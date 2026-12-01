"""RAG 文档管理器 - 文档元数据存储、文件解析、文档管理。

支持：
- 文档元数据存储（JSON 文件）
- 文件解析（TXT/MD/PDF/DOCX）
- 文档列表、详情、删除、重新向量化
- 文件存储目录管理
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional


def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


class DocumentManager:
    """RAG 文档管理器。"""

    def __init__(
        self,
        docs_dir: str = "data/rag_docs",
        metadata_file: str = "data/rag_docs/metadata.json",
    ):
        """初始化文档管理器。

        Args:
            docs_dir: 文档存储目录
            metadata_file: 元数据文件路径
        """
        self.docs_dir = Path(docs_dir)
        self.metadata_file = Path(metadata_file)
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        self.metadata_file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._metadata: Dict[str, Dict[str, Any]] = self._load_metadata()

    def _load_metadata(self) -> Dict[str, Dict[str, Any]]:
        """加载元数据。"""
        if self.metadata_file.exists():
            try:
                with open(self.metadata_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save_metadata(self) -> None:
        """保存元数据。"""
        with open(self.metadata_file, "w", encoding="utf-8") as f:
            json.dump(self._metadata, f, ensure_ascii=False, indent=2)

    def parse_file(self, file_path: str) -> str:
        """解析文件，提取文本内容。

        支持：TXT、MD、PDF、DOCX
        """
        path = Path(file_path)
        suffix = path.suffix.lower()

        if suffix in (".txt", ".md", ".markdown"):
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()

        elif suffix == ".pdf":
            try:
                import pypdf
                reader = pypdf.PdfReader(str(path))
                text = ""
                for page in reader.pages:
                    text += page.extract_text() + "\n"
                return text
            except ImportError:
                # 降级：尝试 pdfplumber
                try:
                    import pdfplumber
                    with pdfplumber.open(str(path)) as pdf:
                        text = ""
                        for page in pdf.pages:
                            text += page.extract_text() + "\n"
                        return text
                except ImportError:
                    return f"[PDF 解析失败：未安装 pypdf 或 pdfplumber] {path.name}"
            except Exception as e:
                return f"[PDF 解析失败：{e}] {path.name}"

        elif suffix in (".docx", ".doc"):
            try:
                from docx import Document
                doc = Document(str(path))
                text = ""
                for para in doc.paragraphs:
                    text += para.text + "\n"
                return text
            except ImportError:
                return f"[DOCX 解析失败：未安装 python-docx] {path.name}"
            except Exception as e:
                return f"[DOCX 解析失败：{e}] {path.name}"

        else:
            # 未知格式，尝试作为文本读取
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    return f.read()
            except Exception:
                return f"[不支持的文件格式：{suffix}] {path.name}"

    @_serialized
    def add_document(
        self,
        filename: str,
        content: str,
        file_size: int = 0,
        file_type: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """添加文档。

        Args:
            filename: 文件名
            content: 文本内容
            file_size: 文件大小（字节）
            file_type: 文件类型
            metadata: 额外元数据

        Returns:
            文档元数据
        """
        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        now = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())

        doc_meta = {
            "id": doc_id,
            "filename": filename,
            "size": file_size,
            "type": file_type or Path(filename).suffix.lower(),
            "uploaded_at": now,
            "status": "pending",  # pending / indexing / ready / error
            "chunk_count": 0,
            "content_length": len(content),
            "metadata": metadata or {},
        }

        self._metadata[doc_id] = doc_meta
        self._save_metadata()
        return doc_meta

    @_serialized
    def update_document(self, doc_id: str, **kwargs) -> Optional[Dict[str, Any]]:
        """更新文档元数据。"""
        if doc_id not in self._metadata:
            return None
        self._metadata[doc_id].update(kwargs)
        self._save_metadata()
        return self._metadata[doc_id]

    @_serialized
    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """获取文档详情。"""
        return self._metadata.get(doc_id)

    @_serialized
    def list_documents(self) -> List[Dict[str, Any]]:
        """列出所有文档。"""
        return sorted(
            self._metadata.values(),
            key=lambda x: x.get("uploaded_at", ""),
            reverse=True,
        )

    @_serialized
    def delete_document(self, doc_id: str) -> bool:
        """删除文档及其元数据。"""
        if doc_id not in self._metadata:
            return False
        del self._metadata[doc_id]
        self._save_metadata()
        return True

    def get_docs_dir(self) -> Path:
        """获取文档存储目录。"""
        return self.docs_dir


# 全局单例
_document_manager: Optional[DocumentManager] = None
_document_manager_lock = threading.Lock()


def get_document_manager(docs_dir: str = "data/rag_docs") -> DocumentManager:
    """获取全局文档管理器单例。"""
    global _document_manager
    with _document_manager_lock:
        if _document_manager is None:
            _document_manager = DocumentManager(docs_dir=docs_dir)
    return _document_manager
