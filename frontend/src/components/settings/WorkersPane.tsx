import { useEffect, useRef, useState } from "react";
import { Skeleton, Switch, EmptyGuide, ErrorState } from "../ui";
import { deleteWorker, fetchWorkers, saveWorker } from "../../lib/api";
import type { WorkerDef, WorkersResponse } from "../../types";
import { toast, askConfirm } from "../../store/ui";
import WorkerModal from "../WorkerModal";

/* ================= 子 Agent（启停开关 + 实时运行状态） =================
   - 每个 worker 加启用/停用 Switch（调用 saveWorker 更新 enabled 字段）
   - 运行状态 5 秒轮询刷新（只更新 running 数组，不重刷整个列表避免闪烁）
   - "运行中" 改为带呼吸动画的状态指示器
   - 停用的 worker 视觉变灰 */

const POLL_MS = 5000;

export default function WorkersPane() {
  const [data, setData] = useState<WorkersResponse | null>(null);
  const [editing, setEditing] = useState<WorkerDef | null>(null);
  const [showModal, setShowModal] = useState(false);
  const [toggling, setToggling] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = () => {
    setError(null);
    return fetchWorkers()
      .then(setData)
      .catch((e) => setError(e?.message || "加载子 Agent 列表失败"));
  };

  // 初始加载
  useEffect(() => { void load(); }, []);

  // 运行状态轮询（只更新 running 数组）
  useEffect(() => {
    pollRef.current = setInterval(() => {
      fetchWorkers()
        .then((r) => {
          setData((prev) => (prev ? { ...prev, running: r.running } : r));
        })
        .catch(() => {});
    }, POLL_MS);
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, []);

  if (!data && !error) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!data) return null;

  const del = (id: string, name: string) => {
    askConfirm(`确定删除子 Agent「${name}」？其配置和工具集将被移除，不可恢复。`, async () => {
      await deleteWorker(id);
      toast("已删除子 Agent");
      load();
    });
  };

  const toggleEnabled = async (w: WorkerDef, on: boolean) => {
    setToggling(w.id);
    try {
      await saveWorker({ ...w, enabled: on });
      toast(on ? `已启用「${w.name}」` : `已停用「${w.name}」`);
      load();
    } catch (e: any) {
      toast(`切换失败：${e.message || e}`);
    } finally {
      setToggling(null);
    }
  };

  return (
    <div className="set-pane">
      <button
        className="sess-btn"
        onClick={() => {
          setEditing(null);
          setShowModal(true);
        }}
      >
        <span className="b-ic">➕</span>
        <span className="b-t">
          <b>新建子 Agent</b>
          <span>把特定任务委派给专用 Agent</span>
        </span>
      </button>

      {data.workers.length === 0 && (
        <EmptyGuide
          icon="🤖"
          title="还没有子 Agent"
          description="把特定任务委派给专用 Agent——它们有独立的系统提示词、工具集和模型，主 Agent 可以随时调用它们完成专业任务。"
          examples={["代码审查员：专门审查代码质量和安全", "数据分析师：处理数据查询和可视化", "文档整理员：归纳总结长文档"]}
          actionLabel="＋ 新建子 Agent"
          onAction={() => { setEditing(null); setShowModal(true); }}
        />
      )}

      {data.workers.map((w) => {
        const isRunning = data.running.includes(w.id);
        const isDisabled = w.enabled === false;
        return (
          <div className={"grp-card plain" + (isDisabled ? " wp-disabled" : "")} key={w.id}>
            <div className="g-head">
              <span className="g-ic">🤖</span>
              <div className="g-info">
                <div className="g-name">
                  {w.name}
                  {isRunning && (
                    <span className="wp-running-badge" title="正在执行任务">
                      <span className="wp-running-dot" />运行中
                    </span>
                  )}
                </div>
                <div className="g-desc">
                  {w.tools.length} 工具 · {w.model || "继承主模型"}
                  {isDisabled ? " · 已停用" : ""}
                </div>
              </div>

              {/* 启用/停用开关 */}
              <div className="wp-toggle-wrap">
                <Switch
                  checked={!isDisabled}
                  onChange={(v) => void toggleEnabled(w, v)}
                  labelOn="启用"
                  labelOff="停用"
                  disabled={toggling === w.id}
                />
              </div>

              <button
                className="w-edit"
                onClick={() => {
                  setEditing(w);
                  setShowModal(true);
                }}
              >
                编辑
              </button>
              <button className="w-edit danger" onClick={() => del(w.id, w.name)}>
                删除
              </button>
            </div>
          </div>
        );
      })}

      {showModal && (
        <WorkerModal
          worker={editing}
          availableTools={data.available_tools}
          onClose={() => {
            setShowModal(false);
            load();
          }}
        />
      )}
    </div>
  );
}
