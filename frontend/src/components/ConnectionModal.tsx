import { useEffect, useMemo, useState } from "react";
import type { ConnectionDef, ProviderDef } from "../types";
import { saveConnection, discoverModels } from "../lib/api";
import { toast } from "../store/ui";
import { PROVIDER_PRESETS, findPreset } from "../lib/providerPresets";

/* ================= 模型连接弹窗（极简版：选厂商预设 → 填 Key → 拉取勾选） =================
   - 选厂商预设：自动填 base_url / env_key / wire_api
   - 编辑模式：可改 Key / Base URL，但厂商锁定（id/name 不可改）
   - 拉取模型后：单层 checkbox + 搜索 + 全选/全不选/反选 */
function slug(s: string): string {
  return (
    s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "conn"
  );
}

export default function ConnectionModal({
  connection,
  onClose,
}: {
  connection: ProviderDef | null;
  onClose: () => void;
}) {
  const isEdit = !!connection?.id;
  // 编辑模式：锁定到原 provider id；新增：默认 openrouter
  const initialPreset = isEdit ? "custom" : "openrouter";
  const [presetId, setPresetId] = useState(initialPreset);
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [wireApi, setWireApi] = useState<"chat" | "responses" | "anthropic">("chat");

  const [discovered, setDiscovered] = useState<string[]>([]);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState("");

  useEffect(() => {
    if (connection) {
      setName(connection.name || connection.id || "");
      setBaseUrl(connection.base_url || "");
      setApiKey(""); // 编辑不回显 key（防明文泄露 + 避免误清空）
      setWireApi((connection.wire_api as "chat" | "responses" | "anthropic") || "chat");
      // 推断匹配哪个预设
      const matched = PROVIDER_PRESETS.find(
        (p) => p.id !== "custom" && p.base_url === (connection.base_url || ""),
      );
      setPresetId(matched?.id || "custom");
      setDiscovered([]);
      setChecked({});
      setFilter("");
    }
  }, [connection]);

  // 切预设：自动填字段
  const onPresetChange = (id: string) => {
    setPresetId(id);
    const p = findPreset(id);
    if (p && p.id !== "custom") {
      if (!isEdit) setName(p.name);
      setBaseUrl(p.base_url || "");
      setWireApi(p.wire_api);
    }
  };

  const doDiscover = async () => {
    if (!baseUrl.trim()) {
      toast("请先填 Base URL");
      return;
    }
    setLoading(true);
    try {
      const r = await discoverModels(baseUrl.trim(), apiKey.trim());
      const list = (r.models || []).filter(Boolean);
      setDiscovered(list);
      setChecked(Object.fromEntries(list.map((m) => [m, true])));
      if (list.length === 0) toast("未发现模型（端点可能不支持 /models）");
      else toast(`发现 ${list.length} 个模型（已全选）`);
    } catch (e) {
      toast("拉取失败：" + (e instanceof Error ? e.message : e));
    } finally {
      setLoading(false);
    }
  };

  const selected = useMemo(
    () => discovered.filter((m) => checked[m]),
    [discovered, checked],
  );
  const filtered = useMemo(
    () =>
      discovered.filter((m) =>
        m.toLowerCase().includes(filter.trim().toLowerCase()),
      ),
    [discovered, filter],
  );
  const selectAll = () =>
    setChecked(Object.fromEntries(discovered.map((m) => [m, true])));
  const clearAll = () => setChecked({});
  const invert = () =>
    setChecked(Object.fromEntries(discovered.map((m) => [m, !checked[m]])));

  const save = async () => {
    if (!name.trim()) {
      toast("请填写连接名称");
      return;
    }
    if (!baseUrl.trim()) {
      toast("请填写 Base URL");
      return;
    }
    const models = selected;
    if (models.length === 0) {
      toast("请先拉取模型列表并至少勾选 1 个");
      return;
    }
    const id = isEdit ? (connection!.id as string) : slug(name);
    const payload: ConnectionDef = {
      id,
      name: name.trim(),
      base_url: baseUrl.trim(),
      api_key: apiKey.trim(),
      wire_api: wireApi,
      models,
    };
    try {
      await saveConnection(payload);
      toast(`已保存：${name}（${models.length} 个模型）`);
      onClose();
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : e));
    }
  };

  const currentPreset = findPreset(presetId);

  return (
    <div className="modal-mask center show">
      <div className="modal-lg" style={{ height: "auto", maxHeight: "86vh", overflowY: "auto" }}>
        <div className="modal-head">
          <h2>
            <span className="ic">🔌</span> {isEdit ? "编辑连接" : "添加模型连接"}
          </h2>
          <button className="modal-x" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="set-pane">
          <div className="set-row">
            <label>厂商预设</label>
            <select
              className="inp"
              value={presetId}
              disabled={isEdit}
              onChange={(e) => onPresetChange(e.target.value)}
            >
              {PROVIDER_PRESETS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
            {currentPreset?.hint && (
              <div className="foot-hint" style={{ marginTop: 4 }}>
                💡 Key 位置：{currentPreset.hint}
              </div>
            )}
          </div>

          <div className="set-row">
            <label>连接名称</label>
            <input
              className="inp"
              value={name}
              disabled={isEdit}
              onChange={(e) => setName(e.target.value)}
              placeholder="OpenRouter"
            />
          </div>

          <div className="set-row">
            <label>Base URL（OpenAI 兼容，通常含 /v1）</label>
            <input
              className="inp"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://openrouter.ai/api/v1"
            />
          </div>

          <div className="set-row">
            <label>
              API Key{isEdit ? "（留空则沿用已保存的 Key）" : ""}
            </label>
            <input
              className="inp"
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="sk-…"
              autoFocus={!isEdit}
            />
          </div>

          <div className="set-row">
            <label>端点类型</label>
            <select
              className="inp"
              value={wireApi}
              onChange={(e) =>
                setWireApi(e.target.value as "chat" | "responses" | "anthropic")
              }
            >
              <option value="chat">OpenAI 兼容 (chat completions)</option>
              <option value="responses">OpenAI Responses API</option>
              <option value="anthropic">Anthropic 原生 (/v1/messages)</option>
            </select>
          </div>

          <div
            className="set-row"
            style={{ flexDirection: "row", alignItems: "center", gap: 8 }}
          >
            <button className="w-edit" onClick={doDiscover} disabled={loading}>
              {loading ? "拉取中…" : "🔄 拉取模型列表"}
            </button>
            <span className="foot-hint">
              {discovered.length > 0
                ? `已发现 ${discovered.length} 个（已选 ${selected.length}）`
                : "调 /v1/models 自动发现"}
            </span>
          </div>

          {discovered.length > 0 && (
            <div className="conn-pick-wrap">
              <div className="conn-pick-head">
                <input
                  className="conn-search"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="🔍 搜索模型…"
                />
                <button type="button" className="mini-btn" onClick={selectAll}>
                  全选
                </button>
                <button type="button" className="mini-btn" onClick={invert}>
                  反选
                </button>
                <button type="button" className="mini-btn" onClick={clearAll}>
                  清空
                </button>
              </div>
              <div className="conn-pick">
                {filtered.length === 0 ? (
                  <div className="conn-empty">无匹配模型</div>
                ) : (
                  filtered.map((m) => (
                    <label className="pick-item" key={m}>
                      <input
                        type="checkbox"
                        checked={!!checked[m]}
                        onChange={(e) =>
                          setChecked({ ...checked, [m]: e.target.checked })
                        }
                      />
                      <span>{m}</span>
                    </label>
                  ))
                )}
              </div>
            </div>
          )}
        </div>

        <div className="modal-foot">
          <span className="foot-hint">
            {isEdit ? "编辑不会清空已存 Key" : "Key 可粘贴或留空走 env"}
          </span>
          <button className="modal-close" onClick={save}>
            保存连接
          </button>
        </div>
      </div>
    </div>
  );
}
