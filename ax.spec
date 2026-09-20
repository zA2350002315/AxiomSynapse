# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for AxiomSynapse CLI (ax.exe)"""

import sys
from pathlib import Path

block_cipher = None

# 项目根目录
ROOT = Path(SPECPATH).resolve()

a = Analysis(
    ['ax.py'],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        # 打包配置文件模板
        ('config.yaml', '.'),
        ('.env.example', '.'),
    ],
    hiddenimports=[
        'app',
        'app.bootstrap',
        'app.config_loader',
        'app.chat_history',
        'yaml',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter',
        'matplotlib',
        'numpy',
        'pandas',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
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
    name='ax',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,  # 控制台应用（CLI）
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,  # TODO: 加图标
)
