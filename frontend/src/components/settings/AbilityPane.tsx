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
  uninstallMarket,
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

/* ================= 能力中心 =================
   把「连接器（装/卸）」与「工具组（亮/暗）」合并到同一张卡片——二者本是同一批
   实体（工具组 = 已注册工具的 source 集合，source 即连接器名）的两个视角。
   用户心智：一个地方看见并管理"我能做什么"。技能作为二级分段并列。 */
export default function AbilityPane({ view = "installed" }: { view?: "installed" | "market" | "custom" }) {
  const [tab, setTab] = useState<"connectors" | "skills">("connectors");
  const [list, setList] = useState<McpServerInfo[]>([]);
  const [activeGroups, setActiveGroups] = useState<string[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [showDev, setShowDev] = useState(false);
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
        setActiveGroups(Array.isArray(ag) ? ag : null); // null/"all" = 全量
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

  const submitDev = async () => {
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
      setShowDev(false);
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
    const t = setTimeout(loadMarket, 250);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mq]);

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

  const onUninstall = async (id: string) => {
    await uninstallMarket(id);
    reload();
    loadMarket();
  };

  const filtered = list.filter(
    (s) =>
      !q.trim() ||
      s.name.toLowerCase().includes(q.toLowerCase()) ||
      s.adapter.toLowerCase().includes(q.toLowerCase()) ||
      s.tools.some((t: string) => t.toLowerCase().includes(q.toLowerCase()))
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
          {view === "installed" && (<>
          <Card
            title="已接入连接器"
            desc="挂载开关＝装/卸（影响工具是否存在）；可见开关＝亮/暗（影响上下文与模型选择质量）"
            actions={
              <>
                <button className="mini-btn" onClick={reload}>↻ 刷新</button>
                <button className="mini-btn" onClick={() => setShowDev((v) => !v)}>
                  {showDev ? "收起高级" : "高级"}
                </button>
              </>
            }
          >
            <input
              className="inp"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="🔍 搜索连接器或工具名"
              style={{ marginBottom: 8 }}
            />

            {showDev && (
              <div className="set-pane" style={{ marginBottom: 10 }}>
                <div className="dim" style={{ fontSize: 11.5, marginBottom: 6 }}>
                  开发者模式：手动指定 stdio 命令（市场一键安装上线后，普通用户无需填这些）
                </div>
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
                <button className="mini-btn primary" onClick={submitDev}>保存并接入</button>
              </div>
            )}

            {loading ? (
              <Skeleton rows={3} />
            ) : filtered.length === 0 ? (
              <Empty icon="🔌" text="没有匹配的连接器" />
            ) : (
              filtered.map((s) => (
                <div className="set-pane" key={s.adapter} style={{ marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <span style={{ fontWeight: 600 }}>{s.name}</span>
                    <Chip>{KIND_LABEL[s.kind] || s.kind}</Chip>
                    <Chip>{s.transport}</Chip>
                    <Chip title="工具数量">{s.tools.length} 工具</Chip>
                    {s.live ? <Chip tone="ok">已挂载</Chip> : <Chip tone="warn">未挂载</Chip>}
                    {!s.enabled && <Chip tone="warn">已禁用</Chip>}
                  </div>
                  {s.description && <div className="dim" style={{ fontSize: 12 }}>{s.description}</div>}
                  <div style={{ display: "flex", gap: 10, margin: "6px 0" }}>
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
                  <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                    <button className="mini-btn" onClick={() => setExpanded(expanded === s.adapter ? null : s.adapter)}>
                      {expanded === s.adapter ? "收起工具" : "查看工具"}
                    </button>
                    {s.kind !== "builtin" && (
                      <button className="mini-btn danger" onClick={() => onDelete(s)}>🗑 删除</button>
                    )}
                  </div>
                  {expanded === s.adapter && (
                    <div className="dim" style={{ fontSize: 11.5, marginTop: 6, lineHeight: 1.7 }}>
                      {s.tools.length ? s.tools.join(" · ") : "（无）"}
                    </div>
                  )}
                </div>
              ))
            )}
          </Card>
          </>)}

          {view === "market" && (<>
          <Card
            title="连接器市场"
            desc="精选榜（人工策展）＋ MCP 官方 Registry 全量源；一键安装，无需手填命令"
            actions={<button className="mini-btn" onClick={loadMarket}>↻ 刷新市场</button>}
          >
            <input
              className="inp"
              value={mq}
              onChange={(e) => setMq(e.target.value)}
              placeholder="🔍 搜索市场（如 time / search / db）"
              style={{ marginBottom: 8 }}
            />
            {mLoading ? (
              <Skeleton rows={2} />
            ) : market.length === 0 ? (
              <Empty icon="🛍" text="没有匹配的连接器" />
            ) : (
              market.slice(0, 12).map((it) => {
                const needEnv = it.env_keys || [];
                const needPh = (it.args || []).filter((a) => a.startsWith("{") && a.endsWith("}"));
                return (
                  <div className="set-pane" key={it.id} style={{ marginBottom: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span style={{ fontWeight: 600 }}>{it.title || it.id}</span>
                      <Chip>{it.source === "curated" ? "精选" : "官方源"}</Chip>
                      {it.registryType && <Chip>{it.registryType}</Chip>}
                      {it.installed && <Chip tone="ok">已安装</Chip>}
                    </div>
                    {it.description && (
                      <div className="dim" style={{ fontSize: 12 }}>{it.description}</div>
                    )}
                    {!it.installed && (needEnv.length > 0 || needPh.length > 0) && (
                      <div style={{ marginTop: 6 }}>
                        {needEnv.map((k) => (
                          <input
                            key={k}
                            className="inp"
                            style={{ marginBottom: 4 }}
                            placeholder={`${k}（凭据）`}
                            value={mEnv[it.id + ":" + k] || ""}
                            onChange={(e) =>
                              setMEnv((s) => ({ ...s, [it.id + ":" + k]: e.target.value }))
                            }
                          />
                        ))}
                        {needPh.map((p) => (
                          <input
                            key={p}
                            className="inp"
                            style={{ marginBottom: 4 }}
                            placeholder={`${p}（必填参数）`}
                            value={mEnv[it.id + ":" + p] || ""}
                            onChange={(e) =>
                              setMEnv((s) => ({ ...s, [it.id + ":" + p]: e.target.value }))
                            }
                          />
                        ))}
                      </div>
                    )}
                    <div style={{ marginTop: 6 }}>
                      {it.installed ? (
                        <button className="mini-btn" onClick={() => onUninstall(it.id)}>卸载</button>
                      ) : (
                        <button className="mini-btn primary" onClick={() => onInstall(it)}>安装</button>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </Card>
          </>)}
        </>
      )}
    </div>
  );
}


