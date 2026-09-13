"""app/app_paths.py — 统一路径（2026-09-13，为 PyInstaller 冻结 / Tauri 打包服务）。

区分两类目录：
- ``RESOURCE_DIR``：只读资源（打包进包的 web 前端等）。开发态=项目根；
  PyInstaller onefile 冻结态=``sys._MEIPASS`` 临时解包目录。
- ``WRITABLE_DIR``：可写数据（SQLite、生成产物、日志、本地模型/llama 二进制）。
  开发态=项目根；安装态=``%APPDATA%\\AxiomSynapse``；便携态=exe 同级（需存在
  ``portable.flag`` 显式声明）。

相对路径与 ``./data/*`` 一律锚定到 WRITABLE_DIR，避免装在 Program Files 只读目录
或 onefile 临时目录被清空导致的数据丢失。可用环境变量 ``SA_APP_DIR`` 覆盖可写根。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

IS_FROZEN = bool(getattr(sys, "frozen", False))


def _resource_dir() -> Path:
    if IS_FROZEN:
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _writable_dir() -> Path:
    if not IS_FROZEN:
        return Path(__file__).resolve().parents[1]
    exe_dir = Path(sys.executable).resolve().parent
    # 便携形态：exe 旁显式存在 portable.flag → 就地写（U盘/绿色版）
    if (exe_dir / "portable.flag").exists():
        return exe_dir
    # 安装形态：写入当前用户 APPDATA（Roaming）
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "AxiomSynapse"
    return exe_dir


RESOURCE_DIR = _resource_dir()
WRITABLE_DIR = _writable_dir()

# 环境变量显式覆盖可写根（测试隔离 / 自定义数据位置）
_override = os.environ.get("SA_APP_DIR")
if _override:
    WRITABLE_DIR = Path(_override)

DATA_DIR = WRITABLE_DIR / "data"
WEB_DIR = RESOURCE_DIR / "web"
BIN_DIR = DATA_DIR / "bin"
MODELS_DIR = DATA_DIR / "models"
GEN_DIR = DATA_DIR / "generated"
LOG_DIR = DATA_DIR / "logs"

# 导入即保证关键可写目录存在
for _d in (DATA_DIR, GEN_DIR, LOG_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _seed_llama_bin() -> None:
    """冻结态首次运行：把随包的 llama.cpp 二进制从只读资源复制到可写 BIN_DIR。"""
    if not IS_FROZEN:
        return
    src = RESOURCE_DIR / "llama-bin"
    if not src.is_dir():
        return
    try:
        if (BIN_DIR / "llama-server.exe").exists():
            return
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        import shutil
        # exe 与 dll 都要复制：llama-server.exe 依赖 impl/common/ggml/libomp 等 DLL
        for _f in src.iterdir():
            if _f.is_file():
                shutil.copy2(_f, BIN_DIR / _f.name)
    except OSError:
        pass


_seed_llama_bin()
