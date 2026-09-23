import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Skeleton, Button, Chip, Empty, ErrorState, Segmented } from "../ui";
import { fetchSettings, saveSettings, fetchSnapshots, restoreSnapshot, fetchServiceKeys, saveServiceKey, type FileSnapshot, type ServiceKeyDef } from "../../lib/api";
import { useUsage, fmtTokens, estimateCost } from "../../store/usage";
import { fmtDuration } from "../../lib/format";
import type { HitlMode, RuntimeSettings } from "../../types";
import { toast, useUi, askConfirm } from "../../store/ui";
import { Download, Upload } from "../../lib/icons";

const HITL_OPTIONS: { value: HitlMode; label: string; desc: string }[] = [
  { value: "default", label: "默认权限", desc: "仅敏感工具（写文件/删除/执行/委派等）触发人工审批" },
  { value: "full", label: "完全控制", desc: "免审批直接执行（高风险操作用户自担）" },
  { value: "strict", label: "始终审批", desc: "所有工具调用都需人工确认" },
];

const DEBOUNCE_MS = 500;

export default function GeneralPane() {
  const [data, setData] = useState<RuntimeSettings | null>(null);
  const [workdir, setWorkdir] = useState("");
  const [hitl, setHitl] = useState<HitlMode>("default");
  const [maxSteps, setMaxSteps] = useState(120);
  const [maxCtx, setMaxCtx] = useState(24000);
  const [lockTier, setLockTier] = useState<"weak" | "medium" | "strict">("medium");
  const [saving, setSaving] = useState(false);
  const dirOpen = useUi((s) => s.dirPickerOpen);
  const openDir = useUi((s) => s.openDirPicker);
  const timers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  // ===== 文件快照 =====
  const [snaps, setSnaps] = useState<FileSnapshot[]>([]);
  const [snapsLoading, setSnapsLoading] = useState(true);
  const [snapsError, setSnapsError] = useState<string | null>(null);
  const [busySnapId, setBusySnapId] = useState<string | null>(null);
  const loadSnaps = useCallback(() => {
    setSnapsLoading(true); setSnapsError(null);
    fetchSnapshots().then((d) => setSnaps(d || [])).catch((e) => setSnapsError((e as Error)?.message || "加载失败")).finally(() => setSnapsLoading(false));
  }, []);
  useEffect(loadSnaps, [loadSnaps]);
  const restoreSnap = (s: FileSnapshot) => {
    setBusySnapId(s.id);
    restoreSnapshot(s.id).then((r) => { toast(`已还原：${r.target}`); loadSnaps(); }).catch((e) => toast(`还原失败：${(e as Error)?.message || e}`)).finally(() => setBusySnapId(null));
  };
  const fmtSnapTime = (iso: string) => { const d = new Date(iso); return isNaN(d.getTime()) ? iso : d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }); };
  const SNAP_KIND: Record<string, string> = { file: "文件", dir: "目录", missing: "新建" };

  // ===== 用量统计 =====
  const [usageRange, setUsageRange] = useState<"today" | "week" | "month">("today");
  const usage = useUsage();
  const usageStats = useMemo(() => {
    if (usageRange === "today") return usage.getToday();
    if (usageRange === "week") return usage.getWeek();
    return usage.getMonth();
  }, [usageRange, usage.records]);
  const usageCost = useMemo(() => estimateCost(usageStats.promptTokens, usageStats.completionTokens), [usageStats]);
  const usageHasData = usageStats.turns > 0 || usage.records.length > 0;

  // ===== 第三方服务 key =====
  const [svcKeys, setSvcKeys] = useState<ServiceKeyDef[]>([]);
  const [svcKeyVals, setSvcKeyVals] = useState<Record<string, string>>({});
  const [svcSaving, setSvcSaving] = useState<string | null>(null);
  const loadSvcKeys = useCallback(() => {
    fetchServiceKeys().then((list) => {
      setSvcKeys(list || []);
      const vals: Record<string, string> = {};
      (list || []).forEach((s) => { vals[s.id] = ""; });
      setSvcKeyVals(vals);
    }).catch(() => {});
  }, []);
  useEffect(loadSvcKeys, [loadSvcKeys]);
  const saveSvcKey = async (id: string) => {
    const val = svcKeyVals[id] || "";
    setSvcSaving(id);
    try {
      await saveServiceKey(id, val);
      toast(val ? "已保存" : "已清除");
      loadSvcKeys();
    } catch (e) {
      toast("保存失败：" + String(e));
    } finally {
      setSvcSaving(null);
    }
  };

  const load = () => fetchSettings().then((d) => {
    setData(d);
    setWorkdir(d.workdir || "");
    setHitl(d.hitl_mode || "default");
    setMaxSteps(d.max_steps ?? 120);
    setMaxCtx(d.max_context_tokens ?? 24000);
    setLockTier((d.tool_lock_tier as "weak" | "medium" | "strict") || "medium");
  }).catch(() => setData({}));
  useEffect(() => { void load(); }, []);
  useEffect(() => { if (!dirOpen) void load(); }, [dirOpen]);
  useEffect(() => () => {
    Object.values(timers.current).forEach(clearTimeout);
  }, []);

  const CONFIG_KEYS = ["synapse_console_v2", "synapse_usage_v1", "synapse_theme"];

  const onExport = () => {
    const data: Record<string, string> = {};
    for (const k of CONFIG_KEYS) {
      const v = localStorage.getItem(k);
      if (v) data[k] = v;
    }
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `synapse-config-${new Date().toISOString().slice(0, 10)}.json`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    toast("配置已导出");
  };

  const onImport = () => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "application/json,.json";
    input.onchange = () => {
      const file = input.files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const data = JSON.parse(String(reader.result));
          let count = 0;
          for (const k of CONFIG_KEYS) {
            if (data[k] && typeof data[k] === "string") {
              localStorage.setItem(k, data[k]);
              count++;
            }
          }
          if (count === 0) { toast("文件中没有可导入的配置"); return; }
          askConfirm(`已读取 ${count} 项配置，导入后将覆盖当前配置并刷新页面，确定继续？`, () => {
            location.reload();
          });
        } catch {
          toast("文件解析失败，请确认是有效的 JSON 配置文件");
        }
      };
      reader.readAsText(file);
    };
    input.click();
  };

  const debouncedSave = (key: string, patch: Partial<RuntimeSettings>) => {
    if (timers.current[key]) clearTimeout(timers.current[key]);
    timers.current[key] = setTimeout(async () => {
      setSaving(true);
      try {
        const r = await saveSettings(patch).catch((e) => ({ error: String(e) }));
        if (r?.error) { toast("保存失败：" + r.error); return; }
        toast("已生效");
        void load();
      } finally {
        setSaving(false);
      }
    }, DEBOUNCE_MS);
  };

  const saveHitl = async (mode: HitlMode) => {
    setHitl(mode);
    const r = await saveSettings({ hitl_mode: mode }).catch((e) => ({ error: String(e) }));
    if (r?.error) { toast("保存失败：" + r.error); return; }
    toast("已生效");
    void load();
  };

  if (!data) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;

  return (
    <div className="set-pane">
      <div className="set-head">
        <span>通用设置</span>
        {saving && <span className="foot-hint" style={{ fontSize: 11 }}>保存中…</span>}
      </div>

      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">📂</span>
          <div className="g-info">
            <div className="g-name">工作目录</div>
            <div className="g-desc">code_exec / 沙箱 / 文件上传的落盘根目录（任意磁盘路径，跨调用持久）</div>
          </div>
        </div>
        <div className="set-row">
          <input
            className="inp"
            value={workdir}
            placeholder="如 D:/agent-workdir（空 = 项目 workspace/）"
            onChange={(e) => {
              const v = e.target.value;
              setWorkdir(v);
              debouncedSave("workdir", { workdir: v });
            }}
          />
          <button className="w-edit" onClick={openDir}>浏览</button>
        </div>
      </div>

      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🛡️</span>
          <div className="g-info">
            <div className="g-name">审批模式（HITL）</div>
            <div className="g-desc">敏感工具执行前是否需要人工确认</div>
          </div>
        </div>
        <div className="set-row">
          <select className="inp" value={hitl} onChange={(e) => void saveHitl(e.target.value as HitlMode)}>
            {HITL_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
  
      {/* ===== 文件快照 ===== */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">💾</span>
          <div className="g-info">
            <div className="g-name">文件快照（{snaps.length}）</div>
            <div className="g-desc">写操作执行前自动备份磁盘文件，可一键还原到改动前</div>
          </div>
          <Button variant="ghost" size="sm" onClick={loadSnaps}>↻ 刷新</Button>
        </div>
        {snapsLoading ? <div style={{ padding: 12 }}><Skeleton variant="list" rows={3} /></div> :
         snapsError ? <ErrorState message={snapsError} onRetry={loadSnaps} /> :
         snaps.length === 0 ? <Empty icon="📄" text="还没有文件快照，智能体修改文件后会自动记录到这里" /> :
         <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 240, overflowY: "auto" }}>
           {snaps.map((s) => (
             <div key={s.id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 10px", border: "1px solid var(--border, #e5e7eb)", borderRadius: 8 }}>
               <Chip tone="muted">{SNAP_KIND[s.kind] || s.kind}</Chip>
               <div style={{ flex: 1, minWidth: 0 }}>
                 <div style={{ fontSize: 12, fontFamily: "monospace", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s.target}</div>
                 <div style={{ fontSize: 10, opacity: 0.55, marginTop: 2 }}>{fmtSnapTime(s.ts)} · {s.operation}</div>
               </div>
               <Button variant="primary" size="sm" disabled={busySnapId === s.id} onClick={() => restoreSnap(s)}>{busySnapId === s.id ? "还原中…" : "还原"}</Button>
             </div>
           ))}
         </div>}
      </div>

      {/* ===== 用量统计 ===== */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">📊</span>
          <div className="g-info">
            <div className="g-name">用量统计</div>
            <div className="g-desc">Token 用量、响应时间、成本估算（数据存储在本地浏览器）</div>
          </div>
          <Segmented value={usageRange} onChange={(v) => setUsageRange(v as "today" | "week" | "month")} options={[{ id: "today", label: "今日" }, { id: "week", label: "本周" }, { id: "month", label: "本月" }]} />
        </div>
        {!usageHasData ? (
          <div style={{ padding: 16, textAlign: "center", fontSize: 12, opacity: 0.6 }}>还没有用量数据，完成一轮对话后自动记录</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))", gap: 8 }}>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>{fmtTokens(usageStats.totalTokens)}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>总 Token</div>
            </div>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>{usageStats.turns}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>对话轮次</div>
            </div>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>{fmtDuration(usageStats.avgDurationMs)}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>平均响应</div>
            </div>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>${usageCost.toFixed(4)}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>估算成本</div>
            </div>
          </div>
        )}
      </div>

      {/* ===== 第三方服务 ===== */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🔑</span>
          <div className="g-info">
            <div className="g-name">第三方服务</div>
            <div className="g-desc">联网搜索等外部服务的 API Key（加密存储，优先于环境变量）</div>
          </div>
        </div>
        {svcKeys.length === 0 ? (
          <div style={{ padding: 16, textAlign: "center", fontSize: 12, opacity: 0.6 }}>加载中…</div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {svcKeys.map((s) => (
              <div key={s.id} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 2 }}>{s.label}</div>
                  <div style={{ fontSize: 11, opacity: 0.6 }}>{s.desc}{s.env_key ? ` · 环境变量回退: ${s.env_key}` : ""}</div>
                </div>
                <input
                  className="inp"
                  type="password"
                  placeholder={s.configured ? "已配置（留空清除）" : "输入 API Key"}
                  value={svcKeyVals[s.id] || ""}
                  onChange={(e) => setSvcKeyVals((v) => ({ ...v, [s.id]: e.target.value }))}
                  style={{ width: 220, fontSize: 12 }}
                  onKeyDown={(e) => { if (e.key === "Enter") saveSvcKey(s.id); }}
                />
                <Button variant="primary" size="sm" disabled={svcSaving === s.id} onClick={() => saveSvcKey(s.id)}>
                  {svcSaving === s.id ? "保存中…" : s.configured ? "更新" : "保存"}
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="set-hint">{HITL_OPTIONS.find((o) => o.value === hitl)?.desc}</div>
      </div>

      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🔁</span>
          <div className="g-info">
            <div className="g-name">最大执行步数</div>
            <div className="g-desc">单个任务图执行步数上限（超限自动收尾；复杂任务调大）</div>
          </div>
        </div>
        <div className="set-row">
          <input
            className="inp"
            type="number"
            min={5}
            max={2000}
            value={maxSteps}
            onChange={(e) => {
              const raw = Number(e.target.value);
              setMaxSteps(raw);
              debouncedSave("max_steps", { max_steps: Math.max(5, Math.min(2000, raw || 120)) });
            }}
          />
        </div>
      </div>

      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">📐</span>
          <div className="g-info">
            <div className="g-name">上下文预算（token）</div>
            <div className="g-desc">LLM 调用前估算消息 token，超限自动把旧历史压缩成摘要；调小省成本、调大保细节</div>
          </div>
        </div>
        <div className="set-row">
          <input
            className="inp"
            type="number"
            min={2000}
            max={200000}
            step={1000}
            value={maxCtx}
            onChange={(e) => {
              const raw = Number(e.target.value);
              setMaxCtx(raw);
              debouncedSave("max_ctx", { max_context_tokens: Math.max(2000, Math.min(200000, raw || 24000)) });
            }}
          />
        </div>
      </div>

      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🔒</span>
          <div className="g-info">
            <div className="g-name">工具保护</div>
            <div className="g-desc">工具反复出错或原地打转时自动暂停，避免白烧资源。模型反应慢选宽松，反应快可选严格</div>
          </div>
        </div>
        <div className="set-row" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {(["weak", "medium", "strict"] as const).map((tier) => {
            const labels: Record<string, string> = { weak: "宽松", medium: "推荐", strict: "严格" };
            const descs: Record<string, string> = {
              weak: "容错更高",
              medium: "推荐设置",
              strict: "快速止损",
            };
            const desc = descs[tier];
            return (
              <button
                key={tier}
                className={"btn " + (lockTier === tier ? "primary" : "")}
                style={{ flex: 1, minWidth: 100, padding: "8px 12px", display: "flex", flexDirection: "column", gap: 2, alignItems: "center" }}
                onClick={() => {
                  setLockTier(tier);
                  void saveSettings({ tool_lock_tier: tier });
                  toast(`已切换为${labels[tier]}模式`);
                }}
              >
                <span style={{ fontWeight: 600 }}>{labels[tier]}</span>
                <span style={{ fontSize: 10, opacity: 0.7 }}>{desc}</span>
              </button>
            );
          })}
        </div>
      </div>

      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">💾</span>
          <div className="g-info">
            <div className="g-name">配置管理</div>
            <div className="g-desc">导出/导入前端配置（会话历史、用量记录、主题偏好），后端模型与连接配置需单独备份</div>
          </div>
        </div>
        <div className="set-row" style={{ display: "flex", gap: 10 }}>
          <button className="btn primary" onClick={onExport} style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <Download size={14} /> 导出配置
          </button>
          <button className="btn" onClick={onImport} style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <Upload size={14} /> 导入配置
          </button>
        </div>
      </div>


      {/* ===== 文件快照 ===== */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">💾</span>
          <div className="g-info">
            <div className="g-name">文件快照（{snaps.length}）</div>
            <div className="g-desc">写操作执行前自动备份磁盘文件，可一键还原到改动前</div>
          </div>
          <Button variant="ghost" size="sm" onClick={loadSnaps}>↻ 刷新</Button>
        </div>
        {snapsLoading ? <div style={{ padding: 12 }}><Skeleton variant="list" rows={3} /></div> :
         snapsError ? <ErrorState message={snapsError} onRetry={loadSnaps} /> :
         snaps.length === 0 ? <Empty icon="📄" text="还没有文件快照，智能体修改文件后会自动记录到这里" /> :
         <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 240, overflowY: "auto" }}>
           {snaps.map((s) => (
             <div key={s.id} style={{ display: "flex", alignItems: "center", gap: 10, padding: "6px 10px", border: "1px solid var(--border, #e5e7eb)", borderRadius: 8 }}>
               <Chip tone="muted">{SNAP_KIND[s.kind] || s.kind}</Chip>
               <div style={{ flex: 1, minWidth: 0 }}>
                 <div style={{ fontSize: 12, fontFamily: "monospace", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s.target}</div>
                 <div style={{ fontSize: 10, opacity: 0.55, marginTop: 2 }}>{fmtSnapTime(s.ts)} · {s.operation}</div>
               </div>
               <Button variant="primary" size="sm" disabled={busySnapId === s.id} onClick={() => restoreSnap(s)}>{busySnapId === s.id ? "还原中…" : "还原"}</Button>
             </div>
           ))}
         </div>}
      </div>

      {/* ===== 用量统计 ===== */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">📊</span>
          <div className="g-info">
            <div className="g-name">用量统计</div>
            <div className="g-desc">Token 用量、响应时间、成本估算（数据存储在本地浏览器）</div>
          </div>
          <Segmented value={usageRange} onChange={(v) => setUsageRange(v as "today" | "week" | "month")} options={[{ id: "today", label: "今日" }, { id: "week", label: "本周" }, { id: "month", label: "本月" }]} />
        </div>
        {!usageHasData ? (
          <div style={{ padding: 16, textAlign: "center", fontSize: 12, opacity: 0.6 }}>还没有用量数据，完成一轮对话后自动记录</div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))", gap: 8 }}>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>{fmtTokens(usageStats.totalTokens)}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>总 Token</div>
            </div>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>{usageStats.turns}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>对话轮次</div>
            </div>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>{fmtDuration(usageStats.avgDurationMs)}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>平均响应</div>
            </div>
            <div style={{ padding: 10, borderRadius: 8, background: "var(--bg-secondary, #f9fafb)", textAlign: "center" }}>
              <div style={{ fontSize: 18, fontWeight: 700 }}>${usageCost.toFixed(4)}</div>
              <div style={{ fontSize: 10, opacity: 0.6, marginTop: 2 }}>估算成本</div>
            </div>
          </div>
        )}
      </div>

      {/* ===== 第三方服务 ===== */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🔑</span>
          <div className="g-info">
            <div className="g-name">第三方服务</div>
            <div className="g-desc">联网搜索等外部服务的 API Key（加密存储，优先于环境变量）</div>
          </div>
        </div>
        {svcKeys.length === 0 ? (
          <div style={{ padding: 16, textAlign: "center", fontSize: 12, opacity: 0.6 }}>加载中…</div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {svcKeys.map((s) => (
              <div key={s.id} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 2 }}>{s.label}</div>
                  <div style={{ fontSize: 11, opacity: 0.6 }}>{s.desc}{s.env_key ? ` · 环境变量回退: ${s.env_key}` : ""}</div>
                </div>
                <input
                  className="inp"
                  type="password"
                  placeholder={s.configured ? "已配置（留空清除）" : "输入 API Key"}
                  value={svcKeyVals[s.id] || ""}
                  onChange={(e) => setSvcKeyVals((v) => ({ ...v, [s.id]: e.target.value }))}
                  style={{ width: 220, fontSize: 12 }}
                  onKeyDown={(e) => { if (e.key === "Enter") saveSvcKey(s.id); }}
                />
                <Button variant="primary" size="sm" disabled={svcSaving === s.id} onClick={() => saveSvcKey(s.id)}>
                  {svcSaving === s.id ? "保存中…" : s.configured ? "更新" : "保存"}
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="set-hint">
        当前：{hitl === "default" ? "默认权限" : hitl === "full" ? "完全控制" : "始终审批"}
        {" · "}工作目录：{workdir || "（默认）"}
        {" · "}最大步数：{maxSteps}
        {" · "}上下文预算：{maxCtx} tok
        {" · "}工具保护：{lockTier === "weak" ? "宽松" : lockTier === "strict" ? "严格" : "推荐"}
        {" · "}v{__APP_VERSION__}（{new Date(__APP_BUILD_AT__).toLocaleDateString()} 构建）
      </div>
    </div>
  );
}
