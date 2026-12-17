import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, Play, RefreshCw, Search, Sparkles, Trash2 } from "lucide-react";
import { getJson, postJson } from "../../lib/api";
import { useConsole } from "../../store/console";
import { askConfirm, toast, useUi, type DockTab } from "../../store/ui";

interface ProgramItem {
  id: string;
  version?: number;
  capability?: string;
  task_description?: string;
  routed?: boolean;
  nodes?: number;
  input_schema?: {
    properties?: Record<string, { type?: string; description?: string; default?: unknown }>;
    required?: string[];
  };
  performance?: { verified_runs?: number };
}

export function DockProgramsPane({ tab }: { tab: DockTab }) {
  const openPrograms = useUi((s) => s.openPrograms);
  const setPrefillText = useUi((s) => s.setPrefillText);
  const model = useConsole((s) => s.settings.model);
  const activeThread = useConsole((s) => s.active);

  const [items, setItems] = useState<ProgramItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [runnerId, setRunnerId] = useState<string | null>(null);
  const [runnerArgs, setRunnerArgs] = useState<Record<string, string>>({});
  const [runnerOutput, setRunnerOutput] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await getJson<{ programs?: ProgramItem[] }>("/api/program?mode=list");
      setItems(Array.isArray(d?.programs) ? d.programs : []);
    } catch {
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [tab.reloadSeq, load]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter((p) =>
      `${p.id} ${p.capability || ""} ${p.task_description || ""}`.toLowerCase().includes(q),
    );
  }, [items, query]);

  const handleToggle = async (p: ProgramItem) => {
    setBusyId(p.id);
    try {
      await postJson("/api/program", { action: "set_enabled", program_id: p.id, enabled: !p.routed });
      toast(p.routed ? "已停用自动复用" : "已启用自动复用");
      await load();
    } catch (err: unknown) {
      toast(err instanceof Error ? err.message : "切换失败");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = (p: ProgramItem) => {
    askConfirm(`确定彻底删除程序「${p.capability || p.id}」吗？`, async () => {
      setBusyId(p.id);
      try {
        await postJson("/api/program", { action: "delete", program_id: p.id });
        toast("程序已删除");
        await load();
      } catch (err: unknown) {
        toast(err instanceof Error ? err.message : "删除失败");
      } finally {
        setBusyId(null);
      }
    });
  };

  const toggleRunner = (p: ProgramItem) => {
    if (runnerId === p.id) {
      setRunnerId(null);
      return;
    }
    const defaults: Record<string, string> = {};
    const props = p.input_schema?.properties || {};
    for (const [k, spec] of Object.entries(props)) {
      defaults[k] = spec?.default != null ? String(spec.default) : "";
    }
    setRunnerArgs(defaults);
    setRunnerId(p.id);
  };

  const executeRun = async (p: ProgramItem) => {
    setBusyId(p.id);
    try {
      const props = p.input_schema?.properties || {};
      const hasParams = Object.keys(props).length > 0;
      const args: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(runnerArgs)) {
        if (v !== "") args[k] = props[k]?.type === "integer" || props[k]?.type === "number" ? Number(v) : v;
      }
      const res = await postJson<{ reply?: string; error?: string }>("/api/program", {
        action: "run",
        program_id: p.id,
        thread_id: activeThread || `prog-${Date.now().toString(36)}`,
        model: model || undefined,
        message: p.capability || p.id,
        ...(hasParams ? { arguments: args } : {}),
      });
      const reply = res.reply || res.error || "执行完成";
      setRunnerOutput((prev) => ({ ...prev, [p.id]: reply.slice(0, 600) }));
      const appMatch = /```app[^\r\n]*\r?\n([\s\S]*?)```/i.exec(reply);
      if (appMatch?.[1]?.trim()) {
        const titleM = /<title[^>]*>(.*?)<\/title>/i.exec(appMatch[1]);
        useUi.getState().openOrFocusDockTab("app-preview", appMatch[1].trim(), titleM?.[1]?.trim() || p.id);
      }
      toast("程序试跑完成");
    } catch (err: unknown) {
      toast(err instanceof Error ? err.message : "试跑失败");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="dock-file-browser">
      <div className="codex-subbar">
        <Sparkles size={13} />
        <span className="dock-subbar-path">复用程序库（{items.length}）</span>
        <button type="button" className="codex-mini-btn" onClick={() => void load()} title="刷新">
          <RefreshCw size={12} className={loading ? "spin" : ""} />
        </button>
        <button type="button" className="codex-mini-btn" onClick={openPrograms}>大图视图</button>
      </div>
      <div className="codex-filter-bar">
        <Search size={13} />
        <input type="text" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索程序 ID 或能力…" />
      </div>
      <div className="dock-file-list">
        {loading && <div className="dock-empty">加载中…</div>}
        {!loading && filtered.length === 0 && <div className="dock-empty">暂无匹配的复用程序</div>}
        {!loading && filtered.map((p) => {
          const props = p.input_schema?.properties || {};
          const paramKeys = Object.keys(props);
          const isOpen = runnerId === p.id;
          return (
            <div key={p.id} className="dock-prog-card">
              <div className="dock-prog-row" style={{ marginBottom: 0, border: "none", padding: 0 }}>
                <div className="dock-prog-info">
                  <div className="dock-prog-title">
                    <span className={`codex-dot ${p.routed ? "on" : "off"}`} />
                    {p.capability || p.task_description || p.id}
                  </div>
                  <div className="dock-prog-meta">
                    <code>{p.id}</code> · {p.nodes || 0} 节点 · 复用 {p.performance?.verified_runs || 0} 次
                  </div>
                </div>
                <div className="codex-row-acts">
                  <button type="button" className="codex-mini-btn" onClick={() => toggleRunner(p)} title="试跑">
                    <Play size={11} />
                  </button>
                  <button type="button" className="codex-mini-btn" onClick={() => setPrefillText(`@${p.id} `)}>@引用</button>
                  <button type="button" className="codex-mini-btn" disabled={busyId === p.id} onClick={() => void handleToggle(p)}>
                    {p.routed ? "停用" : "启用"}
                  </button>
                  <button type="button" className="codex-mini-btn danger" disabled={busyId === p.id} onClick={() => handleDelete(p)} title="删除">
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
              {isOpen && (
                <div className="codex-inline-form" style={{ marginTop: 8 }}>
                  {paramKeys.length === 0 ? (
                    <div className="dock-prog-meta">无参数程序，点击立即运行。</div>
                  ) : (
                    paramKeys.map((k) => (
                      <input
                        key={k}
                        value={runnerArgs[k] ?? ""}
                        onChange={(e) => setRunnerArgs((prev) => ({ ...prev, [k]: e.target.value }))}
                        placeholder={`${k}${props[k]?.description ? ` · ${props[k].description}` : ""}`}
                      />
                    ))
                  )}
                  <div className="codex-inline-form-acts">
                    <button type="button" className="codex-mini-btn" onClick={() => setRunnerId(null)}>收起</button>
                    <button type="button" className="codex-mini-btn primary" disabled={busyId === p.id} onClick={() => void executeRun(p)}>
                      {busyId === p.id ? <><Loader2 size={11} className="spin" /> 运行中…</> : "立即运行"}
                    </button>
                  </div>
                  {runnerOutput[p.id] && <pre className="codex-runner-out">{runnerOutput[p.id]}</pre>}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
