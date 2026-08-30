import { useCallback, useEffect, useState } from "react";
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
   列表（排程/启用/上次结果）+ 新建表单 + 立即执行 / 启停 / 删除。
   15s 轻量轮询：立即执行后状态回填无需手动刷新。 */
const SCHEDULE_HINT = "排程：every:<N>m|<N>h（如 every:30m）或 daily:HH:MM（如 daily:09:30，本地时区）";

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

export default function AutomationPane() {
  const [items, setItems] = useState<Automation[] | null>(null);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ name: "", schedule: "daily:09:30", prompt: "" });
  const askConfirm = useUi((s) => s.askConfirm);

  const load = useCallback(
    () => fetchAutomations().then((d) => setItems(d.automations || [])).catch(() => setItems([])),
    [],
  );

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 15000);
    return () => clearInterval(t);
  }, [load]);

  if (!items)
    return (
      <div className="set-pane">
        <div className="tp-empty">加载中…</div>
      </div>
    );

  const submit = async () => {
    const name = form.name.trim();
    if (!name) return toast("请填写任务名");
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{1,40}$/.test(name))
      return toast("任务名需为 2-40 位字母数字/_/-");
    if (!form.prompt.trim()) return toast("请填写到期执行的指令");
    try {
      await createAutomation(name, form.prompt.trim(), form.schedule.trim());
      toast("已创建定时任务");
      setAdding(false);
      setForm({ name: "", schedule: "daily:09:30", prompt: "" });
      load();
    } catch (e) {
      toast("创建失败：" + (e instanceof Error ? e.message : e));
    }
  };

  const del = (name: string) =>
    askConfirm(`删除定时任务「${name}」？`, async () => {
      await deleteAutomation(name);
      toast("已删除");
      load();
    });

  return (
    <div className="set-pane">
      <div className="set-head">
        <span>
          定时任务 <span className="sub">共 {items.length} 个 · 引擎侧守护线程自动执行</span>
        </span>
        <button className="w-edit" onClick={() => setAdding((v) => !v)}>
          ➕ 新建任务
        </button>
      </div>
      <div className="tp-hint">
        {SCHEDULE_HINT}。到期后引擎在隔离会话自动跑 prompt，结果存档在下方可查看。
      </div>

      {adding && (
        <div className="inline-box">
          <div className="set-hint">新建定时任务</div>
          <input
            className="inp"
            placeholder="任务名（如 cost-daily）"
            value={form.name}
            onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
          />
          <input
            className="inp"
            placeholder="排程（every:30m / daily:09:30）"
            value={form.schedule}
            onChange={(e) => setForm((f) => ({ ...f, schedule: e.target.value }))}
          />
          <textarea
            className="inp"
            rows={3}
            placeholder="到期执行的指令（如：汇总昨日的 token 消耗，按模型分组列出，并给出省钱建议）"
            value={form.prompt}
            onChange={(e) => setForm((f) => ({ ...f, prompt: e.target.value }))}
          />
          <div className="row-btns">
            <button className="c-ok" onClick={submit}>
              保存
            </button>
            <button className="w-edit" onClick={() => setAdding(false)}>
              取消
            </button>
          </div>
        </div>
      )}

      {items.length === 0 && !adding && (
        <div className="tp-empty">
          还没有定时任务
          <br />
          点右上「新建任务」，如每日成本日报、周期记忆整理
        </div>
      )}

      {items.map((a) => {
        const tag = statusTag(a);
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
                  {a.schedule} · 下次 {fmt(a.next_run)} · 上次 {fmt(a.last_run)}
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
                onClick={async () => {
                  await runAutomationNow(a.name);
                  toast("已排入执行队列（≤20s 触发）");
                  load();
                }}
              >
                立即执行
              </button>
              <button
                className="w-edit"
                onClick={async () => {
                  await toggleAutomation(a.name, !a.enabled);
                  toast(a.enabled ? "已停用" : "已启用");
                  load();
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
