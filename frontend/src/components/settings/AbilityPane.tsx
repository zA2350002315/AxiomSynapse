import { useEffect, useState } from "react";
import {
  addMcpServer,
  deleteMcpServer,
  fetchMcpServers,
  fetchTools,
  pushGroups,
  toggleMcpServer,
} from "../../lib/api";
import { toast, useUi } from "../../store/ui";
import { Card, Chip, Empty, Segmented, Skeleton, Switch } from "../ui";
import type { McpServerInfo } from "../../types";
import SkillsPane from "./SkillsPane";

export default function AbilityPane() {
  const [tab, setTab] = useState<"connectors" | "skills">("connectors");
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

  const visible = (s: McpServerInfo) => Array.isArray(activeGroups) && activeGroups.includes(s.adapter);

  const togglePinned = (s: McpServerInfo, on: boolean) => {
    const cur = Array.isArray(activeGroups) ? activeGroups : [];
    const next = on ? Array.from(new Set([...cur, s.adapter])) : cur.filter((x) => x !== s.adapter);
    pushGroups(next)
      .then((r: any) => {
        const ag = r?.active_groups;
        setActiveGroups(Array.isArray(ag) ? ag : []);
        toast(on ? `已将「${s.name}」设为常驻可见` : `「${s.name}」恢复按需激活`);
      })
      .catch(() => toast("更新失败"));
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

  const filtered = list.filter(
    (s) =>
      !q.trim() ||
      s.name.toLowerCase().includes(q.toLowerCase()) ||
      s.adapter.toLowerCase().includes(q.toLowerCase()) ||
      s.tools.some((t: string) => t.toLowerCase().includes(q.toLowerCase())),
  );

  return (
    <div className="set-pane">
      <Segmented
        value={tab}
        onChange={setTab}
        options={[
          { id: "connectors", label: `MCP 连接器 (${list.length})`, icon: "🔌" },
          { id: "skills", label: "技能", icon: "📖" },
        ]}
      />

      {tab === "skills" && <SkillsPane />}

      {tab === "connectors" && (
        <>
          <div style={{ display: "flex", alignItems: "center", gap: 8, margin: "10px 0" }}>
            <input
              className="inp"
              style={{ flex: 1 }}
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索 MCP 连接器或工具名…"
            />
            <button className="mini-btn primary" onClick={() => setShowAdd((v) => !v)}>
              {showAdd ? "收起" : "+ 添加连接器"}
            </button>
          </div>
          <p className="set-hint" style={{ marginBottom: 10 }}>
            默认全部 MCP 连接器按需激活（会话中由小E按需调用 activate_tools 加载，省 token）；开启右侧「常驻」则会每轮固定注入。
          </p>

          {showAdd && (
            <div style={{ marginBottom: 10 }}>
              <Card title="添加自定义 MCP" desc="填写 stdio 命令接入外部 MCP 服务器">
                <div className="set-row"><label>名称</label><input className="inp" value={name} onChange={(e) => setName(e.target.value)} placeholder="my-server" /></div>
                <div className="set-row"><label>可执行文件</label><input className="inp" value={command} onChange={(e) => setCommand(e.target.value)} placeholder="npx / python" /></div>
                <div className="set-row"><label>参数</label><input className="inp" value={args} onChange={(e) => setArgs(e.target.value)} placeholder="-y @modelcontextprotocol/server-xxx" /></div>
                <div className="set-row"><label>环境变量（K=V 每行）</label><textarea className="inp" rows={2} value={env} onChange={(e) => setEnv(e.target.value)} /></div>
                <div className="set-row"><label>工具白名单（逗号分隔）</label><input className="inp" value={include} onChange={(e) => setInclude(e.target.value)} /></div>
                <button className="mini-btn primary" onClick={submitAdd}>保存并接入</button>
              </Card>
            </div>
          )}

          {loading ? (
            <Skeleton rows={3} />
          ) : filtered.length === 0 ? (
            <Empty icon="🔌" text="暂无 MCP 连接器，内置核心工具已开箱即用" />
          ) : (
            <div style={{ display: "grid", gap: 8 }}>
              {filtered.map((s) => (
                <div key={s.name} className="ui-card" style={{ padding: 12 }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <strong>{s.name}</strong>
                      <Chip tone={s.mounted ? "ok" : undefined}>{s.mounted ? `已挂载 · ${s.tools.length} 工具` : "未挂载"}</Chip>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                      <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12 }}>
                        <span>挂载</span>
                        <Switch checked={s.enabled} onChange={(on) => void onMount(s, on)} />
                      </label>
                      {s.mounted && (
                        <label style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 12 }} title="开启后每轮固定注入此组 Schema">
                          <span>常驻</span>
                          <Switch checked={visible(s)} onChange={(on) => togglePinned(s, on)} />
                        </label>
                      )}
                      <button className="mini-btn" onClick={() => setExpanded(expanded === s.name ? null : s.name)}>
                        {expanded === s.name ? "收起" : "工具"}
                      </button>
                      {s.kind !== "builtin" && (
                        <button className="mini-btn danger" onClick={() => onDelete(s)}>删除</button>
                      )}
                    </div>
                  </div>
                  {expanded === s.name && (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginTop: 8 }}>
                      {s.tools.length ? s.tools.map((t) => <Chip key={t}>{t}</Chip>) : <span className="dim">无已注册工具</span>}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
