"""app/gpu_runtime.py — NVIDIA GPU 运行时按需启用（2026-09-13）。

安装包内置 CPU 版 llama（小）。本机若有 N 卡，可通过一个"GPU 组件包"
（含与随包 llama 匹配的 ggml-cuda.dll 及 CUDA 运行时）启用 GPU 加速。

设计原则：
- 纯标准库、fail-safe：任何检测/下载/解压失败都不抛到主流程，更不影响云端模式；
- 组件来源优先级：SA_GPU_PACK（环境变量路径）> 程序/安装目录 > 用户下载目录
  > SA_GPU_PACK_URL（在线下载）；
- 只把白名单 DLL 部署到可写 BIN_DIR，不写其它位置。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from app.app_paths import BIN_DIR, IS_FROZEN

# 随包 llama（build 10919）所需的 CUDA 组件，缺一不可
_REQUIRED = ("ggml-cuda.dll", "cublasLt64_12.dll", "cublas64_12.dll", "cudart64_12.dll")


def detect_nvidia() -> dict | None:
    """返回 {name, vram_mb}；无 N 卡或检测失败返回 None。"""
    # 1) nvidia-smi 最可靠（驱动自带）
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if out.returncode == 0 and out.stdout.strip():
            parts = [p.strip() for p in out.stdout.strip().splitlines()[0].split(",")]
            vram_mb = 0
            if len(parts) > 1 and "MiB" in parts[1]:
                try:
                    vram_mb = int(parts[1].split()[0])
                except ValueError:
                    pass
            return {"name": parts[0], "vram_mb": vram_mb}
    except Exception as e:
            import logging
            logging.getLogger(__name__).warning("操作失败: %s", e)
    # 2) Windows 管理接口兜底
    if sys.platform.startswith("win"):
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_VideoController | "
                 "Where-Object { $_.Name -match 'NVIDIA' } | "
                 "Select-Object -First 1).Name"],
                capture_output=True, text=True, timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            name = out.stdout.strip()
            if name:
                return {"name": name, "vram_mb": 0}
        except Exception as e:
                import logging
                logging.getLogger(__name__).warning("操作失败: %s", e)
    return None


def gpu_enabled() -> bool:
    return (BIN_DIR / "ggml-cuda.dll").exists()


def _candidate_sources() -> list[Path]:
    """按优先级收集可能的 GPU 包（目录或 zip）。"""
    found: list[Path] = []
    search_dirs: list[Path] = []
    env_pack = os.environ.get("SA_GPU_PACK")
    if env_pack:
        p = Path(env_pack)
        if p.exists():
            found.append(p)
    if IS_FROZEN:
        search_dirs.append(Path(sys.executable).resolve().parent)  # 程序/便携目录
    dl = Path.home() / "Downloads"
    search_dirs.append(dl)
    for d in search_dirs:
        if not d.is_dir():
            continue
        z = d / "gpu-pack.zip"
        if z.exists():
            found.append(z)
        zd = d / "gpu-pack"
        if zd.is_dir():
            found.append(zd)
        try:
            for z in d.glob("AxiomSynapse-gpu-pack*.zip"):
                found.append(z)
        except OSError:
            pass
    # 去重并保持顺序
    seen, uniq = set(), []
    for p in found:
        rp = str(p.resolve())
        if rp not in seen:
            seen.add(rp)
            uniq.append(p)
    return uniq


def _collect_from_dir(src: Path) -> dict[str, Path]:
    """从目录中找到所需 DLL（允许嵌套一层）。"""
    picked: dict[str, Path] = {}
    for name in _REQUIRED:
        direct = src / name
        if direct.is_file():
            picked[name] = direct
            continue
        try:
            for sub in src.rglob(name):
                picked[name] = sub
                break
        except OSError:
            pass
    return picked


def _deploy(picked: dict[str, Path]) -> int:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    for name, src in picked.items():
        dst = BIN_DIR / name
        if not dst.exists():
            shutil.copy2(src, dst)
        n += 1
    return n


def _try_source(src: Path) -> int:
    """从目录或 zip 部署，返回部署的组件数；失败返回 0。"""
    try:
        if src.is_dir():
            picked = _collect_from_dir(src)
            return _deploy(picked) if len(picked) == len(_REQUIRED) else 0
        if src.is_file() and src.suffix.lower() == ".zip":
            with tempfile.TemporaryDirectory(prefix="gpupack_") as td:
                with zipfile.ZipFile(src) as z:
                    z.extractall(td)
                picked = _collect_from_dir(Path(td))
                return _deploy(picked) if len(picked) == len(_REQUIRED) else 0
    except Exception:
        return 0
    return 0


def _try_download(url: str) -> int:
    try:
        import urllib.request
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
            tmp = tf.name
        urllib.request.urlretrieve(url, tmp)
        n = _try_source(Path(tmp))
        try:
            os.remove(tmp)
        except OSError:
            pass
        return n
    except Exception:
        return 0


def ensure_gpu_runtime(auto: bool = True) -> dict:
    """检测并在可行时自动启用 GPU。返回状态字典（绝不抛异常）。"""
    gpu = detect_nvidia()
    enabled_before = gpu_enabled()
    status = {
        "has_nvidia": gpu is not None,
        "gpu": gpu,
        "enabled": enabled_before,
        "action": "already-enabled" if enabled_before else
                  ("no-nvidia" if gpu is None else "missing"),
        "detail": "",
    }
    if enabled_before or gpu is None or not auto:
        return status
    for src in _candidate_sources():
        if _try_source(src) and gpu_enabled():
            status.update(enabled=True, action="installed",
                          detail=f"from {src.name}")
            return status
    url = os.environ.get("SA_GPU_PACK_URL")
    if url and _try_download(url) and gpu_enabled():
        status.update(enabled=True, action="downloaded", detail=url)
        return status
    status["detail"] = "未找到匹配的 GPU 组件包 gpu-pack.zip"
    return status
