import { useEffect, useState } from "react";
import {
  deleteConnection,
  fetchModelsConfig,
  saveDefaultModel,
  setImageDefault,
} from "../../lib/api";
import type { ModelsConfig, ProviderDef } from "../../types";
import { toast, useUi } from "../../store/ui";
import { useConsole } from "../../store/console";
import ConnectionModal from "../ConnectionModal";

/* ================= 模型连接（统一版：chat + 生图同一列表） =================
   - 顶部：当前默认 chat 模型 + 默认生图模型
   - 每个连接：名称、URL、Key 状态、模型下拉（chat 点击设默认 / 🎨 生图模型点击设默认生图）
   - 生图不再独立 tab（ImagePane 已合并移除）：purpose:image 条目与 chat 同列展示 */
export default function ModelPane() {
  const [cfg, setCfg] = useState<ModelsConfig | null>(null);
  const [connOpen, setConnOpen] = useState(false);
  const [editing, setEditing] = useState<ProviderDef | null>(null);
  const askConfirm = useUi((s) => s.askConfirm);

  const load = () =>
    fetchModelsConfig().then(setCfg).catch(() => setCfg({ providers: {}, models: [] }));

  useEffect(() => {
    void load();
  }, []);

  if (!cfg) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const connections = Object.entries(cfg.providers)
    .map(([id, p]) => {
      const models = cfg.models.filter((m) => m.provider === id);
      return {
        id,
        name: p.name || id,
        base_url: p.base_url || "",
        hasKey: !!(p.api_key || p.env_key),
        envKey: p.env_key || "",
        chatModels: models.filter((m) => (m.purpose || "chat") !== "image")
          .map((m) => ({ id: m.id, label: m.label || m.model, purpose: m.purpose || "chat" })),
        imageModels: models.filter((m) => (m.purpose || "chat") === "image")
          .map((m) => ({ id: m.id, label: m.label || m.model, purpose: "image" })),
      };
    })
    .filter((c) => c.chatModels.length > 0 || c.imageModels.length > 0 || c.id === "comfyui" || c.base_url);

  const defaultLabel = (() => {
    if (!cfg.default_model) return "未设置";
    const m = cfg.models.find((x) => x.id === cfg.default_model);
    return m?.label || cfg.default_model;
  })();

  const imageDefaultLabel = (() => {
    if (!cfg.default_image_model) return "未设置";
    const m = cfg.models.find((x) => x.id === cfg.default_image_model);
    return m?.label || cfg.default_image_model;
  })();

  const setDefault = async (mid: string) => {
    await saveDefaultModel(mid);
    // 立即同步到当前聊天实际发出的 model，免刷新即时生效
    useConsole.getState().setModel(mid);
    toast("默认模型已更新");
    load();
  };

  const setImageDef = async (mid: string) => {
    await setImageDefault(mid);
    toast("默认生图模型已更新");
    load();
  };

  const delConn = (id: string, name: string, count: number) => {
    askConfirm(
      `删除「${name}」？将移除 ${count} 个模型。`,
      async () => {
        await deleteConnection(id);
        toast("已删除连接");
        load();
      },
    );
  };

  return (
    <div className="set-pane">
      <div className="set-head">
        <span>
          模型连接{" "}
          <span className="sub" title="ComfyUI 不再作为内置默认生图后端，由智能体通过 MCP 自搭工作流">
            对话默认：{defaultLabel} · 生图默认：{imageDefaultLabel}
            {cfg.default_image_model ? "" : "（ComfyUI 走 MCP 自搭工作流）"}
          </span>
        </span>
        <button
          className="w-edit"
          onClick={() => {
            setEditing(null);
            setConnOpen(true);
          }}
        >
          ➕ 添加连接
        </button>
      </div>
      <div className="tp-hint">
        选厂商预设 → 填 Key → 拉取模型列表；chat 与生图模型同列管理，点击设默认，🎨 标记为生图模型。
        当前 ComfyUI 不再作为内置默认生图后端，用户描述需求后由智能体通过 comfyui-mcp 工具自行搭建并运行工作流。
      </div>

      {connections.length === 0 && (
        <div className="tp-empty">
          还没有模型连接
          <br />
          点右上「添加连接」开始
        </div>
      )}

      {connections.map((c) => {
        const all = [...c.chatModels, ...c.imageModels];
        return (
        <div className="grp-card plain" key={c.id}>
          <div className="g-head" style={{ cursor: "default" }}>
            <span className="g-ic">🔌</span>
            <div className="g-info">
              <div className="g-name">{c.name}</div>
              <div className="g-desc">
                {c.base_url}
                {c.hasKey
                  ? c.envKey
                    ? ` · 🔑 env(${c.envKey})`
                    : " · 🔑 已配置"
                  : " · ⚠ 未配置 Key"}
              </div>
            </div>
            <button
              className="w-edit"
              onClick={() => {
                setEditing({
                  id: c.id,
                  name: c.name,
                  base_url: c.base_url,
                  env_key: c.envKey,
                } as ProviderDef);
                setConnOpen(true);
              }}
            >
              编辑
            </button>
            <button
              className="w-edit danger"
              onClick={() => delConn(c.id, c.name, all.length)}
              disabled={all.length === 0}
            >
              删除
            </button>
          </div>
          {all.length > 0 && (
            <div className="conn-models">
              {all.map((m) => {
                const isChat = m.purpose !== "image";
                const isDef = isChat ? cfg.default_model === m.id : cfg.default_image_model === m.id;
                return (
                  <div
                    className={"model-item" + (isDef ? " sel" : "")}
                    key={m.id}
                    onClick={() => (isChat ? setDefault(m.id) : setImageDef(m.id))}
                    title={isChat ? "点击设为默认对话模型" : "点击设为默认生图模型"}
                  >
                    <span className="m-radio" />
                    <div className="m-name" style={{ flex: 1 }}>
                      {isChat ? null : <span style={{ marginRight: 6 }}>🎨</span>}
                      {m.label}
                    </div>
                    {isDef && <span className="m-tag">{isChat ? "默认" : "生图默认"}</span>}
                  </div>
                );
              })}
            </div>
          )}
        </div>
        );
      })}

      {connOpen && (
        <ConnectionModal
          connection={editing}
          onClose={() => {
            setConnOpen(false);
            load();
          }}
        />
      )}
    </div>
  );
}
