import { useEffect, useState } from "react";
import {
  deleteConnection,
  fetchModelsConfig,
  saveDefaultModel,
} from "../../lib/api";
import type { ModelsConfig, ProviderDef } from "../../types";
import { toast, useUi } from "../../store/ui";
import { useConsole } from "../../store/console";
import ConnectionModal from "../ConnectionModal";

/* ================= 模型连接（极简版：单层连接 + 模型下拉） =================
   - 顶部：当前默认模型
   - 每个连接：名称、URL、Key 状态、模型下拉（设默认）、编辑/删除
   - 生图通道：保持独立 tab（ImagePane），本组件只管 chat */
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
      const chat = cfg.models.filter(
        (m) => m.provider === id && (m.purpose || "chat") !== "image",
      );
      return {
        id,
        name: p.name || id,
        base_url: p.base_url || "",
        hasKey: !!(p.api_key || p.env_key),
        envKey: p.env_key || "",
        chatModels: chat.map((m) => ({ id: m.id, label: m.label || m.model })),
      };
    })
    .filter((c) => c.chatModels.length > 0 || c.id === "comfyui" || c.base_url); // 保留有 chat 模型的连接

  const defaultLabel = (() => {
    if (!cfg.default_model) return "未设置";
    const m = cfg.models.find((x) => x.id === cfg.default_model);
    return m?.label || cfg.default_model;
  })();

  const setDefault = async (mid: string) => {
    await saveDefaultModel(mid);
    // 立即同步到当前聊天实际发出的 model，免刷新即时生效
    useConsole.getState().setModel(mid);
    toast("默认模型已更新");
    load();
  };

  const delConn = (id: string, name: string, count: number) => {
    askConfirm(
      `删除「${name}」？将移除 ${count} 个对话模型。`,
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
          <span className="sub">默认：{defaultLabel}</span>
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
        选厂商预设 → 填 Key → 拉取模型列表；现有连接可改 Key、删模型、切换默认。
      </div>

      {connections.length === 0 && (
        <div className="tp-empty">
          还没有模型连接
          <br />
          点右上「添加连接」开始
        </div>
      )}

      {connections.map((c) => (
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
              onClick={() => delConn(c.id, c.name, c.chatModels.length)}
              disabled={c.chatModels.length === 0}
            >
              删除
            </button>
          </div>
          {c.chatModels.length > 0 && (
            <div className="conn-models">
              {c.chatModels.map((m) => (
                <div
                  className={"model-item" + (cfg.default_model === m.id ? " sel" : "")}
                  key={m.id}
                  onClick={() => setDefault(m.id)}
                  title="点击设为默认"
                >
                  <span className="m-radio" />
                  <div className="m-name" style={{ flex: 1 }}>
                    {m.label}
                  </div>
                  {cfg.default_model === m.id && <span className="m-tag">默认</span>}
                </div>
              ))}
            </div>
          )}
        </div>
      ))}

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
