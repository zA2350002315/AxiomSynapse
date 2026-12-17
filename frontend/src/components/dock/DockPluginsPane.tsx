import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChevronLeft,
  Loader2,
  Plug,
  Plus,
  RefreshCw,
  Save,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import { delJson, getJson, postJson } from "../../lib/api";
import { askConfirm, toast } from "../../store/ui";

interface McpItem {
  name: string;
  enabled: boolean;
  connected?: boolean;
  tools?: string[];
  tool_count?: number;
  command?: string;
  args?: string[];
  url?: string;
  description?: string;
  source?: string;
}

interface SkillItem {
  name: string;
  description?: string;
  path?: string;
}

export function DockPluginsPane() {
  const [sub, setSub] = useState<"mcp" | "skills">("mcp");
  const [query, setQuery] = useState("");

  // MCP state
  const [mcps, setMcps] = useState<McpItem[]>([]);
  const [mcpLoading, setMcpLoading] = useState(true);
  const [mcpBusy, setMcpBusy] = useState<string | null>(null);
  const [addingMcp, setAddingMcp] = useState(false);
  const [newMcpName, setNewMcpName] = useState("");
  const [newMcpCmd, setNewMcpCmd] = useState("");
  const [newMcpUrl, setNewMcpUrl] = useState("");
  const [newMcpDesc, setNewMcpDesc] = useState("");

  // Skills state
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [skillsLoading, setSkillsLoading] = useState(false);
  const [editingSkill, setEditingSkill] = useState<{ name: string; body: string; isNew?: boolean } | null>(null);
  const [savingSkill, setSavingSkill] = useState(false);

  const loadMcps = useCallback(async () => {
    setMcpLoading(true);
    try {
      const data = await getJson<{ servers?: McpItem[] }>("/api/mcp");
      setMcps(Array.isArray(data?.servers) ? data.servers : []);
    } catch {
      setMcps([]);
    } finally {
      setMcpLoading(false);
    }
  }, []);

  const loadSkills = useCallback(async () => {
    setSkillsLoading(true);
    try {
      const data = await getJson<{ skills?: SkillItem[] }>("/api/skills");
      setSkills(Array.isArray(data?.skills) ? data.skills : []);
    } catch {
      setSkills([]);
    } finally {
      setSkillsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (sub === "mcp") void loadMcps();
    else void loadSkills();
  }, [sub, loadMcps, loadSkills]);

  const filteredMcps = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return mcps;
    return mcps.filter((m) =>
      `${m.name} ${m.description || ""} ${m.command || ""} ${m.url || ""}`.toLowerCase().includes(q),
    );
  }, [mcps, query]);

  const filteredSkills = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return skills;
    return skills.filter((s) => `${s.name} ${s.description || ""}`.toLowerCase().includes(q));
  }, [skills, query]);

  const handleToggleMcp = async (m: McpItem) => {
    setMcpBusy(m.name);
    try {
      await postJson("/api/mcp/toggle", { name: m.name, enabled: !m.enabled });
      toast(m.enabled ? `已停用 MCP：${m.name}` : `已启用 MCP：${m.name}`);
      await loadMcps();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "切换失败");
    } finally {
      setMcpBusy(null);
    }
  };

  const handleDeleteMcp = (m: McpItem) => {
    askConfirm(`确定删除 MCP 服务器「${m.name}」吗？`, async () => {
      setMcpBusy(m.name);
      try {
        await delJson(`/api/mcp?name=${encodeURIComponent(m.name)}`);
        toast(`已删除 MCP：${m.name}`);
        await loadMcps();
      } catch (e: unknown) {
        toast(e instanceof Error ? e.message : "删除失败");
      } finally {
        setMcpBusy(null);
      }
    });
  };

  const handleAddMcp = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newMcpName.trim();
    const cmdRaw = newMcpCmd.trim();
    const url = newMcpUrl.trim();
    if (!name || (!cmdRaw && !url)) {
      toast("请填写名称，以及启动命令或远程 URL 之一");
      return;
    }
    const parts = cmdRaw ? cmdRaw.split(/\s+/) : [];
    setMcpBusy("__add__");
    try {
      await postJson("/api/mcp", {
        name,
        command: parts[0] || undefined,
        args: parts.slice(1),
        url: url || undefined,
        description: newMcpDesc.trim(),
        enabled: true,
      });
      toast(`已添加并挂载 MCP：${name}`);
      setNewMcpName("");
      setNewMcpCmd("");
      setNewMcpUrl("");
      setNewMcpDesc("");
      setAddingMcp(false);
      await loadMcps();
    } catch (err: unknown) {
      toast(err instanceof Error ? err.message : "添加失败");
    } finally {
      setMcpBusy(null);
    }
  };

  const openSkillEditor = async (name: string) => {
    setSavingSkill(true);
    try {
      const data = await getJson<{ name?: string; body?: string; content?: string }>(
        `/api/skills/${encodeURIComponent(name)}`,
      );
      setEditingSkill({ name: data.name || name, body: data.body ?? data.content ?? "" });
    } catch (err: unknown) {
      toast(err instanceof Error ? err.message : "读取技能失败");
    } finally {
      setSavingSkill(false);
    }
  };

  const handleSaveSkill = async () => {
    if (!editingSkill) return;
    const name = editingSkill.name.trim();
    if (!name) {
      toast("请填写技能名称");
      return;
    }
    setSavingSkill(true);
    try {
      if (editingSkill.isNew) {
        await postJson("/api/skills", { name, body: editingSkill.body });
        toast(`已新建技能：${name}`);
      } else {
        await postJson(`/api/skills/${encodeURIComponent(name)}`, { body: editingSkill.body });
        toast(`已保存技能：${name}`);
      }
      setEditingSkill(null);
      await loadSkills();
    } catch (err: unknown) {
      toast(err instanceof Error ? err.message : "保存技能失败");
    } finally {
      setSavingSkill(false);
    }
  };

  const handleDeleteSkill = (s: SkillItem) => {
    askConfirm(`确定删除技能「${s.name}」吗？`, async () => {
      try {
        await delJson(`/api/skills/${encodeURIComponent(s.name)}`);
        toast(`已删除技能：${s.name}`);
        await loadSkills();
      } catch (err: unknown) {
        toast(err instanceof Error ? err.message : "删除技能失败");
      }
    });
  };

  if (sub === "skills" && editingSkill) {
    return (
      <div className="dock-file-view">
        <div className="codex-subbar">
          <button type="button" className="codex-mini-btn" onClick={() => setEditingSkill(null)}>
            <ChevronLeft size={13} /> 返回
          </button>
          {editingSkill.isNew ? (
            <input
              className="dock-url-input"
              value={editingSkill.name}
              onChange={(e) => setEditingSkill({ ...editingSkill, name: e.target.value })}
              placeholder="技能英文名（如 code-review）"
            />
          ) : (
            <span className="dock-subbar-path">{editingSkill.name}</span>
          )}
          <button type="button" className="codex-mini-btn primary" onClick={() => void handleSaveSkill()} disabled={savingSkill}>
            {savingSkill ? <Loader2 size={12} className="spin" /> : <Save size={12} />} 保存
          </button>
        </div>
        <textarea
          className="dock-code-editor"
          value={editingSkill.body}
          onChange={(e) => setEditingSkill({ ...editingSkill, body: e.target.value })}
          placeholder="输入 SKILL.md 内容…"
          spellCheck={false}
        />
      </div>
    );
  }

  return (
    <div className="dock-file-browser">
      <div className="codex-subbar">
        <div className="codex-seg">
          <button type="button" className={sub === "mcp" ? "active" : ""} onClick={() => setSub("mcp")}>
            <Plug size={12} /> MCP ({mcps.length})
          </button>
          <button type="button" className={sub === "skills" ? "active" : ""} onClick={() => setSub("skills")}>
            <Sparkles size={12} /> 技能 ({skills.length})
          </button>
        </div>
        <div style={{ marginLeft: "auto", display: "inline-flex", gap: 4 }}>
          {sub === "mcp" ? (
            <button type="button" className="codex-mini-btn" onClick={() => setAddingMcp((v) => !v)} title="添加 MCP">
              <Plus size={12} /> 新增
            </button>
          ) : (
            <button
              type="button"
              className="codex-mini-btn"
              onClick={() => setEditingSkill({ name: "", body: "---\nname: my-skill\ndescription: 简短描述\n---\n\n# 技能指令\n", isNew: true })}
              title="新建技能"
            >
              <Plus size={12} /> 新建
            </button>
          )}
          <button
            type="button"
            className="codex-mini-btn"
            onClick={() => (sub === "mcp" ? void loadMcps() : void loadSkills())}
            title="刷新"
          >
            <RefreshCw size={12} className={(sub === "mcp" ? mcpLoading : skillsLoading) ? "spin" : ""} />
          </button>
        </div>
      </div>

      <div className="codex-filter-bar">
        <Search size={13} />
        <input
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={sub === "mcp" ? "搜索 MCP 服务器…" : "搜索技能名称或描述…"}
        />
      </div>

      {sub === "mcp" && addingMcp && (
        <form className="codex-inline-form" onSubmit={handleAddMcp}>
          <input value={newMcpName} onChange={(e) => setNewMcpName(e.target.value)} placeholder="名称（如 github）*" />
          <input value={newMcpCmd} onChange={(e) => setNewMcpCmd(e.target.value)} placeholder="命令（如 npx -y @modelcontextprotocol/server-xxx）" />
          <input value={newMcpUrl} onChange={(e) => setNewMcpUrl(e.target.value)} placeholder="或 SSE/HTTP URL（与命令二选一）" />
          <input value={newMcpDesc} onChange={(e) => setNewMcpDesc(e.target.value)} placeholder="简介（可选）" />
          <div className="codex-inline-form-acts">
            <button type="button" className="codex-mini-btn" onClick={() => setAddingMcp(false)}>取消</button>
            <button type="submit" className="codex-mini-btn primary" disabled={mcpBusy === "__add__"}>
              {mcpBusy === "__add__" ? "挂载中…" : "保存并启用"}
            </button>
          </div>
        </form>
      )}

      <div className="dock-file-list">
        {sub === "mcp" ? (
          mcpLoading ? (
            <div className="dock-empty">加载 MCP 列表…</div>
          ) : filteredMcps.length === 0 ? (
            <div className="dock-empty">暂无匹配的 MCP 服务器</div>
          ) : (
            filteredMcps.map((m) => (
              <div key={m.name} className="dock-prog-row">
                <div className="dock-prog-info">
                  <div className="dock-prog-title">
                    <span className={`codex-dot ${m.enabled ? "on" : "off"}`} />
                    {m.name}
                    {typeof (m.tool_count ?? m.tools?.length) === "number" && (
                      <span className="codex-tag">{m.tool_count ?? m.tools?.length} 工具</span>
                    )}
                  </div>
                  <div className="dock-prog-meta">
                    {m.description || m.url || m.command || "自定义 MCP 连接器"}
                  </div>
                </div>
                <div className="codex-row-acts">
                  <button
                    type="button"
                    className="codex-mini-btn"
                    disabled={mcpBusy === m.name}
                    onClick={() => void handleToggleMcp(m)}
                  >
                    {m.enabled ? "停用" : "启用"}
                  </button>
                  <button
                    type="button"
                    className="codex-mini-btn danger"
                    disabled={mcpBusy === m.name}
                    onClick={() => handleDeleteMcp(m)}
                    title="删除"
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
            ))
          )
        ) : skillsLoading ? (
          <div className="dock-empty">加载技能列表…</div>
        ) : filteredSkills.length === 0 ? (
          <div className="dock-empty">暂无匹配技能，点右上角「新建」即可创建。</div>
        ) : (
          filteredSkills.map((s) => (
            <div key={s.name} className="dock-prog-row">
              <div className="dock-prog-info" style={{ cursor: "pointer" }} onClick={() => void openSkillEditor(s.name)}>
                <div className="dock-prog-title">{s.name}</div>
                <div className="dock-prog-meta">{s.description || "点击查看或编辑 SKILL.md"}</div>
              </div>
              <div className="codex-row-acts">
                <button type="button" className="codex-mini-btn" onClick={() => void openSkillEditor(s.name)}>编辑</button>
                <button type="button" className="codex-mini-btn danger" onClick={() => handleDeleteSkill(s)} title="删除">
                  <Trash2 size={12} />
                </button>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
