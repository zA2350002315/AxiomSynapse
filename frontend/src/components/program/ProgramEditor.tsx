import { useCallback, useMemo, useState } from "react";
import ReactFlow, {
  Background, Controls, MiniMap,
  useNodesState, useEdgesState,
  type Connection, type Edge, type Node,
} from "reactflow";
import "reactflow/dist/style.css";
import { fetchTools, programPost } from "../../lib/api";
import type { ProgramDetail } from "../../types";

/* ============== 程序可视化编排编辑器（React Flow） ==============
   - 节点 kind ∈ tool/llm/verify/hitl，与 ProgramArtifact.NodeSpec 对齐
   - 每个节点最多一条出边（内核约束）：新连接自动替换旧出边
   - 保存为 compiled_by="manual" 工件，经 POST /api/program {action:"register"} 登记        */

type Kind = "tool" | "llm" | "verify" | "hitl";
interface PData {
  kind: Kind;
  tool?: string;
  prompt?: string;
  condition?: string;
  label: string;
}

const KIND_COLOR: Record<Kind, string> = {
  tool: "#7c9eff",
  llm: "#e07aa0",
  verify: "#1f9d61",
  hitl: "#faad14",
};
const KIND_LABEL: Record<Kind, string> = {
  tool: "工具", llm: "推理", verify: "验证", hitl: "审批",
};

function nodeLabel(kind: Kind, tool?: string, prompt?: string): string {
  if (kind === "tool") return `🔧 ${tool || "选工具"}`;
  if (kind === "llm") return `🧠 ${prompt ? prompt.slice(0, 14) : "LLM"}`;
  if (kind === "verify") return "✓ 验证";
  return "👤 审批";
}

/** 工件 → React Flow（简单纵向布局，位置仅本次编辑有效，不写回工件） */
function artifactToFlow(detail: ProgramDetail | null): {
  nodes: Node<PData>[]; edges: Edge[];
} {
  if (!detail) return { nodes: [], edges: [] };
  const art = detail.artifact;
  const nodes: Node<PData>[] = art.nodes.map((n, i) => {
    const kind = (n.kind as Kind) || "llm";
    return {
      id: n.id,
      position: { x: 60, y: i * 120 },
      data: {
        kind, tool: n.tool ?? undefined, prompt: n.prompt ?? undefined,
        label: nodeLabel(kind, n.tool ?? undefined, n.prompt ?? undefined),
      },
      style: { borderColor: KIND_COLOR[kind] },
    };
  });
  const edges: Edge[] = (art.edges ?? []).map(([f, t]) => ({
    id: `${f}-${t}`, source: f, target: t,
  }));
  return { nodes, edges };
}

interface EditorProps {
  initial: ProgramDetail | null;
  initialId: string;
  onClose: () => void;
  onSaved: (id: string) => void;
}

export default function ProgramEditor({ initial, initialId, onClose, onSaved }: EditorProps) {
  const init = useMemo(() => artifactToFlow(initial), [initial]);
  const [nodes, setNodes, onNodesChange] = useNodesState<PData>(init.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(init.edges);
  const [pid, setPid] = useState(initial?.id || initialId || "");
  const [toolNames, setToolNames] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [saving, setSaving] = useState(false);
  const [seq, setSeq] = useState(nodes.length);

  const selected = nodes.find((n) => n.selected) || null;

  const ensureTools = useCallback(() => {
    if (toolNames.length) return;
    fetchTools()
      .then((r) => setToolNames(r.tools.map((t) => t.name)))
      .catch(() => undefined);
  }, [toolNames.length]);

  const addNode = (kind: Kind) => {
    ensureTools();
    let id = `n${seq + 1}`;
    const exist = new Set(nodes.map((n) => n.id));
    let k = seq + 1;
    while (exist.has(id)) id = `n${++k}`;
    const tool = kind === "tool" ? toolNames[0] : undefined;
    setSeq(k);
    setNodes((ns) => ns.concat({
      id,
      position: { x: 40 + ((k - 1) % 2) * 190, y: 40 + Math.floor((k - 1) / 2) * 130 },
      data: { kind, tool, label: nodeLabel(kind, tool) },
      style: { borderColor: KIND_COLOR[kind] },
      selected: true,
    }));
  };

  // 单出边约束：连接时移除 source 已有出边
  const onConnect = useCallback((c: Connection) => {
    if (!c.source || !c.target) return;
    setEdges((es) => {
      const rest = es.filter((e) => e.source !== c.source);
      return rest.concat({ id: `${c.source}-${c.target}`, source: c.source, target: c.target } as Edge);
    });
  }, [setEdges]);

  const patchSelected = (patch: Partial<PData>) => {
    if (!selected) return;
    setNodes((ns) => ns.map((n) => {
      if (n.id !== selected.id) return n;
      const data = { ...n.data, ...patch };
      data.label = nodeLabel(data.kind, data.tool, data.prompt);
      return { ...n, data };
    }));
  };

  const save = async () => {
    setErr("");
    const id = pid.trim();
    if (!id) return setErr("请填写程序 ID");
    if (nodes.length === 0) return setErr("至少需要一个节点");
    const ids = new Set<string>();
    for (const n of nodes) {
      if (ids.has(n.id)) return setErr(`节点 id 重复：${n.id}`);
      ids.add(n.id);
      if (n.data.kind === "tool" && !n.data.tool) return setErr(`节点 ${n.id} 是工具节点但未选工具`);
    }
    const artifact = {
      schema_version: "synapse.program/v1",
      id,
      version: initial?.artifact.version || 1,
      task: { description: id },
      nodes: nodes.map((n) => ({
        id: n.id, kind: n.data.kind,
        tool: n.data.kind === "tool" ? n.data.tool : null,
        prompt: n.data.kind === "llm" ? (n.data.prompt || null) : null,
        condition: n.data.kind === "verify" ? (n.data.condition || null) : null,
      })),
      edges: edges.map((e) => [e.source, e.target]),
      provenance: { compiled_by: "manual" },
    };
    setSaving(true);
    try {
      await programPost({ action: "register", artifact });
      onSaved(id);
    } catch (e) {
      setErr(String(e));
    }
    setSaving(false);
  };

  return (
    <div className="pe-wrap" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
        <input value={pid} onChange={(e) => setPid(e.target.value)}
          placeholder="程序 ID" style={{ width: 130 }} />
        {(["tool", "llm", "verify", "hitl"] as Kind[]).map((k) => (
          <button key={k} className="btn-sm" onClick={() => addNode(k)}
            style={{ borderColor: KIND_COLOR[k] }}>
            + {KIND_LABEL[k]}
          </button>
        ))}
        <span style={{ flex: 1 }} />
        <button className="btn-sm primary" disabled={saving} onClick={save}>
          {saving ? "保存中…" : "保存登记"}
        </button>
        <button className="btn-sm" onClick={onClose}>取消</button>
      </div>

      {err && <div style={{ color: "#e24b4a", fontSize: 12 }}>{err}</div>}

      <div style={{ display: "flex", gap: 8 }}>
        <div style={{ flex: 1, height: 440, border: "1px solid var(--line,#e5d9e0)", borderRadius: 10 }}>
          <ReactFlow
            nodes={nodes} edges={edges}
            onNodesChange={onNodesChange} onEdgesChange={onEdgesChange}
            onConnect={onConnect} fitView deleteKeyCode={["Backspace", "Delete"]}
          >
            <Background />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>

        {selected && (
          <div style={{ width: 200, display: "flex", flexDirection: "column", gap: 6, fontSize: 12 }}>
            <div>节点 <b>{selected.id}</b></div>
            {selected.data.kind === "tool" && (
              <label>
                工具
                <select value={selected.data.tool || ""}
                  onFocus={ensureTools}
                  onChange={(e) => patchSelected({ tool: e.target.value })}>
                  {toolNames.map((t) => <option key={t} value={t}>{t}</option>)}
                </select>
              </label>
            )}
            {selected.data.kind === "llm" && (
              <label>
                提示
                <textarea rows={5} value={selected.data.prompt || ""}
                  onChange={(e) => patchSelected({ prompt: e.target.value })} />
              </label>
            )}
            {selected.data.kind === "verify" && (
              <label>
                验证契约
                <input value={selected.data.condition || ""}
                  placeholder='如 {"type":"non_empty"}'
                  onChange={(e) => patchSelected({ condition: e.target.value })} />
              </label>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
