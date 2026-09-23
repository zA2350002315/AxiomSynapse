import { useEffect, useRef, useState } from "react";
import { toast } from "../../store/ui";
import { Skeleton, Empty } from "../ui";

/* mermaid 懒加载：仅当用户切到"关系图谱"视图时才动态下载（数百 KB），
   参照 MarkdownHeavy 的按需 import 模式，不进设置首屏 chunk。 */
let mermaidPromise: Promise<any> | null = null;
function loadMermaid(): Promise<any> {
  if (!mermaidPromise) {
    mermaidPromise = import("mermaid").then((mod) => mod.default);
  }
  return mermaidPromise;
}

/* ================= 记忆关系图谱 =================
   - 场景时间线：按时间展示记忆场景
   - 关系图谱：mermaid flowchart 展示记忆节点关联
   - 记忆详情：点击节点查看内容和关联 */

interface MemoryScene {
  id: number;
  thread_id: string;
  digest: string;
  when: string;
}

interface MemoryLink {
  mem_id: number;
  links: Array<{ target: number; weight: number; type: string }>;
  related: Array<{ id: number; content: string; kind: string }>;
}

interface MemoryItem {
  id: number;
  content: string;
  kind: string;
  status?: string;
  created_at?: string;
}

const KIND_COLORS: Record<string, string> = {
  preference: "#ff5c9e",
  fact: "#4a9bff",
  skill: "#9b6bff",
  todo: "#1f9d61",
  lesson: "#ff9f43",
};

const kindColor = (k: string) => KIND_COLORS[k] || "#9b8a92";

export default function MemoryGraph() {
  const [view, setView] = useState<"scenes" | "graph">("scenes");
  const [scenes, setScenes] = useState<MemoryScene[]>([]);
  const [scenesLoading, setScenesLoading] = useState(true);
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [selectedMemId, setSelectedMemId] = useState<number | null>(null);
  const [linkData, setLinkData] = useState<MemoryLink | null>(null);
  const [linkLoading, setLinkLoading] = useState(false);
  const [detail, setDetail] = useState<MemoryItem | null>(null);
  const mermaidRef = useRef<HTMLDivElement>(null);
  const mermaidIdRef = useRef(0);

  // 加载场景
  const loadScenes = () => {
    setScenesLoading(true);
    fetch("/api/memory/scenes")
      .then((r) => r.json())
      .then((d) => setScenes(d.data?.scenes || []))
      .catch(() => toast("加载场景失败"))
      .finally(() => setScenesLoading(false));
  };

  // 加载记忆列表
  const loadMemories = () => {
    fetch("/api/memories")
      .then((r) => r.json())
      .then((d) => {
        const mems = (d.data?.memories || []).filter((m: MemoryItem) => (m.status || "active") === "active");
        setMemories(mems);
        if (mems.length > 0 && selectedMemId === null) {
          setSelectedMemId(mems[0].id);
        }
      })
      .catch(() => toast("加载记忆列表失败"));
  };

  useEffect(() => {
    loadScenes();
    loadMemories();
  }, []);

  // 加载选中记忆的关联
  useEffect(() => {
    if (selectedMemId === null) return;
    setLinkLoading(true);
    fetch(`/api/memory/links?mem_id=${selectedMemId}`)
      .then((r) => r.json())
      .then((d) => {
        setLinkData(d.data);
        const mem = memories.find((m) => m.id === selectedMemId);
        if (mem) setDetail(mem);
      })
      .catch(() => toast("加载关联失败"))
      .finally(() => setLinkLoading(false));
  }, [selectedMemId, memories]);

  // 渲染 mermaid 图
  useEffect(() => {
    if (!linkData || !mermaidRef.current || view !== "graph") return;

    const nodes = new Map<number, { content: string; kind: string }>();
    const selfMem = memories.find((m) => m.id === selectedMemId);
    if (selfMem) nodes.set(selfMem.id, { content: selfMem.content, kind: selfMem.kind });
    for (const r of linkData.related || []) {
      nodes.set(r.id, { content: r.content, kind: r.kind });
    }

    if (nodes.size === 0) {
      mermaidRef.current.innerHTML = '<div style="text-align:center;padding:40px;opacity:0.5">暂无关联记忆</div>';
      return;
    }

    // 构建 mermaid 语法
    const id = `mem-graph-${++mermaidIdRef.current}`;
    let graph = "graph TD;\n";
    for (const [mid, node] of nodes) {
      const label = node.content.length > 20 ? node.content.slice(0, 20) + "…" : node.content;
      const color = kindColor(node.kind);
      const safeLabel = label.replace(/"/g, "'").replace(/\n/g, " ");
      graph += `  M${mid}["${safeLabel}"];\n`;
      graph += `  style M${mid} fill:${color}22,stroke:${color},stroke-width:2px;\n`;
    }
    for (const link of linkData.links || []) {
      if (nodes.has(link.target)) {
        const weight = link.weight >= 0.7 ? "==>" : link.weight >= 0.4 ? "-->" : "-.->";
        graph += `  M${selectedMemId} ${weight} M${link.target};\n`;
      }
    }

    // 按需加载 mermaid（首次切到图谱视图才下载），初始化后再渲染
    loadMermaid().then((mermaid) => {
      mermaid.initialize({
        startOnLoad: false,
        theme: "default",
        securityLevel: "loose",
        flowchart: { htmlLabels: true, curve: "basis" },
      });
      mermaid.render(id, graph).then(({ svg }: { svg: string }) => {
        if (mermaidRef.current) {
          mermaidRef.current.innerHTML = svg;
          // 点击节点
          mermaidRef.current.querySelectorAll(".node").forEach((el) => {
            (el as HTMLElement).style.cursor = "pointer";
            el.addEventListener("click", () => {
              const text = el.querySelector("text")?.textContent || "";
              const mem = [...nodes.entries()].find(([, n]) => n.content.startsWith(text.slice(0, 10)));
              if (mem) {
                const full = memories.find((m) => m.id === mem[0]);
                if (full) setDetail(full);
              }
            });
          });
        }
      }).catch((e: { message?: string }) => {
        if (mermaidRef.current) {
          mermaidRef.current.innerHTML = `<div style="text-align:center;padding:20px;color:#ef4444">图谱渲染失败: ${e.message}</div>`;
        }
      });
    }).catch((e: { message?: string }) => {
      if (mermaidRef.current) {
        mermaidRef.current.innerHTML = `<div style="text-align:center;padding:20px;color:#ef4444">mermaid 加载失败: ${e.message}</div>`;
      }
    });
  }, [linkData, selectedMemId, memories, view]);

  return (
    <div className="set-pane">
      {/* 视图切换 */}
      <div style={{ display: "flex", gap: 2, background: "var(--bg-secondary, #f3f4f6)", borderRadius: 8, padding: 3, marginBottom: 12, width: "fit-content" }}>
        <button
          onClick={() => setView("scenes")}
          style={{
            padding: "5px 14px", fontSize: 12, borderRadius: 6, border: "none", cursor: "pointer",
            background: view === "scenes" ? "var(--bg1, #fff)" : "transparent",
            fontWeight: view === "scenes" ? 600 : 400,
            boxShadow: view === "scenes" ? "0 1px 3px rgba(0,0,0,0.1)" : "none",
          }}
        >
          🕐 场景时间线
        </button>
        <button
          onClick={() => setView("graph")}
          style={{
            padding: "5px 14px", fontSize: 12, borderRadius: 6, border: "none", cursor: "pointer",
            background: view === "graph" ? "var(--bg1, #fff)" : "transparent",
            fontWeight: view === "graph" ? 600 : 400,
            boxShadow: view === "graph" ? "0 1px 3px rgba(0,0,0,0.1)" : "none",
          }}
        >
          🕸️ 关系图谱
        </button>
      </div>

      {/* 场景时间线视图 */}
      {view === "scenes" && (
        <div>
          {scenesLoading ? (
            <Skeleton variant="list" rows={5} />
          ) : scenes.length === 0 ? (
            <Empty icon="🕐" text="暂无记忆场景，开始聊天后会自动记录" />
          ) : (
            <div style={{ position: "relative", paddingLeft: 24 }}>
              {/* 时间线竖线 */}
              <div style={{ position: "absolute", left: 8, top: 8, bottom: 8, width: 2, background: "linear-gradient(to bottom, var(--accent, #3b82f6), transparent)" }} />

              {scenes.map((scene, i) => (
                <div key={scene.id} style={{ position: "relative", marginBottom: 16 }}>
                  {/* 时间线圆点 */}
                  <div style={{
                    position: "absolute", left: -20, top: 14, width: 12, height: 12,
                    borderRadius: "50%", background: "var(--bg1, #fff)",
                    border: `3px solid ${i === 0 ? "var(--accent, #3b82f6)" : "var(--border, #d1d5db)"}`,
                    boxShadow: i === 0 ? "0 0 8px var(--accent, #3b82f6)" : "none",
                  }} />

                  <div style={{
                    padding: "10px 14px", borderRadius: 8, border: "1px solid var(--line, #e5e7eb)",
                    background: "var(--bg-secondary, #fafafa)", transition: "all 0.15s",
                  }}
                  onMouseEnter={(e) => { e.currentTarget.style.borderColor = "var(--accent, #3b82f6)"; e.currentTarget.style.boxShadow = "0 2px 8px rgba(0,0,0,0.06)"; }}
                  onMouseLeave={(e) => { e.currentTarget.style.borderColor = "var(--line, #e5e7eb)"; e.currentTarget.style.boxShadow = "none"; }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                      <span style={{ fontSize: 11, fontWeight: 600, color: "var(--accent, #3b82f6)" }}>
                        #{scene.id}
                      </span>
                      <span style={{ fontSize: 11, opacity: 0.5 }}>{scene.when}</span>
                    </div>
                    <div style={{ fontSize: 13, lineHeight: 1.5, opacity: 0.85, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                      {scene.digest}
                    </div>
                    <div style={{ marginTop: 6, fontSize: 10, opacity: 0.4, fontFamily: "monospace" }}>
                      thread: {scene.thread_id.slice(0, 20)}…
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* 关系图谱视图 */}
      {view === "graph" && (
        <div className="mg-layout" style={{ display: "grid", gridTemplateColumns: "180px 1fr", gap: 12 }}>
          {/* 左侧：记忆列表 */}
          <div style={{ border: "1px solid var(--line, #e5e7eb)", borderRadius: 8, overflow: "hidden" }}>
            <div style={{ padding: "8px 10px", background: "var(--bg-secondary, #f9fafb)", borderBottom: "1px solid var(--line, #e5e7eb)", fontSize: 12, fontWeight: 600 }}>
              记忆列表（{memories.length}）
            </div>
            <div style={{ maxHeight: 400, overflowY: "auto" }}>
              {memories.map((m) => (
                <div
                  key={m.id}
                  onClick={() => setSelectedMemId(m.id)}
                  style={{
                    padding: "8px 10px", cursor: "pointer", borderBottom: "1px solid var(--border, #f3f4f6)",
                    background: selectedMemId === m.id ? "var(--accent-bg, #eff6ff)" : "transparent",
                    borderLeft: selectedMemId === m.id ? `3px solid ${kindColor(m.kind)}` : "3px solid transparent",
                    transition: "all 0.15s",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 4, marginBottom: 2 }}>
                    <span style={{
                      fontSize: 9, padding: "1px 5px", borderRadius: 4, fontWeight: 600,
                      background: `${kindColor(m.kind)}22`, color: kindColor(m.kind),
                    }}>
                      {m.kind}
                    </span>
                  </div>
                  <div style={{ fontSize: 11, lineHeight: 1.4, opacity: 0.8, display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden" }}>
                    {m.content}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* 右侧：图谱 + 详情 */}
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {/* 图谱 */}
            <div style={{ border: "1px solid var(--line, #e5e7eb)", borderRadius: 8, padding: 12, minHeight: 280, background: "var(--bg1, #fff)" }}>
              {linkLoading ? (
                <div style={{ textAlign: "center", padding: 60, opacity: 0.5 }}>
                  <div style={{ fontSize: 24, marginBottom: 8, animation: "spin 1s linear infinite" }}>🕸️</div>
                  加载关联图谱…
                </div>
              ) : (
                <div ref={mermaidRef} style={{ width: "100%", overflow: "auto" }} />
              )}
            </div>

            {/* 详情 */}
            {detail && (
              <div style={{ border: "1px solid var(--line, #e5e7eb)", borderRadius: 8, padding: 12, background: "var(--bg-secondary, #fafafa)" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                  <span style={{
                    fontSize: 11, padding: "2px 8px", borderRadius: 4, fontWeight: 600,
                    background: `${kindColor(detail.kind)}22`, color: kindColor(detail.kind),
                  }}>
                    {detail.kind}
                  </span>
                  <span style={{ fontSize: 11, opacity: 0.5 }}>ID: {detail.id}</span>
                  {linkData && linkData.links && linkData.links.length > 0 && (
                    <span style={{ fontSize: 11, opacity: 0.5 }}>🔗 {linkData.links.length} 个关联</span>
                  )}
                </div>
                <div style={{ fontSize: 13, lineHeight: 1.6, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                  {detail.content}
                </div>
                {linkData && linkData.related && linkData.related.length > 0 && (
                  <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--line, #e5e7eb)" }}>
                    <div style={{ fontSize: 11, fontWeight: 600, opacity: 0.6, marginBottom: 6 }}>相关记忆</div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                      {linkData.related.slice(0, 5).map((r) => (
                        <span
                          key={r.id}
                          onClick={() => { const m = memories.find((x) => x.id === r.id); if (m) { setSelectedMemId(r.id); setDetail(m); } }}
                          style={{
                            fontSize: 11, padding: "3px 8px", borderRadius: 4, cursor: "pointer",
                            background: `${kindColor(r.kind)}15`, border: `1px solid ${kindColor(r.kind)}40`,
                            maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
                          }}
                          title={r.content}
                        >
                          {r.content.slice(0, 25)}…
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      <style>{`
        @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
      `}</style>
    </div>
  );
}
