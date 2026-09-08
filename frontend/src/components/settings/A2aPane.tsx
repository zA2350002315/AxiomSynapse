import { useEffect, useState } from "react";
import { Skeleton, EmptyGuide, ErrorState } from "../ui";
import { addA2aPartner, deleteA2aPartner, fetchA2a } from "../../lib/api";
import type { A2aResponse } from "../../types";
import { toast, askConfirm } from "../../store/ui";

/* ================= A2A 伙伴（极简版） =================
   - 本机信息压缩为一行：状态 + 我的地址
   - 添加伙伴：输入对方地址，自动补全 /.well-known/agent.json
   - 伙伴列表：名称 + 状态 + 删除
   - 移除收件箱（移到侧边栏独立入口） */

export default function A2aPane() {
  const [data, setData] = useState<A2aResponse | null>(null);
  const [url, setUrl] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);

  const load = () => {
    setError(null);
    return fetchA2a().then(setData).catch((e) => setError(e?.message || "加载失败"));
  };

  useEffect(() => {
    void load();
  }, []);

  // 自动补全：用户输入裸域名时自动补全 /.well-known/agent.json
  const normalizeUrl = (input: string): string => {
    let u = input.trim();
    if (!u) return "";
    // 没有协议头时补 https://
    if (!/^https?:\/\//i.test(u)) {
      u = "https://" + u;
    }
    // 裸域名（没有路径）时补全 agent.json
    try {
      const parsed = new URL(u);
      if (parsed.pathname === "/" || parsed.pathname === "") {
        parsed.pathname = "/.well-known/agent.json";
      }
      return parsed.toString();
    } catch {
      return u;
    }
  };

  const add = async () => {
    if (!url.trim()) return;
    setAdding(true);
    try {
      const normalized = normalizeUrl(url);
      await addA2aPartner(normalized);
      toast("已添加伙伴");
      setUrl("");
      load();
    } catch (e: any) {
      toast(`添加失败：${e?.message || e}`);
    } finally {
      setAdding(false);
    }
  };

  const delPartner = (id: string) => {
    askConfirm("确定删除这个伙伴？连接关系将被移除。", async () => {
      await deleteA2aPartner(id);
      toast("已删除伙伴");
      load();
    });
  };

  if (!data && !error) return <div className="set-pane"><Skeleton variant="list" rows={3} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!data) return null;

  const others = data.agents.filter((a) => a.id !== data.self_id);

  return (
    <div className="set-pane">
      {/* 本机状态：压缩为一行 */}
      <div className="ap-status-bar">
        <span className={"ap-dot" + (data.enabled ? " on" : " off")} />
        <span className="ap-status-text">
          {data.enabled ? "A2A 已启用" : "A2A 未启用"}
        </span>
        {data.a2a_endpoint && (
          <span className="ap-my-url" title={data.a2a_endpoint}>
            我的地址：{data.a2a_endpoint}
          </span>
        )}
        <span className="ap-count">{others.length} 个伙伴</span>
      </div>

      {/* 添加伙伴 */}
      <p className="set-hint">填入对方 Agent 的地址，即可连接为伙伴，实现跨 Agent 协作。</p>
      <div className="inline-box">
        <input
          className="inp"
          placeholder="对方地址，如 example.com 或 https://example.com"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && !adding && void add()}
        />
        <div className="row-btns">
          <button className="c-ok" onClick={add} disabled={adding}>
            {adding ? "添加中…" : "添加伙伴"}
          </button>
        </div>
      </div>

      {/* 伙伴列表 */}
      <div className="set-head">
        <span>已连接伙伴（{others.length}）</span>
      </div>
      {others.length === 0 && (
        <EmptyGuide
          icon="🔗"
          title="还没有伙伴"
          description="连接其他支持 A2A 协议的 Agent，连接后可在对话中 @ 远程伙伴，把任务委派给它执行。"
          examples={["填入对方地址即可自动连接", "对方需要开启 A2A 服务", "支持自动补全 agent.json 路径"]}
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
              <div className="g-desc">{a.card_url || "已连接"}</div>
            </div>
            <button className="w-edit danger" onClick={() => delPartner(a.id)}>
              删除
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
