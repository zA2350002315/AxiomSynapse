import { useMemo, useState } from "react";
import { useUsage, fmtTokens, estimateCost } from "../../store/usage";
import { fmtDuration } from "../../lib/format";
import { Chip, Segmented, Button } from "../ui";
import { askConfirm } from "../../store/ui";

/* ================= 用量监控面板 =================
   展示 token 用量、响应时间、按模型分组、成本估算。
   数据来源：usage store（doTurn 完成后自动记录，持久化 localStorage）。 */

type Range = "today" | "week" | "month";

export function UsagePane() {
  const [range, setRange] = useState<Range>("today");
  const usage = useUsage();

  const stats = useMemo(() => {
    if (range === "today") return usage.getToday();
    if (range === "week") return usage.getWeek();
    return usage.getMonth();
  }, [range, usage.records]);

  const modelBreakdown = useMemo(() => usage.getModelBreakdown(
    range === "today" ? 1 : range === "week" ? 7 : 30
  ), [range, usage.records]);

  const recent7 = useMemo(() => usage.getRecentDays(7), [usage.records]);

  const cost = useMemo(() => estimateCost(stats.promptTokens, stats.completionTokens), [stats]);

  const maxDaily = useMemo(() => Math.max(...recent7.map((d) => d.totalTokens), 1), [recent7]);

  const hasData = stats.turns > 0 || usage.records.length > 0;

  return (
    <div className="set-pane usage-pane">
      <div className="usage-header">
        <h3>用量监控</h3>
        <Segmented
          value={range}
          onChange={(v) => setRange(v as Range)}
          options={[
            { id: "today", label: "今日" },
            { id: "week", label: "本周" },
            { id: "month", label: "本月" },
          ]}
        />
      </div>

      {!hasData && (
        <div className="usage-empty">
          <div className="usage-empty-icon">📊</div>
          <p>还没有用量数据</p>
          <p className="usage-empty-hint">完成一轮对话后，token 用量和响应时间会自动记录在这里</p>
        </div>
      )}

      {hasData && (
        <>
          {/* 核心指标卡片 */}
          <div className="usage-cards">
            <div className="usage-card">
              <div className="usage-card-label">总 Token</div>
              <div className="usage-card-value">{fmtTokens(stats.totalTokens)}</div>
              <div className="usage-card-sub">
                输入 {fmtTokens(stats.promptTokens)} · 输出 {fmtTokens(stats.completionTokens)}
              </div>
            </div>
            <div className="usage-card">
              <div className="usage-card-label">对话轮次</div>
              <div className="usage-card-value">{stats.turns}</div>
              <div className="usage-card-sub">轮</div>
            </div>
            <div className="usage-card">
              <div className="usage-card-label">平均响应</div>
              <div className="usage-card-value">{fmtDuration(stats.avgDurationMs)}</div>
              <div className="usage-card-sub">P95 {fmtDuration(stats.p95DurationMs)}</div>
            </div>
            <div className="usage-card">
              <div className="usage-card-label">缓存命中</div>
              <div className="usage-card-value">
                {stats.promptTokens > 0 ? Math.round((stats.cacheHitTokens / stats.promptTokens) * 100) : 0}%
              </div>
              <div className="usage-card-sub">{fmtTokens(stats.cacheHitTokens)} tokens</div>
            </div>
            <div className="usage-card usage-card-cost">
              <div className="usage-card-label">估算成本</div>
              <div className="usage-card-value">${cost.toFixed(4)}</div>
              <div className="usage-card-sub">按通用均价估算</div>
            </div>
          </div>

          {/* 最近 7 天趋势 */}
          <div className="usage-section">
            <h4>最近 7 天趋势</h4>
            <div className="usage-chart">
              {recent7.map((d) => (
                <div key={d.date} className="usage-bar-col" title={`${d.date}: ${fmtTokens(d.totalTokens)} tokens, ${d.turns} 轮`}>
                  <div
                    className="usage-bar"
                    style={{ height: `${Math.max((d.totalTokens / maxDaily) * 100, 2)}%` }}
                  />
                  <div className="usage-bar-label">{d.date.slice(5)}</div>
                </div>
              ))}
              {recent7.length === 0 && (
                <div className="usage-chart-empty">暂无数据</div>
              )}
            </div>
          </div>

          {/* 按模型分组 */}
          {modelBreakdown.length > 0 && (
            <div className="usage-section">
              <h4>按模型分组</h4>
              <div className="usage-model-list">
                {modelBreakdown.map((m) => (
                  <div key={m.model} className="usage-model-item">
                    <div className="usage-model-info">
                      <span className="usage-model-name">{m.model}</span>
                      <span className="usage-model-turns">{m.turns} 轮</span>
                    </div>
                    <div className="usage-model-bar-wrap">
                      <div className="usage-model-bar" style={{ width: `${m.pct}%` }} />
                    </div>
                    <div className="usage-model-tokens">
                      {fmtTokens(m.totalTokens)}
                      <span className="usage-model-pct">({m.pct}%)</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 明细 */}
          <div className="usage-section">
            <h4>明细</h4>
            <div className="usage-detail-grid">
              <div className="usage-detail-item">
                <span className="usage-detail-label">输入 Token</span>
                <span className="usage-detail-value">{fmtTokens(stats.promptTokens)}</span>
              </div>
              <div className="usage-detail-item">
                <span className="usage-detail-label">输出 Token</span>
                <span className="usage-detail-value">{fmtTokens(stats.completionTokens)}</span>
              </div>
              <div className="usage-detail-item">
                <span className="usage-detail-label">缓存命中</span>
                <span className="usage-detail-value">{fmtTokens(stats.cacheHitTokens)}</span>
              </div>
              <div className="usage-detail-item">
                <span className="usage-detail-label">平均响应</span>
                <span className="usage-detail-value">{fmtDuration(stats.avgDurationMs)}</span>
              </div>
              <div className="usage-detail-item">
                <span className="usage-detail-label">P95 响应</span>
                <span className="usage-detail-value">{fmtDuration(stats.p95DurationMs)}</span>
              </div>
              <div className="usage-detail-item">
                <span className="usage-detail-label">总记录数</span>
                <span className="usage-detail-value">{usage.records.length}</span>
              </div>
            </div>
          </div>

          {/* 清空数据 */}
          <div className="usage-footer">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => askConfirm("确定清空所有用量记录？此操作不可恢复。", () => usage.clear())}
            >
              清空用量记录
            </Button>
            <Chip>数据存储在本地浏览器，不会上传</Chip>
          </div>
        </>
      )}
    </div>
  );
}
