"""The Windows secret store: each item encrypted with DPAPI and kept as one file under %LOCALAPPDATA%\\GamGUI\\vault.

Windows Credential Manager (keyring's Windows backend) caps an item at 2,560 bytes, and oauth2service.json is
bigger, so it can't hold the credentials. DPAPI has no size cap. It encrypts to the signed-in Windows user: another
user, or the file copied to another PC, can't read it, but any program running as that user can. The Keychain asks
before another app reads an item; Windows has nothing like that (SECURITY.md).
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import secrets
from pathlib import Path
from typing import Callable, Optional

from .. import fsys
from ..paths import app_data_dir

# Mixed into every item, so a blob from another program's DPAPI use doesn't decrypt here by accident.
_ENTROPY = b"GamGUI vault v1"
_CAP = 1 << 20


class VaultError(Exception):
    """An item that is there but can't be read or written. Never read as "no such item"."""


def _keyring_error() -> type:
    try:
        from keyring.errors import KeyringError
        return KeyringError
    except ImportError:          # pragma: no cover - keyring is an app dependency
        return Exception


class DpapiBackend:
    """keyring's get/set/delete, kept as DPAPI-encrypted files. ``protect`` and ``unprotect`` are DPAPI by default;
    tests on macOS pass a stand-in that fails on a changed blob as DPAPI does."""

    def __init__(self, root: Optional[Path] = None, protect: Optional[Callable[[bytes], bytes]] = None,
                 unprotect: Optional[Callable[[bytes], bytes]] = None) -> None:
        self.root = Path(root) if root else app_data_dir() / "vault"
        self._protect = protect or _dpapi_protect
        self._unprotect = unprotect or _dpapi_unprotect
        # A failure is a KeyringError, so every route that already says "the Keychain refused" says it here too.
        self._error = type("DpapiVaultError", (VaultError, _keyring_error()), {})

    def _name(self, service: str, username: str) -> str:
        # Hashed, so the name is exact (no case folding by NTFS) and says nothing about the domain.
        return hashlib.sha256(f"{service}\x00{username}".encode("utf-8")).hexdigest() + ".bin"

    def _folder(self) -> fsys.Dir:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            return fsys.open_dir(self.root)
        except OSError as exc:
            raise self._error(f"{self.root} isn't a folder GamGUI can use (it may be a link).") from exc

    def get_password(self, service: str, username: str) -> Optional[str]:
        folder = self._folder()
        try:
            try:
                fd = fsys.open_in(folder, self._name(service, username), os.O_RDONLY)
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise self._error("A stored credential couldn't be opened.") from exc
            try:
                blob = os.read(fd, _CAP + 1)
            except OSError as exc:
                raise self._error("A stored credential couldn't be read.") from exc
            finally:
                os.close(fd)
        finally:
            fsys.close_dir(folder)
        if not blob or len(blob) > _CAP:
            raise self._error("A stored credential is empty or too large to be one.")
        try:
            return self._unprotect(blob).decode("utf-8")
        except (OSError, ValueError) as exc:
            raise self._error("A stored credential couldn't be decrypted for this Windows user.") from exc

    def set_password(self, service: str, username: str, password: str) -> None:
        try:
            blob = self._protect(password.encode("utf-8"))
        except (OSError, ValueError) as exc:
            raise self._error("Windows couldn't encrypt the credential.") from exc
        name = self._name(service, username)
        temp = f".{name}.{secrets.token_hex(6)}"
        folder = self._folder()
        try:
            fd = fsys.open_in(folder, temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                written = 0
                while written < len(blob):
                    written += os.write(fd, blob[written:])
                os.fsync(fd)
            finally:
                os.close(fd)
            fsys.replace_in(folder, temp, name)
        except OSError as exc:
            try:
                fsys.unlink_in(folder, temp)
            except OSError:
                pass
            raise self._error("The credential couldn't be saved.") from exc
        finally:
            fsys.close_dir(folder)

    def delete_password(self, service: str, username: str) -> None:
        folder = self._folder()
        try:
            fsys.unlink_in(folder, self._name(service, username))
        except FileNotFoundError:
            return                      # deleting an absent item is a no-op, as keyring's is
        except OSError as exc:
            raise self._error("A stored credential couldn't be deleted; it may still be there.") from exc
        finally:
            fsys.close_dir(folder)


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> "tuple[_Blob, ctypes.Array]":
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(call: str, data: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)        # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)      # type: ignore[attr-defined]
    data_in, _keep_in = _blob(data)
    entropy, _keep_e = _blob(_ENTROPY)
    out = _Blob()
    ui_forbidden = 0x1    # CRYPTPROTECT_UI_FORBIDDEN; never CRYPTPROTECT_LOCAL_MACHINE: the user's key, not the PC's
    if call == "protect":
        ok = crypt32.CryptProtectData(ctypes.byref(data_in), None, ctypes.byref(entropy), None, None, ui_forbidden,
                                      ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(data_in), None, ctypes.byref(entropy), None, None, ui_forbidden,
                                        ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.get_last_error(), f"DPAPI {call} failed")  # type: ignore[attr-defined]
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def _dpapi_protect(data: bytes) -> bytes:
    return _dpapi("protect", data)


def _dpapi_unprotect(blob: bytes) -> bytes:
    return _dpapi("unprotect", blob)
