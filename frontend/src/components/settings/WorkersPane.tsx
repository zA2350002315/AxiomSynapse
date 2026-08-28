import { useEffect, useState } from "react";
import { deleteWorker, fetchWorkers } from "../../lib/api";
import type { WorkerDef, WorkersResponse } from "../../types";
import { toast } from "../../store/ui";
import WorkerModal from "../WorkerModal";

/* ================= 子 Agent ================= */
export default function WorkersPane() {
  const [data, setData] = useState<WorkersResponse | null>(null);
  const [editing, setEditing] = useState<WorkerDef | null>(null);
  const [showModal, setShowModal] = useState(false);

  const load = () =>
    fetchWorkers()
      .then(setData)
      .catch(() => setData({ workers: [], running: [], available_tools: [] }));

  useEffect(() => { void load(); }, []);

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const del = async (id: string) => {
    await deleteWorker(id);
    toast("已删除子 Agent");
    load();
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

      {data.workers.length === 0 && <div className="tp-empty">还没有子 Agent</div>}

      {data.workers.map((w) => (
        <div className="grp-card plain" key={w.id}>
          <div className="g-head">
            <span className="g-ic">🤖</span>
            <div className="g-info">
              <div className="g-name">{w.name}</div>
              <div className="g-desc">
                {w.tools.length} 工具 · {w.model || "继承主模型"}
                {w.enabled === false ? " · 已停用" : ""}
              </div>
            </div>
            {data.running.includes(w.id) && <span className="g-count">运行中</span>}
            <button
              className="w-edit"
              onClick={() => {
                setEditing(w);
                setShowModal(true);
              }}
            >
              编辑
            </button>
            <button className="w-edit danger" onClick={() => del(w.id)}>
              删除
            </button>
          </div>
        </div>
      ))}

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
