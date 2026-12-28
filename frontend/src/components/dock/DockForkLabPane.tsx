import { useCallback, useEffect, useState } from "react";
import { Check, GitFork, History, Loader2, Play, Plus, RefreshCw, RotateCcw } from "lucide-react";
import { fetchModels, getJson, postJson } from "../../lib/api";
import { useConsole } from "../../store/console";
import { askConfirm, toast } from "../../store/ui";

interface TimelineCheckpoint {
  id: string;
  thread_id: string;
  parent_id?: string | null;
  label: string;
  message_count: number;
  file_count: number;
  workdir: string;
  created_at: string;
}

interface FileDiffEntry {
  path: string;
  status: string;
  additions: number;
  deletions: number;
  diff: string;
}

interface ForkBranchResult {
  branch_id: string;
  label: string;
  model: string;
  prompt: string;
  status: string;
  reply: string;
  error?: string | null;
  duration_ms: number;
  total_tokens: number;
  sandbox_dir: string;
  diffs: FileDiffEntry[];
  total_additions: number;
  total_deletions: number;
}

interface ForkExperiment {
  id: string;
  thread_id: string;
  checkpoint_id: string;
  created_at: string;
  adopted_branch?: string | null;
  branches: ForkBranchResult[];
}

export function DockForkLabPane() {
  const active = useConsole((s) => s.active) || "default";
  const activeModel = useConsole((s) => s.settings.model);
  const hydrate = useConsole((s) => s.hydrate);

  const [checkpoints, setCheckpoints] = useState<TimelineCheckpoint[]>([]);
  const [experiments, setExperiments] = useState<ForkExperiment[]>([]);
  const [models, setModels] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");

  const [selectedCp, setSelectedCp] = useState<string>("");
  const [modelA, setModelA] = useState<string>(activeModel || "");
  const [modelB, setModelB] = useState<string>(activeModel || "");
  const [promptA, setPromptA] = useState("方案 A：用更简洁、最少改动的方式实现当前目标");
  const [promptB, setPromptB] = useState("方案 B：注重可扩展性与边界健壮性来实现当前目标");
  const [runningFork, setRunningFork] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const [cpRes, expRes, modRes] = await Promise.all([
        getJson<{ checkpoints: TimelineCheckpoint[] }>(`/api/timeline/checkpoints?thread_id=${encodeURIComponent(active)}`),
        getJson<{ experiments: ForkExperiment[] }>(`/api/timeline/experiments?thread_id=${encodeURIComponent(active)}`),
        fetchModels().catch(() => ({ models: [] as string[] })),
      ]);
      const cps = cpRes.checkpoints || [];
      setCheckpoints(cps);
      setExperiments(expRes.experiments || []);
      const mods = (modRes.models || []).filter((m) => !m.toLowerCase().startsWith("comfyui/"));
      setModels(mods);
      if (!selectedCp && cps.length > 0) setSelectedCp(cps[0].id);
      if (!modelA && (activeModel || mods[0])) setModelA(activeModel || mods[0]);
      if (!modelB && (activeModel || mods[1] || mods[0])) setModelB(activeModel || mods[1] || mods[0]);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "双时间线服务暂未就绪（需启动 rust-core 后端）");
    } finally {
      setLoading(false);
    }
  }, [active, activeModel, modelA, modelB, selectedCp]);

  useEffect(() => {
    void load();
  }, [load]);

  const takeSnapshot = async () => {
    setBusyId("snap");
    try {
      const res = await postJson<{ checkpoint: TimelineCheckpoint }>("/api/timeline/checkpoint", {
        thread_id: active,
        label: `手动快照 ${new Date().toTimeString().slice(0, 5)}`,
      });
      if (res?.checkpoint) {
        setCheckpoints((prev) => [res.checkpoint, ...prev.filter((c) => c.id !== res.checkpoint.id)]);
        setSelectedCp(res.checkpoint.id);
        toast(`已保存双时间线快照（${res.checkpoint.file_count} 个文件）`);
      }
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "创建快照失败");
    } finally {
      setBusyId(null);
    }
  };

  const restoreCheckpoint = (cp: TimelineCheckpoint) => {
    askConfirm(
      `确定将「对话记录」和「本地工作区文件」同步回滚到「${cp.label}」（${cp.file_count} 个文件）吗？`,
      async () => {
        setBusyId(cp.id);
        try {
          const res = await postJson<{ restored_files: number }>("/api/timeline/restore", {
            checkpoint_id: cp.id,
          });
          toast(`✓ 已时间旅行回滚（还原 ${res.restored_files} 个文件与对话状态）`);
          await hydrate();
          await load();
        } catch (e: unknown) {
          toast(e instanceof Error ? e.message : "回滚失败");
        } finally {
          setBusyId(null);
        }
      },
    );
  };

  const launchFork = async () => {
    if (!promptA.trim() || !promptB.trim()) {
      toast("请填写方案 A 和方案 B 的提示词");
      return;
    }
    setRunningFork(true);
    setErr("");
    try {
      await postJson<{ experiment: ForkExperiment }>("/api/timeline/fork", {
        thread_id: active,
        checkpoint_id: selectedCp || undefined,
        branches: [
          { label: "方案 A", model: modelA || undefined, prompt: promptA.trim() },
          { label: "方案 B", model: modelB || undefined, prompt: promptB.trim() },
        ],
      });
      toast("✓ 双分支并发实验完成，可在下方对比 Diff 并一键采纳");
      await load();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "分叉实验运行失败");
    } finally {
      setRunningFork(false);
    }
  };

  const adoptBranch = (exp: ForkExperiment, b: ForkBranchResult) => {
    askConfirm(
      `采纳「${b.label}」？将把该分叉沙箱中的文件变更写入当前工作区，并生成新的双时间线快照。`,
      async () => {
        setBusyId(`${exp.id}:${b.branch_id}`);
        try {
          const res = await postJson<{ adopted_files: number }>("/api/timeline/adopt", {
            experiment_id: exp.id,
            branch_id: b.branch_id,
          });
          toast(`✓ 已采纳「${b.label}」（同步 ${res.adopted_files} 个工作区文件）`);
          await load();
        } catch (e: unknown) {
          toast(e instanceof Error ? e.message : "采纳失败");
        } finally {
          setBusyId(null);
        }
      },
    );
  };

  return (
    <div className="fork-lab-pane">
      <div className="codex-subbar">
        <GitFork size={13} />
        <span>双时间线 · 分叉对比实验室</span>
        <span style={{ marginLeft: "auto" }} />
        <button type="button" className="codex-mini-btn" onClick={() => void takeSnapshot()} disabled={busyId === "snap"} title="保存当前对话与工作区文件快照">
          {busyId === "snap" ? <Loader2 size={12} className="spin" /> : <Plus size={12} />} 打快照
        </button>
        <button type="button" className="codex-mini-btn" onClick={() => void load()} title="刷新">
          <RefreshCw size={12} className={loading ? "spin" : ""} />
        </button>
      </div>

      {err && <div className="dock-err">{err}</div>}

      <div className="fork-lab-body">
        {/* Section 1: Dual-Timeline Checkpoints */}
        <section className="fork-sec">
          <div className="fork-sec-head">
            <History size={12} />
            <span>双时间线快照（对话 + 本地文件联动）</span>
            <small>{checkpoints.length}</small>
          </div>
          {checkpoints.length === 0 ? (
            <div className="fork-empty-mini">
              暂无快照。点右上角「打快照」或发送一轮对话，引擎会自动记录对话与工作区双快照。
            </div>
          ) : (
            <div className="fork-cp-list">
              {checkpoints.slice(0, 8).map((cp) => {
                const isSel = selectedCp === cp.id;
                return (
                  <div key={cp.id} className={`fork-cp-row${isSel ? " selected" : ""}`}>
                    <button type="button" className="fork-cp-pick" onClick={() => setSelectedCp(cp.id)}>
                      <span className="fork-cp-title">{cp.label}</span>
                      <span className="fork-cp-meta">
                        <code>{cp.id}</code> · {cp.message_count} 消息 · {cp.file_count} 文件
                      </span>
                    </button>
                    <button
                      type="button"
                      className="codex-mini-btn"
                      disabled={busyId === cp.id}
                      onClick={() => restoreCheckpoint(cp)}
                      title="同步回滚对话与本地文件到此快照"
                    >
                      <RotateCcw size={11} /> 还原
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Section 2: Concurrent Dual-Branch Fork Launcher */}
        <section className="fork-sec">
          <div className="fork-sec-head">
            <GitFork size={12} />
            <span>双分支并发赛马（隔离沙箱 A/B 对比）</span>
            {selectedCp && <code>基于 {selectedCp}</code>}
          </div>
          <div className="fork-ab-form">
            <div className="fork-branch-box">
              <div className="fork-branch-top">
                <strong>方案 A</strong>
                {models.length > 0 && (
                  <select value={modelA} onChange={(e) => setModelA(e.target.value)} aria-label="方案 A 模型">
                    {models.map((m) => <option key={m} value={m}>{m}</option>)}
                  </select>
                )}
              </div>
              <textarea rows={2} value={promptA} onChange={(e) => setPromptA(e.target.value)} placeholder="输入方案 A 指令…" />
            </div>
            <div className="fork-branch-box">
              <div className="fork-branch-top">
                <strong>方案 B</strong>
                {models.length > 0 && (
                  <select value={modelB} onChange={(e) => setModelB(e.target.value)} aria-label="方案 B 模型">
                    {models.map((m) => <option key={m} value={m}>{m}</option>)}
                  </select>
                )}
              </div>
              <textarea rows={2} value={promptB} onChange={(e) => setPromptB(e.target.value)} placeholder="输入方案 B 指令…" />
            </div>
            <button
              type="button"
              className="codex-mini-btn primary fork-run-btn"
              disabled={runningFork}
              onClick={() => void launchFork()}
            >
              {runningFork ? <><Loader2 size={12} className="spin" /> Rust 并发执行中…</> : <><Play size={12} /> 并发分叉对比</>}
            </button>
          </div>
        </section>

        {/* Section 3: Side-by-Side Comparison Results */}
        {experiments.length > 0 && (
          <section className="fork-sec">
            <div className="fork-sec-head">
              <span>实验对比结果</span>
              <small>{experiments.length}</small>
            </div>
            {experiments.slice(0, 4).map((exp) => (
              <div key={exp.id} className="fork-exp-card">
                <div className="fork-exp-head">
                  <code>{exp.id}</code>
                  <span>基线 {exp.checkpoint_id}</span>
                  {exp.adopted_branch && <span className="fork-adopted-tag">✓ 已采纳 {exp.adopted_branch}</span>}
                </div>
                <div className="fork-exp-grid">
                  {exp.branches.map((b) => {
                    const adopted = exp.adopted_branch === b.branch_id;
                    return (
                      <div key={b.branch_id} className={`fork-res-col${adopted ? " adopted" : ""}`}>
                        <div className="fork-res-head">
                          <strong>{b.label}</strong>
                          <span className="fork-res-meta">
                            {(b.duration_ms / 1000).toFixed(1)}s · {b.total_tokens} tok
                          </span>
                        </div>
                        <div className="fork-res-diff-stat">
                          <span className="diff-add">+{b.total_additions}</span>
                          <span className="diff-del">-{b.total_deletions}</span>
                          <span>{b.diffs.length} 文件变更</span>
                        </div>
                        {b.error ? (
                          <div className="fork-res-err">{b.error}</div>
                        ) : (
                          <div className="fork-res-reply">{b.reply || "（无文本输出）"}</div>
                        )}
                        {b.diffs.length > 0 && (
                          <details className="fork-diff-details">
                            <summary>查看 {b.diffs.length} 个文件 Diff</summary>
                            {b.diffs.map((d) => (
                              <div key={d.path} className="fork-diff-file">
                                <div className="fork-diff-path">{d.status.toUpperCase()} {d.path}</div>
                                <pre className="codex-diff-code">
                                  {(d.diff || "").split("\n").map((ln, idx) => {
                                    let cls = "diff-ln";
                                    if (ln.startsWith("@@")) cls += " hunk";
                                    else if (ln.startsWith("+") && !ln.startsWith("+++")) cls += " add";
                                    else if (ln.startsWith("-") && !ln.startsWith("---")) cls += " del";
                                    else if (ln.startsWith("diff ") || ln.startsWith("index ") || ln.startsWith("---") || ln.startsWith("+++")) cls += " meta";
                                    return <div key={idx} className={cls}>{ln || " "}</div>;
                                  })}
                                </pre>
                              </div>
                            ))}
                          </details>
                        )}
                        <button
                          type="button"
                          className={`codex-mini-btn${adopted ? "" : " primary"}`}
                          disabled={adopted || busyId === `${exp.id}:${b.branch_id}` || !!b.error}
                          onClick={() => adoptBranch(exp, b)}
                        >
                          {adopted ? <><Check size={11} /> 已采纳</> : "采纳此方案到工作区"}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </section>
        )}
      </div>
    </div>
  );
}
