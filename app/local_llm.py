"""本地大模型推理管理器。

职责：
- 下载 llama-server 二进制（Windows，免编译）
- 下载 GGUF 模型到 data/models/
- 启停 llama-server 子进程（OpenAI 兼容 API）
- 健康检查 + 自动注册到 models.json
- 支持远程模式（只填 URL，不下载二进制/模型）

配置统一到 models.json：本地模型使用 provider == "local-llm"，
下载信息存放在模型条目的 "local" 扩展字段中。
"""
import json
from app.state_schema import sp
import os
import subprocess
import threading
import time
import urllib.request
import urllib.parse
from pathlib import Path
from typing import Optional

# 项目根目录
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
MODELS_DIR = DATA_DIR / "models"
BIN_DIR = DATA_DIR / "bin"
MODELS_DIR.mkdir(parents=True, exist_ok=True)
BIN_DIR.mkdir(parents=True, exist_ok=True)

# llama-server 下载地址（GitHub releases，Windows CUDA 12 版本）
LLAMA_SERVER_VERSION = "b10868"
LLAMA_SERVER_URL = (
    f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_SERVER_VERSION}/"
    f"llama-{LLAMA_SERVER_VERSION}-bin-win-cuda-12.4-x64.zip"
)
LLAMA_SERVER_EXE = BIN_DIR / "llama-server.exe"

# 模型配置文件（统一到 models.json）
MODELS_JSON = ROOT / "models.json"
LOCAL_PROVIDER_ID = "local-llm"

DEFAULT_PORT = 18080


def _to_legacy_format(model: dict) -> dict:
    """将 models.json 中的新格式转换为旧格式（兼容现有代码）。"""
    local = model.get("local", {})
    model_id = model.get("id", "")
    # 去掉 local/ 前缀
    if model_id.startswith("local/"):
        model_id = model_id[6:]
    label = model.get("label", model.get("name", ""))
    # 去掉"（本地）"后缀
    if label.endswith("（本地）"):
        label = label[:-4]
    return {
        "id": model_id,
        "name": label,
        "size": local.get("size", "?"),
        "desc": local.get("desc", ""),
        "preset": local.get("preset", False),
        "url": local.get("download_url", ""),
        "filename": local.get("filename", model.get("model", "")),
    }


def _to_new_format(model: dict) -> dict:
    """将旧格式转换为 models.json 中的新格式。"""
    model_id = model.get("id", "")
    # 确保没有 local/ 前缀
    if model_id.startswith("local/"):
        model_id = model_id[6:]
    name = model.get("name", "")
    # 确保有"（本地）"后缀
    if not name.endswith("（本地）"):
        label = f"{name}（本地）"
    else:
        label = name
    filename = model.get("filename", "")
    return {
        "id": f"local/{model_id}",
        "label": label,
        "provider": LOCAL_PROVIDER_ID,
        "model": filename,
        "purpose": "chat",
        "local": {
            "size": model.get("size", "?"),
            "desc": model.get("desc", "自定义模型"),
            "preset": model.get("preset", False),
            "download_url": model.get("url", ""),
            "filename": filename,
        },
    }


def _load_models() -> list:
    """从 models.json 加载本地模型列表（provider == local-llm）。"""
    try:
        cfg = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
        local_models = [
            _to_legacy_format(m)
            for m in cfg.get("models", [])
            if m.get("provider") == LOCAL_PROVIDER_ID
        ]
        if local_models:
            return local_models
    except Exception:
        pass
    return []


def _save_models(models: list):
    """将本地模型列表保存回 models.json（替换所有 local-llm 模型）。"""
    try:
        cfg = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    except Exception:
        cfg = {"providers": {}, "models": [], "wire_apis": []}

    # 确保 local-llm provider 存在
    providers = cfg.setdefault("providers", {})
    if LOCAL_PROVIDER_ID not in providers:
        providers[LOCAL_PROVIDER_ID] = {
            "id": LOCAL_PROVIDER_ID,
            "name": "本地 llama-server",
            "base_url": f"http://127.0.0.1:{DEFAULT_PORT}/v1",
            "env_key": "",
            "api_key": "local",
            "wire_api": "chat",
            "type": "local",
        }

    # 移除所有 local-llm 模型，然后添加新的
    non_local = [
        m for m in cfg.get("models", [])
        if m.get("provider") != LOCAL_PROVIDER_ID
    ]
    new_local = [_to_new_format(m) for m in models]
    cfg["models"] = new_local + non_local

    MODELS_JSON.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


class LocalLLMManager:
    """单例：管理本地 llama-server 生命周期。"""

    _instance: Optional["LocalLLMManager"] = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self._proc: Optional[subprocess.Popen] = None
        self._port = DEFAULT_PORT
        self._current_model: Optional[str] = None
        self._download_state: dict = {}  # model_id -> {total, downloaded, status}
        self._status_file = DATA_DIR / "local_llm_status.json"
        self._models = _load_models()
        self._load_status()

    # ------------------------------------------------------------------ status

    def _load_status(self):
        if self._status_file.exists():
            try:
                self._saved = json.loads(self._status_file.read_text(encoding="utf-8"))
            except Exception:
                self._saved = {}
        else:
            self._saved = {}

    def _save_status(self):
        self._status_file.write_text(
            json.dumps(self._saved, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def status(self) -> dict:
        alive = self._proc is not None and self._proc.poll() is None
        return {
            "running": alive,
            "port": self._port if alive else None,
            "model": self._current_model,
            "binary_exists": LLAMA_SERVER_EXE.exists(),
            "models_dir": str(MODELS_DIR),
            "preset_models": self._models,
            "local_models": self.list_local_models(),
            "downloads": self._download_state,
        }

    # ------------------------------------------------------------------ models

    def list_local_models(self) -> list:
        """列出 data/models/ 下的 GGUF 文件。"""
        models = []
        for f in MODELS_DIR.glob("*.gguf"):
            size_mb = f.stat().st_size / (1024 * 1024)
            models.append({
                "filename": f.name,
                "path": str(f),
                "size_mb": round(size_mb, 1),
                "size": f"{size_mb/1024:.1f} GB" if size_mb > 1024 else f"{size_mb:.0f} MB",
            })
        return models

    def download_model(self, model_id: str) -> dict:
        """下载预置模型，返回 {ok, message}。下载在后台线程进行。"""
        preset = next((m for m in self._models if m["id"] == model_id), None)
        if not preset:
            return {"ok": False, "error": f"未知模型: {model_id}"}

        dest = MODELS_DIR / preset["filename"]
        if dest.exists():
            return {"ok": True, "message": "模型已存在", "filename": preset["filename"]}

        # 检查是否已在下载
        if model_id in self._download_state and self._download_state[model_id]["status"] == "downloading":
            return {"ok": False, "error": "正在下载中"}

        self._download_state[model_id] = {
            "total": 0, "downloaded": 0, "status": "downloading", "filename": preset["filename"],
        }

        t = threading.Thread(target=self._download_worker, args=(preset, dest), daemon=True)
        t.start()
        return {"ok": True, "message": "开始下载", "filename": preset["filename"]}

    def _download_worker(self, preset: dict, dest: Path):
        mid = preset["id"]
        tmp = dest.with_suffix(".gguf.part")
        try:
            req = urllib.request.Request(preset["url"], headers={"User-Agent": "AxiomSynapse"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                total = int(resp.headers.get("Content-Length", 0))
                self._download_state[mid]["total"] = total
                downloaded = 0
                with open(tmp, "wb") as f:
                    while True:
                        chunk = resp.read(1024 * 1024)  # 1MB
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        self._download_state[mid]["downloaded"] = downloaded
            tmp.rename(dest)
            self._download_state[mid]["status"] = "done"
        except Exception as e:
            self._download_state[mid]["status"] = "error"
            self._download_state[mid]["error"] = str(e)
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def download_progress(self) -> dict:
        return self._download_state

    # ------------------------------------------------------------------ binary

    def ensure_binary(self) -> dict:
        """下载 llama-server 二进制（首次使用）。"""
        if LLAMA_SERVER_EXE.exists():
            return {"ok": True, "message": "二进制已存在"}

        # 简化：提示用户手动下载，因为 GitHub 大文件自动下载不稳定
        # 实际项目中可以用 zip 下载 + 解压
        return {
            "ok": False,
            "error": "llama-server 未找到",
            "hint": (
                f"请从 {LLAMA_SERVER_URL} 下载，解压后把 llama-server.exe 放到 {BIN_DIR}"
            ),
            "download_url": LLAMA_SERVER_URL,
            "target_dir": str(BIN_DIR),
        }

    # ------------------------------------------------------------------ server

    def start(self, model_filename: str, port: int = DEFAULT_PORT,
              n_gpu_layers: int = -1, n_ctx: int = 4096,
              cache_type_k: str = "f16", cache_type_v: str = "f16") -> dict:
        """启动 llama-server。n_gpu_layers=-1 表示全部卸载到 GPU。

        cache_type_k/v: KV Cache 量化类型（f16/q8_0/q4_0），大上下文可省显存。
        """
        if self._proc is not None and self._proc.poll() is None:
            return {"ok": False, "error": "服务已在运行"}

        if not LLAMA_SERVER_EXE.exists():
            return self.ensure_binary()

        model_path = MODELS_DIR / model_filename
        if not model_path.exists():
            return {"ok": False, "error": f"模型文件不存在: {model_filename}"}

        cmd = [
            str(LLAMA_SERVER_EXE),
            "-m", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "-ngl", str(n_gpu_layers),
            "-c", str(n_ctx),
            "-t", "8",  # CPU 线程数
            "--cache-type-k", cache_type_k,
            "--cache-type-v", cache_type_v,
        ]

        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as e:
            return {"ok": False, "error": f"启动失败: {e}"}

        self._port = port
        self._current_model = model_filename

        # 等待服务就绪（最多 30s）
        for _ in range(60):
            time.sleep(0.5)
            if self._health_check():
                self._saved = {
                    "model": model_filename, "port": port,
                    "n_gpu_layers": n_gpu_layers, "n_ctx": n_ctx,
                    "cache_type_k": cache_type_k, "cache_type_v": cache_type_v,
                }
                self._save_status()
                self._register_provider(port, model_filename)
                return {"ok": True, "message": "服务已启动", "port": port, "model": model_filename}

        # 超时，进程可能崩了
        if self._proc.poll() is not None:
            self._proc = None
            return {"ok": False, "error": "服务启动后退出（可能模型太大或显存不足）"}
        return {"ok": True, "message": "服务启动中（模型加载较慢）", "port": port}

    def stop(self) -> dict:
        if self._proc is None or self._proc.poll() is not None:
            return {"ok": True, "message": "服务未运行"}
        try:
            self._proc.terminate()
            self._proc.wait(timeout=10)
        except Exception:
            self._proc.kill()
        self._proc = None
        self._current_model = None
        return {"ok": True, "message": "服务已停止"}

    def _health_check(self) -> bool:
        try:
            url = f"http://127.0.0.1:{self._port}/health"
            with urllib.request.urlopen(url, timeout=2) as r:
                return r.status == 200
        except Exception:
            return False

    # ------------------------------------------------------------------ provider

    def _register_provider(self, port: int, model_filename: str):
        """更新 models.json 中 local-llm provider 的 base_url（端口可能变化）。

        模型条目已预先存在于 models.json，此处只更新 provider 配置。
        """
        try:
            cfg = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
        except Exception:
            cfg = {"providers": {}, "models": [], "wire_apis": []}

        base_url = f"http://127.0.0.1:{port}/v1"

        # 更新/新增 provider
        providers = cfg.setdefault("providers", {})
        if LOCAL_PROVIDER_ID in providers:
            providers[LOCAL_PROVIDER_ID]["base_url"] = base_url
        else:
            providers[LOCAL_PROVIDER_ID] = {
                "id": LOCAL_PROVIDER_ID,
                "name": "本地 llama-server",
                "base_url": base_url,
                "env_key": "",
                "api_key": "local",
                "wire_api": "chat",
                "type": "local",
            }

        MODELS_JSON.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_custom_model(self, model: dict) -> dict:
        """添加自定义模型。model: {id, name, size, desc, url, filename}"""
        required = ["id", "name", "url", "filename"]
        for k in required:
            if not model.get(k):
                return {"ok": False, "error": f"缺少必填字段: {k}"}
        if any(m["id"] == model["id"] for m in self._models):
            return {"ok": False, "error": f"模型 ID 已存在: {model['id']}"}
        model["preset"] = False
        model.setdefault("size", "?")
        model.setdefault("desc", "自定义模型")
        self._models.append(model)
        _save_models(self._models)
        return {"ok": True, "message": "已添加", "model": model}

    def remove_model(self, model_id: str) -> dict:
        """删除模型（预置模型也可删）。"""
        before = len(self._models)
        self._models = [m for m in self._models if m["id"] != model_id]
        if len(self._models) == before:
            return {"ok": False, "error": f"模型不存在: {model_id}"}
        _save_models(self._models)
        return {"ok": True, "message": "已删除"}

    def auto_start(self) -> dict:
        """服务启动时，如果上次有运行的本地模型，自动恢复。"""
        if not self._saved.get("model"):
            return {"ok": False, "message": "无保存的本地模型"}
        if not LLAMA_SERVER_EXE.exists():
            return {"ok": False, "message": "llama-server 未安装"}
        model_path = MODELS_DIR / self._saved["model"]
        if not model_path.exists():
            return {"ok": False, "message": f"模型文件丢失: {self._saved['model']}"}
        return self.start(
            self._saved["model"],
            port=self._saved.get("port", DEFAULT_PORT),
            n_gpu_layers=self._saved.get("n_gpu_layers", -1),
        )


# 便捷函数
def get_manager() -> LocalLLMManager:
    return LocalLLMManager()
