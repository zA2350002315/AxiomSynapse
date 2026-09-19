import { useCallback, useMemo, useState } from "react";
import {
  useNodesState, useEdgesState,
  type Connection, type Edge,
} from "reactflow";
import { fetchTools, programPost, debugRunWorkflow, type WorkflowDebugResult } from "../../lib/api";
import type { ProgramDetail } from "../../types";
import LogicFlowCanvas from "./LogicFlowCanvas";
import {
  KIND_META, KIND_ORDER, WORKFLOW_ORDER, nodeLabel, layoutArtifact,
  type FlowNodeData, type NodeKind, type ProgramKind, type WorkflowKind,
  type BranchCase,
} from "./flowModel";

/* ============== 编排编辑器：程序模式 / Dify 工作流模式 ==============
   mode="program"  -> tool/llm/verify/hitl（每节点单出边）
   mode="workflow" -> start/llm_call/knowledge/code/branch/answer
                      branch 节点允许多条带 case 标签出边（择一），其余单出边 */

interface EditorProps {
  initial: ProgramDetail | null;
  initialId: string;
  mode: "program" | "workflow";
  onClose: () => void;
  onSaved: (id: string) => void;
  fill?: boolean;
}

export default function ProgramEditor({ initial, initialId, mode, onClose, onSaved, fill }: EditorProps) {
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
  const [runInput, setRunInput] = useState("");
  const [debug, setDebug] = useState<WorkflowDebugResult | null>(null);
  const [debugging, setDebugging] = useState(false);

  const selected = nodes.find((n) => n.selected) || null;
  const palette: NodeKind[] = mode === "workflow" ? WORKFLOW_ORDER : KIND_ORDER;

  const ensureTools = useCallback(() => {
    if (toolNames.length || mode !== "program") return;
    fetchTools()
      .then((r) => setToolNames(r.tools.map((t) => t.name)))
      .catch(() => undefined);
  }, [toolNames.length, mode]);

  const addNode = (kind: NodeKind) => {
    ensureTools();
    const exist = new Set(nodes.map((n) => n.id));
    let k = seq + 1;
    let id = `n${k}`;
    while (exist.has(id)) id = `n${++k}`;
    const tool = kind === "tool" ? toolNames[0] : undefined;
    const extra: Partial<FlowNodeData> = kind === "branch"
      ? { cases: [{ id: "true", conditions: [{ left: "", op: "not_empty", right: "" }] }], default_case: "false" }
      : {};
    setSeq(k);
    setNodes((ns) => ns.concat({
      id,
      type: "card",
      position: { x: 40 + ((k - 1) % 2) * 200, y: 40 + Math.floor((k - 1) / 2) * 140 },
      data: { kind, tool, label: nodeLabel(kind, tool), ...extra },
      selected: true,
    }));
  };

  const kindById = useMemo(() => {
    const m = new Map<string, NodeKind>();
    nodes.forEach((n) => m.set(n.id, n.data.kind));
    return m;
  }, [nodes]);

  const onConnect = useCallback((c: Connection) => {
    if (!c.source || !c.target) return;
    const srcKind = kindById.get(c.source);
    setEdges((es) => {
      let label: string | undefined;
      if (srcKind === "branch") {
        // branch 多出边：按已有条数取下一个 case id 作为标签
        const srcNode = nodes.find((n) => n.id === c.source);
        const idx = es.filter((e) => e.source === c.source).length;
        label = srcNode?.data.cases?.[idx]?.id || `case${idx + 1}`;
      }
      const rest = srcKind === "branch" ? es : es.filter((e) => e.source !== c.source);
      return rest.concat({
        id: label ? `${c.source}-${c.target}-${label}` : `${c.source}-${c.target}`,
        source: c.source, target: c.target, label,
      } as Edge);
    });
  }, [setEdges, kindById, nodes]);

  const patchSelected = (patch: Partial<FlowNodeData>) => {
    if (!selected) return;
    setNodes((ns) => ns.map((n) => {
      if (n.id !== selected.id) return n;
      const data = { ...n.data, ...patch };
      data.label = nodeLabel(data.kind, data.tool, data.prompt);
      return { ...n, data };
    }));
  };

  /** 由当前画布组装 artifact；校验失败抛 Error（消息直接展示）。 */
  const buildArtifact = (id: string) => {
    if (nodes.length === 0) throw new Error("至少需要一个节点");
    const ids = new Set<string>();
    for (const n of nodes) {
      if (ids.has(n.id)) throw new Error(`节点 id 重复：${n.id}`);
      ids.add(n.id);
      if (mode === "program" && n.data.kind === "tool" && !n.data.tool)
        throw new Error(`节点 ${n.id} 是工具节点但未选工具`);
    }
    let outNodes: Record<string, unknown>[];
    let outEdges: string[][];
    if (mode === "program") {
      outNodes = nodes.map((n) => ({
        id: n.id, kind: n.data.kind,
        tool: n.data.kind === "tool" ? n.data.tool : null,
        prompt: n.data.kind === "llm" ? (n.data.prompt || null) : null,
        condition: n.data.kind === "verify" ? (n.data.condition || null) : null,
      }));
      outEdges = edges.map((e) => [e.source, e.target]);
    } else {
      outNodes = nodes.map((n) => {
        const d = n.data;
        return {
          id: n.id, kind: d.kind,
          system: d.kind === "llm_call" ? d.system || null : null,
          prompt: (d.kind === "llm_call" || d.kind === "knowledge") ? d.prompt || null : null,
          template: d.kind === "answer" ? d.template || null : null,
          cases: d.kind === "branch" ? d.cases || [] : null,
          default_case: d.kind === "branch" ? d.default_case || null : null,
          params: d.kind === "code" ? d.params || {} : null,
          code: d.kind === "code" ? d.code || null : null,
          top_k: d.kind === "knowledge" ? d.top_k ?? 4 : null,
          max_tokens: d.kind === "llm_call" ? d.max_tokens ?? 1024 : null,
        };
      });
      outEdges = edges.map((e) =>
        e.label ? [e.source, e.target, String(e.label)] : [e.source, e.target]);
    }
    return {
      schema_version: "synapse.program/v1",
      id,
      version: initial?.artifact.version || 1,
      task: { description: id },
      nodes: outNodes,
      edges: outEdges,
      provenance: { compiled_by: "manual" },
    };
  };

  const save = async () => {
    setErr("");
    const id = pid.trim();
    if (!id) return setErr("请填写 ID");
    let artifact: Record<string, unknown>;
    try { artifact = buildArtifact(id); }
    catch (e) { return setErr(String((e as Error).message)); }
    setSaving(true);
    try {
      await programPost({ action: "register", artifact });
      onSaved(id);
    } catch (e) {
      setErr(String(e));
    }
    setSaving(false);
  };

  /** 试运行：用当前未保存画布 + 输入跑一遍，回收逐节点产出。 */
  const runDebug = async () => {
    setErr("");
    let artifact: Record<string, unknown>;
    try { artifact = buildArtifact(pid.trim() || "debug-untitled"); }
    catch (e) { return setErr((e as Error).message); }
    setDebugging(true);
    setDebug(null);
    try {
      const r = await debugRunWorkflow(artifact, runInput);
      setDebug(r);
    } catch (e) {
      setErr(String(e));
    }
    setDebugging(false);
  };

  // 试运行高亮：在执行顺序里的节点标 completed
  const displayNodes = useMemo(() => {
    if (!debug) return nodes;
    const done = new Set(debug.order);
    return nodes.map((n) => done.has(n.id)
      ? { ...n, className: "flow-status-completed" } : n);
  }, [nodes, debug]);


  return (
    <div className="pe-wrap" style={{ display: "flex", flexDirection: "column", gap: 8, ...(fill ? { flex: 1, minHeight: 0 } : {}) }}>
      <div className="codex-toolbar" style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <input value={pid} onChange={(e) => setPid(e.target.value)}
          placeholder={mode === "workflow" ? "工作流 ID" : "程序 ID"}
           style={{ width: 140 }} />
        {palette.map((k) => (
          <button key={k}
            className="btn-sm"
            onClick={() => addNode(k)}
            style={{
              borderLeft: `3px solid ${KIND_META[k].color}`,
              background: "rgba(255,255,255,0.05)",
              color: "#e0e0e0",
            }}>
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

      {/* 试运行栏 */}
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input value={runInput} onChange={(e) => setRunInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") void runDebug(); }}
          placeholder="试运行输入（模拟用户问题）"
           style={{ flex: 1 }} />
        <button className="btn-sm primary" disabled={debugging} onClick={runDebug}>
          {debugging ? "运行中…" : "▶ 试运行"}
        </button>
        {debug && (
          <button className="btn-sm" onClick={() => setDebug(null)} title="清除高亮">清除</button>
        )}
      </div>
      {debug && (debug.final || debug.error) && (
        <div className="wf-debug-result" style={{
          fontSize: 12, padding: "6px 9px", borderRadius: 8,
          background: debug.error ? "rgba(226,75,74,.08)" : "var(--bg-sub,#f6eef3)",
          color: debug.error ? "#e24b4a" : "var(--text)",
          maxHeight: 96, overflowY: "auto", whiteSpace: "pre-wrap",
        }}>
          {debug.error ? `✗ ${debug.error}` : `最终输出：${debug.final}`}
        </div>
      )}

      <div style={{ display: "flex", gap: 8, ...(fill ? { flex: 1, minHeight: 0 } : {}) }}>
        <div style={{ flex: 1, ...(fill ? { minHeight: 0 } : { height: 440 }), border: "1px solid var(--line,#e5d9e0)", borderRadius: 10 }}>
          <LogicFlowCanvas
            nodes={displayNodes} edges={edges}
            onNodesChange={onNodesChange} onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            showMinimap
            fitView={false}
            deleteKeyCode={["Backspace", "Delete"]}
          />
        </div>

        {selected && (
          <div style={{ width: 220, display: "flex", flexDirection: "column", gap: 6, fontSize: 12, flex: "none", overflowY: "auto" }}>
            <div>节点 <b>{selected.id}</b></div>
            {mode === "program"
              ? <ProgramInspector data={selected.data} toolNames={toolNames} ensureTools={ensureTools} patch={patchSelected} />
              : <WorkflowInspector data={selected.data} patch={patchSelected} />}
            {debug?.outputs[selected.id] && (
              <NodeOutputs outputs={debug.outputs[selected.id]} />
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------- 程序模式检查器 ---------- */
function ProgramInspector({ data, toolNames, ensureTools, patch }: {
  data: FlowNodeData; toolNames: string[]; ensureTools: () => void;
  patch: (p: Partial<FlowNodeData>) => void;
}) {
  return (
    <>
      {data.kind === "tool" && (
        <label>工具
          <select value={data.tool || ""} onFocus={ensureTools}
            onChange={(e) => patch({ tool: e.target.value })}>
            {toolNames.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </label>
      )}
      {data.kind === "llm" && (
        <label>提示
          <textarea rows={5} value={data.prompt || ""}
            onChange={(e) => patch({ prompt: e.target.value })} />
        </label>
      )}
      {data.kind === "verify" && (
        <label>验证契约
          <input value={data.condition || ""} placeholder='{"type":"non_empty"}'
            onChange={(e) => patch({ condition: e.target.value })} />
        </label>
      )}
    </>
  );
}

/* ---------- Dify 工作流检查器 ---------- */
function WorkflowInspector({ data, patch }: {
  data: FlowNodeData; patch: (p: Partial<FlowNodeData>) => void;
}) {
  if (data.kind === "start")
    return <div style={{ color: "#9c8995" }}>开始节点：自动接收用户输入（{"{{sys.query}}"}）</div>;
  if (data.kind === "llm_call")
    return (
      <>
        <label>System
          <textarea rows={3} value={data.system || ""}
            onChange={(e) => patch({ system: e.target.value })} />
        </label>
        <label>Prompt（可用 {"{{节点.字段}}"}）
          <textarea rows={4} value={data.prompt || ""}
            onChange={(e) => patch({ prompt: e.target.value })} />
        </label>
        <label>max_tokens
          <input type="number" value={data.max_tokens ?? 1024}
            onChange={(e) => patch({ max_tokens: Number(e.target.value) })} />
        </label>
      </>
    );
  if (data.kind === "knowledge")
    return (
      <>
        <label>检索 Query（留空=用户输入）
          <input value={data.prompt || ""}
            onChange={(e) => patch({ prompt: e.target.value })} />
        </label>
        <label>top_k
          <input type="number" value={data.top_k ?? 4}
            onChange={(e) => patch({ top_k: Number(e.target.value) })} />
        </label>
      </>
    );
  if (data.kind === "code")
    return (
      <>
        <label>代码（用 params 取入参，result 作为产出）
          <textarea rows={6} value={data.code || ""}
            onChange={(e) => patch({ code: e.target.value })} />
        </label>
        <label>params（JSON）
          <textarea rows={3} value={safeJson(data.params)}
            onChange={(e) => patch({ params: parseJson(e.target.value) as Record<string, unknown> })} />
        </label>
      </>
    );
  if (data.kind === "branch")
    return (
      <>
        <label>cases（JSON：id + conditions）
          <textarea rows={6} value={safeJson(data.cases ?? [])}
            onChange={(e) => patch({ cases: parseJson(e.target.value) as BranchCase[] })} />
        </label>
        <label>default_case
          <input value={data.default_case || ""}
            onChange={(e) => patch({ default_case: e.target.value })} />
        </label>
        <div style={{ color: "#9c8995" }}>从本节点拉线到目标即按 cases 顺序标注分支</div>
      </>
    );
  if (data.kind === "answer")
    return (
      <label>输出模板（{"{{节点.字段}}"}）
        <textarea rows={5} value={data.template || ""}
          onChange={(e) => patch({ template: e.target.value })} />
      </label>
    );
  return null;
}

function safeJson(v: unknown): string {
  try { return JSON.stringify(v, null, 2); } catch { return ""; }
}
function parseJson(s: string): unknown {
  try { return JSON.parse(s); } catch { return undefined; }
}

/* 节点试运行产出（只读 JSON） */
function NodeOutputs({ outputs }: { outputs: Record<string, unknown> }) {
  return (
    <div style={{ borderTop: "1px solid var(--line)", paddingTop: 6 }}>
      <div style={{ fontWeight: 650, marginBottom: 3 }}>本节点产出</div>
      <pre style={{
        margin: 0, fontSize: 10.5, background: "var(--bg-sub,#f6eef3)",
        padding: 6, borderRadius: 6, maxHeight: 200, overflow: "auto", whiteSpace: "pre-wrap",
      }}>{safeJson(outputs)}</pre>
    </div>
  );
}

export type { ProgramKind, WorkflowKind };
