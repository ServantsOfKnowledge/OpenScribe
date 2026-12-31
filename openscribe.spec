# -*- mode: python ; coding: utf-8 -*-
import os
import re
import sys
from pathlib import Path

root = Path(SPECPATH)
cfg_txt = (root / "openscribe" / "config.py").read_text(encoding="utf-8")
_ver_m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', cfg_txt)
_app_version = _ver_m.group(1) if _ver_m else "0.4.1"
icon_icns = root / "dist" / "icon.icns"
icon_ico = root / "dist" / "icon.ico"

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "openscribe.app",
    "openscribe.tray",
    "openscribe.cameras.gphoto2_driver",
    "openscribe.cameras.ptp_camera",
    "openscribe.cameras.mobile",
    "openscribe.cameras.simulated",
]

datas = [
    (str(root / "openscribe" / "collection_sets.json"), "openscribe"),
    (str(root / "openscribe" / "static"), "openscribe/static"),
]

a = Analysis(
    [str(root / "scripts" / "openscribe_entry.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter.test", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="SOK OpenScribe",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        icon=str(icon_icns) if icon_icns.exists() else None,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="SOK OpenScribe",
    )
    app = BUNDLE(
        coll,
        name="SOK OpenScribe.app",
        icon=str(icon_icns) if icon_icns.exists() else None,
        bundle_identifier="org.servantsofknowledge.openscribe",
        info_plist={
            "CFBundleDisplayName": "SOK OpenScribe",
            "CFBundleName": "SOK OpenScribe",
            "CFBundleShortVersionString": _app_version,
            "NSHighResolutionCapable": True,
            "NSCameraUsageDescription": "OpenScribe accesses connected cameras to digitize book pages.",
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="SOK-OpenScribe",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        icon=str(icon_ico) if icon_ico.exists() else None,
    )
