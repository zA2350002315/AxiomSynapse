import { useEffect, useState } from "react";
import {
  deleteImageBackend,
  fetchImageConfig,
  saveImageBackend,
  setImageDefault,
} from "../../lib/api";
import type { ImageBackend, ImageConfig } from "../../types";
import { toast } from "../../store/ui";

/* ================= 生图后端 =================
   列表 + 设为默认 + 增 / 改 / 删（内联表单）。 */
export default function ImagePane() {
  const [data, setData] = useState<ImageConfig | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState<Partial<ImageBackend>>({ backend: "openrouter" });

  const load = () =>
    fetchImageConfig().then(setData).catch(() => setData({ backends: {}, default: null }));

  useEffect(() => { void load(); }, []);

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const set = (k: keyof ImageBackend, v: unknown) => setForm((f) => ({ ...f, [k]: v }));

  const openAdd = () => {
    setAdding(true);
    setEditingId(null);
    setForm({ backend: "openrouter", name: "", base_url: "", model: "", env_key: "", checkpoint: "" });
  };

  const openEdit = (id: string) => {
    const b = data.backends[id];
    if (!b) return;
    setEditingId(id);
    setAdding(false);
    setForm({ ...b, id });
  };

  const close = () => {
    setAdding(false);
    setEditingId(null);
  };

  const submit = async () => {
    if (!form.name?.trim()) {
      toast("请填写名称");
      return;
    }
    try {
      await saveImageBackend(form as ImageBackend);
      toast(editingId ? "已更新后端" : "已添加后端");
      close();
      load();
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : e));
    }
  };

  const backends = Object.entries(data.backends);

  return (
    <div className="set-pane">
      <p className="set-hint">
        生图默认走子 Agent（imagecreater）。这里配置可选的生图后端（OpenRouter 图像通道 / 本地 ComfyUI）。
      </p>

      <button className="sess-btn" onClick={openAdd} style={{ background: "linear-gradient(120deg,#a06bff,#ff6fa8)" }}>
        <span className="b-ic">➕</span>
        <span className="b-t">
          <b>添加生图后端</b>
          <span>OpenRouter 或本地 ComfyUI</span>
        </span>
      </button>

      {(adding || editingId) && (
        <div className="inline-box">
          <div className="set-hint">{editingId ? "编辑后端：" + editingId : "新建生图后端"}</div>
          <select className="inp" value={form.backend} onChange={(e) => set("backend", e.target.value as ImageBackend["backend"])}>
            <option value="openrouter">OpenRouter（云端图像 API）</option>
            <option value="comfyui">ComfyUI（本地工作流）</option>
          </select>
          <input className="inp" placeholder="名称（如 openrouter_img）" value={form.name ?? ""} onChange={(e) => set("name", e.target.value)} />
          {form.backend === "openrouter" && (
            <>
              <input className="inp" placeholder="Base URL" value={form.base_url ?? ""} onChange={(e) => set("base_url", e.target.value)} />
              <input className="inp" placeholder="模型（如 google/gemini-3-pro-image）" value={form.model ?? ""} onChange={(e) => set("model", e.target.value)} />
              <input className="inp" placeholder="API Key 环境变量名" value={form.env_key ?? ""} onChange={(e) => set("env_key", e.target.value)} />
            </>
          )}
          {form.backend === "comfyui" && (
            <>
              <input className="inp" placeholder="ComfyUI 地址（如 http://127.0.0.1:8188）" value={form.base_url ?? ""} onChange={(e) => set("base_url", e.target.value)} />
              <input className="inp" placeholder="Checkpoint 名称（可选）" value={form.checkpoint ?? ""} onChange={(e) => set("checkpoint", e.target.value)} />
            </>
          )}
          <div className="row-btns">
            <button className="c-ok" onClick={submit}>
              保存
            </button>
            <button className="w-edit" onClick={close}>
              取消
            </button>
          </div>
        </div>
      )}

      {backends.length === 0 && !adding && <div className="tp-empty">还没有配置生图后端</div>}

      {backends.map(([id, b]) => (
        <div className="grp-card plain" key={id}>
          <div className="g-head">
            <span className="g-ic">🎨</span>
            <div className="g-info">
              <div className="g-name">
                {b.name || id}
                {data.default === id && <span className="m-tag">默认</span>}
              </div>
              <div className="g-desc">
                {b.backend}
                {b.model ? " · " + b.model : ""}
                {b.base_url ? " · " + b.base_url : ""}
              </div>
            </div>
            {data.default !== id && (
              <button className="w-edit" onClick={async () => { await setImageDefault(id); toast("已设为默认"); load(); }}>
                设为默认
              </button>
            )}
            <button className="w-edit" onClick={() => openEdit(id)}>
              编辑
            </button>
            <button className="w-edit danger" onClick={async () => { await deleteImageBackend(id); toast("已删除"); load(); }}>
              删除
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
