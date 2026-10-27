"""app/rag/vector_store.py — 向量存储抽象。

支持多种向量存储后端：Memory（内存）、Chroma、Qdrant、Milvus。
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class VectorRecord:
    """向量记录。"""
    id: str  # 记录 ID
    text: str  # 文本内容
    vector: List[float]  # 向量
    metadata: Dict[str, Any] = field(default_factory=dict)  # 元数据
    score: float = 0.0  # 相似度分数（查询时填充）


class BaseVectorStore:
    """向量存储基类。"""

    def add(self, records: List[VectorRecord]) -> None:
        """添加记录。"""
        raise NotImplementedError

    def delete(self, ids: List[str]) -> None:
        """删除记录。"""
        raise NotImplementedError

    def search(
        self,
        query_vector: List[float],
        top_k: int = 5,
        filter: Optional[Dict[str, Any]] = None,
    ) -> List[VectorRecord]:
        """搜索相似记录。"""
        raise NotImplementedError

    def count(self) -> int:
        """返回记录数。"""
        raise NotImplementedError

    def clear(self) -> None:
        """清空所有记录。"""
        raise NotImplementedError

    def delete_by_metadata(self, metadata_filter: Dict[str, Any]) -> int:
        """按元数据过滤删除记录，返回删除的数量。"""
        raise NotImplementedError


class MemoryVectorStore(BaseVectorStore):
    """内存向量存储。

    纯 Python 实现，无外部依赖，适合测试和小规模使用。
    """

    def __init__(self):
        """初始化内存向量存储。"""
        self._records: Dict[str, VectorRecord] = {}

    def add(self, records: List[VectorRecord]) -> None:
        """添加记录。"""
        for record in records:
            self._records[record.id] = record

    def delete(self, ids: List[str]) -> None:
        """删除记录。"""
        for id in ids:
            self._records.pop(id, None)

    def search(
        self,
        query_vector: List[float],
        top_k: int = 5,
        filter: Optional[Dict[str, Any]] = None,
    ) -> List[VectorRecord]:
        """搜索相似记录（余弦相似度）。"""
        results = []
        for record in self._records.values():
            # 应用过滤
            if filter:
                match = all(
                    record.metadata.get(k) == v
                    for k, v in filter.items()
                )
                if not match:
                    continue

            # 计算余弦相似度
            score = self._cosine_similarity(query_vector, record.vector)
            record.score = score
            results.append(record)

        # 按分数排序
        results.sort(key=lambda r: r.score, reverse=True)
        return results[:top_k]

    def count(self) -> int:
        """返回记录数。"""
        return len(self._records)

    def clear(self) -> None:
        """清空所有记录。"""
        self._records.clear()

    def delete_by_metadata(self, metadata_filter: Dict[str, Any]) -> int:
        """按元数据过滤删除记录，返回删除的数量。"""
        to_delete = []
        for record in self._records.values():
            match = all(
                record.metadata.get(k) == v
                for k, v in metadata_filter.items()
            )
            if match:
                to_delete.append(record.id)
        for rid in to_delete:
            self._records.pop(rid, None)
        return len(to_delete)

    @staticmethod
    def _cosine_similarity(v1: List[float], v2: List[float]) -> float:
        """计算余弦相似度。"""
        if len(v1) != len(v2):
            return 0.0
        dot = sum(a * b for a, b in zip(v1, v2))
        norm1 = math.sqrt(sum(a * a for a in v1))
        norm2 = math.sqrt(sum(b * b for b in v2))
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return dot / (norm1 * norm2)


class ChromaVectorStore(BaseVectorStore):
    """Chroma 向量存储。

    依赖 chromadb 库。
    """

    def __init__(
        self,
        collection_name: str = "default",
        persist_directory: Optional[str] = None,
        client=None,
    ):
        """初始化 Chroma 向量存储。

        Args:
            collection_name: 集合名称
            persist_directory: 持久化目录（None=内存模式）
            client: 已有的 Chroma 客户端（可选）
        """
        self.collection_name = collection_name
        self._client = client
        self._collection = None
        self._persist_directory = persist_directory

    def _get_collection(self):
        """获取或创建集合。"""
        if self._collection is not None:
            return self._collection

        import chromadb
        if self._client is None:
            if self._persist_directory:
                self._client = chromadb.PersistentClient(path=self._persist_directory)
            else:
                self._client = chromadb.Client()

        self._collection = self._client.get_or_create_collection(
            name=self.collection_name,
        )
        return self._collection

    def add(self, records: List[VectorRecord]) -> None:
        """添加记录。"""
        collection = self._get_collection()
        collection.add(
            ids=[r.id for r in records],
            documents=[r.text for r in records],
            embeddings=[r.vector for r in records],
            metadatas=[r.metadata for r in records],
        )

    def delete(self, ids: List[str]) -> None:
        """删除记录。"""
        collection = self._get_collection()
        collection.delete(ids=ids)

    def search(
        self,
        query_vector: List[float],
        top_k: int = 5,
        filter: Optional[Dict[str, Any]] = None,
    ) -> List[VectorRecord]:
        """搜索相似记录。"""
        collection = self._get_collection()
        results = collection.query(
            query_embeddings=[query_vector],
            n_results=top_k,
            where=filter,
        )

        records = []
        for i in range(len(results["ids"][0])):
            record = VectorRecord(
                id=results["ids"][0][i],
                text=results["documents"][0][i],
                vector=[],  # Chroma 不返回向量
                metadata=results["metadatas"][0][i] or {},
                score=results["distances"][0][i] if "distances" in results else 0.0,
            )
            records.append(record)
        return records

    def count(self) -> int:
        """返回记录数。"""
        collection = self._get_collection()
        return collection.count()

    def clear(self) -> None:
        """清空所有记录。"""
        collection = self._get_collection()
        all_ids = collection.get()["ids"]
        if all_ids:
            collection.delete(ids=all_ids)

    def delete_by_metadata(self, metadata_filter: Dict[str, Any]) -> int:
        """按元数据过滤删除记录，返回删除的数量。"""
        collection = self._get_collection()
        # 先获取匹配的 ID
        result = collection.get(where=metadata_filter)
        ids = result.get("ids", [])
        if ids:
            collection.delete(ids=ids)
        return len(ids)


class QdrantVectorStore(BaseVectorStore):
    """Qdrant 向量存储。

    依赖 qdrant-client 库。
    """

    def __init__(
        self,
        collection_name: str = "default",
        url: str = "http://localhost:6333",
        client=None,
    ):
        """初始化 Qdrant 向量存储。

        Args:
            collection_name: 集合名称
            url: Qdrant 服务 URL
            client: 已有的 Qdrant 客户端（可选）
        """
        self.collection_name = collection_name
        self.url = url
        self._client = client

    def _get_client(self):
        """获取客户端。"""
        if self._client is None:
            from qdrant_client import QdrantClient
            self._client = QdrantClient(url=self.url)
        return self._client

    def add(self, records: List[VectorRecord]) -> None:
        """添加记录。"""
        from qdrant_client.models import PointStruct
        client = self._get_client()
        points = [
            PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, record.id)),
                vector=record.vector,
                payload={"text": record.text, "metadata": record.metadata, "id": record.id},
            )
            for record in records
        ]
        client.upsert(collection_name=self.collection_name, points=points)

    def delete(self, ids: List[str]) -> None:
        """删除记录。"""
        from qdrant_client.models import Filter, FieldCondition, MatchAny
        if not ids:
            return
        client = self._get_client()
        client.delete(
            collection_name=self.collection_name,
            points_selector=Filter(
                must=[FieldCondition(key="id", match=MatchAny(any=ids))]
            ),
        )

    def search(
        self,
        query_vector: List[float],
        top_k: int = 5,
        filter: Optional[Dict[str, Any]] = None,
    ) -> List[VectorRecord]:
        """搜索相似记录。"""
        from qdrant_client.models import Filter, FieldCondition, MatchValue
        client = self._get_client()

        search_filter = None
        if filter:
            search_filter = Filter(
                must=[
                    FieldCondition(key=f"metadata.{k}", match=MatchValue(value=v))
                    for k, v in filter.items()
                ]
            )

        results = client.search(
            collection_name=self.collection_name,
            query_vector=query_vector,
            limit=top_k,
            query_filter=search_filter,
        )

        records = []
        for result in results:
            payload = result.payload or {}
            record = VectorRecord(
                id=payload.get("id", str(result.id)),
                text=payload.get("text", ""),
                vector=[],
                metadata=payload.get("metadata", {}),
                score=result.score,
            )
            records.append(record)
        return records

    def count(self) -> int:
        """返回记录数。"""
        client = self._get_client()
        collection_info = client.get_collection(collection_name=self.collection_name)
        return collection_info.points_count

    def clear(self) -> None:
        """清空所有记录。"""
        client = self._get_client()
        client.delete_collection(collection_name=self.collection_name)
        client.create_collection(
            collection_name=self.collection_name,
            vectors_config={"size": 384, "distance": "Cosine"},  # 默认维度
        )

    def delete_by_metadata(self, metadata_filter: Dict[str, Any]) -> int:
        """按元数据过滤删除记录，返回删除的数量。"""
        from qdrant_client.models import Filter, FieldCondition, MatchValue
        client = self._get_client()
        # Qdrant 的元数据存储在 payload.metadata 下
        search_filter = Filter(
            must=[
                FieldCondition(key=f"metadata.{k}", match=MatchValue(value=v))
                for k, v in metadata_filter.items()
            ]
        )
        # 先获取匹配的数量
        try:
            points = client.scroll(
                collection_name=self.collection_name,
                scroll_filter=search_filter,
                limit=10000,
            )
            count = len(points[0]) if points else 0
        except Exception:
            count = -1
        client.delete(collection_name=self.collection_name, points_selector=search_filter)
        return count


# ============================================================================
# 向量存储工厂
# ============================================================================

def create_vector_store(
    backend: str = "memory",
    **kwargs,
) -> BaseVectorStore:
    """创建向量存储（工厂函数）。

    Args:
        backend: 存储后端（memory/chroma/qdrant）
        **kwargs: 额外参数

    Returns:
        向量存储实例
    """
    backend = backend.lower()
    if backend == "memory":
        return MemoryVectorStore()
    elif backend == "chroma":
        return ChromaVectorStore(**kwargs)
    elif backend == "qdrant":
        return QdrantVectorStore(**kwargs)
    else:
        raise ValueError(f"unknown vector store backend: {backend}")
