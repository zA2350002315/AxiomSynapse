"""app/app_paths.py — 统一路径（2026-09-13，为 PyInstaller 冻结 / Tauri 打包服务）。"""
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
    if (exe_dir / "portable.flag").exists():
        return exe_dir
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "AxiomSynapse"
    return exe_dir

RESOURCE_DIR = _resource_dir()
WRITABLE_DIR = _writable_dir()

_override = os.environ.get("SA_APP_DIR")
if _override:
    WRITABLE_DIR = Path(_override)

DATA_DIR = WRITABLE_DIR / "data"
WEB_DIR = RESOURCE_DIR / "web"
BIN_DIR = DATA_DIR / "bin"
MODELS_DIR = DATA_DIR / "models"
GEN_DIR = DATA_DIR / "generated"
LOG_DIR = DATA_DIR / "logs"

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
        for _f in src.iterdir():
            if _f.is_file():
                shutil.copy2(_f, BIN_DIR / _f.name)
    except OSError:
        pass

_seed_llama_bin()
