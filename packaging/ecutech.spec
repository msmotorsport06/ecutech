# -*- mode: python ; coding: utf-8 -*-
"""Spécification PyInstaller pour ECUTech (application de bureau).

Produit un exécutable unique (onefile) qui lance le serveur local et ouvre
l'interface dans le navigateur. Les données du paquet (interface web, profils
MS43, définitions, bibliothèque, clé de licence) sont embarquées.

Build :  pyinstaller packaging/ecutech.spec
"""
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, collect_all

_ICON = "ecutech.ico" if (sys.platform == "win32" and os.path.exists("ecutech.ico")) else None

block_cipher = None

# Toutes les données non-.py du paquet (web/static, profiles/ms43, library, *.pem…)
datas = collect_data_files("ecutech", include_py_files=False)

# uvicorn/starlette chargent des sous-modules dynamiquement.
hiddenimports = (
    collect_submodules("ecutech")
    + collect_submodules("uvicorn")
    + ["python_multipart", "multipart"]
)
u_datas, u_bins, u_hidden = collect_all("uvicorn")
datas += u_datas
hiddenimports += u_hidden

a = Analysis(
    ["ecutech_launcher.py"],
    pathex=[".."],
    binaries=u_bins,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PySide6", "pytest", "anthropic"],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ECUTech",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,            # garde une console (affiche l'URL ; fermer = quitter)
    disable_windowed_traceback=False,
    icon=_ICON,
)
