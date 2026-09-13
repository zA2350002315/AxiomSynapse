import { useCallback, useMemo, useState } from "react";
import {
  useNodesState, useEdgesState,
  type Connection, type Edge,
} from "reactflow";
import { fetchTools, programPost } from "../../lib/api";
import type { ProgramDetail } from "../../types";
import FlowCanvas from "./FlowCanvas";
import {
  KIND_META, KIND_ORDER, nodeLabel, layoutArtifact,
  type FlowNodeData, type NodeKind,
} from "./flowModel";

/* ============== 程序可视化编排编辑器（基于通用 FlowCanvas） ==============
   - 节点 kind ∈ tool/llm/verify/hitl，与 ProgramArtifact.NodeSpec 对齐
   - 每个节点最多一条出边（内核约束）：新连接自动替换旧出边
   - 保存为 compiled_by="manual" 工件，经 POST /api/program {action:"register"} 登记 */

interface EditorProps {
  initial: ProgramDetail | null;
  initialId: string;
  onClose: () => void;
  onSaved: (id: string) => void;
  fill?: boolean;
}

export default function ProgramEditor({ initial, initialId, onClose, onSaved, fill }: EditorProps) {
  const init = useMemo(
    () => (initial ? layoutArtifact(initial.artifact) : { nodes: [], edges: [] }),
    [initial],
  );
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNodeData>(init.nodes);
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

  const addNode = (kind: NodeKind) => {
    ensureTools();
    const exist = new Set(nodes.map((n) => n.id));
    let k = seq + 1;
    let id = `n${k}`;
    while (exist.has(id)) id = `n${++k}`;
    const tool = kind === "tool" ? toolNames[0] : undefined;
    setSeq(k);
    setNodes((ns) => ns.concat({
      id,
      position: { x: 40 + ((k - 1) % 2) * 190, y: 40 + Math.floor((k - 1) / 2) * 130 },
      data: { kind, tool, label: nodeLabel(kind, tool) },
      style: { borderColor: KIND_META[kind].color },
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

  const patchSelected = (patch: Partial<FlowNodeData>) => {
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
    <div className="pe-wrap" style={{ display: "flex", flexDirection: "column", gap: 8, ...(fill ? { flex: 1, minHeight: 0 } : {}) }}>
      <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
        <input value={pid} onChange={(e) => setPid(e.target.value)}
          placeholder="程序 ID" style={{ width: 130 }} />
        {KIND_ORDER.map((k) => (
          <button key={k} className="btn-sm" onClick={() => addNode(k)}
            style={{ borderColor: KIND_META[k].color }}>
            + {KIND_META[k].label}
          </button>
        ))}
        <span style={{ flex: 1 }} />
        <button className="btn-sm primary" disabled={saving} onClick={save}>
          {saving ? "保存中…" : "保存登记"}
        </button>
        <button className="btn-sm" onClick={onClose}>取消</button>
      </div>

      {err && <div style={{ color: "#e24b4a", fontSize: 12 }}>{err}</div>}

      <div style={{ display: "flex", gap: 8, ...(fill ? { flex: 1, minHeight: 0 } : {}) }}>
        <div style={{ flex: 1, ...(fill ? { minHeight: 0 } : { height: 440 }), border: "1px solid var(--line,#e5d9e0)", borderRadius: 10 }}>
          <FlowCanvas
            nodes={nodes} edges={edges}
            onNodesChange={onNodesChange} onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            showMinimap
            fitView={false}
            deleteKeyCode={["Backspace", "Delete"]}
          />
        </div>

        {selected && (
          <div style={{ width: 200, display: "flex", flexDirection: "column", gap: 6, fontSize: 12, flex: "none" }}>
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
