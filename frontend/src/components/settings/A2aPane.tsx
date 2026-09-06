import { useEffect, useState } from "react";
import { Skeleton, EmptyGuide, ErrorState } from "../ui";
import {
  addA2aPartner,
  deleteA2aPartner,
  fetchA2a,
  fetchA2aInbox,
  markA2aInboxRead,
  deleteA2aInbox,
} from "../../lib/api";
import type { A2aResponse, A2aInboxItem } from "../../types";
import { toast, useUi, askConfirm } from "../../store/ui";
import { useConsole } from "../../store/console";

/* ================= A2A 伙伴 + 收件箱（紧凑版） =================
   - 本机实例信息从 6 行键值对压缩为 chip 行 + 端点描述
   - 「查看会话」加 loading 状态（hydrate 全量拉取时按钮变「加载中…」）
   - 收件箱长内容截断（max 3 行）+ 点击展开/收起 */

export default function A2aPane() {
  const [data, setData] = useState<A2aResponse | null>(null);
  const [url, setUrl] = useState("");
  const [inbox, setInbox] = useState<{ items: A2aInboxItem[]; unread: number; count: number } | null>(null);
  const [openingThread, setOpeningThread] = useState<string | null>(null);
  const [expandedInbox, setExpandedInbox] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    setError(null);
    return fetchA2a().then(setData).catch((e) => setError(e?.message || "加载 A2A 实例信息失败"));
  };
  const loadInbox = () =>
    fetchA2aInbox()
      .then(setInbox)
      .catch(() => setInbox({ items: [], unread: 0, count: 0 }));

  useEffect(() => {
    void load();
    void loadInbox();
    const t = setInterval(() => void loadInbox(), 5000);
    return () => clearInterval(t);
  }, []);

  const openThread = async (tid: string) => {
    setOpeningThread(tid);
    try {
      // 先把 a2a- 会话从服务端拉进 store，再切到该会话、关掉设置面板
      await useConsole.getState().hydrate();
      useConsole.getState().switchSession(tid);
      useUi.getState().closeSettings();
    } catch (e: any) {
      toast(`打开会话失败：${e.message || e}`);
      setOpeningThread(null);
    }
  };

  const markRead = async (id: string) => {
    await markA2aInboxRead(id);
    loadInbox();
  };
  const del = (id: string) => {
    askConfirm("确定删除这条收件消息？不可恢复。", async () => {
      await deleteA2aInbox(id);
      toast("已删除收件");
      loadInbox();
    });
  };

  const add = async () => {
    if (!url.trim()) return;
    await addA2aPartner(url.trim());
    toast("已添加伙伴");
    setUrl("");
    load();
  };
  const delPartner = (id: string) => {
    askConfirm("确定删除这个 A2A 伙伴？连接关系将被移除，不可恢复。", async () => {
      await deleteA2aPartner(id);
      toast("已删除伙伴");
      load();
    });
  };

  const toggleInboxExpand = (id: string) =>
    setExpandedInbox((s) => {
      const n = new Set(s);
      n.has(id) ? n.delete(id) : n.add(id);
      return n;
    });

  if (!data && !error) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!data) return null;

  const others = data.agents.filter((a) => a.id !== data.self_id);

  return (
    <div className="set-pane">
      {/* 本机 A2A 实例：紧凑 chip 行 */}
      <div className="grp-card self-banner">
        <div className="g-head">
          <span className="g-ic">🛰️</span>
          <div className="g-info">
            <div className="g-name">本机 A2A 实例</div>
            <div className="g-desc">{data.self_id}</div>
          </div>
          {/* 状态 chip 直接放头部 */}
          <span className={"ap-status-chip" + (data.enabled ? " on" : " off")}>
            {data.enabled ? "● 已启用" : "○ 未启用"}
          </span>
        </div>
        {/* 紧凑信息行：chip 标签 */}
        <div className="ap-chips-row">
          <span className="ap-chip">协议 {data.protocol_version || "—"}</span>
          <span className={"ap-chip" + (data.token_configured ? " on" : " off")}>
            {data.token_configured ? "Token 已配置" : "Token 未配置"}
          </span>
          <span className="ap-chip">{data.count} 个伙伴</span>
        </div>
        {/* 端点信息：紧凑两行 */}
        <div className="ap-endpoints">
          {data.agent_card_url && (
            <div className="ap-endpoint-row">
              <span className="ap-endpoint-k">AgentCard</span>
              <a href={data.agent_card_url} target="_blank" rel="noreferrer" className="ap-endpoint-v">
                {data.agent_card_url}
              </a>
            </div>
          )}
          {data.a2a_endpoint && (
            <div className="ap-endpoint-row">
              <span className="ap-endpoint-k">A2A 端点</span>
              <span className="ap-endpoint-v">{data.a2a_endpoint}</span>
            </div>
          )}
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
      {others.length === 0 && (
        <EmptyGuide
          icon="🔗"
          title="还没有 A2A 伙伴"
          description="连接其他支持 A2A 协议的远程 Agent，实现跨 Agent 协作——你可以把任务委派给远程 Agent，也可以接收它们发来的消息。"
          examples={["填入对方的 AgentCard URL 即可连接", "对方 Agent 需要开启 A2A 服务端", "连接后可在对话中 @ 远程 Agent"]}
          actionLabel="＋ 添加伙伴"
          onAction={() => (document.querySelector('.inline-box .inp') as HTMLInputElement)?.focus()}
        />
      )}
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

      {/* ============ A2A 收件箱 ============ */}
      <div className="set-head">
        <span>
          📨 A2A 收件箱{inbox && inbox.unread > 0 ? `（${inbox.unread} 未读）` : ""}
        </span>
      </div>
      {inbox && inbox.items.length === 0 && <div className="tp-empty">暂无入站消息</div>}
      {inbox?.items.map((it) => {
        const isExpanded = expandedInbox.has(it.id);
        const isLong = (it.content?.length ?? 0) > 120;
        const isOpening = openingThread === it.thread_id;
        return (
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
                <button
                  className="w-edit"
                  onClick={() => openThread(it.thread_id)}
                  disabled={isOpening || openingThread !== null}
                >
                  {isOpening ? "⏳ 加载中…" : "查看会话"}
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
            {/* 内容截断 + 展开 */}
            <div
              className={"ap-inbox-content" + (isLong && !isExpanded ? " clamped" : "")}
              onClick={() => isLong && toggleInboxExpand(it.id)}
            >
              {it.content}
            </div>
            {isLong && (
              <button className="ap-inbox-more" onClick={() => toggleInboxExpand(it.id)}>
                {isExpanded ? "收起 ▲" : "展开全文 ▼"}
              </button>
            )}
            <div className="g-desc" style={{ fontSize: 11, opacity: 0.8 }}>
              {new Date(it.ts * 1000).toLocaleString()} · 会话 {it.thread_id}
            </div>
          </div>
        );
      })}
    </div>
  );
}
