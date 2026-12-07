# PyInstaller spec for Windows, macOS and Linux. Build with:  python build.py
# Folder ("onedir") build, UPX off, no admin manifest: the combination least likely to trigger antivirus false positives.
import os
import sys

from PyInstaller.utils.hooks import collect_all

sys.path.insert(0, SPECPATH)  # noqa: F821 - SPECPATH is injected by PyInstaller
from tekserve_local import __version__  # noqa: E402

APP_NAME = "TekServeLocal"
BUNDLE_ID = "tech.teksquad.tekserve.local"
ASSETS = os.path.join(SPECPATH, "tekserve_local", "assets")  # noqa: F821

ctk_datas, ctk_binaries, ctk_hidden = collect_all("customtkinter")

a = Analysis(  # noqa: F821
    ["tekserve_local/__main__.py"],
    pathex=[SPECPATH],  # noqa: F821
    binaries=ctk_binaries,
    datas=ctk_datas + [(ASSETS, "tekserve_local/assets")],  # window icon is loaded from here at runtime
    hiddenimports=ctk_hidden + ["tekserve_local.gui", "segno", "cryptography"],  # GUI is imported lazily so headless mode works without Tk
    excludes=["tkinter.test", "test", "matplotlib", "numpy", "pandas", "scipy", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

version_resource = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )

    parts = (tuple(int(p) for p in __version__.split(".")) + (0, 0, 0, 0))[:4]
    version_resource = VSVersionInfo(
        ffi=FixedFileInfo(filevers=parts, prodvers=parts, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "TekSquad"),
                StringStruct("FileDescription", "TekServe Local - local network file sharing"),
                StringStruct("FileVersion", __version__),
                StringStruct("InternalName", APP_NAME),
                StringStruct("OriginalFilename", f"{APP_NAME}.exe"),
                StringStruct("ProductName", "TekServe Local"),
                StringStruct("ProductVersion", __version__),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    console=False,
    upx=False,
    strip=False,
    version=version_resource,
    icon=os.path.join(ASSETS, "icon.ico") if sys.platform == "win32" else None,
    disable_windowed_traceback=True,
)
coll = COLLECT(  # noqa: F821
    exe, a.binaries, a.datas,
    name=APP_NAME,
    upx=False,
    strip=False,
)

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name=f"{APP_NAME}.app",
        icon=os.path.join(ASSETS, "icon.icns"),
        bundle_identifier=BUNDLE_ID,
        info_plist={
            "CFBundleName": "TekServe Local",
            "CFBundleDisplayName": "TekServe Local",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
        },
    )
