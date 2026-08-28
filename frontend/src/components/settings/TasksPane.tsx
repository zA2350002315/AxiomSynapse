import { useEffect, useState } from "react";
import { deleteTask, fetchTasks } from "../../lib/api";
import type { LongTask } from "../../types";
import { toast } from "../../store/ui";

/* ================= 长程任务 ================= */
export default function TasksPane() {
  const [data, setData] = useState<{ tasks: LongTask[] } | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = () => fetchTasks().then(setData).catch(() => setData({ tasks: [] }));
  useEffect(() => { void load(); }, []);

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const del = async (id: string) => {
    await deleteTask(id);
    toast("已删除任务");
    load();
  };

  return (
    <div className="set-pane">
      {data.tasks.length === 0 && <div className="tp-empty">还没有长程任务</div>}
      {data.tasks.map((t) => {
        const total = t.plan.length || 1;
        const pct = Math.round((t.done_steps / total) * 100);
        return (
          <div className="grp-card plain" key={t.id}>
            <div className="g-head" style={{ cursor: "pointer" }} onClick={() => setOpen(open === t.id ? null : t.id)}>
              <span className="g-ic">📋</span>
              <div className="g-info">
                <div className="g-name">
                  {t.title} <span className="g-desc">· {t.status}</span>
                </div>
                <div className="g-desc">{t.goal || ""}</div>
              </div>
              <button className="w-edit danger" onClick={(e) => { e.stopPropagation(); del(t.id); }}>
                删除
              </button>
            </div>
            <div className="task-bar">
              <i style={{ width: pct + "%" }} />
            </div>
            {open === t.id && (
              <div className="task-detail">
                {t.plan.map((step, i) => (
                  <div key={i} className={"task-step " + (i < t.done_steps ? "ok" : "todo")}>
                    {i < t.done_steps ? "✓" : "○"} {step}
                  </div>
                ))}
                {t.last_note && <div className="set-hint">{t.last_note}</div>}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
