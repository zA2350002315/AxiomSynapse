import { useEffect, useMemo, useState } from "react";
import { createSkill, deleteSkill, fetchSkill, fetchSkills, importSkill, updateSkill } from "../../lib/api";
import type { SkillDetail, SkillMeta } from "../../types";
import { toast, askConfirm } from "../../store/ui";

export default function SkillsPane() {
  const [data, setData] = useState<{ skills: SkillMeta[]; count: number } | null>(null);
  const [query, setQuery] = useState("");
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [editing, setEditing] = useState<{ name: string; body: string; isNew: boolean } | null>(null);
  const [importUrl, setImportUrl] = useState("");
  const [importOpen, setImportOpen] = useState(false);

  const load = () => fetchSkills().then(setData).catch(() => setData({ skills: [], count: 0 }));
  useEffect(() => { void load(); }, []);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.skills ?? []).filter(
      (s) => !q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q),
    );
  }, [data, query]);

  const viewDetail = async (name: string) => {
    try { setDetail(await fetchSkill(name)); } catch { toast("加载技能详情失败"); }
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
    if (!editing || !editing.body.trim()) { toast("技能内容不能为空"); return; }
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
    } catch { toast("保存失败"); }
  };

  const doImport = async () => {
    if (!importUrl.trim()) return;
    try {
      await importSkill(importUrl.trim());
      toast("已导入技能");
      setImportUrl("");
      setImportOpen(false);
      load();
    } catch { toast("导入失败"); }
  };

  return (
    <div className="set-pane">
      <div style={{ display: "flex", alignItems: "center", gap: 8, margin: "10px 0", flexWrap: "wrap" }}>
        <input
          className="inp"
          style={{ flex: 1, minWidth: 160 }}
          placeholder="搜索本地 SKILL.md…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <button className="mini-btn" onClick={() => setImportOpen((v) => !v)}>Git 导入</button>
        <button
          className="mini-btn primary"
          onClick={() => setEditing({ name: "", body: "---\ndescription: 新技能\n---\n\n# 技能说明\n", isNew: true })}
        >
          + 新建技能
        </button>
      </div>

      {importOpen && (
        <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
          <input
            className="inp"
            style={{ flex: 1 }}
            placeholder="输入 Git 仓库或 SKILL.md 地址"
            value={importUrl}
            onChange={(e) => setImportUrl(e.target.value)}
          />
          <button className="mini-btn primary" onClick={() => void doImport()}>导入</button>
        </div>
      )}

      {filtered.length === 0 ? (
        <div className="dim" style={{ padding: 20, textAlign: "center", fontSize: 13 }}>
          暂无本地技能，可点击「新建技能」或直接在 skills/ 目录放置 SKILL.md
        </div>
      ) : (
        <div style={{ display: "grid", gap: 8 }}>
          {filtered.map((s) => (
            <div key={s.name} className="ui-card" style={{ padding: 12 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <strong>{s.name}</strong>
                <div style={{ display: "flex", gap: 6 }}>
                  <button className="mini-btn" onClick={() => void viewDetail(s.name)}>查看 / 编辑</button>
                  <button className="mini-btn danger" onClick={() => doDelete(s.name)}>删除</button>
                </div>
              </div>
              <div className="dim" style={{ fontSize: 12, marginTop: 4 }}>{s.description || "（无描述）"}</div>
            </div>
          ))}
        </div>
      )}

      {detail && (
        <div className="settings-dialog-mask" onClick={() => setDetail(null)}>
          <div className="settings-dialog" style={{ width: "min(620px, 92vw)", padding: 18 }} onClick={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <strong>{detail.name}</strong>
              <div style={{ display: "flex", gap: 6 }}>
                <button className="mini-btn" onClick={() => { setEditing({ name: detail.name, body: detail.body, isNew: false }); setDetail(null); }}>编辑</button>
                <button className="mini-btn" onClick={() => setDetail(null)}>关闭</button>
              </div>
            </div>
            <pre style={{ maxHeight: "60vh", overflow: "auto", fontSize: 12, whiteSpace: "pre-wrap" }}>{detail.body}</pre>
          </div>
        </div>
      )}

      {editing && (
        <div className="settings-dialog-mask" onClick={() => setEditing(null)}>
          <div className="settings-dialog" style={{ width: "min(620px, 92vw)", padding: 18 }} onClick={(e) => e.stopPropagation()}>
            <strong style={{ display: "block", marginBottom: 10 }}>{editing.isNew ? "新建技能" : `编辑 ${editing.name}`}</strong>
            {editing.isNew && (
              <input
                className="inp"
                style={{ width: "100%", marginBottom: 8 }}
                placeholder="技能名（小写字母/数字/连字符）"
                value={editing.name}
                onChange={(e) => setEditing({ ...editing, name: e.target.value })}
              />
            )}
            <textarea
              className="inp"
              rows={14}
              style={{ width: "100%", fontFamily: "monospace", fontSize: 12 }}
              value={editing.body}
              onChange={(e) => setEditing({ ...editing, body: e.target.value })}
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 10 }}>
              <button className="mini-btn" onClick={() => setEditing(null)}>取消</button>
              <button className="mini-btn primary" onClick={() => void saveEdit()}>保存</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
