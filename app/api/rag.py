# -*- coding: utf-8 -*-
"""RAG 知识库 HTTP 路由。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_admin_ctx, get_auth_ctx, ok

logger = logging.getLogger("synapse_agent.api_chat")

def _await_engine(coro):
    """经由 app.api.chat（即 app.api_chat）解析 await_engine，兼容测试 monkeypatch。"""
    import sys
    mod = sys.modules.get("app.api.chat")
    fn = getattr(mod, "await_engine", None) if mod is not None else None
    if fn is None:
        from app.bootstrap import await_engine as fn
    return fn(coro)


async def _resolve_rag_components():
    import inspect
    import sys
    mod = sys.modules.get("app.api.chat")
    fn = getattr(mod, "_rag_components", None) if mod is not None else None
    if fn is not None and fn is not _rag_components:
        res = fn()
        return await res if inspect.isawaitable(res) else res
    return await _rag_components()


async def _rag_components():
    from app.integration import get_integration_state
    from app.rag.document_manager import get_document_manager
    return await asyncio.to_thread(
        lambda: (get_integration_state().get("rag_pipeline"), get_document_manager()))


async def handle_rag_documents(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/rag/documents —— 知识库文档列表。"""
    pipeline, doc_mgr = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    try:
        def _list_documents():
            docs = doc_mgr.list_documents()
            total_chunks = pipeline.count_chunks()
            return docs, total_chunks
        docs, total_chunks = await asyncio.to_thread(_list_documents)
        return ok({"documents": docs, "total": len(docs),
                   "total_chunks": total_chunks,
                   "backend": getattr(pipeline, "vector_store_type", "unknown")})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


async def handle_rag_document_detail(request: Request, doc_id: str,
                                     ctx=Depends(get_auth_ctx)):
    """GET /api/rag/documents/{id} —— 文档详情 + 分块。"""
    pipeline, doc_mgr = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    chunks = []
    try:
        found = await asyncio.to_thread(pipeline.search_by_metadata, {"doc_id": doc_id})
        for r in found:
            chunks.append({"id": r.id, "text": r.text[:200],
                           "metadata": r.metadata})
    except Exception:  # noqa: BLE001
        pass
    return ok({"document": doc, "chunks": chunks, "chunk_count": len(chunks)})


async def handle_rag_delete_document(request: Request, doc_id: str,
                                     ctx=Depends(get_auth_ctx)):
    """DELETE /api/rag/documents/{id} —— 删除文档及向量分块。"""
    pipeline, doc_mgr = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    def _delete_document():
        try:
            pipeline.delete_by_metadata({"doc_id": doc_id})
        except Exception:  # noqa: BLE001
            pass
        doc_mgr.delete_document(doc_id)
        fp = doc_mgr.get_docs_dir() / f"{doc_id}_{doc.get('filename', '')}"
        if fp.exists():
            fp.unlink()
    await asyncio.to_thread(_delete_document)
    return ok({"deleted": doc_id})


async def handle_rag_reindex(request: Request, doc_id: str,
                             ctx=Depends(get_auth_ctx)):
    """POST /api/rag/documents/{id}/reindex —— 重新向量化。"""
    pipeline, doc_mgr = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    fp = doc_mgr.get_docs_dir() / f"{doc_id}_{doc.get('filename', '')}"
    if not await asyncio.to_thread(fp.exists):
        return fail(400, "文件不存在，无法重新向量化", "INVALID_STATE")
    def _reindex_document():
        content = doc_mgr.parse_file(str(fp))
        try:
            pipeline.delete_by_metadata({"doc_id": doc_id})
        except Exception:  # noqa: BLE001
            pass
        chunk_count = pipeline.add_documents(
            [content], ids=[doc_id],
            metadata=[{"filename": doc.get("filename"), "doc_id": doc_id}])
        doc_mgr.update_document(doc_id, status="ready", chunk_count=chunk_count)
        return chunk_count
    chunk_count = await asyncio.to_thread(_reindex_document)
    return ok({"doc_id": doc_id, "chunk_count": chunk_count})


async def handle_rag_search(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/rag/search?q=&top_k=5 —— 检索知识库。"""
    pipeline, _ = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    query = request.query_params.get("q", "")
    if not query:
        return fail(400, "缺少 q 参数", "INVALID_PARAM")
    try:
        top_k = int(request.query_params.get("top_k", "5"))
        if not 1 <= top_k <= 100:
            return fail(400, "top_k 需在 1-100 之间", "INVALID_PARAM")
        results = await asyncio.to_thread(pipeline.search, query, top_k=top_k)
        from dataclasses import asdict
        records = [asdict(record) for record in results.records]
        return ok({"query": query, "results": records, "contexts": results.contexts, "count": len(records)})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


async def handle_rag_add(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/rag/documents —— 添加纯文本文档。"""
    body = await body_json(request)
    pipeline, doc_mgr = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    content = body.get("content", "")
    if not content:
        return fail(400, "缺少 content 字段", "INVALID_PARAM")
    filename = body.get("filename", "text_input.txt")
    metadata = body.get("metadata", {})
    def _add_document():
        doc = doc_mgr.add_document(
            filename=filename, content=content,
            file_size=len(content.encode("utf-8")), file_type=".txt",
            metadata=metadata)
        doc_mgr.update_document(doc["id"], status="indexing")
        chunk_count = pipeline.add_documents(
            [content], ids=[doc["id"]],
            metadata=[{"filename": filename, "doc_id": doc["id"], **metadata}])
        doc_mgr.update_document(doc["id"], status="ready", chunk_count=chunk_count)
        return doc["id"], chunk_count
    doc_id, chunk_count = await asyncio.to_thread(_add_document)
    return ok({"doc_id": doc_id, "chunk_count": chunk_count})


async def handle_rag_upload(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/rag/upload —— multipart 上传文件到知识库。"""
    pipeline, doc_mgr = await _resolve_rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    try:
        form = await request.form()
        uploads = [v for v in form.values() if getattr(v, "filename", None)]
        if not uploads:
            return fail(400, "缺少 file 字段", "INVALID_PARAM")
        up = uploads[0]
        file_data = await up.read()
        # 2026-09-22 安全止血：上传大小上限 25MB，防 OOM
        _RAG_MAX_BYTES = 25 * 1024 * 1024
        if len(file_data) > _RAG_MAX_BYTES:
            return fail(413, f"文件超过 25MB 上限（当前 {len(file_data) // 1024 // 1024}MB）", "FILE_TOO_LARGE")
        # 路径遍历防护：只取文件名部分，防止 ../../evil.dll 跳出 docs 目录
        filename = Path(up.filename or "uploaded_file").name
        if not file_data:
            return fail(400, "文件内容为空", "INVALID_PARAM")
        metadata = {}
        if form.get("metadata"):
            try:
                metadata = json.loads(form["metadata"])
            except Exception:  # noqa: BLE001
                pass
        def _index_upload():
            doc = doc_mgr.add_document(
                filename=filename, content="", file_size=len(file_data),
                file_type=Path(filename).suffix.lower())
            save_path = doc_mgr.get_docs_dir() / f"{doc['id']}_{filename}"
            save_path.write_bytes(file_data)
            doc_mgr.update_document(doc["id"], status="indexing")
            text_content = doc_mgr.parse_file(str(save_path))
            if not text_content:
                doc_mgr.update_document(doc["id"], status="error",
                                        error="文件解析失败或内容为空")
                return None, 0, 0
            chunk_count = pipeline.add_documents(
                [text_content], ids=[doc["id"]],
                metadata=[{"filename": filename, "doc_id": doc["id"], **metadata}])
            doc_mgr.update_document(doc["id"], status="ready",
                                    chunk_count=chunk_count,
                                    content_length=len(text_content))
            return doc["id"], chunk_count, len(text_content)
        doc_id, chunk_count, content_length = await asyncio.to_thread(_index_upload)
        if not doc_id:
            return fail(400, "文件解析失败或内容为空", "PARSE_ERROR")
        return ok({"doc_id": doc_id, "filename": filename,
                   "size": len(file_data), "chunk_count": chunk_count,
                   "content_length": content_length,
                   "file_type": Path(filename).suffix.lower()})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


async def handle_rag_document_update(request: Request, doc_id: str,
                                     ctx=Depends(get_auth_ctx)):
    """PUT /api/rag/documents/{id} —— 更新文档元数据。"""
    body = await body_json(request)
    _, doc_mgr = await _resolve_rag_components()
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    update_fields = {}
    for f in ("filename", "description", "tags"):
        if f in body:
            update_fields[f] = body[f]
    if isinstance(body.get("metadata"), dict):
        meta = doc.get("metadata", {}) or {}
        meta.update(body["metadata"])
        update_fields["metadata"] = meta
    if not update_fields:
        return fail(400, "没有提供要更新的字段", "INVALID_PARAM")
    updated = await asyncio.to_thread(doc_mgr.update_document, doc_id, **update_fields)
    if updated is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    return ok({"document": updated, "updated_fields": list(update_fields.keys())})

