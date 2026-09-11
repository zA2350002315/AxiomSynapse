import { useEffect, useMemo, useRef, useState } from "react";
import { fetchAutomations } from "../lib/api";
import { useConsole } from "../store/console";
import { notify } from "../lib/notify";
import { Badge, Button, Empty, Skeleton } from "./ui";
import { Sun, Clock } from "../lib/icons";
import type { Automation } from "../types";

/* ================= 统一收件箱（T7） =================
   ① 待审批：跨会话聚合所有 pending 审批（引擎挂起等人）——跳转到对应会话处理。
   ② 任务结果：定时任务（automation）最近产出——新结果标「新」，避免无人看守的盲跑。
   附加：标签页后台时出现新待办 → 系统通知（统一走 lib/notify：标题闪烁 + 惰性授权，
   与 console 任务完成/出错同一封装，2026-09-05 接线收口）。
   设计取舍：审批的「直接批准」需要按 thread 续跑的 store 支持，MVP 先跳转——
   收件箱的价值在「不错过」，处理仍走会话内的审批卡（带附言/完整上下文）。 */

type AutoRow = Automation & { _seen?: boolean };

function _loadSeen(): Record<string, number> {
  try { return JSON.parse(localStorage.getItem("inbox_seen") || "{}"); } catch { return {}; }
}

export default function InboxPanel() {
  const sessions = useConsole((s) => s.sessions);
  const switchSession = useConsole((s) => s.switchSession);
  const [autos, setAutos] = useState<AutoRow[] | null>(null);
  const [seen, setSeen] = useState<Record<string, number>>(_loadSeen);
  const [expanded, setExpanded] = useState<number | null>(null);

  const pendings = useMemo(() => {
    const out: { threadId: string; title: string; action: string; count: number }[] = [];
    for (const [tid, sess] of Object.entries(sessions || {})) {
      const msgs = (sess.messages || []).filter((m) => m.pending);
      if (msgs.length === 0) continue;
      const first = msgs[0];
      const action = (first.tool_call as { action?: string } | undefined)?.action || "工具调用";
      out.push({ threadId: tid, title: sess.title || tid, action, count: msgs.length });
    }
    return out;
  }, [sessions]);

  const loadAutos = () => {
    fetchAutomations()
      .then((d) => setAutos(d.automations || []))
      .catch(() => setAutos([]));
  };
  useEffect(() => { loadAutos(); }, []);

  /* 系统通知：统一走 lib/notify（内部自判「仅后台时打扰」+ 标题闪烁 + 惰性授权）。
     每次挂起数变化至多一条。 */
  const prevPending = useRef(pendings.length);
  useEffect(() => {
    if (pendings.length > prevPending.current) {
      notify("approval", `${pendings.length} 个工具调用挂起中`);
    }
    prevPending.current = pendings.length;
  }, [pendings.length]);

  const markSeen = (id: number) => {
    const s = { ...seen, [String(id)]: Date.now() };
    setSeen(s);
    try { localStorage.setItem("inbox_seen", JSON.stringify(s)); } catch { /* 隐私模式忽略 */ }
  };

  return (
    <div className="ib-wrap">
      <div className="ib-sec-title">⏸ 待审批（{pendings.length}）</div>
      {pendings.length === 0 ? (
        <Empty icon={<Sun size={24} />} text="没有挂起的审批——agent 们都在安分干活" />
      ) : (
        pendings.map((p) => (
          <div className="ib-item" key={p.threadId}>
            <div className="ib-item-head">
              <Badge tone="warn">待审批</Badge>
              <b className="ib-name">{p.title}</b>
              <span className="ib-sub">{p.count} 项</span>
            </div>
            <div className="ib-sub">工具：{p.action} · 线程 {p.threadId}</div>
            <div className="ib-actions">
              <Button size="sm" variant="primary" onClick={() => switchSession(p.threadId)}>
                去处理
              </Button>
            </div>
          </div>
        ))
      )}

      <div className="ib-sec-title" style={{ marginTop: 14 }}>📥 定时任务结果</div>
      {!autos ? (
        <div style={{ padding: "8px 0" }}><Skeleton variant="list" rows={3} /></div>
      ) : autos.length === 0 ? (
        <Empty icon={<Clock size={24} />} text="还没有定时任务——在「设置 → 任务 → 定时任务」创建" />
      ) : (
        autos.map((a) => {
          const isNew = a.last_run != null && a.last_run > (seen[String(a.id)] || 0);
          const ok = a.last_status === "ok";
          return (
            <div className={"ib-item" + (isNew ? " ib-new" : "")} key={a.id} onClick={() => markSeen(a.id)}>
              <div className="ib-item-head">
                <Badge tone={ok ? "ok" : "danger"}>{a.last_status === "ok" ? "✓ 完成" : a.last_status ? "✗ " + a.last_status : "未运行"}</Badge>
                <b className="ib-name">{a.name}</b>
                {isNew && <span className="ib-newtag">新</span>}
              </div>
              <div className="ib-sub">
                {a.schedule} · {a.last_run ? new Date(a.last_run * 1000).toLocaleString("zh-CN") : "从未运行"}
              </div>
              {a.last_result && (
                <>
                  <div className="ib-sub ib-result">
                    {expanded === a.id ? a.last_result : a.last_result.slice(0, 120) + (a.last_result.length > 120 ? "…" : "")}
                  </div>
                  {a.last_result.length > 120 && (
                    <Button size="sm" variant="ghost" onClick={() => setExpanded(expanded === a.id ? null : a.id)}>
                      {expanded === a.id ? "收起" : "展开全文"}
                    </Button>
                  )}
                </>
              )}
            </div>
          );
        })
      )}
    </div>
  );
}
