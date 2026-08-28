import { useEffect, useState } from "react";
import {
  addA2aPartner,
  deleteA2aPartner,
  fetchA2a,
  fetchA2aInbox,
  markA2aInboxRead,
  deleteA2aInbox,
} from "../../lib/api";
import type { A2aResponse, A2aInboxItem } from "../../types";
import { toast, useUi } from "../../store/ui";
import { useConsole } from "../../store/console";

/* ================= A2A 伙伴 + 收件箱 ================= */
export default function A2aPane() {
  const [data, setData] = useState<A2aResponse | null>(null);
  const [url, setUrl] = useState("");
  const [inbox, setInbox] = useState<{ items: A2aInboxItem[]; unread: number; count: number } | null>(null);

  const load = () => fetchA2a().then(setData).catch(() => setData({ agents: [], count: 0, self_id: "" }));
  const loadInbox = () =>
    fetchA2aInbox()
      .then(setInbox)
      .catch(() => setInbox({ items: [], unread: 0, count: 0 }));

  useEffect(() => {
    void load();
    void loadInbox();
    // 每 5s 轮询收件箱（A2A 入站无实时推送，轻量轮询保证及时出现）
    const t = setInterval(() => void loadInbox(), 5000);
    return () => clearInterval(t);
  }, []);

  const openThread = async (tid: string) => {
    // 先把 a2a- 会话从服务端拉进 store，再切到该会话、关掉设置面板
    await useConsole.getState().hydrate();
    useConsole.getState().switchSession(tid);
    useUi.getState().closeSettings();
  };
  const markRead = async (id: string) => {
    await markA2aInboxRead(id);
    loadInbox();
  };
  const del = async (id: string) => {
    await deleteA2aInbox(id);
    toast("已删除收件");
    loadInbox();
  };

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const add = async () => {
    if (!url.trim()) return;
    await addA2aPartner(url.trim());
    toast("已添加伙伴");
    setUrl("");
    load();
  };
  const delPartner = async (id: string) => {
    await deleteA2aPartner(id);
    toast("已删除伙伴");
    load();
  };

  const others = data.agents.filter((a) => a.id !== data.self_id);

  return (
    <div className="set-pane">
      {/* 本机 A2A 实例横幅：展示本端如何被对端发现 / 调用 */}
      <div className="grp-card self-banner">
        <div className="g-head">
          <span className="g-ic">🛰️</span>
          <div className="g-info">
            <div className="g-name">本机 A2A 实例</div>
            <div className="g-desc">{data.self_id}</div>
          </div>
        </div>
        <div className="ap-a2a">
          <div className="ap-row">
            <span className="ap-k">状态</span>
            <span className={"ap-v" + (data.enabled ? " on" : " off")}>
              {data.enabled ? "已启用" : "未启用"}
            </span>
          </div>
          <div className="ap-row">
            <span className="ap-k">协议</span>
            <span className="ap-v">{data.protocol_version || "—"}</span>
          </div>
          <div className="ap-row">
            <span className="ap-k">AgentCard</span>
            <span className="ap-v">
              {data.agent_card_url ? (
                <a href={data.agent_card_url} target="_blank" rel="noreferrer">
                  {data.agent_card_url}
                </a>
              ) : (
                "—"
              )}
            </span>
          </div>
          <div className="ap-row">
            <span className="ap-k">A2A 端点</span>
            <span className="ap-v">{data.a2a_endpoint || "—"}</span>
          </div>
          <div className="ap-row">
            <span className="ap-k">鉴权 Token</span>
            <span className={"ap-v" + (data.token_configured ? " on" : " off")}>
              {data.token_configured ? "已配置" : "未配置"}
            </span>
          </div>
          <div className="ap-row">
            <span className="ap-k">已连接伙伴</span>
            <span className="ap-v">{data.count} 个</span>
          </div>
        </div>
      </div>

      <p className="set-hint">添加支持 A2A 协议的远程 Agent（填入对方 AgentCard URL）。</p>
      <div className="inline-box">
        <div className="set-hint">添加伙伴 AgentCard URL</div>
        <input
          className="inp"
          placeholder="https://host/.well-known/agent.json"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
        <div className="row-btns">
          <button className="c-ok" onClick={add}>
            添加
          </button>
        </div>
      </div>

      <div className="set-head">
        <span>已连接伙伴（{others.length}）</span>
      </div>
      {others.length === 0 && <div className="tp-empty">还没有伙伴</div>}
      {others.map((a) => (
        <div className="grp-card plain" key={a.id}>
          <div className="g-head">
            <span className="g-ic">🔗</span>
            <div className="g-info">
              <div className="g-name">{a.name || a.id}</div>
              <div className="g-desc">{a.card_url || ""}</div>
            </div>
            <button className="w-edit danger" onClick={() => delPartner(a.id)}>
              删除
            </button>
          </div>
        </div>
      ))}

      {/* ============ A2A 收件箱：别的智能体发来的消息 ============ */}
      <div className="set-head">
        <span>
          📨 A2A 收件箱{inbox && inbox.unread > 0 ? `（${inbox.unread} 未读）` : ""}
        </span>
      </div>
      {!inbox && <div className="tp-empty">加载中…</div>}
      {inbox && inbox.items.length === 0 && <div className="tp-empty">暂无入站消息</div>}
      {inbox?.items.map((it) => (
        <div className="grp-card plain" key={it.id} style={{ opacity: it.read ? 0.62 : 1 }}>
          <div className="g-head">
            <span className="g-ic">{it.read ? "📨" : "🆕"}</span>
            <div className="g-info">
              <div className="g-name">
                {it.sender}
                {it.read ? "" : " · 未读"}
              </div>
              </div>
            <div className="row-btns">
              <button className="w-edit" onClick={() => openThread(it.thread_id)}>
                查看会话
              </button>
              {!it.read && (
                <button className="w-edit" onClick={() => markRead(it.id)}>
                  标已读
                </button>
              )}
              <button className="w-edit danger" onClick={() => del(it.id)}>
                删除
              </button>
            </div>
          </div>
          <div className="g-desc">{it.content}</div>
          <div className="g-desc" style={{ fontSize: 11, opacity: 0.8 }}>
            {new Date(it.ts * 1000).toLocaleString()} · 会话 {it.thread_id}
          </div>
        </div>
      ))}
    </div>
  );
}
