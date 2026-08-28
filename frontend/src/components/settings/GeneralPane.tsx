import { useEffect, useState } from "react";
import { fetchSettings, saveSettings } from "../../lib/api";
import type { HitlMode, RuntimeSettings } from "../../types";
import { toast, useUi } from "../../store/ui";

/* ================= 通用设置（对齐 /api/settings：工作目录 / 审批模式 / 最大步数） ================= */
const HITL_OPTIONS: { value: HitlMode; label: string; desc: string }[] = [
  { value: "default", label: "默认权限", desc: "仅敏感工具（写文件/删除/执行/委派等）触发人工审批" },
  { value: "full", label: "完全控制", desc: "免审批直接执行（高风险操作用户自担）" },
  { value: "strict", label: "始终审批", desc: "所有工具调用都需人工确认" },
];

export default function GeneralPane() {
  const [data, setData] = useState<RuntimeSettings | null>(null);
  const [workdir, setWorkdir] = useState("");
  const [hitl, setHitl] = useState<HitlMode>("default");
  const [maxSteps, setMaxSteps] = useState(120);
  const [maxCtx, setMaxCtx] = useState(24000);
  const dirOpen = useUi((s) => s.dirPickerOpen);
  const openDir = useUi((s) => s.openDirPicker);

  const load = () => fetchSettings().then((d) => {
    setData(d);
    setWorkdir(d.workdir || "");
    setHitl(d.hitl_mode || "default");
    setMaxSteps(d.max_steps ?? 120);
    setMaxCtx(d.max_context_tokens ?? 24000);
  }).catch(() => setData({}));
  useEffect(() => { void load(); }, []);
  // 目录选择器保存后（dirPickerOpen 由 true→false）刷新当前值
  useEffect(() => { if (!dirOpen) void load(); }, [dirOpen]);

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const save = async (patch: Partial<RuntimeSettings>) => {
    const r = await saveSettings(patch).catch((e) => ({ error: String(e) }));
    if (r?.error) { toast("保存失败：" + r.error); return; }
    toast("已生效");
    load();
  };

  return (
    <div className="set-pane">
      <div className="set-head">⚙️ 通用设置</div>

      {/* 工作目录 */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">📂</span>
          <div className="g-info">
            <div className="g-name">工作目录</div>
            <div className="g-desc">code_exec / 沙箱 / 文件上传的落盘根目录（任意磁盘路径，跨调用持久）</div>
          </div>
        </div>
        <div className="set-row">
          <input className="inp" value={workdir} placeholder="如 D:/agent-workdir（空 = 项目 workspace/）"
            onChange={(e) => setWorkdir(e.target.value)} onBlur={() => save({ workdir })} />
          <button className="w-edit" onClick={openDir}>📂 浏览</button>
        </div>
      </div>

      {/* 审批模式 */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🛡️</span>
          <div className="g-info">
            <div className="g-name">审批模式（HITL）</div>
            <div className="g-desc">敏感工具执行前是否需要人工确认</div>
          </div>
        </div>
        <div className="set-row">
          <select className="inp" value={hitl} onChange={(e) => save({ hitl_mode: e.target.value as HitlMode })}>
            {HITL_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
        <div className="set-hint">{HITL_OPTIONS.find((o) => o.value === hitl)?.desc}</div>
      </div>

      {/* 最大步数 */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">🔁</span>
          <div className="g-info">
            <div className="g-name">最大执行步数</div>
            <div className="g-desc">单个任务图执行步数上限（超限自动收尾；复杂任务调大）</div>
          </div>
        </div>
        <div className="set-row">
          <input className="inp" type="number" min={5} max={2000} value={maxSteps}
            onChange={(e) => setMaxSteps(Number(e.target.value))}
            onBlur={() => { const v = Math.max(5, Math.min(2000, maxSteps || 120)); setMaxSteps(v); save({ max_steps: v }); }} />
        </div>
      </div>

      {/* 上下文预算 */}
      <div className="grp-card plain">
        <div className="g-head">
          <span className="g-ic">📐</span>
          <div className="g-info">
            <div className="g-name">上下文预算（token）</div>
            <div className="g-desc">LLM 调用前估算消息 token，超限自动把旧历史压缩成摘要；调小省成本、调大保细节</div>
          </div>
        </div>
        <div className="set-row">
          <input className="inp" type="number" min={2000} max={200000} step={1000} value={maxCtx}
            onChange={(e) => setMaxCtx(Number(e.target.value))}
            onBlur={() => { const v = Math.max(2000, Math.min(200000, maxCtx || 24000)); setMaxCtx(v); save({ max_context_tokens: v }); }} />
        </div>
      </div>

      <div className="set-hint">当前审批模式：{hitl} · 工作目录：{workdir || "（默认）"} · 上下文预算：{maxCtx}</div>
    </div>
  );
}
