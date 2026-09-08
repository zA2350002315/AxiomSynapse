import { useEffect, useRef, useState } from "react";
import {
  addRagDocument,
  deleteRagDocument,
  fetchRagDocuments,
  fetchRagDocumentDetail,
  reindexRagDocument,
  searchRag,
  uploadRagDocument,
} from "../../lib/api";
import { askConfirm, toast } from "../../store/ui";
import { Card, Empty, ErrorState, Skeleton } from "../ui";
import type { RagDocument, RagDocumentsResponse, RagSearchResult } from "../../types";

/* ================= RAG 知识库管理 =================
   概览：文档总数 + 分块总数 + 后端类型
   文档列表：文件名/大小/类型/上传时间/状态/分块数 + 删除/重新向量化
   文件上传：支持 PDF/DOCX/TXT/MD 等，拖拽或点击上传
   纯文本添加：折叠表单
   搜索：关键词检索 + 结果列表 */

const STATUS_LABELS: Record<string, { label: string; color: string }> = {
  ready: { label: "已就绪", color: "#22c55e" },
  indexing: { label: "索引中", color: "#3b82f6" },
  pending: { label: "待处理", color: "#eab308" },
  error: { label: "错误", color: "#ef4444" },
};

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatDate(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function DocumentItem({
  doc,
  onDelete,
  onReindex,
  onPreview,
  actioning,
}: {
  doc: RagDocument;
  onDelete: (id: string) => void;
  onReindex: (id: string) => void;
  onPreview: (id: string) => void;
  actioning: string | null;
}) {
  const status = STATUS_LABELS[doc.status] || { label: doc.status, color: "#6b7280" };
  const isActioning = actioning === doc.id;

  return (
    <div style={{
      padding: 12,
      borderRadius: 8,
      border: "1px solid var(--border)",
      backgroundColor: doc.status === "error" ? "rgba(239,68,68,0.05)" : "transparent",
    }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4, flexWrap: "wrap" }}>
            <span style={{ fontSize: 14, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              📄 {doc.filename}
            </span>
            <span style={{ fontSize: 10, padding: "2px 6px", borderRadius: 4, backgroundColor: `${status.color}20`, color: status.color }}>
              {status.label}
            </span>
            <span style={{ fontSize: 10, opacity: 0.5 }}>{doc.type}</span>
          </div>
          <div style={{ fontSize: 11, opacity: 0.6, display: "flex", gap: 12, flexWrap: "wrap" }}>
            <span>{formatSize(doc.size)}</span>
            <span>{formatDate(doc.uploaded_at)}</span>
            <span>{doc.chunk_count} 个分块</span>
            {doc.content_length > 0 && <span>{(doc.content_length / 1024).toFixed(1)} KB 文本</span>}
          </div>
        </div>
        <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
          <button
            className="w-edit"
            onClick={() => onPreview(doc.id)}
            style={{ fontSize: 12 }}
          >
            👁 预览
          </button>
          <button
            className="w-edit"
            onClick={() => onReindex(doc.id)}
            disabled={isActioning}
            style={{ fontSize: 12 }}
          >
            {isActioning ? "…" : "↻ 重索引"}
          </button>
          <button
            className="w-edit danger"
            onClick={() => onDelete(doc.id)}
            disabled={isActioning}
            style={{ fontSize: 12 }}
          >
            删除
          </button>
        </div>
      </div>
    </div>
  );
}

export default function RagPane({ view = "documents" }: { view?: "documents" | "search" }) {
  const [docs, setDocs] = useState<RagDocument[]>([]);
  const [totalChunks, setTotalChunks] = useState(0);
  const [backend, setBackend] = useState("unknown");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actioning, setActioning] = useState<string | null>(null);

  // 搜索状态
  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [results, setResults] = useState<RagSearchResult[]>([]);
  const [searched, setSearched] = useState(false);

  // 纯文本添加状态
  const [showAddText, setShowAddText] = useState(false);
  const [newContent, setNewContent] = useState("");
  const [newMetadata, setNewMetadata] = useState("");
  const [adding, setAdding] = useState(false);

  // 文件上传状态
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // 文档预览状态
  const [previewDoc, setPreviewDoc] = useState<any>(null);
  const [previewChunks, setPreviewChunks] = useState<any[]>([]);
  const [previewLoading, setPreviewLoading] = useState(false);

  const doPreview = async (id: string) => {
    setPreviewLoading(true);
    try {
      const d = await fetchRagDocumentDetail(id);
      setPreviewDoc(d.document || d);
      setPreviewChunks(d.chunks || []);
    } catch (e) {
      toast(`预览失败：${(e as Error)?.message || e}`);
    } finally {
      setPreviewLoading(false);
    }
  };

  const load = () => {
    setLoading(true);
    setError(null);
    fetchRagDocuments()
      .then((d: RagDocumentsResponse) => {
        setDocs(d.documents || []);
        setTotalChunks(d.total_chunks || 0);
        setBackend(d.backend || "unknown");
      })
      .catch((e: unknown) => setError((e as Error)?.message || "加载知识库失败"))
      .finally(() => setLoading(false));
  };

  useEffect(load, []);

  const doSearch = () => {
    const q = query.trim();
    if (!q) {
      toast("请输入搜索关键词");
      return;
    }
    setSearching(true);
    setSearched(true);
    searchRag(q, 5)
      .then((d) => setResults(d.results || []))
      .catch((e) => {
        toast(`搜索失败：${(e as Error)?.message || e}`);
        setResults([]);
      })
      .finally(() => setSearching(false));
  };

  const doAddText = () => {
    const content = newContent.trim();
    if (!content) {
      toast("请输入文档内容");
      return;
    }
    let metadata: Record<string, unknown> = {};
    if (newMetadata.trim()) {
      try {
        metadata = JSON.parse(newMetadata);
      } catch {
        toast("元数据必须是合法 JSON");
        return;
      }
    }
    setAdding(true);
    addRagDocument(content, metadata)
      .then((d) => {
        toast(`✓ 已添加 ${d.ids?.length || 1} 篇文档`);
        setNewContent("");
        setNewMetadata("");
        setShowAddText(false);
        load();
      })
      .catch((e) => toast(`添加失败：${(e as Error)?.message || e}`))
      .finally(() => setAdding(false));
  };

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) doUpload(file);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) doUpload(file);
  };

  const doUpload = async (file: File) => {
    if (file.size > 50 * 1024 * 1024) {
      toast("文件过大，最大支持 50MB");
      return;
    }
    setUploading(true);
    try {
      const r = await uploadRagDocument(file);
      if (r.ok) {
        toast(`✓ 已上传 ${r.filename}（${formatSize(r.size)}），生成 ${r.chunk_count} 个分块`);
        load();
      } else {
        toast("上传失败");
      }
    } catch (e) {
      toast(`上传失败：${(e as Error)?.message || e}`);
    } finally {
      setUploading(false);
    }
  };

  const doDelete = (id: string) => {
    const doc = docs.find((d) => d.id === id);
    askConfirm(
      `确定要删除文档「${doc?.filename || id}」吗？将同时删除其向量分块和服务器文件，此操作不可恢复。`,
      async () => {
        setActioning(id);
        try {
          await deleteRagDocument(id);
          toast("✓ 已删除文档");
          load();
        } catch (e) {
          toast(`删除失败：${(e as Error)?.message || e}`);
        } finally {
          setActioning(null);
        }
      }
    );
  };

  const doReindex = async (id: string) => {
    setActioning(id);
    try {
      const r = await reindexRagDocument(id);
      if (r.ok) {
        toast(`✓ 重新向量化完成，生成 ${r.chunk_count} 个分块`);
        load();
      } else {
        toast("重新向量化失败");
      }
    } catch (e) {
      toast(`重新向量化失败：${(e as Error)?.message || e}`);
    } finally {
      setActioning(null);
    }
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={load} /></div>;

  return (
    <div className="set-pane">
      {view === "documents" && (<>
      {/* 知识库概览 */}
      <Card title="知识库概览" desc={`向量后端：${backend}`}>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 12, marginBottom: 12 }}>
          <div style={{ textAlign: "center", padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div style={{ fontSize: 24, fontWeight: 700 }}>{docs.length}</div>
            <div style={{ fontSize: 11, opacity: 0.6 }}>文档数</div>
          </div>
          <div style={{ textAlign: "center", padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div style={{ fontSize: 24, fontWeight: 700, color: "#3b82f6" }}>{totalChunks}</div>
            <div style={{ fontSize: 11, opacity: 0.6 }}>向量分块</div>
          </div>
          <div style={{ textAlign: "center", padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div style={{ fontSize: 24, fontWeight: 700, color: "#22c55e" }}>
              {docs.filter((d) => d.status === "ready").length}
            </div>
            <div style={{ fontSize: 11, opacity: 0.6 }}>已就绪</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="c-ok" onClick={() => fileInputRef.current?.click()} disabled={uploading}>
            {uploading ? "上传中…" : "📁 上传文件"}
          </button>
          <button className="w-edit" onClick={() => setShowAddText(!showAddText)}>
            {showAddText ? "收起" : "📝 添加文本"}
          </button>
          <button className="w-edit" onClick={load}>↻ 刷新</button>
        </div>
        <input
          ref={fileInputRef}
          type="file"
          accept=".pdf,.doc,.docx,.txt,.md,.markdown,.json,.csv,.log,.xml,.html,.css,.js,.ts,.py,.java,.c,.cpp,.go,.rs,.toml,.yaml,.yml"
          style={{ display: "none" }}
          onChange={handleFileSelect}
        />
      </Card>

      {/* 拖拽上传区域 */}
      <div
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={handleDrop}
        style={{
          padding: 20,
          borderRadius: 8,
          border: `2px dashed ${dragOver ? "var(--accent)" : "var(--border)"}`,
          backgroundColor: dragOver ? "var(--accent-bg)" : "transparent",
          textAlign: "center",
          marginBottom: 12,
          cursor: "pointer",
          transition: "all 0.15s",
        }}
        onClick={() => fileInputRef.current?.click()}
      >
        <div style={{ fontSize: 24, marginBottom: 4 }}>📤</div>
        <div style={{ fontSize: 13, opacity: 0.7 }}>
          {dragOver ? "松开以上传文件" : "拖拽文件到此处，或点击选择文件"}
        </div>
        <div style={{ fontSize: 11, opacity: 0.4, marginTop: 4 }}>
          支持 PDF / DOCX / TXT / MD / JSON / CSV / 代码文件，最大 50MB
        </div>
      </div>

      {/* 纯文本添加表单（折叠） */}
      {showAddText && (
        <Card title="添加文本文档" desc="直接粘贴文本内容，自动分块向量化">
          <div className="set-row">
            <label>文档内容</label>
            <textarea
              className="inp"
              rows={5}
              value={newContent}
              onChange={(e) => setNewContent(e.target.value)}
              placeholder="输入要入库的文本内容…"
            />
          </div>
          <div className="set-row">
            <label>元数据（JSON，可选）</label>
            <textarea
              className="inp"
              rows={2}
              value={newMetadata}
              onChange={(e) => setNewMetadata(e.target.value)}
              placeholder='{"source": "manual", "tag": "api"}'
            />
          </div>
          <div className="row-btns">
            <button className="c-ok" onClick={doAddText} disabled={adding}>
              {adding ? "添加中…" : "添加到知识库"}
            </button>
            <button className="w-edit" onClick={() => setShowAddText(false)}>取消</button>
          </div>
        </Card>
      )}

      {/* 文档列表 */}
      <Card title="文档列表" desc={`共 ${docs.length} 个文档`}>
        {docs.length === 0 ? (
          <Empty icon="📚" text="知识库还是空的，上传文件或添加文本开始使用" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 400, overflowY: "auto" }}>
            {docs.map((doc) => (
              <DocumentItem
                key={doc.id}
                doc={doc}
                onDelete={doDelete}
                onReindex={doReindex}
                onPreview={doPreview}
                actioning={actioning}
              />
            ))}
          </div>
        )}
      </Card>

      </>)}

      {view === "search" && (<>
      {/* 知识库搜索 */}
      <Card title="知识库检索" desc="语义搜索，即使关键词不完全匹配也能找到相关内容">
        <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
          <input
            className="inp"
            placeholder="输入搜索关键词…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && doSearch()}
            style={{ flex: 1 }}
          />
          <button className="c-ok" onClick={doSearch} disabled={searching}>
            {searching ? "搜索中…" : "🔍 搜索"}
          </button>
        </div>

        {searching && <Skeleton variant="list" rows={3} />}

        {!searching && searched && results.length === 0 && (
          <Empty icon="🔍" text="没有找到相关文档，换个关键词试试" />
        )}

        {!searching && results.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {results.map((r, i) => {
              const score = r.score;
              const scoreColor = score !== undefined ? (score >= 0.8 ? "#22c55e" : score >= 0.5 ? "#eab308" : "#ef4444") : undefined;
              return (
                <div key={i} style={{
                  padding: 12,
                  borderRadius: 8,
                  border: "1px solid var(--border)",
                }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                    <span style={{ fontSize: 12, fontWeight: 600 }}>#{i + 1}</span>
                    {score !== undefined && (
                      <span style={{ fontSize: 11, padding: "2px 8px", borderRadius: 4, backgroundColor: `${scoreColor}20`, color: scoreColor }}>
                        相似度 {(score * 100).toFixed(1)}%
                      </span>
                    )}
                  </div>
                  <div style={{ fontSize: 13, lineHeight: 1.6, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                    {r.content}
                  </div>
                  {r.metadata && Object.keys(r.metadata).length > 0 && (
                    <div style={{ marginTop: 8, fontSize: 11, opacity: 0.5, display: "flex", gap: 8, flexWrap: "wrap" }}>
                      {Object.entries(r.metadata).map(([k, v]) => (
                        <span key={k}>{k}: {String(v)}</span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>
      </>)}

      {/* 文档预览模态框 */}
      {previewDoc && (
        <div className="rag-preview-overlay" onClick={() => { setPreviewDoc(null); setPreviewChunks([]); }}>
          <div className="rag-preview-modal" onClick={(e) => e.stopPropagation()}>
            <div className="rag-preview-head">
              <div className="rag-preview-title">
                📄 {previewDoc.filename || previewDoc.name || "文档预览"}
              </div>
              <button className="rag-preview-close" onClick={() => { setPreviewDoc(null); setPreviewChunks([]); }}>✕</button>
            </div>
            <div className="rag-preview-meta">
              <span>{previewDoc.type || "未知"}</span>
              <span>{previewDoc.size ? (previewDoc.size / 1024).toFixed(1) + " KB" : ""}</span>
              <span>{previewDoc.chunk_count || previewChunks.length} 个分块</span>
              {previewDoc.uploaded_at && <span>{formatDate(previewDoc.uploaded_at)}</span>}
            </div>
            <div className="rag-preview-body">
              {previewLoading ? (
                <div style={{ textAlign: "center", padding: 40, opacity: 0.5 }}>加载中…</div>
              ) : previewChunks.length > 0 ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {previewChunks.map((chunk, i) => (
                    <div key={i} className="rag-chunk-item">
                      <div className="rag-chunk-head">
                        <span className="rag-chunk-idx">分块 #{i + 1}</span>
                        {chunk.metadata && Object.entries(chunk.metadata).slice(0, 3).map(([k, v]) => (
                          <span key={k} className="rag-chunk-meta">{k}: {String(v)}</span>
                        ))}
                      </div>
                      <div className="rag-chunk-text">{chunk.text || chunk.content || "(空)"}</div>
                    </div>
                  ))}
                </div>
              ) : (
                <div style={{ textAlign: "center", padding: 40, opacity: 0.5 }}>
                  该文档暂无分块数据（可能正在索引中，或向量后端不支持按文档检索）
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

