import { useEffect, useState } from "react";
import {
  addMcpServer,
  deleteMcpServer,
  fetchMcpServers,
  fetchMarket,
  fetchTools,
  installMarket,
  pushGroups,
  toggleMcpServer,
} from "../../lib/api";
import { toast, useUi } from "../../store/ui";
import { Card, Chip, Empty, Segmented, Skeleton, Switch } from "../ui";
import type { MarketItem, McpServerInfo } from "../../types";
import SkillsPane from "./SkillsPane";

const KIND_LABEL: Record<string, string> = {
  builtin: "内置",
  custom: "自定义",
  plugin: "插件",
  market: "市场",
};

/* 市场卡片的 emoji 图标（按名称关键词匹配） */
const marketIcon = (title: string) => {
  const t = title.toLowerCase();
  if (t.includes("time") || t.includes("clock")) return "⏰";
  if (t.includes("search") || t.includes("tavily") || t.includes("web")) return "🔍";
  if (t.includes("db") || t.includes("database") || t.includes("sql")) return "🗄️";
  if (t.includes("file") || t.includes("filesystem")) return "📁";
  if (t.includes("git") || t.includes("github")) return "🐙";
  if (t.includes("weather")) return "🌤️";
  if (t.includes("slack")) return "💬";
  if (t.includes("discord")) return "🎮";
  if (t.includes("notion")) return "📝";
  if (t.includes("drive") || t.includes("google")) return "📂";
  if (t.includes("code") || t.includes("context")) return "📚";
  if (t.includes("math") || t.includes("calc")) return "🧮";
  if (t.includes("translate")) return "🌐";
  if (t.includes("image") || t.includes("draw")) return "🎨";
  return "🔌";
};

/* ================= 连接器管理 =================
   已接入：紧凑列表，聚焦管理
   市场：卡片网格，聚焦发现 */
export default function AbilityPane() {
  const [tab, setTab] = useState<"connectors" | "skills">("connectors");
  const [view, setView] = useState<"installed" | "market">("installed");
  const [list, setList] = useState<McpServerInfo[]>([]);
  const [activeGroups, setActiveGroups] = useState<string[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [showAdd, setShowAdd] = useState(false);
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [env, setEnv] = useState("");
  const [include, setInclude] = useState("");
  const [market, setMarket] = useState<MarketItem[]>([]);
  const [mLoading, setMLoading] = useState(false);
  const [mq, setMq] = useState("");
  const [mEnv, setMEnv] = useState<Record<string, string>>({});
  const askConfirm = useUi((s) => s.askConfirm);

  const reload = () => {
    setLoading(true);
    Promise.all([fetchMcpServers(), fetchTools()])
      .then(([m, t]: any) => {
        setList(m.servers || []);
        const ag = t?.active_groups;
        setActiveGroups(Array.isArray(ag) ? ag : null);
      })
      .catch(() => toast("能力列表加载失败"))
      .finally(() => setLoading(false));
  };

  useEffect(reload, []);

  const allOn = activeGroups === null;
  const visible = (s: McpServerInfo) => allOn || (activeGroups ?? []).includes(s.adapter);

  const applyGroups = (next: string[] | null) => {
    pushGroups(next)
      .then((r: any) => {
        const ag = r?.active_groups;
        setActiveGroups(Array.isArray(ag) ? ag : null);
      })
      .catch(() => toast("可见性更新失败"));
  };

  const toggleVisible = (s: McpServerInfo, on: boolean) => {
    const cur = allOn ? list.map((x) => x.adapter) : (activeGroups ?? []);
    const next = on ? Array.from(new Set([...cur, s.adapter])) : cur.filter((x) => x !== s.adapter);
    applyGroups(next.length === list.length ? null : next);
  };

  const onMount = async (s: McpServerInfo, on: boolean) => {
    try {
      await toggleMcpServer(s.name, on);
      reload();
    } catch (e: any) {
      toast(`切换失败：${e.message || e}`);
    }
  };

  const onDelete = (s: McpServerInfo) => {
    askConfirm(`删除连接器「${s.name}」？其工具将从引擎注销。`, async () => {
      await deleteMcpServer(s.name);
      reload();
    });
  };

  const submitAdd = async () => {
    try {
      const envObj: Record<string, string> = {};
      for (const line of env.split("\n")) {
        const [k, ...rest] = line.split("=");
        if (k && k.trim()) envObj[k.trim()] = rest.join("=").trim();
      }
      const r: any = await addMcpServer({
        name: name.trim(),
        transport: "stdio",
        command: command.trim(),
        args: args.split(/\s+/).filter(Boolean),
        env: envObj,
        include_tools: include.split(",").map((s) => s.trim()).filter(Boolean),
      });
      toast(r.warn || `已接入：${r.attached?.length ?? 0} 个工具`);
      setShowAdd(false);
      setName(""); setCommand(""); setArgs(""); setEnv(""); setInclude("");
      reload();
    } catch (e: any) {
      toast(`添加失败：${e.message || e}`);
    }
  };

  const loadMarket = () => {
    setMLoading(true);
    fetchMarket(mq)
      .then((r) => setMarket(r.items || []))
      .catch(() => toast("市场加载失败"))
      .finally(() => setMLoading(false));
  };

  useEffect(() => {
    if (view !== "market") return;
    const t = setTimeout(loadMarket, 250);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mq, view]);

  const onInstall = async (it: MarketItem) => {
    const keys = [...(it.env_keys || []), ...(it.args || []).filter((a) => a.startsWith("{") && a.endsWith("}"))];
    const env: Record<string, string> = {};
    const placeholders: Record<string, string> = {};
    for (const k of keys) {
      const v = (mEnv[it.id + ":" + k] || "").trim();
      if (k.startsWith("{") && k.endsWith("}")) placeholders[k.slice(1, -1)] = v;
      else env[k] = v;
    }
    try {
      const r: any = await installMarket({ id: it.id, env, placeholders });
      toast(r.warn || r.hint || "安装完成");
      reload();
      loadMarket();
    } catch (e: any) {
      toast(`安装失败：${e.message || e}`);
    }
  };

  const filtered = list.filter(
    (s) =>
      !q.trim() ||
      s.name.toLowerCase().includes(q.toLowerCase()) ||
      s.adapter.toLowerCase().includes(q.toLowerCase()) ||
      s.tools.some((t: string) => t.toLowerCase().includes(q.toLowerCase()))
  );

  const marketFiltered = market.filter(
    (it) =>
      !mq.trim() ||
      (it.title || it.id).toLowerCase().includes(mq.toLowerCase()) ||
      (it.description || "").toLowerCase().includes(mq.toLowerCase())
  );

  return (
    <div className="set-pane">
      <Segmented
        value={tab}
        onChange={setTab}
        options={[
          { id: "connectors", label: "连接器", icon: "🔌" },
          { id: "skills", label: "技能", icon: "📖" },
        ]}
      />

      {tab === "skills" && <SkillsPane />}

      {tab === "connectors" && (
        <>
          {/* 视图切换 + 添加按钮 */}
          <div style={{ display: "flex", alignItems: "center", gap: 8, margin: "10px 0" }}>
            <Segmented
              value={view}
              onChange={(v) => setView(v as "installed" | "market")}
              options={[
                { id: "installed", label: `已接入 (${list.length})` },
                { id: "market", label: "市场" },
              ]}
            />
            <div style={{ flex: 1 }} />
            <button
              className="mini-btn primary"
              onClick={() => { setShowAdd((v) => !v); if (!showAdd) setView("installed"); }}
            >
              {showAdd ? "收起" : "+ 添加连接器"}
            </button>
          </div>

          {/* 手动添加表单 */}
          {showAdd && (
            <div style={{ marginBottom: 10 }}><Card title="手动添加" desc="填写 stdio 命令接入自定义 MCP；或去「市场」一键安装">
              <div className="set-row">
                <label>名称</label>
                <input className="inp" value={name} onChange={(e) => setName(e.target.value)} placeholder="my-server" />
              </div>
              <div className="set-row">
                <label>可执行文件</label>
                <input className="inp" value={command} onChange={(e) => setCommand(e.target.value)} placeholder="D:/.../python.exe 或 npx" />
              </div>
              <div className="set-row">
                <label>参数</label>
                <input className="inp" value={args} onChange={(e) => setArgs(e.target.value)} placeholder="-m some_mcp_server" />
              </div>
              <div className="set-row">
                <label>环境变量（K=V 每行）</label>
                <textarea className="inp" rows={2} value={env} onChange={(e) => setEnv(e.target.value)} />
              </div>
              <div className="set-row">
                <label>工具白名单（逗号分隔）</label>
                <input className="inp" value={include} onChange={(e) => setInclude(e.target.value)} />
              </div>
              <button className="mini-btn primary" onClick={submitAdd}>保存并接入</button>
            </Card></div>
          )}

          {/* ===== 已接入：紧凑列表 ===== */}
          {view === "installed" && (
            <div>
              <input
                className="inp"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="🔍 搜索连接器或工具名"
                style={{ marginBottom: 8 }}
              />
              {loading ? (
                <Skeleton rows={3} />
              ) : filtered.length === 0 ? (
                <Empty icon="🔌" text="没有匹配的连接器" />
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {filtered.map((s) => (
                    <div
                      key={s.adapter}
                      style={{
                        border: "1px solid var(--border, #e5e7eb)",
                        borderRadius: 8,
                        padding: "8px 12px",
                        background: "var(--card-bg, #fff)",
                      }}
                    >
                      {/* 第一行：名称 + 状态 */}
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span style={{ fontWeight: 600, fontSize: 13.5 }}>{s.name}</span>
                        <Chip>{KIND_LABEL[s.kind] || s.kind}</Chip>
                        <Chip title="工具数量">{s.tools.length}</Chip>
                        {s.live ? <Chip tone="ok">运行中</Chip> : <Chip tone="warn">未运行</Chip>}
                        <div style={{ flex: 1 }} />
                        <button
                          className="mini-btn"
                          style={{ fontSize: 11, padding: "2px 8px" }}
                          onClick={() => setExpanded(expanded === s.adapter ? null : s.adapter)}
                        >
                          {expanded === s.adapter ? "收起" : "工具"}
                        </button>
                        {s.kind !== "builtin" && (
                          <button
                            className="mini-btn danger"
                            style={{ fontSize: 11, padding: "2px 8px" }}
                            onClick={() => onDelete(s)}
                          >
                            删除
                          </button>
                        )}
                      </div>
                      {/* 第二行：开关 */}
                      <div style={{ display: "flex", gap: 16, marginTop: 4 }}>
                        <Switch
                          checked={s.enabled}
                          onChange={(v) => onMount(s, v)}
                          labelOn="已挂载"
                          labelOff="已卸载"
                        />
                        <Switch
                          checked={visible(s)}
                          onChange={(v) => toggleVisible(s, v)}
                          labelOn="可见"
                          labelOff="隐藏"
                          disabled={!s.live}
                        />
                      </div>
                      {/* 展开的工具列表 */}
                      {expanded === s.adapter && (
                        <div style={{ fontSize: 11.5, marginTop: 6, color: "var(--text-dim, #6b7280)", lineHeight: 1.8 }}>
                          {s.tools.length ? s.tools.join(" · ") : "（无）"}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* ===== 市场：卡片网格 ===== */}
          {view === "market" && (
            <div>
              <input
                className="inp"
                value={mq}
                onChange={(e) => setMq(e.target.value)}
                placeholder="🔍 搜索市场（如 time / search / db）"
                style={{ marginBottom: 10 }}
              />
              {mLoading ? (
                <Skeleton rows={3} />
              ) : marketFiltered.length === 0 ? (
                <Empty icon="🛍" text="没有匹配的连接器" />
              ) : (
                <div style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))",
                  gap: 10,
                }}>
                  {marketFiltered.slice(0, 24).map((it) => {
                    const needEnv = (it.env_keys || []).length > 0 ||
                      (it.args || []).some((a) => a.startsWith("{") && a.endsWith("}"));
                    return (
                      <div
                        key={it.id}
                        style={{
                          border: "1px solid var(--border, #e5e7eb)",
                          borderRadius: 10,
                          padding: 12,
                          background: it.installed ? "var(--bg-subtle, #f9fafb)" : "var(--card-bg, #fff)",
                          opacity: it.installed ? 0.75 : 1,
                          display: "flex",
                          flexDirection: "column",
                          gap: 6,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <span style={{ fontSize: 22 }}>{marketIcon(it.title || it.id)}</span>
                          <span style={{ fontWeight: 600, fontSize: 13.5, flex: 1 }}>{it.title || it.id}</span>
                          {it.installed && <Chip tone="ok">已装</Chip>}
                        </div>
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          <Chip>{it.source === "curated" ? "精选" : "官方"}</Chip>
                          {it.registryType && <Chip>{it.registryType}</Chip>}
                          {needEnv && !it.installed && <Chip tone="warn">需配置</Chip>}
                        </div>
                        {it.description && (
                          <div style={{ fontSize: 12, color: "var(--text-dim, #6b7280)", lineHeight: 1.5, flex: 1 }}>
                            {it.description.length > 80 ? it.description.slice(0, 80) + "…" : it.description}
                          </div>
                        )}
                        {/* 需要配置的展开输入 */}
                        {!it.installed && needEnv && (
                          <div style={{ marginTop: 4 }}>
                            {(it.env_keys || []).map((k) => (
                              <input
                                key={k}
                                className="inp"
                                style={{ marginBottom: 4, fontSize: 12, padding: "4px 8px" }}
                                placeholder={`${k}（凭据）`}
                                value={mEnv[it.id + ":" + k] || ""}
                                onChange={(e) =>
                                  setMEnv((s) => ({ ...s, [it.id + ":" + k]: e.target.value }))
                                }
                              />
                            ))}
                            {(it.args || []).filter((a) => a.startsWith("{") && a.endsWith("}")).map((p) => (
                              <input
                                key={p}
                                className="inp"
                                style={{ marginBottom: 4, fontSize: 12, padding: "4px 8px" }}
                                placeholder={`${p}（必填）`}
                                value={mEnv[it.id + ":" + p] || ""}
                                onChange={(e) =>
                                  setMEnv((s) => ({ ...s, [it.id + ":" + p]: e.target.value }))
                                }
                              />
                            ))}
                          </div>
                        )}
                        <div>
                          {it.installed ? (
                            <button className="mini-btn" style={{ width: "100%" }} onClick={() => setView("installed")}>
                              去管理
                            </button>
                          ) : (
                            <button className="mini-btn primary" style={{ width: "100%" }} onClick={() => onInstall(it)}>
                              安装
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
