import { useCallback, useEffect, useState } from "react";
import { Skeleton, EmptyGuide, ErrorState } from "../ui";
import {
  createAutomation,
  deleteAutomation,
  fetchAutomations,
  runAutomationNow,
  toggleAutomation,
} from "../../lib/api";
import type { Automation } from "../../types";
import { toast, useUi } from "../../store/ui";

/* ================= 定时任务（automation） =================
   列表（排程/启用/上次结果）+ 新建/编辑表单（排程选择器，不再手填文本）
   + 立即执行 / 启停 / 删除。15s 轻量轮询：立即执行后状态回填无需手动刷新。
   编辑实现：后端不支持 update，用 delete + create（同名）模拟，name 锁定不可改。 */

type Freq = "every_m" | "every_h" | "daily";

/** 排程字符串 → 选择器状态 */
function parseSchedule(spec: string): { freq: Freq; value: string } {
  const s = (spec || "").toLowerCase().trim();
  const mEvery = s.match(/^every:(\d+)([mh])$/);
  if (mEvery) return { freq: mEvery[2] === "h" ? "every_h" : "every_m", value: mEvery[1] };
  const mDaily = s.match(/^daily:(\d{2}):(\d{2})$/);
  if (mDaily) return { freq: "daily", value: `${mDaily[1]}:${mDaily[2]}` };
  return { freq: "daily", value: "09:30" };
}

/** 选择器状态 → 排程字符串 */
function buildSchedule(freq: Freq, value: string): string {
  if (freq === "daily") return `daily:${value || "09:30"}`;
  const n = parseInt(value, 10);
  const num = isNaN(n) || n < 1 ? 1 : n;
  return `every:${num}${freq === "every_h" ? "h" : "m"}`;
}

function fmt(ts?: number | null): string {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function statusTag(a: Automation): { text: string; cls: string } {
  if (!a.enabled) return { text: "已停用", cls: "m-tag" };
  const st = a.last_status || "未运行";
  if (st === "running") return { text: "执行中", cls: "m-tag warn" };
  if (st === "ok") return { text: "上次成功", cls: "m-tag ok" };
  if (st === "error") return { text: "上次失败", cls: "m-tag danger" };
  return { text: "待运行", cls: "m-tag" };
}

/** 排程中文描述 */
function scheduleLabel(spec: string): string {
  const { freq, value } = parseSchedule(spec);
  if (freq === "daily") return `每天 ${value}`;
  if (freq === "every_h") return `每 ${value} 小时`;
  return `每 ${value} 分钟`;
}

/* ---------- 新建/编辑表单（抽出来共用） ---------- */
function AutomationForm({
  editing,
  onSubmit,
  onCancel,
  submitting,
}: {
  editing: Automation | null;
  onSubmit: (name: string, prompt: string, schedule: string) => void;
  onCancel: () => void;
  submitting: boolean;
}) {
  const [name, setName] = useState(editing?.name || "");
  const [prompt, setPrompt] = useState(editing?.prompt || "");
  const init = editing ? parseSchedule(editing.schedule) : { freq: "daily" as Freq, value: "09:30" };
  const [freq, setFreq] = useState<Freq>(init.freq);
  const [interval, setIntervalNum] = useState(init.freq === "daily" ? "" : init.value);
  const [time, setTime] = useState(init.freq === "daily" ? init.value : "09:30");

  const isEdit = !!editing;

  const submit = () => {
    const n = name.trim();
    if (!n) return toast("请填写任务名");
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{1,40}$/.test(n))
      return toast("任务名需为 2-40 位字母数字/_/-");
    if (!prompt.trim()) return toast("请填写到期执行的指令");
    const value = freq === "daily" ? time : interval;
    const schedule = buildSchedule(freq, value);
    onSubmit(n, prompt.trim(), schedule);
  };

  return (
    <div className="inline-box">
      <div className="set-hint">{isEdit ? "编辑定时任务" : "新建定时任务"}</div>

      <div className="set-row">
        <label>任务名{isEdit ? "（不可修改）" : ""}</label>
        <input
          className="inp"
          placeholder="如 cost-daily"
          value={name}
          disabled={isEdit}
          onChange={(e) => setName(e.target.value)}
        />
      </div>

      {/* 排程选择器 */}
      <div className="set-row">
        <label>执行频率</label>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          <select
            className="inp"
            style={{ flex: 1 }}
            value={freq}
            onChange={(e) => setFreq(e.target.value as Freq)}
          >
            <option value="daily">每天</option>
            <option value="every_h">每 N 小时</option>
            <option value="every_m">每 N 分钟</option>
          </select>
          {freq === "daily" ? (
            <input
              className="inp"
              type="time"
              value={time}
              onChange={(e) => setTime(e.target.value)}
              style={{ width: 130 }}
            />
          ) : (
            <>
              <input
                className="inp"
                type="number"
                min={1}
                max={freq === "every_h" ? 168 : 10080}
                value={interval}
                onChange={(e) => setIntervalNum(e.target.value)}
                placeholder="1"
                style={{ width: 90 }}
              />
              <span style={{ fontSize: 12, color: "var(--txt3)", whiteSpace: "nowrap" }}>
                {freq === "every_h" ? "小时" : "分钟"}
              </span>
            </>
          )}
        </div>
        <div className="foot-hint" style={{ marginTop: 4 }}>
          实际排程：{scheduleLabel(buildSchedule(freq, freq === "daily" ? time : interval))}
        </div>
      </div>

      <div className="set-row">
        <label>到期执行的指令</label>
        <textarea
          className="inp"
          rows={3}
          placeholder="如：汇总昨日的 token 消耗，按模型分组列出，并给出省钱建议"
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
        />
      </div>

      <div className="row-btns">
        <button className="c-ok" onClick={submit} disabled={submitting}>
          {submitting ? "保存中…" : isEdit ? "保存修改" : "创建"}
        </button>
        <button className="w-edit" onClick={onCancel} disabled={submitting}>
          取消
        </button>
      </div>
    </div>
  );
}

export default function AutomationPane() {
  const [items, setItems] = useState<Automation[] | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Automation | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [runningId, setRunningId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const askConfirm = useUi((s) => s.askConfirm);

  const load = useCallback(
    () => {
      setError(null);
      return fetchAutomations()
        .then((d) => setItems(d.automations || []))
        .catch((e) => setError(e?.message || "加载定时任务列表失败"));
    },
    [],
  );
  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 15000);
    return () => clearInterval(t);
  }, [load]);

  if (!items && !error) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!items) return null;

  const openNew = () => { setEditing(null); setFormOpen(true); };
  const openEdit = (a: Automation) => { setEditing(a); setFormOpen(true); };
  const closeForm = () => { setFormOpen(false); setEditing(null); };

  const handleSubmit = async (name: string, prompt: string, schedule: string) => {
    setSubmitting(true);
    try {
      if (editing) {
        // 编辑：先删后建（同名），后端不支持 update
        await deleteAutomation(editing.name);
        await createAutomation(name, prompt, schedule);
        toast("已保存修改");
      } else {
        await createAutomation(name, prompt, schedule);
        toast("已创建定时任务");
      }
      closeForm();
      void load();
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : e));
      // 编辑时如果 delete 成功但 create 失败，数据已丢，需要提示
      if (editing) toast("注意：原任务已删除，修改未生效，请重新创建");
    } finally {
      setSubmitting(false);
    }
  };

  const del = (name: string) =>
    askConfirm(`删除定时任务「${name}」？`, async () => {
      await deleteAutomation(name);
      toast("已删除");
      void load();
    });

  const runNow = async (a: Automation) => {
    setRunningId(a.id);
    try {
      await runAutomationNow(a.name);
      toast("已排入执行队列（≤20s 触发）");
      void load();
    } catch (e) {
      toast("执行失败：" + (e instanceof Error ? e.message : e));
    } finally {
      setTimeout(() => setRunningId(null), 3000);
    }
  };

  return (
    <div className="set-pane">
      <div className="set-head">
        <span>
          定时任务 <span className="sub">共 {items.length} 个 · 引擎侧守护线程自动执行</span>
        </span>
        {!formOpen && (
          <button className="w-edit" onClick={openNew}>➕ 新建任务</button>
        )}
      </div>

      {formOpen && (
        <AutomationForm
          editing={editing}
          onSubmit={handleSubmit}
          onCancel={closeForm}
          submitting={submitting}
        />
      )}

      {items.length === 0 && !formOpen && (
        <EmptyGuide
          icon="⏰"
          title="还没有定时任务"
          description="按计划自动执行任务——引擎侧守护线程会在指定时间触发，无需人工干预。支持每天固定时间、每 N 小时、每 N 分钟三种排程。"
          examples={["每天 9 点：生成昨日成本与用量日报", "每小时：同步外部数据并更新记忆", "每天 0 点：整理过期记忆和临时文件"]}
          actionLabel="＋ 新建定时任务"
          onAction={openNew}
        />
      )}

      {items.map((a) => {
        const tag = statusTag(a);
        const isRunning = runningId === a.id || a.last_status === "running";
        return (
          <div className="grp-card plain" key={a.id}>
            <div className="g-head" style={{ cursor: "default" }}>
              <span className="g-ic">⏰</span>
              <div className="g-info">
                <div className="g-name">
                  {a.name}
                  <span className={tag.cls} style={{ marginLeft: 8 }}>
                    {tag.text}
                  </span>
                </div>
                <div className="g-desc">
                  {scheduleLabel(a.schedule)} · 下次 {fmt(a.next_run)} · 上次 {fmt(a.last_run)}
                </div>
                <div className="g-desc" style={{ marginTop: 4, opacity: 0.85 }}>
                  {a.prompt}
                </div>
                {a.last_result ? (
                  <div className="g-desc" style={{ marginTop: 6, whiteSpace: "pre-wrap" }}>
                    上次结果：{a.last_result}
                  </div>
                ) : null}
              </div>
              <button
                className="w-edit"
                onClick={() => void runNow(a)}
                disabled={isRunning}
              >
                {isRunning ? "执行中…" : "立即执行"}
              </button>
              <button className="w-edit" onClick={() => openEdit(a)}>
                编辑
              </button>
              <button
                className="w-edit"
                onClick={async () => {
                  await toggleAutomation(a.name, !a.enabled);
                  toast(a.enabled ? "已停用" : "已启用");
                  void load();
                }}
              >
                {a.enabled ? "停用" : "启用"}
              </button>
              <button className="w-edit danger" onClick={() => del(a.name)}>
                删除
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
