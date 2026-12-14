"""image_backends —— 生图后端（纯函数，stdlib-only，零第三方依赖）。"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from app.app_paths import GEN_DIR  # 生成图写入可写目录（非只读 web）
GEN_URL_PREFIX = "/generated"

_IMG_RE = re.compile(r"/generated/[A-Za-z0-9_.\-]+\.(?:png|jpe?g|webp)")

def extract_image_urls(text: str) -> List[str]:
    """从工具结果文本里抽取已落盘的图片 URL（/generated/...）。"""
    return _IMG_RE.findall(text or "")

def _ensure_dir() -> None:
    GEN_DIR.mkdir(parents=True, exist_ok=True)

def _save_bytes(data: bytes, ext: str = "png") -> str:
    _ensure_dir()
    fn = f"{int(time.time() * 1000)}_{os.urandom(4).hex()}.{ext}"
    (GEN_DIR / fn).write_bytes(data)
    return f"{GEN_URL_PREFIX}/{fn}"

def _save_b64(b64: str, ext: str = "png") -> str:
    return _save_bytes(base64.b64decode(b64), ext)

def _safe_stem(name: str) -> str:
    """把原始文件名清洗成可出现在 URL 中的安全片段（去掉空格/非法字符）。"""
    return re.sub(r"[^A-Za-z0-9_.\-]", "_", name.strip()) or "img"

def publish_local_image(src: str) -> Optional[str]:
    """把工具落盘的本地图片发布为前端可访问的 /generated/ URL。"""
    try:
        p = Path(src)
        if not p.is_file() or p.stat().st_size == 0:
            if p.name:
                safe = _safe_stem(p.stem or "")
                ext = p.suffix.lower().lstrip(".")
                for prev in GEN_DIR.glob(f"*_{safe}.{ext or '*'}"):
                    return f"{GEN_URL_PREFIX}/{prev.name}"
                exact = GEN_DIR / p.name
                if exact.is_file():
                    return f"{GEN_URL_PREFIX}/{p.name}"
            return None
        ext = p.suffix.lower().lstrip(".")
        if ext not in ("png", "jpg", "jpeg", "webp", "gif"):
            return None
        _ensure_dir()
        stem = _safe_stem(p.stem or "")
        fn = f"{int(time.time() * 1000)}_{os.urandom(3).hex()}_{stem}.{ext}"
        (GEN_DIR / fn).write_bytes(p.read_bytes())
        return f"{GEN_URL_PREFIX}/{fn}"
    except Exception:  # noqa: BLE001 - 发布失败不阻塞工具结果
        return None

def _proxy_for_https() -> Optional[str]:
    return (os.environ.get("OPENROUTER_PROXY")
            or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or None)

def _urlopen_with_proxy(req: urllib.request.Request, timeout: int):
    proxy = _proxy_for_https()
    if proxy:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy, "http": proxy}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)

def gen_openrouter(prompt: str, size: str, n: int, *, base_url: str, model: str, api_key: str) -> str:
    """调 OpenAI Images 兼容 /images 端点（OpenRouter / OpenAI 本家 / 硅基流动等均可）。"""
    if not api_key:
        return "[image_gen 失败] 该后端未配置 API Key（请在设置-模型面板为对应 provider 直存 api_key 或配置 env_key 环境变量）"
    base = (base_url or "https://openrouter.ai/api/v1").rstrip("/")
    payload = {"model": model, "prompt": prompt, "size": size}
    req = urllib.request.Request(
        base + "/images", data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
    )
    try:
        with _urlopen_with_proxy(req, timeout=180) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return f"[image_gen 失败] HTTP {e.code}: {e.read().decode()[:200]}"
    except Exception as e:  # noqa: BLE001
        return f"[image_gen 失败] {type(e).__name__}: {e}"
    images = data.get("data") or []
    urls: List[str] = []
    for im in images:
        if im.get("b64_json"):
            urls.append(_save_b64(im["b64_json"]))
        elif im.get("url"):
            urls.append(im["url"])
    if not urls:
        return f"[image_gen 失败] 接口未返回图像（data 为空）。响应摘要: {str(data)[:200]}"
    shown = urls[:n]
    return "已生成 " + str(len(urls)) + " 张图：\n" + "\n".join(f"![生成图]({u})" for u in shown)

def _default_comfyui_workflow(prompt: str, size: str, checkpoint: str) -> dict:
    try:
        w, h = (int(x) for x in size.split("x"))
    except Exception:
        w, h = 1024, 1024
    wf: dict = {}
    wf["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}}
    wf["2"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}}
    wf["3"] = {"class_type": "CLIPTextEncode",
               "inputs": {"text": "low quality, worst quality, bad anatomy, extra limbs", "clip": ["1", 1]}}
    wf["5"] = {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}}
    wf["4"] = {"class_type": "KSampler", "inputs": {
        "seed": int(time.time() * 1000) % 1000000, "steps": 25, "cfg": 7.0,
        "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
        "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
        "latent_image": ["5", 0],
    }}
    wf["6"] = {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0], "vae": ["1", 2]}}
    wf["7"] = {"class_type": "SaveImage",
               "inputs": {"images": ["6", 0], "filename_prefix": "synapse"}}
    return {"prompt": wf, "client_id": "synapse"}

def gen_comfyui(prompt: str, size: str, n: int, *, base_url: str, checkpoint: str) -> str:
    base = (base_url or "http://127.0.0.1:8188").rstrip("/")
    workflow = _default_comfyui_workflow(prompt, size, checkpoint or "dreamshaper_8.safetensors")
    req = urllib.request.Request(
        base + "/prompt", data=json.dumps(workflow).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            q = json.loads(r.read().decode())
    except Exception as e:  # noqa: BLE001
        return (f"[image_gen 失败] 无法连接 ComfyUI（{base}）。请确认 ComfyUI 已启动、"
                f"COMFYUI_BASE_URL 正确，且 checkpoint 已载入：{type(e).__name__}: {e}")
    pid = q.get("prompt_id")
    if not pid:
        return f"[image_gen 失败] ComfyUI 未返回 prompt_id：{q}"
    out_urls: List[str] = []
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + f"/history/{pid}", timeout=10) as r:
                hist = json.loads(r.read().decode())
        except Exception:
            time.sleep(2)
            continue
        if pid in hist:
            for node_out in hist[pid].get("outputs", {}).values():
                for img in node_out.get("images", []):
                    fn = img["filename"]
                    sub = img.get("subfolder", "")
                    url = (f"{base}/view?filename={urllib.parse.quote(fn)}"
                           f"&subfolder={urllib.parse.quote(sub)}&type={img.get('type', 'output')}")
                    try:
                        with urllib.request.urlopen(url, timeout=30) as ir:
                            out_urls.append(_save_bytes(ir.read()))
                    except Exception:
                        out_urls.append(url)
            break
        time.sleep(2)
    else:
        return "[image_gen 失败] ComfyUI 生成超时（180s）"
    if not out_urls:
        return "[image_gen 失败] ComfyUI 完成但未产出图像"
    return "已生成 " + str(len(out_urls)) + " 张图：\n" + "\n".join(f"![生成图]({u})" for u in out_urls[:n])

def generate(backend_cfg: Dict[str, object], prompt: str, size: str = "1024x1024", n: int = 1) -> str:
    """按后端配置条目生成图片。backend_cfg: image_config.load_config() 里某个后端记录。"""
    n = max(1, min(int(n), 4))
    try:
        kind = (backend_cfg.get("backend") or "openrouter").lower()
        if kind == "comfyui":
            return gen_comfyui(
                prompt, size, n,
                base_url=backend_cfg.get("base_url") or "http://127.0.0.1:8188",
                checkpoint=backend_cfg.get("checkpoint") or "dreamshaper_8.safetensors",
            )
        api_key = (backend_cfg.get("api_key") or "").strip()
        if not api_key:
            env_key = backend_cfg.get("env_key") or ""
            api_key = os.environ.get(env_key, "") if env_key else ""
        return gen_openrouter(
            prompt, size, n,
            base_url=backend_cfg.get("base_url") or "https://openrouter.ai/api/v1",
            model=backend_cfg.get("model") or "google/gemini-3-pro-image",
            api_key=api_key,
        )
    except Exception as exc:  # noqa: BLE001 - 生图失败不应击穿调用方
        return f"[image_gen 错误] {type(exc).__name__}: {exc}"
