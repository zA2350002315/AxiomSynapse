import { useEffect, useRef, useState } from "react";
import { Skeleton } from "../ui";
import { fetchSettings, saveSettings } from "../../lib/api";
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
