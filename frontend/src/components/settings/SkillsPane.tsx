import { useEffect, useMemo, useState } from "react";
import {
  createSkill,
  deleteSkill,
  fetchSkill,
  fetchSkills,
  importSkill,
  updateSkill,
} from "../../lib/api";
import type { SkillDetail, SkillMeta } from "../../types";
import { toast, askConfirm } from "../../store/ui";
import { SKILL_PRESETS, SKILL_CATEGORIES, type SkillPreset } from "./skillsPresets";

/* ================= 技能市场 =================
   - 我的技能：已安装的技能列表
   - 技能市场：预置技能模板，一键安装
   - 搜索 + 分类筛选
   - 卡片网格布局
   - 详情弹窗（Markdown 渲染 SKILL.md）
   - 创建/编辑弹窗 */

type ViewMode = "mine" | "market";

export default function SkillsPane() {
  const [data, setData] = useState<{ skills: SkillMeta[]; count: number } | null>(null);
  const [view, setView] = useState<ViewMode>("mine");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("all");
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [editing, setEditing] = useState<{ name: string; body: string; isNew: boolean } | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importTab, setImportTab] = useState<"git" | "text">("git");
  const [importUrl, setImportUrl] = useState("");
  const [pasteName, setPasteName] = useState("");
  const [pasteBody, setPasteBody] = useState("");
  const [installing, setInstalling] = useState<string | null>(null);

  const load = () => fetchSkills().then(setData).catch(() => setData({ skills: [], count: 0 }));
  useEffect(() => { void load(); }, []);

  const installedNames = useMemo(() => new Set((data?.skills ?? []).map((s) => s.name)), [data]);

  /* ===== 过滤 ===== */
  const filteredMine = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.skills ?? []).filter((s) => {
      if (q && !s.name.toLowerCase().includes(q) && !s.description.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [data, query]);

  const filteredMarket = useMemo(() => {
    const q = query.trim().toLowerCase();
    return SKILL_PRESETS.filter((p) => {
      if (category !== "all" && p.category !== category) return false;
      if (q && !p.name.toLowerCase().includes(q) && !p.description.toLowerCase().includes(q) && !p.tags.some((t) => t.toLowerCase().includes(q))) return false;
      return true;
    });
  }, [query, category]);

  /* ===== 操作 ===== */
  const viewDetail = async (name: string) => {
    try {
      const d = await fetchSkill(name);
      setDetail(d);
    } catch {
      toast("加载技能详情失败");
    }
  };

  const installPreset = async (preset: SkillPreset) => {
    if (installedNames.has(preset.name)) {
      toast("该技能已安装");
      return;
    }
    setInstalling(preset.name);
    try {
      await createSkill(preset.name, preset.body);
      toast(`已安装「${preset.name}」`);
      load();
    } catch {
      toast("安装失败");
    } finally {
      setInstalling(null);
    }
  };

  const doDelete = (name: string) => {
    askConfirm(`确定删除技能「${name}」？此操作不可恢复。`, async () => {
      await deleteSkill(name);
      toast("已删除");
      setDetail(null);
      load();
    });
  };

  const saveEdit = async () => {
    if (!editing) return;
    if (!editing.body.trim()) {
      toast("技能内容不能为空");
      return;
    }
    try {
      if (editing.isNew) {
        await createSkill(editing.name, editing.body);
        toast("已创建技能");
      } else {
        await updateSkill(editing.name, editing.body);
        toast("已更新技能");
      }
      setEditing(null);
      load();
    } catch {
      toast("保存失败");
    }
  };

  const doImport = async () => {
    if (!importUrl.trim()) return;
    try {
      await importSkill(importUrl.trim());
      toast("已导入技能");
      setImportUrl("");
      setImportOpen(false);
      load();
    } catch {
      toast("导入失败");
    }
  };

  const doImportText = async () => {
    if (!pasteName.trim() || !pasteBody.trim()) {
      toast("请填写技能名称和内容");
      return;
    }
    try {
      let body = pasteBody.trim();
      if (!body.startsWith("---")) {
        body = `---\ndescription: ${pasteName.trim()}\n---\n\n${body}`;
      }
      await createSkill(pasteName.trim().toLowerCase().replace(/[^a-z0-9-]/g, "-"), body);
      toast("已创建技能");
      setPasteName("");
      setPasteBody("");
      setImportOpen(false);
      load();
    } catch {
      toast("创建失败");
    }
  };

  const PRESET_REPOS = [
    { label: "官方技能库", url: "https://github.com/axiom-synapse/skills" },
    { label: "社区精选", url: "https://github.com/axiom-synapse/community-skills" },
    { label: "开发工具集", url: "https://github.com/axiom-synapse/dev-skills" },
  ];

  const createNew = () => {
    setEditing({
      name: "",
      body: `---\ndescription: 新技能描述\nauthor: \nversion: 1.0.0\n---\n\n# 新技能\n\n在这里描述技能的使用方法...\n`,
      isNew: true,
    });
  };

  /* ===== 渲染 ===== */
  return (
    <div className="set-pane">
      {/* 顶部工具栏 */}
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 14, flexWrap: "wrap" }}>
        {/* 视图切换 */}
        <div style={{ display: "flex", gap: 2, background: "var(--bg-secondary, #f3f4f6)", borderRadius: 8, padding: 3 }}>
          <button
            onClick={() => setView("mine")}
            style={{
              padding: "5px 14px", fontSize: 12, borderRadius: 6, border: "none", cursor: "pointer",
              background: view === "mine" ? "var(--bg1, #fff)" : "transparent",
              fontWeight: view === "mine" ? 600 : 400,
              boxShadow: view === "mine" ? "0 1px 3px rgba(0,0,0,0.1)" : "none",
            }}
          >
            📖 我的技能 ({data?.count ?? 0})
          </button>
          <button
            onClick={() => setView("market")}
            style={{
              padding: "5px 14px", fontSize: 12, borderRadius: 6, border: "none", cursor: "pointer",
              background: view === "market" ? "var(--bg1, #fff)" : "transparent",
              fontWeight: view === "market" ? 600 : 400,
              boxShadow: view === "market" ? "0 1px 3px rgba(0,0,0,0.1)" : "none",
            }}
          >
            🏪 技能市场 ({SKILL_PRESETS.length})
          </button>
        </div>

        {/* 搜索框 */}
        <input
          className="inp"
          placeholder="搜索技能..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ flex: 1, minWidth: 160, maxWidth: 280 }}
        />

        <div style={{ flex: 1 }} />

        {/* 操作按钮 */}
        <button className="c-ok" onClick={createNew} style={{ padding: "6px 14px", fontSize: 12 }}>
          + 新建
        </button>
        <button className="w-edit" onClick={() => setImportOpen(!importOpen)} style={{ padding: "6px 14px", fontSize: 12 }}>
          ⬇ 导入
        </button>
      </div>

      {/* 导入面板 */}
      {importOpen && (
        <div style={{ padding: 14, background: "var(--bg-secondary, #f9fafb)", borderRadius: 10, marginBottom: 14, border: "1px solid var(--border, #e5e7eb)" }}>
          {/* Tab 切换 */}
          <div style={{ display: "flex", gap: 2, marginBottom: 12, background: "var(--bg1, #fff)", borderRadius: 6, padding: 2, width: "fit-content" }}>
            <button
              onClick={() => setImportTab("git")}
              style={{
                padding: "4px 12px", fontSize: 12, borderRadius: 4, border: "none", cursor: "pointer",
                background: importTab === "git" ? "var(--bg-secondary, #f3f4f6)" : "transparent",
                fontWeight: importTab === "git" ? 600 : 400,
              }}
            >
              🔗 从 Git 导入
            </button>
            <button
              onClick={() => setImportTab("text")}
              style={{
                padding: "4px 12px", fontSize: 12, borderRadius: 4, border: "none", cursor: "pointer",
                background: importTab === "text" ? "var(--bg-secondary, #f3f4f6)" : "transparent",
                fontWeight: importTab === "text" ? 600 : 400,
              }}
            >
              📋 粘贴内容
            </button>
          </div>

          {/* Git 导入 */}
          {importTab === "git" && (
            <div>
              <div style={{ fontSize: 12, marginBottom: 8, opacity: 0.85 }}>从 Git 仓库导入技能包（含 SKILL.md 的仓库）</div>
              <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
                <input
                  className="inp"
                  placeholder="https://github.com/org/repo 或 https://.../SKILL.md"
                  value={importUrl}
                  onChange={(e) => setImportUrl(e.target.value)}
                  style={{ flex: 1 }}
                />
                <button className="c-ok" onClick={doImport} style={{ padding: "6px 16px", fontSize: 12 }}>导入</button>
              </div>
              <div style={{ fontSize: 11, opacity: 0.7, marginBottom: 6 }}>热门仓库（点击填充）：</div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {PRESET_REPOS.map((r) => (
                  <button
                    key={r.url}
                    onClick={() => setImportUrl(r.url)}
                    style={{
                      padding: "3px 10px", fontSize: 11, borderRadius: 4, border: "1px solid var(--border, #d1d5db)",
                      background: "var(--bg1, #fff)", cursor: "pointer", opacity: 0.8,
                    }}
                  >
                    {r.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* 文本粘贴导入 */}
          {importTab === "text" && (
            <div>
              <div style={{ fontSize: 12, marginBottom: 8, opacity: 0.85 }}>直接粘贴 SKILL.md 内容，快速创建技能</div>
              <input
                className="inp"
                placeholder="技能名称（如：my-custom-skill）"
                value={pasteName}
                onChange={(e) => setPasteName(e.target.value)}
                style={{ marginBottom: 8 }}
              />
              <textarea
                className="inp"
                rows={8}
                placeholder="粘贴 SKILL.md 内容（含 frontmatter 或纯文本均可）"
                value={pasteBody}
                onChange={(e) => setPasteBody(e.target.value)}
                style={{ fontFamily: "monospace", fontSize: 12, lineHeight: 1.6, marginBottom: 8 }}
              />
              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <button className="c-ok" onClick={doImportText} style={{ padding: "6px 16px", fontSize: 12 }}>创建技能</button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* 市场分类筛选 */}
      {view === "market" && (
        <div style={{ display: "flex", gap: 6, marginBottom: 14, flexWrap: "wrap" }}>
          {SKILL_CATEGORIES.map((c) => (
            <button
              key={c.id}
              onClick={() => setCategory(c.id)}
              style={{
                padding: "4px 12px", fontSize: 11, borderRadius: 12, border: "1px solid",
                cursor: "pointer", transition: "all 0.15s",
                background: category === c.id ? "var(--accent, #3b82f6)" : "transparent",
                borderColor: category === c.id ? "var(--accent, #3b82f6)" : "var(--border, #d1d5db)",
                color: category === c.id ? "#fff" : "inherit",
                opacity: category === c.id ? 1 : 0.7,
              }}
            >
              {c.icon} {c.label}
            </button>
          ))}
        </div>
      )}

      {/* 我的技能 - 列表 */}
      {view === "mine" && (
        <div>
          {!data ? (
            <div style={{ padding: 40, textAlign: "center", opacity: 0.7 }}>加载中...</div>
          ) : filteredMine.length === 0 ? (
            <div style={{ padding: 40, textAlign: "center" }}>
              <div style={{ fontSize: 40, marginBottom: 10 }}>📖</div>
              <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 4 }}>还没有技能</div>
              <div style={{ fontSize: 12, opacity: 0.8, marginBottom: 12 }}>去技能市场一键安装，或自己创建一个</div>
              <button className="c-ok" onClick={() => setView("market")} style={{ padding: "6px 16px", fontSize: 12 }}>
                逛逛技能市场
              </button>
            </div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 12 }}>
              {filteredMine.map((s) => (
                <SkillCard
                  key={s.name}
                  icon="📖"
                  name={s.name}
                  description={s.description}
                  tags={[s.trust === "thirdparty" ? "第三方" : "本地", ...(s.allowed_tools ? [s.allowed_tools] : [])]}
                  meta={`${s.lines} 行${s.usage && s.usage.hits != null ? ` · 命中 ${s.usage.hits} 次` : ""}`}
                  actions={
                    <>
                      <button className="w-edit" onClick={() => viewDetail(s.name)} style={{ fontSize: 11, padding: "3px 10px" }}>查看</button>
                      <button className="w-edit" onClick={() => { fetchSkill(s.name).then((d) => setEditing({ name: s.name, body: d.body, isNew: false })); }} style={{ fontSize: 11, padding: "3px 10px" }}>编辑</button>
                      <button className="w-edit danger" onClick={() => doDelete(s.name)} style={{ fontSize: 11, padding: "3px 10px" }}>删除</button>
                    </>
                  }
                />
              ))}
            </div>
          )}
        </div>
      )}

      {/* 技能市场 - 卡片网格 */}
      {view === "market" && (
        <div>
          {filteredMarket.length === 0 ? (
            <div style={{ padding: 40, textAlign: "center", opacity: 0.7 }}>没有匹配的技能</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 12 }}>
              {filteredMarket.map((p) => {
                const installed = installedNames.has(p.name);
                return (
                  <SkillCard
                    key={p.name}
                    icon={p.icon}
                    name={p.name}
                    description={p.description}
                    tags={p.tags}
                    meta={`${p.author} · v${p.version}`}
                    highlight={!installed}
                    actions={
                      installed ? (
                        <button className="w-edit" disabled style={{ fontSize: 11, padding: "3px 10px", opacity: 0.7, cursor: "default" }}>✓ 已安装</button>
                      ) : (
                        <button
                          className="c-ok"
                          onClick={() => installPreset(p)}
                          disabled={installing === p.name}
                          style={{ fontSize: 11, padding: "3px 12px" }}
                        >
                          {installing === p.name ? "安装中..." : "一键安装"}
                        </button>
                      )
                    }
                  />
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* 详情弹窗 */}
      {detail && (
        <Modal title={detail.name} onClose={() => setDetail(null)} width={680}>
          <div style={{ marginBottom: 12, display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <span style={{ fontSize: 11, padding: "2px 8px", borderRadius: 4, background: "var(--bg-secondary, #f3f4f6)" }}>
              {detail.trust === "thirdparty" ? "⚠️ 第三方" : "✅ 本地"}
            </span>
            {detail.license && <span style={{ fontSize: 11, opacity: 0.8 }}>📄 {detail.license}</span>}
            <span style={{ fontSize: 11, opacity: 0.8 }}>📏 {detail.lines} 行</span>
            {detail.allowed_tools && <span style={{ fontSize: 11, opacity: 0.8 }}>⚙ {detail.allowed_tools}</span>}
            {detail.usage && detail.usage.hits != null && detail.usage.hits > 0 && <span style={{ fontSize: 11, opacity: 0.8 }}>🎯 命中 {detail.usage.hits} 次</span>}
          </div>
          <div style={{ fontSize: 13, opacity: 0.8, marginBottom: 12, lineHeight: 1.6 }}>{detail.description}</div>
          <div style={{ border: "1px solid var(--border, #e5e7eb)", borderRadius: 8, overflow: "hidden" }}>
            <div style={{ padding: "6px 12px", background: "var(--bg-secondary, #f9fafb)", borderBottom: "1px solid var(--border, #e5e7eb)", fontSize: 11, fontWeight: 600, opacity: 0.85 }}>
              SKILL.md
            </div>
            <pre style={{ padding: 14, margin: 0, fontSize: 12, lineHeight: 1.6, overflow: "auto", maxHeight: 400, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
              {detail.body}
            </pre>
          </div>
          <div style={{ marginTop: 14, display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button className="w-edit danger" onClick={() => doDelete(detail.name)}>删除</button>
            <button className="w-edit" onClick={() => { setEditing({ name: detail.name, body: detail.body, isNew: false }); setDetail(null); }}>编辑</button>
            <button className="c-ok" onClick={() => setDetail(null)}>关闭</button>
          </div>
        </Modal>
      )}

      {/* 编辑/创建弹窗 */}
      {editing && (
        <Modal title={editing.isNew ? "新建技能" : `编辑：${editing.name}`} onClose={() => setEditing(null)} width={680}>
          {editing.isNew && (
            <div style={{ marginBottom: 12 }}>
              <label style={{ fontSize: 12, fontWeight: 600, display: "block", marginBottom: 4 }}>技能名称</label>
              <input
                className="inp"
                placeholder="my-skill（小写字母、数字、连字符）"
                value={editing.name}
                onChange={(e) => setEditing({ ...editing, name: e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-") })}
              />
            </div>
          )}
          <div style={{ marginBottom: 12 }}>
            <label style={{ fontSize: 12, fontWeight: 600, display: "block", marginBottom: 4 }}>
              SKILL.md 内容 <span style={{ fontWeight: 400, opacity: 0.7 }}>（frontmatter + 使用说明）</span>
            </label>
            <textarea
              className="inp"
              rows={18}
              value={editing.body}
              onChange={(e) => setEditing({ ...editing, body: e.target.value })}
              style={{ fontFamily: "monospace", fontSize: 12, lineHeight: 1.6 }}
            />
          </div>
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button className="w-edit" onClick={() => setEditing(null)}>取消</button>
            <button className="c-ok" onClick={saveEdit} disabled={editing.isNew && !editing.name.trim()}>
              {editing.isNew ? "创建" : "保存"}
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

/* ================= 技能卡片 ================= */
function SkillCard({ icon, name, description, tags, meta, actions, highlight }: {
  icon: string;
  name: string;
  description: string;
  tags: string[];
  meta: string;
  actions: React.ReactNode;
  highlight?: boolean;
}) {
  return (
    <div
      style={{
        padding: 14,
        borderRadius: 10,
        border: `1px solid ${highlight ? "var(--accent, #3b82f6)40" : "var(--border, #e5e7eb)"}`,
        background: "var(--bg1, #fff)",
        transition: "all 0.15s",
        display: "flex",
        flexDirection: "column",
        gap: 8,
      }}
      onMouseEnter={(e) => {
        e.currentTarget.style.boxShadow = "0 4px 12px rgba(0,0,0,0.08)";
        e.currentTarget.style.transform = "translateY(-2px)";
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.boxShadow = "none";
        e.currentTarget.style.transform = "translateY(0)";
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <span style={{ fontSize: 22 }}>{icon}</span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{name}</div>
          <div style={{ fontSize: 10, opacity: 0.7 }}>{meta}</div>
        </div>
      </div>
      <div style={{ fontSize: 12, opacity: 0.855, lineHeight: 1.5, display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden", minHeight: 36 }}>
        {description}
      </div>
      <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
        {tags.slice(0, 3).map((t, i) => (
          <span key={i} style={{ fontSize: 10, padding: "1px 6px", borderRadius: 3, background: "var(--bg-secondary, #f3f4f6)", opacity: 0.85 }}>
            {t}
          </span>
        ))}
      </div>
      <div style={{ display: "flex", gap: 6, marginTop: "auto", paddingTop: 4 }}>
        {actions}
      </div>
    </div>
  );
}

/* ================= 弹窗 ================= */
function Modal({ title, children, onClose, width = 560 }: {
  title: string;
  children: React.ReactNode;
  onClose: () => void;
  width?: number;
}) {
  return (
    <div
      style={{
        position: "fixed", inset: 0, background: "rgba(0,0,0,0.4)", zIndex: 1000,
        display: "flex", alignItems: "center", justifyContent: "center", padding: 20,
      }}
      onClick={onClose}
    >
      <div
        style={{
          background: "var(--bg1, #fff)", borderRadius: 12, padding: 20,
          width: "100%", maxWidth: width, maxHeight: "85vh", overflow: "auto",
          boxShadow: "0 20px 60px rgba(0,0,0,0.2)",
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 16 }}>
          <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>{title}</h3>
          <button onClick={onClose} style={{ background: "none", border: "none", fontSize: 18, cursor: "pointer", opacity: 0.7, padding: "0 4px" }}>×</button>
        </div>
        {children}
      </div>
    </div>
  );
}
