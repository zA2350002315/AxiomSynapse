import { useEffect, useState } from "react";
import { fetchEvalDatasets, fetchEvalReports, runEval } from "../../lib/api";
import { toast } from "../../store/ui";
import { Card, Chip, Empty, ErrorState, Skeleton } from "../ui";
import type { EvalDataset, EvalReport, EvalReportFile, EvalRunRequest } from "../../types";

/* ================= 评估框架 =================
   运行评估（参数折叠） + 结果展示 + 数据集 + 历史报告 */

function formatPct(v: number): string {
  return `${(v * 100).toFixed(1)}%`;
}

function MetricCard({ label, value, color }: { label: string; value: string | number; color?: string }) {
  return (
    <div style={{ padding: 10, borderRadius: 8, backgroundColor: "var(--bg-secondary)", textAlign: "center" }}>
      <div style={{ fontSize: 18, fontWeight: 700, color: color || "inherit" }}>{value}</div>
      <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>{label}</div>
    </div>
  );
}

export default function EvalPane() {
  const [datasets, setDatasets] = useState<EvalDataset[]>([]);
  const [reports, setReports] = useState<EvalReportFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<EvalReport | null>(null);
  const [reportName, setReportName] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [showAdvanced, setShowAdvanced] = useState(false);

  // 评估参数
  const [datasetName, setDatasetName] = useState("");
  const [scorerType, setScorerType] = useState("rule");
  const [agentType, setAgentType] = useState("real");
  const [maxSamples, setMaxSamples] = useState("");
  const [maxConcurrent, setMaxConcurrent] = useState("4");

  const load = () => {
    setLoading(true);
    setError(null);
    Promise.all([fetchEvalDatasets(), fetchEvalReports()])
      .then(([d, r]) => {
        setDatasets(d.datasets || []);
        setReports(r.reports || []);
      })
      .catch((e) => setError((e as Error)?.message || "加载失败"))
      .finally(() => setLoading(false));
  };

  useEffect(load, []);

  const doRun = () => {
    setRunning(true);
    setResult(null);
    setReportName(null);
    const params: EvalRunRequest = {
      scorer_type: scorerType,
      agent_type: agentType,
      max_concurrent: parseInt(maxConcurrent) || 4,
    };
    if (datasetName) params.dataset_name = datasetName;
    if (maxSamples) {
      const n = parseInt(maxSamples);
      if (n > 0) params.max_samples = n;
    }
    runEval(params)
      .then((r) => {
        if (r.ok && r.report) {
          setResult(r.report);
          setReportName(r.report_name || null);
          toast(`✓ 评估完成：准确率 ${formatPct(r.report.metrics?.accuracy || 0)}`);
          load();
        } else {
          toast("评估失败：返回数据异常");
        }
      })
      .catch((e) => toast(`评估失败：${(e as Error)?.message || e}`))
      .finally(() => setRunning(false));
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={load} /></div>;

  const m = result?.metrics;

  return (
    <div className="set-pane">
      {/* 运行评估 */}
      <Card
        title="运行评估"
        desc="测试 Agent 在数据集上的表现"
        actions={
          <button className="w-edit" style={{ fontSize: 12 }} onClick={() => setShowAdvanced(!showAdvanced)}>
            {showAdvanced ? "收起参数" : "⚙ 参数"}
          </button>
        }
      >
        <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: showAdvanced ? 12 : 0 }}>
          <select className="inp" value={datasetName} onChange={(e) => setDatasetName(e.target.value)} style={{ flex: 1, maxWidth: 300 }}>
            <option value="">示例数据集（默认）</option>
            {datasets.map((d) => (
              <option key={d.name} value={d.name}>{d.name}（{d.size} 样本）</option>
            ))}
          </select>
          <button className="c-ok" onClick={doRun} disabled={running}>
            {running ? "运行中…" : "▶ 运行评估"}
          </button>
          {agentType === "echo" && <Chip tone="warn">回显演示</Chip>}
        </div>

        {showAdvanced && (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 10, padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>评分器</label>
              <select className="inp" value={scorerType} onChange={(e) => setScorerType(e.target.value)}>
                <option value="rule">规则匹配</option>
                <option value="llm">LLM 评分</option>
                <option value="human">人工评分</option>
              </select>
            </div>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>Agent</label>
              <select className="inp" value={agentType} onChange={(e) => setAgentType(e.target.value)}>
                <option value="real">真实 Agent</option>
                <option value="echo">回显演示</option>
              </select>
            </div>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>最大并发</label>
              <input className="inp" type="number" min={1} max={50} value={maxConcurrent} onChange={(e) => setMaxConcurrent(e.target.value)} />
            </div>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>样本数（可选）</label>
              <input className="inp" type="number" min={1} value={maxSamples} onChange={(e) => setMaxSamples(e.target.value)} placeholder="全部" />
            </div>
          </div>
        )}
      </Card>

      {/* 评估结果 */}
      {result && m && (
        <Card title="评估结果" desc={`${result.dataset_name} · ${result.completed_samples}/${result.total_samples} 样本 · ${result.duration?.toFixed(1)}s${reportName ? ` · ${reportName}` : ""}`}>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8, marginBottom: 12 }}>
            <MetricCard label="准确率" value={formatPct(m.accuracy || 0)} color={m.accuracy >= 0.8 ? "#22c55e" : m.accuracy >= 0.5 ? "#eab308" : "#ef4444"} />
            <MetricCard label="工具成功率" value={formatPct(m.tool_call_success_rate || 0)} />
            <MetricCard label="错误率" value={formatPct(m.error_rate || 0)} color={m.error_rate > 0.2 ? "#ef4444" : undefined} />
            <MetricCard label="平均步数" value={m.avg_steps?.toFixed(1) || "-"} />
            <MetricCard label="平均延迟" value={`${m.avg_latency?.toFixed(2) || "-"}s`} />
            <MetricCard label="平均 Token" value={m.avg_tokens?.toFixed(0) || "-"} />
            <MetricCard label="平均成本" value={`$${m.avg_cost?.toFixed(4) || "-"}`} />
            <MetricCard label="完成/总数" value={`${result.completed_samples}/${result.total_samples}`} />
          </div>

          {/* 样本详情 */}
          <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8, opacity: 0.8 }}>样本详情（{result.results?.length || 0}）</div>
          <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 400, overflowY: "auto" }}>
            {result.results?.map((item, i) => (
              <div key={i} style={{ border: "1px solid var(--border)", borderRadius: 6, overflow: "hidden" }}>
                <div
                  style={{ padding: "8px 12px", cursor: "pointer", display: "flex", justifyContent: "space-between", alignItems: "center", backgroundColor: "var(--bg-secondary)" }}
                  onClick={() => setExpanded(expanded === i ? null : i)}
                >
                  <span style={{ fontSize: 12, fontWeight: 600 }}>
                    #{i + 1} {item.input?.slice(0, 50)}{item.input?.length > 50 ? "…" : ""}
                  </span>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    {item.error && <Chip tone="danger">错误</Chip>}
                    {item.score?.score !== undefined && (
                      <Chip tone={item.score.score >= 0.8 ? "ok" : item.score.score >= 0.5 ? "warn" : "danger"}>
                        {formatPct(item.score.score)}
                      </Chip>
                    )}
                    <span style={{ fontSize: 10, opacity: 0.5 }}>{expanded === i ? "▲" : "▼"}</span>
                  </div>
                </div>
                {expanded === i && (
                  <div style={{ padding: 12, fontSize: 12, lineHeight: 1.6 }}>
                    <div style={{ marginBottom: 8 }}><strong>输入：</strong>{item.input}</div>
                    <div style={{ marginBottom: 8 }}><strong>输出：</strong>{item.output}</div>
                    {item.expected_output && <div style={{ marginBottom: 8 }}><strong>期望：</strong>{item.expected_output}</div>}
                    {item.error && <div style={{ marginBottom: 8, color: "#ef4444" }}><strong>错误：</strong>{item.error}</div>}
                    <div style={{ display: "flex", gap: 16, opacity: 0.7, fontSize: 11 }}>
                      <span>延迟：{item.latency?.toFixed(2)}s</span>
                      <span>步数：{item.steps}</span>
                      <span>Token：{item.tokens}</span>
                      <span>成本：${item.cost?.toFixed(4)}</span>
                      <span>工具：{item.tools_used?.length || 0}</span>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      {/* 数据集 + 报告 */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        <Card title="评估数据集" desc={`共 ${datasets.length} 个`}>
          {datasets.length === 0 ? (
            <Empty icon="📊" text="还没有评估数据集" action={<button className="c-ok" style={{ fontSize: 12, marginTop: 8 }} onClick={doRun} disabled={running}>立即运行示例评估</button>} />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {datasets.map((d) => (
                <div key={d.name} style={{ padding: "8px 12px", borderRadius: 6, backgroundColor: "var(--bg-secondary)", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 500 }}>📄 {d.name}</span>
                  <Chip tone="muted">{d.size} 样本</Chip>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title="历史报告" desc={`共 ${reports.length} 份`}>
          {reports.length === 0 ? (
            <Empty icon="📋" text="运行评估后报告会自动保存到这里" />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 300, overflowY: "auto" }}>
              {reports.map((r) => (
                <div key={r.name} style={{ padding: "8px 12px", borderRadius: 6, backgroundColor: "var(--bg-secondary)", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: 13, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>📊 {r.name}</span>
                  <span style={{ fontSize: 11, opacity: 0.5, flexShrink: 0 }}>{(r.size / 1024).toFixed(1)} KB</span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
