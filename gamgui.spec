# PyInstaller spec — builds GamGUI.app (macOS), or the GamGUI folder for the experimental Windows zip.
# Use scripts/build_app.sh (macOS) or scripts/build_windows.py, which vendor GAM and install PyInstaller first.
import os
import re
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("gamgui/web/templates", "gamgui/web/templates"),
    ("gamgui/web/static", "gamgui/web/static"),
]
binaries = []
# The bundle's version (Finder's Get Info, CFBundleShortVersionString) is the package's own, read from its one source.
with open("gamgui/__init__.py", encoding="utf-8") as f:
    VERSION = re.search(r'^__version__ = "([^"]+)"', f.read(), re.M)[1]
hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("keyring.backends")
    + ["uvicorn.lifespan.on", "uvicorn.loops.auto", "uvicorn.protocols.http.auto"]
)

# pywebview + its macOS (Cocoa/WebKit via pyobjc) backend — collect everything it needs.
_wv_datas, _wv_binaries, _wv_hidden = collect_all("webview")
datas += _wv_datas
binaries += _wv_binaries
hiddenimports += _wv_hidden

# Bundle the vendored GAM7 (resolved at runtime via sys._MEIPASS/resources/gam7/gam, or gam.exe and the folder of
# libraries beside it on Windows).
_GAM = "gam.exe" if sys.platform == "win32" else "gam"
if os.path.isdir("gamgui/resources/gam7") and os.path.exists(f"gamgui/resources/gam7/{_GAM}"):
    datas.append(("gamgui/resources/gam7", "resources/gam7"))

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="GamGUI", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="GamGUI")
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="GamGUI.app",
        icon=None,
        bundle_identifier="io.github.goetchstone.gamgui",
        version=VERSION,
        info_plist={
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )
