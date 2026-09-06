import { useEffect, useState } from "react";
import { Skeleton, EmptyGuide, ErrorState } from "../ui";
import { deleteTask, fetchTasks } from "../../lib/api";
import type { LongTask } from "../../types";
import { toast, askConfirm } from "../../store/ui";

/* ================= 长程任务 ================= */
const STATUS_LABEL: Record<string, string> = {
  running: "运行中",
  done: "已完成",
  failed: "失败",
  pending: "等待中",
  cancelled: "已取消",
  queued: "排队中",
};
export default function TasksPane() {
  const [data, setData] = useState<{ tasks: LongTask[] } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    setError(null);
    return fetchTasks().then(setData).catch((e) => setError(e?.message || "加载任务列表失败"));
  };
  useEffect(() => { void load(); }, []);
  if (!data && !error) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!data) return null;



  const del = (id: string, title: string) => {
    askConfirm(`确定删除任务「${title}」？任务记录和执行历史将被移除，不可恢复。`, async () => {
      await deleteTask(id);
      toast("已删除任务");
      load();
    });
  };

  return (
    <div className="set-pane">
      {data.tasks.length === 0 && (
        <EmptyGuide
          icon="📋"
          title="还没有长程任务"
          description="需要多步骤执行的复杂任务会出现在这里——AI 自动规划步骤并逐步执行，你可以实时查看进度和每步结果。"
          examples={["在对话中说：帮我搭建一个 React 项目", "在对话中说：分析这份数据并生成报告", "任务执行中会自动出现在这里"]}
        />
      )}
      {data.tasks.map((t) => {
        const total = t.plan.length || 1;
        const pct = Math.round((t.done_steps / total) * 100);
        return (
          <div className="grp-card plain" key={t.id}>
            <div className="g-head" style={{ cursor: "pointer" }} onClick={() => setOpen(open === t.id ? null : t.id)}>
              <span className="g-ic">📋</span>
              <div className="g-info">
                <div className="g-name">
                  {t.title} <span className="g-desc">· {STATUS_LABEL[t.status] || t.status}</span>
                </div>
                <div className="g-desc">{t.goal || ""}</div>
              </div>
              <button className="w-edit danger" onClick={(e) => { e.stopPropagation(); del(t.id, t.title); }}>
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
