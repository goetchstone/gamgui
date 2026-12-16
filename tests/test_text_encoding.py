"""Every text read and write in the app names its encoding. Windows Python defaults to the locale's (cp1252), so a store
written as UTF-8 and read without one came back "unreadable" there and was set aside; the Windows CI build caught a
script doing the same."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The app, and the scripts that run on Windows (the rest are macOS and developer tools).
ON_WINDOWS = ("check_app.py", "check_windows.py", "build_windows.py", "fetch_gam_windows.py")
FILES = sorted((ROOT / "gamgui").rglob("*.py")) + [p for p in sorted((ROOT / "scripts").glob("*.py")) if p.name in ON_WINDOWS]


def _text_mode(call: ast.Call) -> bool:
    """open()/fdopen() in text mode: no mode, or a mode without 'b'."""
    mode = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "mode"), None)
    if mode is None:
        return True
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" not in mode.value


def _missing_encoding(tree: ast.AST):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
        if name in ("read_text", "write_text"):
            yield node.lineno
        elif name == "open" and owner in ("", "io") and _text_mode(node):
            yield node.lineno
        elif name == "fdopen" and owner == "os" and _text_mode(node):
            yield node.lineno


def test_every_text_read_and_write_names_its_encoding():
    found = [f"{p.relative_to(ROOT)}:{line}" for p in FILES if "resources" not in p.parts
             for line in _missing_encoding(ast.parse(p.read_text(encoding="utf-8")))]
    assert not found, "pass encoding='utf-8' (Windows defaults to cp1252): " + ", ".join(found)


def test_the_windows_zip_s_sha256_is_written_with_lf():
    # On Windows, write_text turns "\n" into "\r\n"; shasum -c on a Mac then reads the file name with the \r on it and
    # finds no such file. The release carries this .sha256 beside the Mac zip's, which is LF.
    tree = ast.parse((ROOT / "scripts" / "build_windows.py").read_text(encoding="utf-8"))
    writes = [c for c in ast.walk(tree)
              if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "write_text"]
    assert writes and all(any(k.arg == "newline" and isinstance(k.value, ast.Constant) and k.value.value == "\n"
                              for k in c.keywords) for c in writes)
