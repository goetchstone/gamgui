"""The Windows secret store (secrets/dpapi.py). On macOS a stand-in replaces DPAPI and refuses a changed blob as
DPAPI does; on Windows CI the real DPAPI runs, with a service-account key bigger than Credential Manager holds."""

from __future__ import annotations

import hashlib
import json
import sys

import pytest

from gamgui.core import fsys
from gamgui.core.secrets.dpapi import DpapiBackend, VaultError
from gamgui.core.secrets.vault import SecretsVault

BIG_KEY = json.dumps({"type": "service_account", "client_id": "1", "client_email": "gam@p.iam.gserviceaccount.com",
                      "private_key": "-----BEGIN PRIVATE KEY-----\n" + "A" * 3200 + "\n-----END PRIVATE KEY-----\n"})


def _fake_protect(data: bytes) -> bytes:
    return b"F" + hashlib.sha256(data).digest() + data[::-1]


def _fake_unprotect(blob: bytes) -> bytes:
    if blob[:1] != b"F":
        raise OSError(13, "not ours")
    data = blob[33:][::-1]
    if hashlib.sha256(data).digest() != blob[1:33]:
        raise OSError(13, "changed")
    return data


@pytest.fixture(params=["posix-fs", "windows-fs"])
def backend(request, tmp_path, monkeypatch):
    if request.param == "posix-fs" and sys.platform == "win32":
        pytest.skip("the POSIX calls don't exist on Windows")
    monkeypatch.setattr(fsys, "_emulate", request.param == "windows-fs")
    return DpapiBackend(tmp_path / "vault", _fake_protect, _fake_unprotect)


def test_a_key_bigger_than_credential_manager_holds_round_trips(backend):
    assert len(BIG_KEY.encode("utf-16-le")) > 2560
    backend.set_password("gamgui:example.com", "oauth2service", BIG_KEY)
    assert backend.get_password("gamgui:example.com", "oauth2service") == BIG_KEY
    assert backend.get_password("gamgui:example.com", "oauth2") is None


def test_names_are_exact_so_the_vault_does_not_fold_case(backend):
    vault = SecretsVault(backend)
    assert vault.folds_case() is False


def test_a_changed_or_foreign_blob_is_an_error_never_a_missing_item(backend):
    backend.set_password("s", "u", "secret")
    [stored] = [p for p in backend.root.iterdir() if not p.name.startswith(".")]
    stored.write_bytes(stored.read_bytes()[:-1] + b"X")
    with pytest.raises(VaultError):
        backend.get_password("s", "u")           # unknown, not "no credentials" (invariant 10)


def test_delete_is_a_no_op_when_absent_and_leaves_no_file(backend):
    backend.delete_password("s", "u")
    backend.set_password("s", "u", "x")
    backend.delete_password("s", "u")
    assert backend.get_password("s", "u") is None and list(backend.root.iterdir()) == []


def test_a_linked_vault_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(fsys, "_emulate", True)
    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "vault").symlink_to(real)
    b = DpapiBackend(tmp_path / "vault", _fake_protect, _fake_unprotect)
    with pytest.raises(VaultError):
        b.set_password("s", "u", "x")
    assert list(real.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="real DPAPI exists only on Windows")
def test_real_dpapi_holds_a_large_service_account_key(tmp_path):
    b = DpapiBackend(tmp_path / "vault")
    b.set_password("gamgui:example.com", "oauth2service", BIG_KEY)
    assert b.get_password("gamgui:example.com", "oauth2service") == BIG_KEY
    [stored] = list((tmp_path / "vault").iterdir())
    assert BIG_KEY.encode() not in stored.read_bytes()          # encrypted on disk
