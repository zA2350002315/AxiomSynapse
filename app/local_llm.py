"""本地大模型推理管理器。

职责：
- 下载 llama-server 二进制（Windows，免编译）
- 下载 GGUF 模型到 data/models/
- 启停 llama-server 子进程（OpenAI 兼容 API）
- 健康检查 + 自动注册到 models.json
- 支持远程模式（只填 URL，不下载二进制/模型）
"""
import json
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

# 模型配置文件（预置 + 自定义）
MODELS_CONFIG = DATA_DIR / "local_llm_models.json"

_DEFAULT_MODELS = [
    {"id": "qwen2.5-3b-instruct", "name": "Qwen2.5 3B Instruct", "size": "1.9 GB",
     "desc": "轻量通用，CPU 可跑，适合日常对话", "preset": True,
     "url": "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
     "filename": "qwen2.5-3b-instruct-q4_k_m.gguf"},
    {"id": "qwen2.5-7b-instruct", "name": "Qwen2.5 7B Instruct", "size": "4.7 GB",
     "desc": "均衡之选，需 8GB+ 内存/显存", "preset": True,
     "url": "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/resolve/main/qwen2.5-7b-instruct-q4_k_m.gguf",
     "filename": "qwen2.5-7b-instruct-q4_k_m.gguf"},
    {"id": "glm-4-9b-chat", "name": "GLM-4 9B Chat", "size": "5.5 GB",
     "desc": "智谱开源，中文能力强，需 10GB+", "preset": True,
     "url": "https://huggingface.co/THUDM/glm-4-9b-chat-GGUF/resolve/main/glm-4-9b-chat-q4_k_m.gguf",
     "filename": "glm-4-9b-chat-q4_k_m.gguf"},
    {"id": "deepseek-r1-7b", "name": "DeepSeek-R1 7B Distill", "size": "4.7 GB",
     "desc": "推理模型，适合复杂任务，需 8GB+", "preset": True,
     "url": "https://huggingface.co/deepseek-ai/DeepSeek-R1-Distill-Qwen-7B-GGUF/resolve/main/DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
     "filename": "deepseek-r1-distill-qwen-7b-q4_k_m.gguf"},
]


def _load_models() -> list:
    """从配置文件加载模型列表，不存在则写入默认预置。"""
    if MODELS_CONFIG.exists():
        try:
            return json.loads(MODELS_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            pass
    MODELS_CONFIG.write_text(json.dumps(_DEFAULT_MODELS, ensure_ascii=False, indent=2), encoding="utf-8")
    return list(_DEFAULT_MODELS)


def _save_models(models: list):
    MODELS_CONFIG.write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding="utf-8")

DEFAULT_PORT = 18080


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
              n_gpu_layers: int = -1, n_ctx: int = 4096) -> dict:
        """启动 llama-server。n_gpu_layers=-1 表示全部卸载到 GPU。"""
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
                self._saved = {"model": model_filename, "port": port, "n_gpu_layers": n_gpu_layers}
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
        """把本地 llama-server 注册到 models.json，模型列表自动可见。"""
        models_json = ROOT / "models.json"
        try:
            cfg = json.loads(models_json.read_text(encoding="utf-8"))
        except Exception:
            cfg = {"providers": {}, "models": [], "wire_apis": []}

        provider_id = "local-llm"
        base_url = f"http://127.0.0.1:{port}/v1"
        model_name = model_filename.replace(".gguf", "")

        # 更新/新增 provider
        cfg.setdefault("providers", {})[provider_id] = {
            "base_url": base_url,
            "api_key": "local",
            "type": "openai",
        }

        # 更新/新增模型条目
        models = cfg.setdefault("models", [])
        exists = any(m.get("id") == f"local/{model_name}" for m in models)
        if not exists:
            models.append({
                "id": f"local/{model_name}",
                "name": f"本地: {model_name}",
                "provider": provider_id,
                "context_window": 4096,
            })

        models_json.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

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
