# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for NewsFlow AI Desktop (Requirement 16.1).

Builds a one-folder application bundling the PySide6 UI, SQLAlchemy/Alembic data
layer, and service providers. The spec is cross-platform: ``scripts/build.py``
invokes it via ``PyInstaller --noconfirm newsflow.spec`` on each target OS, after
which platform-specific packagers (NSIS installer, DMG, AppImage) and a portable
ZIP wrap the produced ``dist/`` output.
"""

from pathlib import Path

block_cipher = None

PROJECT_ROOT = Path(SPECPATH)  # noqa: F821 - SPECPATH injected by PyInstaller

# Data files bundled with the app: Alembic migrations and UI assets.
datas = [
    (str(PROJECT_ROOT / "app" / "database" / "migrations"), "app/database/migrations"),
    (str(PROJECT_ROOT / "alembic.ini"), "."),
]

# Hidden imports PyInstaller's static analysis can miss (dynamic SQLAlchemy
# dialects, async driver, and Qt platform plugins are handled by their hooks).
hiddenimports = [
    "aiosqlite",
    "app.database.models",
]

a = Analysis(  # noqa: F821 - provided by PyInstaller at build time
    ["app/main.py"],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NewsFlowAI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="NewsFlowAI",
)
