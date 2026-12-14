"""嵌入客户端（2026-09-04 重构：配置驱动后端 + vLLM/llama.cpp 接入）。"""
import json
from app.services.state_schema import sp
import logging
import os
import threading
import time
import urllib.request

logger = logging.getLogger("synapse.embed")
_HF_MIRROR = "https://hf-mirror.com"

class FastEmbedEmbedder:
    """进程内 ONNX 嵌入（无 torch、无独立服务）。"""

    def __init__(self, model: str = ""):
        self.model_id = model or os.environ.get("SA_EMBED_MODEL_HF") or "BAAI/bge-small-zh-v1.5"
        self._model = None
        self._lock = threading.Lock()
        self._down_until = 0.0  # 失败冷却，超时后允许重试（替代旧版永久 _failed 锁）
        os.environ.setdefault("HF_ENDPOINT", _HF_MIRROR)
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")  # hf-mirror 不支持 Xet CAS 后端
        _stable = os.environ.get("FASTEMBED_CACHE_PATH") or os.path.join(
            os.path.expanduser("~"), ".cache", "synapse", "fastembed")
        os.environ.setdefault("FASTEMBED_CACHE_PATH", _stable)

    def preload(self) -> None:
        try:
            self._get()
        except Exception as ex:  # noqa: BLE001 - 预载失败记日志，运行时冷却重试
            logger.warning("[embed] fastembed preload failed (will retry): %s", ex)

    def _get(self):
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding
                provs = os.environ.get("SA_EMBED_PROVIDERS")
                if provs:
                    self._model = TextEmbedding(
                        model_name=self.model_id,
                        providers=[p.strip() for p in provs.split(",") if p.strip()])
                else:
                    self._model = TextEmbedding(model_name=self.model_id)
            return self._model

    def embed(self, text: str):
        if time.time() < self._down_until:
            return None
        try:
            m = self._get()
            vec = list(m.embed([(text or "")[:2000]]))[0]
            return [float(x) for x in vec]
        except Exception as ex:  # noqa: BLE001
            logger.warning("[embed] fastembed embed failed (cooldown 300s): %s", ex)
            self._down_until = time.time() + 300
            return None

class OllamaEmbedder:
    def __init__(self, url: str = "", model: str = "", timeout: float = 8.0):
        self.model_id = model or os.environ.get("SA_EMBED_MODEL") or "bge-m3"
        self.url = (url or os.environ.get("SA_EMBED_URL")
                    or "http://127.0.0.1:11434").rstrip("/")
        self.timeout = timeout
        self._down_until = 0.0
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def preload(self) -> None:
        pass  # Ollama 由服务端管理，无需进程内预载

    def embed(self, text: str):
        if time.time() < self._down_until:
            return None
        try:
            req = urllib.request.Request(
                self.url + "/api/embeddings",
                data=json.dumps({"model": self.model_id,
                                 "prompt": (text or "")[:2000]}).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with self._opener.open(req, timeout=self.timeout) as resp:
                vec = json.loads(resp.read()).get("embedding")
            if not vec:
                raise RuntimeError("empty embedding")
            return vec
        except Exception as ex:  # noqa: BLE001
            logger.warning("[embed] ollama down (cooldown 60s): %s", ex)
            self._down_until = time.time() + 60
            return None

class OpenAICompatEmbedder:
    """OpenAI 兼容 /v1/embeddings：覆盖 vLLM、llama.cpp server、TEI、远程。"""

    def __init__(self, url: str = "", model: str = "", timeout: float = 20.0):
        self.model_id = model or os.environ.get("SA_EMBED_MODEL") or "BAAI/bge-m3"
        base = (url or os.environ.get("SA_EMBED_URL")
                or "http://127.0.0.1:8000").rstrip("/")
        self.url = base + "/v1/embeddings"
        self.timeout = float(os.environ.get("SA_EMBED_TIMEOUT", timeout))
        self._down_until = 0.0
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def preload(self) -> None:
        logger.info("[embed] openai-compat configured url=%s model=%s", self.url, self.model_id)

    def embed(self, text: str):
        if time.time() < self._down_until:
            return None
        try:
            req = urllib.request.Request(
                self.url,
                data=json.dumps({"model": self.model_id,
                                 "input": (text or "")[:2000]}).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with self._opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
            if not isinstance(data, dict):
                raise RuntimeError("unexpected response type")
            arr = data.get("data") or [{}]
            vec = arr[0].get("embedding") if arr else None
            if not vec:
                raise RuntimeError("empty embedding from openai-compat endpoint")
            return [float(x) for x in vec]
        except Exception as ex:  # noqa: BLE001
            logger.warning("[embed] openai-compat down (cooldown 60s): %s", ex)
            self._down_until = time.time() + 60
            return None

def make_embed_fn():
    """工厂：按 SA_EMBED_BACKEND 选后端；默认 fastembed → Ollama → None。"""
    if os.environ.get("SA_MEMORY_SEMANTIC", "1") != "1":
        logger.info("[embed] semantic path disabled (SA_MEMORY_SEMANTIC!=1)")
        return None

    def _wrap(e):
        def _fn(text, _e=e):
            return _e.embed(text)
        _fn.model_id = e.model_id
        _fn.preload = e.preload
        _fn.backend = type(e).__name__
        return _fn

    backend = os.environ.get("SA_EMBED_BACKEND", "fastembed").lower()

    if backend == "openai-compat":
        e = OpenAICompatEmbedder()
        e.preload()
        return _wrap(e)
    if backend == "ollama":
        e = OllamaEmbedder()
        e.preload()
        return _wrap(e)
    try:
        e = FastEmbedEmbedder()
        e.preload()
        if e._model is not None:
            logger.info("[embed] backend=fastembed model=%s", e.model_id)
            return _wrap(e)
        logger.warning("[embed] fastembed unavailable after preload, fallback ollama")
    except Exception as ex:  # noqa: BLE001 - 构造级错误（极少见）
        logger.warning("[embed] fastembed construct failed: %s", ex)
    try:
        e = OllamaEmbedder()
        e.preload()
        logger.info("[embed] fallback backend=ollama model=%s", e.model_id)
        return _wrap(e)
    except Exception as ex:  # noqa: BLE001
        logger.warning("[embed] ollama fallback failed: %s", ex)
    logger.warning("[embed] all backends unavailable, semantic path disabled")
    return None
