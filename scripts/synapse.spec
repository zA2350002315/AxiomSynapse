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

# llama.cpp 二进制：仅打 CPU 核心（约 40MB），排除 CUDA 运行时三件套
# （ggml-cuda/cublasLt/cublas 合计约 1.07GB）。GPU 加速可由用户把 CUDA DLL
# 放入可写 BIN_DIR 后启用（开发机 data/bin 已自带）。
_llama_src = os.path.join(ROOT, 'data', 'bin')
_CUDA_DLLS = {'ggml-cuda.dll', 'cublasLt64_12.dll', 'cublas64_12.dll', 'cudart64_12.dll'}
if os.path.isdir(_llama_src):
    _llama_tmp = os.path.join(ROOT, 'build', 'llama-filtered')
    os.makedirs(_llama_tmp, exist_ok=True)
    import shutil
    for _f in os.listdir(_llama_src):
        if _f in _CUDA_DLLS:
            continue
        shutil.copy2(os.path.join(_llama_src, _f), os.path.join(_llama_tmp, _f))
    datas += [(_llama_tmp, 'llama-bin')]

# 瘦身：排除语义记忆 / 训练 / 可选重依赖栈（桌面默认 SA_MEMORY_SEMANTIC=0）。
# 已核查 app/synapse_agent 核心不直接依赖这些；playwright 仅被可选 web_tools 惰性
# 引用（浏览器自动化主路径走 npx @playwright/mcp，不受影响）。
excludes = [
    # 语义记忆 / 训练栈
    'torch', 'torchvision', 'transformers', 'sympy', 'hf_xet',
    'chromadb', 'chromadb_rust_bindings', 'onnxruntime',
    'fastembed', 'sentence_transformers', 'sklearn', 'skimage',
    # 科学计算（核心未用）
    'scipy', 'pandas', 'matplotlib',
    # 可选浏览器 / 网络 / 字体
    'playwright', 'primp', 'fontTools', 'kubernetes',
    # 开发 / 杂项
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
