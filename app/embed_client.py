"""嵌入客户端（2026-09-04 速度调优版）：fastembed 进程内优先，Ollama 兜底。

速度账（用户拍板"别慢"）：
- bge-m3（5.6 亿参数）CPU 单条 100~300ms——放每轮检索的热路径不可接受
- 默认改 **BAAI/bge-small-zh-v1.5**（24M 参数，中文优化，CPU 10~30ms）——
  对"一句话记忆"的语义检索，小模型质量损失可忽略
- bge-m3 质量档保留为可选项（SA_EMBED_MODEL_HF=BAAI/bge-m3）
- 模型加载（首次 1~3s）走 preload 后台线程，不卡首次检索
- HF 下载默认走 hf-mirror（国内网络）；失败自动旁路语义路
"""
import json
import os
import threading
import time
import urllib.request

_HF_MIRROR = "https://hf-mirror.com"


class FastEmbedEmbedder:
    """进程内 ONNX 嵌入（无 torch、无独立服务）。线程内串行调用。"""

    def __init__(self, model: str = ""):
        self.model_id = model or os.environ.get("SA_EMBED_MODEL_HF") or "BAAI/bge-small-zh-v1.5"
        self._model = None
        self._lock = threading.Lock()
        self._failed = False
        os.environ.setdefault("HF_ENDPOINT", _HF_MIRROR)  # 国内镜像（仅在未设置时）
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")  # hf-mirror 不支持 Xet CAS 后端（401），走经典下载

    def preload(self) -> None:
        """启动后台预加载：把模型加载/下载的 1~3s 挪出首次检索。"""
        try:
            self._get()
        except Exception:  # noqa: BLE001 - 预载失败静默（检索时再降级）
            pass

    def _get(self):
        with self._lock:
            if self._failed:
                raise RuntimeError("fastembed previously failed")
            if self._model is None:
                from fastembed import TextEmbedding
                # GPU 可选（SA_EMBED_PROVIDERS="CUDAExecutionProvider" 或
                # "DmlExecutionProvider"，需另装对应 onnxruntime 运行时）：
                # 24M 小模型 CPU 已 2~4ms，GPU 仅在 bge-m3 质量档才有收益
                provs = os.environ.get("SA_EMBED_PROVIDERS")
                if provs:
                    self._model = TextEmbedding(
                        model_name=self.model_id,
                        providers=[p.strip() for p in provs.split(",") if p.strip()])
                else:
                    self._model = TextEmbedding(model_name=self.model_id)
            return self._model

    def embed(self, text: str):
        """text -> 向量；fastembed 未安装/模型下载失败返回 None（降级 Ollama/FTS）。"""
        try:
            m = self._get()
            vec = list(m.embed([(text or "")[:2000]]))[0]
            return [float(x) for x in vec]
        except Exception:
            self._failed = True  # 记忆库场景不重试：失败即永久旁路，零拖累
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
        except Exception:
            self._down_until = time.time() + 60
            return None


def make_embed_fn():
    """工厂：fastembed（进程内，优先）→ Ollama（外部服务）→ None（纯 FTS5）。

    返回的函数带 .model_id / .preload 属性（供向量表按模型过滤与启动预载）。
    SA_MEMORY_SEMANTIC=0 时返回 None（关闭语义路）。
    """
    if os.environ.get("SA_MEMORY_SEMANTIC", "1") != "1":
        return None
    # 闭包包装（绑定方法不支持挂属性；普通函数可以）
    def _wrap(embedder):
        def _fn(text, _e=embedder):
            return _e.embed(text)
        _fn.model_id = embedder.model_id
        _fn.preload = embedder.preload
        return _fn

    try:  # 优先：进程内 fastembed（无服务依赖，延迟最低）
        return _wrap(FastEmbedEmbedder())
    except Exception:  # noqa: BLE001 - fastembed 未安装
        pass
    return _wrap(OllamaEmbedder())  # 兜底：Ollama 外部服务
