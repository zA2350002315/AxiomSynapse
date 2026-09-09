import { useEffect, useState } from "react";
import { Skeleton } from "../ui";
import {
  createSkill,
  deleteSkill,
  deletePlugin,
  fetchPlugins,
  fetchSkill,
  fetchSkills,
  importPlugin,
  importSkill,
  updateSkill,
} from "../../lib/api";
import type { PluginInfo } from "../../lib/api";
import type { SkillDetail, SkillMeta } from "../../types";
import { toast } from "../../store/ui";

/* ================= 技能库 =================
   新建 / 导入 / 查看 / 编辑 / 删除；Agent Plugins 1.0 插件导入。 */
export default function SkillsPane() {
  const [data, setData] = useState<{ skills: SkillMeta[]; count: number } | null>(null);
  const [preview, setPreview] = useState<SkillDetail | null>(null);
  const [editing, setEditing] = useState<{ name: string; body: string } | null>(null);
  const [newName, setNewName] = useState("");
  const [newBody, setNewBody] = useState("");
  const [importUrl, setImportUrl] = useState("");
  const [plugins, setPlugins] = useState<PluginInfo[] | null>(null);
  const [pluginUrl, setPluginUrl] = useState("");
  const [pluginOpen, setPluginOpen] = useState(false);

  const load = () => fetchSkills().then(setData).catch(() => setData({ skills: [], count: 0 }));
  const loadPlugins = () => fetchPlugins().then((d) => setPlugins(d.plugins)).catch(() => setPlugins([]));
  useEffect(() => { void load(); void loadPlugins(); }, []);


  const view = async (name: string) => {
    setPreview(await fetchSkill(name));
    setEditing(null);
  };
  const edit = async (name: string) => {
    const d = await fetchSkill(name);
    setEditing({ name, body: d.body });
    setPreview(null);
  };
  const saveEdit = async () => {
    if (!editing) return;
    await updateSkill(editing.name, editing.body);
    toast("已更新技能");
    setEditing(null);
    load();
  };
  const del = async (name: string) => {
    await deleteSkill(name);
    toast("已删除技能");
    load();
  };
  const create = async () => {
    if (!newName.trim()) {
      toast("请填写技能名称");
      return;
    }
    // 自动补 SKILL.md frontmatter（后端要求 description 必填）
    let body = newBody.trim();
    if (!body.startsWith("---")) {
      body = `---\ndescription: ${newName.trim()}\n---\n\n${body}`;
    }
    await createSkill(newName.trim(), body);
    toast("已创建技能");
    setNewName("");
    setNewBody("");
    load();
  };
  const doImport = async () => {
    if (!importUrl.trim()) return;
    await importSkill(importUrl.trim());
    toast("已导入技能");
    setImportUrl("");
    load();
  };
  const doImportPlugin = async () => {
    if (!pluginUrl.trim()) return;
    const r = await importPlugin(pluginUrl.trim());
    toast(r.hint || `已导入插件 ${r.plugin?.name ?? ""}`);
    setPluginUrl("");
    load();
    loadPlugins();
  };
  const delPlugin = async (name: string) => {
    await deletePlugin(name);
    toast(`已卸载插件 ${name}（其技能与 MCP 已移除）`);
    load();
    loadPlugins();
  };

  if (!data) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;

  return (
    <div className="set-pane">
      <div className="inline-box">
        <div className="set-hint">新建技能（SKILL.md 正文）</div>
        <input className="inp" placeholder="技能名称" value={newName} onChange={(e) => setNewName(e.target.value)} />
        <textarea className="inp" rows={5} placeholder="技能正文…" value={newBody} onChange={(e) => setNewBody(e.target.value)} />
        <div className="row-btns">
          <button className="c-ok" onClick={create}>
            创建
          </button>
        </div>
      </div>

      <div className="inline-box">
        <div className="set-hint">从 URL 导入技能</div>
        <input className="inp" placeholder="https://.../SKILL.md 或仓库地址" value={importUrl} onChange={(e) => setImportUrl(e.target.value)} />
        <div className="row-btns">
          <button className="c-ok" onClick={doImport}>
            导入
          </button>
        </div>
      </div>

      {/* Agent Plugins 1.0 插件导入 */}
      <div className="grp-card plain" style={{ marginTop: 10 }}>
        <div className="g-head" onClick={() => setPluginOpen(!pluginOpen)} style={{ cursor: "pointer" }}>
          <span className="g-ic">🧩</span>
          <div className="g-info">
            <div className="g-name">Agent Plugins 1.0 插件</div>
            <div className="g-desc">可移植插件包（技能 + MCP 服务器统一打包）</div>
          </div>
          <span className="g-desc">{pluginOpen ? "▾" : "▸"} {plugins?.length ?? 0} 个</span>
        </div>
        {pluginOpen && (
          <div style={{ padding: "0 13px 13px" }}>
            <div className="set-hint">从 git 仓库导入插件：技能自动入技能库（thirdparty 须审批），stdio MCP 重启后挂载；streamable-http/sse 暂不支持</div>
            <input className="inp" placeholder="https://github.com/org/my-plugin.git" value={pluginUrl} onChange={(e) => setPluginUrl(e.target.value)} />
            <div className="row-btns">
              <button className="c-ok" onClick={doImportPlugin}>导入插件</button>
            </div>
            {plugins && plugins.length > 0 && (
              <div style={{ marginTop: 10 }}>
                {plugins.map((p) => (
                  <div className="grp-card plain" key={p.name}>
                    <div className="g-head">
                      <span className="g-ic">📦</span>
                      <div className="g-info">
                        <div className="g-name">{p.name} <span className="g-desc">@{p.version}</span></div>
                        <div className="g-desc">
                          {p.description || ""}
                          {p.license && <span className="g-chip">{p.license}</span>}
                          {" "}技能 {p.skills?.length ?? 0} · MCP {p.mcp_servers?.length ?? 0}
                          {p.skipped && p.skipped.length > 0 && <span className="g-desc"> · 跳过 {p.skipped.join("、")}</span>}
                        </div>
                      </div>
                      <button className="w-edit danger" onClick={() => delPlugin(p.name)}>卸载</button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="set-head">
        <span>技能库（{data.count}）</span>
      </div>
      {data.skills.length === 0 && <div className="tp-empty">还没有技能</div>}
      {data.skills.map((s) => (
        <div className="grp-card plain" key={s.name}>
          <div className="g-head">
            <span className="g-ic">📖</span>
            <div className="g-info">
              <div className="g-name">
                {s.name}
                {s.trust === "thirdparty" && <span className="g-dead">第三方</span>}
              </div>
              <div className="g-desc">
                {s.description} · {s.lines} 行
                {s.source === "distill" && <span className="g-chip" title="任务成功后自动蒸馏生成">🧪 蒸馏</span>}
                {s.license && <span className="g-chip">{s.license}</span>}
                {s.allowed_tools && <span className="g-chip" title={s.allowed_tools}>⚙ {s.allowed_tools}</span>}
                {s.usage && (s.usage.hits ?? 0) > 0 &&
                  <span className="g-chip" title="被加载使用次数">命中 {s.usage.hits} 次</span>}
              </div>
            </div>
            <button className="w-edit" onClick={() => view(s.name)}>
              查看
            </button>
            <button className="w-edit" onClick={() => edit(s.name)}>
              编辑
            </button>
            <button className="w-edit danger" onClick={() => del(s.name)}>
              删除
            </button>
          </div>
        </div>
      ))}

      {preview && (
        <div className="inline-box">
          <div className="set-hint">
            {preview.name} · {preview.lines} 行 {preview.error ? "· ⚠ " + preview.error : ""}
          </div>
          <div className="skill-prev">
            <pre>{preview.body}</pre>
          </div>
          <div className="row-btns">
            <button className="w-edit" onClick={() => setPreview(null)}>
              关闭
            </button>
          </div>
        </div>
      )}

      {editing && (
        <div className="inline-box">
          <div className="set-hint">编辑：{editing.name}</div>
          <textarea className="inp" rows={12} value={editing.body} onChange={(e) => setEditing({ ...editing, body: e.target.value })} />
          <div className="row-btns">
            <button className="c-ok" onClick={saveEdit}>
              保存
            </button>
            <button className="w-edit" onClick={() => setEditing(null)}>
              取消
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
