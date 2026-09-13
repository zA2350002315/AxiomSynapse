# -*- mode: python ; coding: utf-8 -*-
# AxiomSynapse Tauri sidecar 构建脚本（onefile）。
# 在项目根执行： .venv\Scripts\pyinstaller scripts\synapse.spec --noconfirm
import os
import sys

# SPECPATH 由 PyInstaller 注入 = 本 spec 所在目录（scripts/），其上一级即项目根
ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))
sys.path.insert(0, ROOT)

from PyInstaller.utils.hooks import collect_submodules, collect_data_files

hiddenimports = ['mcp']
hiddenimports += collect_submodules('app')
hiddenimports += collect_submodules('synapse_agent')

# 包内非 .py 数据（json 模板 / 配置 / graph_config 等）
datas = collect_data_files('app')

# 前端构建产物（只读资源）-> 解包根 web/
datas += [(os.path.join(ROOT, 'web'), 'web')]

# llama.cpp 二进制（体积小），冻结后由 app_paths 首次运行播种到可写目录
_llama_src = os.path.join(ROOT, 'data', 'bin')
if os.path.isdir(_llama_src):
    datas += [(_llama_src, 'llama-bin')]

# 瘦身：排除语义记忆 / 训练重依赖栈（桌面默认 SA_MEMORY_SEMANTIC=0，不加载这些）
excludes = [
    'torch', 'torchvision', 'transformers', 'chromadb', 'onnxruntime',
    'fastembed', 'sentence_transformers', 'spacy', 'matplotlib', 'pandas',
    'notebook', 'pytest', 'IPython', 'tkinter',
]

a = Analysis(
    [os.path.join(ROOT, 'electron', 'backend_entry.py')],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='synapse',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,           # windowed：不弹黑控制台；stdout/stderr 落 LOG_DIR
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
