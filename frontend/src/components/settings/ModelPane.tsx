import { useEffect, useState } from "react";
import { deleteConnection, deleteModel, fetchModelsConfig, saveDefaultModel } from "../../lib/api";
import { askConfirm, toast } from "../../store/ui";
import { useConsole } from "../../store/console";
import type { ModelsConfig, ProviderDef } from "../../types";
import ConnectionModal from "../ConnectionModal";
import { Card, Chip, Empty, Skeleton } from "../ui";
import { LocalLlmStatusBar, LocalLlmManager } from "./LocalLlmPane";

/* ================= 模型设置 =================
   模型列表：已启用模型，设默认/删除
   本地推理：顶部紧凑状态栏，点击「管理」弹窗操作
   连接管理：API 连接与密钥，编辑/删除
   新增模型/连接统一走弹窗 */
export default function ModelPane({ view = "models" }: { view?: "models" | "connections" }) {
  const [cfg, setCfg] = useState<ModelsConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [connOpen, setConnOpen] = useState(false);
  const [connEditing, setConnEditing] = useState<ProviderDef | null>(null);
  const [localMgrOpen, setLocalMgrOpen] = useState(false);
  const [defaultingId, setDefaultingId] = useState<string | null>(null);
  const [setDefaultErr, setSetDefaultErr] = useState("");
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [deletingConnId, setDeletingConnId] = useState<string | null>(null);

  const load = () => {
    setLoading(true);
    fetchModelsConfig()
      .then((value) => { setCfg(value); setLoadError(""); })
      .catch(() => setLoadError("模型配置读取失败，请检查连接后重试。"))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    void load();
  }, []);

  const chatModels = (cfg?.models ?? []).filter((m) => (m.purpose || "chat") !== "image");
  const imageModels = (cfg?.models ?? []).filter((m) => m.purpose === "image");
  const providers = cfg ? Object.entries(cfg.providers) : [];

  const openNew = () => {
    setConnEditing(null);
    setConnOpen(true);
  };

  const openEdit = (pid: string, p: ProviderDef) => {
    setConnEditing({
      id: pid,
      name: p.name || pid,
      base_url: p.base_url || "",
      env_key: p.env_key || "",
      wire_api: p.wire_api,
    } as ProviderDef);
    setConnOpen(true);
  };

  const setDefault = (id: string) => {
    setDefaultingId(id);
    setSetDefaultErr("");
    saveDefaultModel(id)
      .then((updated) => {
        setCfg(updated);
        void useConsole.getState().syncDefaultModel();
      })
      .catch((e) => setSetDefaultErr(e?.message || "设置失败"))
      .finally(() => setDefaultingId(null));
  };

  const clearDefault = () => {
    setDefaultingId("");
    setSetDefaultErr("");
    saveDefaultModel("")
      .then((updated) => {
        setCfg(updated);
        useConsole.getState().setModel("", "未配置模型");
        void useConsole.getState().syncDefaultModel();
      })
      .catch((e) => setSetDefaultErr(e?.message || "取消默认模型失败"))
      .finally(() => setDefaultingId(null));
  };

  const removeModel = (id: string, label: string) => askConfirm(
    `删除模型「${label}」？删除后需要重新添加才能使用。`,
    async () => {
      setDeletingId(id);
      try {
        await deleteModel(id);
        if (useConsole.getState().settings.model === id) {
          useConsole.getState().setModel("", "未配置模型");
        }
        load();
        void useConsole.getState().syncDefaultModel();
      } catch (e: any) {
        toast(`删除失败：${e?.message || e}`);
      } finally {
        setDeletingId(null);
      }
    },
  );

  const removeConnection = (id: string, label: string) => askConfirm(
    `删除连接「${label}」？其对话模型也会移除；生图模型会保留。`,
    async () => {
      setDeletingConnId(id);
      try {
        const removedIds = chatModels.filter((m) => m.provider === id).map((m) => m.id);
        await deleteConnection(id);
        if (removedIds.includes(useConsole.getState().settings.model)) {
          useConsole.getState().setModel("", "未配置模型");
        }
        load();
        void useConsole.getState().syncDefaultModel();
      } catch (e: any) {
        toast(`删除失败：${e?.message || e}`);
      } finally {
        setDeletingConnId(null);
      }
    },
  );

  return (
    <div className="set-pane">
      {loadError && <div role="alert" className="set-row">{loadError} <button type="button" onClick={load}>重试</button></div>}
      {view === "models" && (
        <>
          {/* 本地推理紧凑状态栏 */}
          <LocalLlmStatusBar onOpenManager={() => setLocalMgrOpen(true)} />
          {setDefaultErr && (
            <div style={{ color: "#c0392b", fontSize: 13, margin: "6px 2px" }}>{setDefaultErr}</div>
          )}

          <Card
            title="已启用模型"
            desc={!cfg && loadError ? "模型配置暂不可用" : `${cfg?.default_model ? `默认：${chatModels.find((m) => m.id === cfg.default_model)?.label || cfg.default_model}` : "未设置默认模型；聊天前请选择一个模型"} · 共 ${chatModels.length} 个对话模型${imageModels.length > 0 ? `，${imageModels.length} 个生图模型` : ""}`}
            actions={<button className="mini-btn primary" onClick={openNew}>＋ 新增模型</button>}
          >
            {loading ? (
              <Skeleton rows={3} />
            ) : !cfg && loadError ? null : chatModels.length === 0 ? (
              <Empty icon="🧠" text="还没有模型，点右上角「新增模型」开始接入" />
            ) : (
              chatModels.map((m) => {
                const isDefault = m.id === cfg?.default_model;
                return (
                  <div className={"set-pane model-config-item" + (isDefault ? " is-default" : "")} key={m.id} style={{ marginBottom: 8 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span style={{ fontWeight: 600 }}>{m.label || m.model}</span>
                      {isDefault && <Chip tone="ok">默认</Chip>}
                      <Chip>{m.provider}</Chip>
                      {m.max_tokens && <Chip>{m.max_tokens} tok</Chip>}
                    </div>
                    <div className="dim" style={{ fontSize: 12, marginTop: 2 }}>
                      模型 ID：{m.model}
                    </div>
                    <div className="dim" style={{ fontSize: 12, marginTop: 4 }}>
                      上下文：{(m.context_window ?? m.detected_context_window)?.toLocaleString() ?? "未识别，使用兜底预算"}
                      {(m.context_window ?? m.detected_context_window) ? " token" : ""}
                      {m.effective_context_tokens != null && ` · ${m.effective_context_tokens.toLocaleString()} token 时整理历史`}
                    </div>
                    <div className="dim" style={{ fontSize: 12, marginTop: 4 }}>在对话输入框旁的「上下文」中调整</div>
                    <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                      {!isDefault && (
                        <button className="mini-btn" disabled={defaultingId === m.id} onClick={() => setDefault(m.id)}>{defaultingId === m.id ? "设置中…" : "设为默认"}</button>
                      )}
                      {isDefault && <button className="mini-btn" disabled={defaultingId !== null} onClick={clearDefault}>{defaultingId === "" ? "处理中…" : "取消默认"}</button>}
                      <button className="mini-btn" onClick={() => openEdit(m.provider, cfg?.providers[m.provider] || {})}>编辑连接</button>
                      <button className="mini-btn danger" disabled={deletingId === m.id} onClick={() => removeModel(m.id, m.label || m.model)}>{deletingId === m.id ? "删除中…" : "删除模型"}</button>
                    </div>
                  </div>
                );
              })
            )}
          </Card>

          {imageModels.length > 0 && (
            <Card title="生图模型" desc={`共 ${imageModels.length} 个`}>
              {imageModels.map((m) => (
                <div className="set-pane" key={m.id} style={{ marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span style={{ fontWeight: 600 }}>{m.label || m.model}</span>
                    {m.id === cfg?.default_image_model && <Chip tone="ok">默认生图</Chip>}
                    <Chip>{m.provider}</Chip>
                  </div>
                </div>
              ))}
            </Card>
          )}
        </>
      )}

      {view === "connections" && (
        <Card
          title="连接管理"
          desc={!cfg && loadError ? "连接配置暂不可用" : `共 ${providers.length} 个 API 连接`}
          actions={<button className="mini-btn primary" onClick={openNew}>＋ 新增连接</button>}
        >
          {loading ? (
            <Skeleton rows={3} />
          ) : !cfg && loadError ? null : providers.length === 0 ? (
            <Empty icon="🔑" text="还没有连接，点右上角「新增连接」开始接入" />
          ) : (
            providers.map(([pid, p]) => {
              const modelCount = chatModels.filter((m) => m.provider === pid).length;
              return (
                <div className="set-pane model-config-item" key={pid} style={{ marginBottom: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <span style={{ fontWeight: 600 }}>{p.name || pid}</span>
                    <Chip>{modelCount} 个模型</Chip>
                    {p.wire_api && <Chip>{p.wire_api}</Chip>}
                  </div>
                  <div className="dim" style={{ fontSize: 12, marginTop: 2, wordBreak: "break-all" }}>
                    {p.base_url || "（未设置 base_url）"}
                  </div>
                  <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                    <button className="mini-btn" onClick={() => openEdit(pid, p)}>编辑 Key</button>
                    <button className="mini-btn danger" disabled={deletingConnId === pid} onClick={() => removeConnection(pid, p.name || pid)}>{deletingConnId === pid ? "删除中…" : "删除连接"}</button>
                  </div>
                </div>
              );
            })
          )}
        </Card>
      )}

      {connOpen && (
        <ConnectionModal
          connection={connEditing}
          onClose={() => {
            setConnOpen(false);
            setConnEditing(null);
            void load();
          }}
        />
      )}

      {/* 本地推理管理弹窗 */}
      {localMgrOpen && (
        <div
          className="settings-dialog-mask"
          onClick={() => setLocalMgrOpen(false)}
        >
          <div
            className="settings-dialog"
            style={{
              width: "min(560px, 90vw)",
              maxHeight: "85vh",
              overflow: "hidden",
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              padding: "14px 18px",
              borderBottom: "1px solid var(--border, #e5e7eb)",
            }}>
              <span style={{ fontWeight: 600, fontSize: 15 }}>本地推理管理</span>
              <button
                onClick={() => setLocalMgrOpen(false)}
                style={{
                  background: "none",
                  border: "none",
                  fontSize: 18,
                  cursor: "pointer",
                  opacity: 0.5,
                  padding: "4px 8px",
                }}
              >
                ✕
              </button>
            </div>
            <div style={{ padding: "14px 18px", overflowY: "auto", maxHeight: "calc(85vh - 52px)" }}>
              <LocalLlmManager />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
