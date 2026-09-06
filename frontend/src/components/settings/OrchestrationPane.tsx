import { useEffect, useState } from "react";
import { fetchOrchestrationAgents, fetchOrchestrationModes, runOrchestration } from "../../lib/api";
import { toast } from "../../store/ui";
import { Card, Empty, ErrorState, Skeleton } from "../ui";
import type { OrchestrationAgent, OrchestrationRunResponse } from "../../types";

/* ================= 多智能体编排 =================
   模式选择：sequential/parallel/debate/vote/hierarchical
   角色选择：预定义角色多选（researcher/coder/critic/writer/planner）
   任务输入：任务描述
   运行结果：最终答案 + 错误 + 步骤数 */

const MODE_LABELS: Record<string, { label: string; desc: string; icon: string }> = {
  sequential: { label: "顺序编排", desc: "A→B→C 顺序执行，每个 agent 的输出作为下一个的输入", icon: "→" },
  parallel: { label: "并行编排", desc: "A/B/C 并行执行，结果汇聚", icon: "⇉" },
  debate: { label: "辩论编排", desc: "A/B 辩论，裁判裁决", icon: "⚖" },
  vote: { label: "投票编排", desc: "A/B/C 投票，多数决", icon: "🗳" },
  hierarchical: { label: "层级编排", desc: "Manager→Worker 层级管理", icon: "🏢" },
};

export default function OrchestrationPane() {
  const [agents, setAgents] = useState<OrchestrationAgent[]>([]);
  const [modes, setModes] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // 选择状态
  const [selectedMode, setSelectedMode] = useState("sequential");
  const [selectedRoles, setSelectedRoles] = useState<string[]>(["researcher", "coder", "critic"]);
  const [task, setTask] = useState("");

  // 运行状态
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<OrchestrationRunResponse | null>(null);

  const loadData = () => {
    setLoading(true);
    setError(null);
    Promise.all([fetchOrchestrationAgents(), fetchOrchestrationModes()])
      .then(([a, m]) => {
        setAgents(a.agents || []);
        setModes(m.modes || []);
      })
      .catch((e) => setError(e?.message || "加载编排配置失败"))
      .finally(() => setLoading(false));
  };

  useEffect(loadData, []);

  const toggleRole = (role: string) => {
    setSelectedRoles((prev) =>
      prev.includes(role) ? prev.filter((r) => r !== role) : [...prev, role]
    );
  };

  const doRun = () => {
    const t = task.trim();
    if (!t) {
      toast("请输入任务描述");
      return;
    }
    if (selectedRoles.length === 0) {
      toast("请至少选择一个角色");
      return;
    }
    setRunning(true);
    setResult(null);
    runOrchestration(t, selectedMode, selectedRoles)
      .then((r) => {
        setResult(r);
        toast(`✓ 编排完成，共 ${r.step_count} 步`);
      })
      .catch((e) => {
        toast(`编排失败：${e?.message || e}`);
      })
      .finally(() => setRunning(false));
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={loadData} /></div>;

  return (
    <div className="set-pane">
      {/* 编排模式选择 */}
      <Card title="编排模式" desc="选择多智能体协作方式">
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 8 }}>
          {modes.map((mode) => {
            const info = MODE_LABELS[mode] || { label: mode, desc: "", icon: "❓" };
            const active = selectedMode === mode;
            return (
              <div
                key={mode}
                onClick={() => setSelectedMode(mode)}
                style={{
                  padding: 10,
                  borderRadius: 8,
                  border: active ? "2px solid var(--accent)" : "1px solid var(--border)",
                  backgroundColor: active ? "var(--accent-bg)" : "transparent",
                  cursor: "pointer",
                  transition: "all 0.15s",
                }}
              >
                <div style={{ fontSize: 16, marginBottom: 4 }}>{info.icon} {info.label}</div>
                <div style={{ fontSize: 11, opacity: 0.6, lineHeight: 1.4 }}>{info.desc}</div>
              </div>
            );
          })}
        </div>
      </Card>

      {/* 角色选择 */}
      <Card title="参与角色" desc={`已选 ${selectedRoles.length} 个角色`}>
        {agents.length === 0 ? (
          <Empty icon="🤖" text="没有可用的预定义角色" />
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(200px, 1fr))", gap: 8 }}>
            {agents.map((agent) => {
              const active = selectedRoles.includes(agent.name);
              return (
                <div
                  key={agent.name}
                  onClick={() => toggleRole(agent.name)}
                  style={{
                    padding: 10,
                    borderRadius: 8,
                    border: active ? "2px solid var(--accent)" : "1px solid var(--border)",
                    backgroundColor: active ? "var(--accent-bg)" : "transparent",
                    cursor: "pointer",
                    transition: "all 0.15s",
                  }}
                >
                  <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 4 }}>
                    {active ? "✓ " : ""}{agent.name}
                  </div>
                  <div style={{ fontSize: 11, opacity: 0.6, lineHeight: 1.4 }}>{agent.description}</div>
                </div>
              );
            })}
          </div>
        )}
      </Card>

      {/* 任务输入 */}
      <Card title="任务描述" desc="描述需要多智能体协作完成的任务">
        <textarea
          className="inp"
          rows={4}
          value={task}
          onChange={(e) => setTask(e.target.value)}
          placeholder="例如：分析 AxiomSynapse 项目的架构设计，并给出改进建议…"
        />
        <div style={{ marginTop: 12, display: "flex", gap: 8, alignItems: "center" }}>
          <button
            className="w-primary"
            onClick={doRun}
            disabled={running || !task.trim() || selectedRoles.length === 0}
          >
            {running ? "编排运行中…" : "▶ 运行编排"}
          </button>
          <span style={{ fontSize: 11, opacity: 0.5 }}>
            模式：{MODE_LABELS[selectedMode]?.label || selectedMode} | 角色：{selectedRoles.length} 个
          </span>
        </div>
      </Card>

      {/* 运行结果 */}
      {result && (
        <Card title="编排结果" desc={`模式：${result.mode} | 步骤：${result.step_count}`}>
          {result.errors && result.errors.length > 0 && (
            <div style={{
              padding: 10,
              borderRadius: 6,
              backgroundColor: "rgba(239, 68, 68, 0.1)",
              border: "1px solid rgba(239, 68, 68, 0.3)",
              marginBottom: 12,
            }}>
              <div style={{ fontWeight: 600, fontSize: 12, color: "#ef4444", marginBottom: 6 }}>
                ⚠ 错误（{result.errors.length}）
              </div>
              {result.errors.map((err, i) => (
                <div key={i} style={{ fontSize: 12, opacity: 0.8, marginBottom: 2 }}>• {err}</div>
              ))}
            </div>
          )}
          <div style={{
            padding: 12,
            borderRadius: 6,
            backgroundColor: "var(--bg-secondary)",
            border: "1px solid var(--border)",
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
            fontSize: 13,
            lineHeight: 1.6,
            maxHeight: 400,
            overflowY: "auto",
          }}>
            {result.final_answer || "（无最终答案）"}
          </div>
          <div style={{ marginTop: 10, fontSize: 11, opacity: 0.5 }}>
            参与角色：{result.roles?.join(", ") || "未知"}
          </div>
        </Card>
      )}
    </div>
  );
}
