import { useEffect, useMemo, useState } from "react";
import type { ConnectionDef, ProviderDef } from "../types";
import {
  saveConnection,
  saveQuickModel,
  discoverModels,
  fetchModelsConfig,
  deleteModel,
  testConnection,
} from "../lib/api";
import { toast, useUi } from "../store/ui";
import type { ModelsConfig } from "../types";
import { PROVIDER_PRESETS, findPreset } from "../lib/providerPresets";

/* ================= 模型连接弹窗（双模式） =================
   ⚡ 快速添加：WorkBuddy 式三字段（URL / Key / 模型名），provider 按 host
      自动生成复用——30 秒接入一个模型，不出现"厂商/端点类型"概念。
   📦 批量接入：选厂商预设 → 填 Key → 拉取模型列表勾选（多模型场景）。
   编辑模式：锁定到原 provider，走批量表单（可改 Key / Base URL）。 */
function slug(s: string): string {
  return (
    s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "conn"
  );
}

export default function ConnectionModal({
  connection,
  initialMode = "quick",
  onEditConnection,
  onClose,
}: {
  connection: ProviderDef | null;
  initialMode?: "quick" | "batch";
  onEditConnection?: (pid: string) => void;
  onClose: () => void;
}) {
  const isEdit = !!connection?.id;
  const [mode, setMode] = useState<"quick" | "batch">(isEdit ? "batch" : initialMode);
  // ---- 批量接入状态 ----
  const initialPreset = isEdit ? "custom" : "openrouter";
  const [presetId, setPresetId] = useState(initialPreset);
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [wireApi, setWireApi] = useState<"chat" | "responses" | "anthropic">("chat");
  const [discovered, setDiscovered] = useState<string[]>([]);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [filter, setFilter] = useState("");
  // ---- 快速添加状态 ----
  const [qUrl, setQUrl] = useState("");
  const [qKey, setQKey] = useState("");
  const [qModel, setQModel] = useState("");
  const [qLabel, setQLabel] = useState("");
  const [cfg, setCfg] = useState<ModelsConfig | null>(null);
  const askConfirm = useUi((s) => s.askConfirm);

  const loadCfg = () =>
    fetchModelsConfig()
      .then(setCfg)
      .catch(() => setCfg({ providers: {}, models: [] }));

  useEffect(() => {
    void loadCfg();
  }, []);

  useEffect(() => {
    if (connection) {
      setName(connection.name || connection.id || "");
      setBaseUrl(connection.base_url || "");
      setApiKey(""); // 编辑不回显 key（防明文泄露 + 避免误清空）
      setWireApi((connection.wire_api as "chat" | "responses" | "anthropic") || "chat");
      const matched = PROVIDER_PRESETS.find(
        (p) => p.id !== "custom" && p.base_url === (connection.base_url || ""),
      );
      setPresetId(matched?.id || "custom");
      setDiscovered([]);
      setChecked({});
      setFilter("");
      setMode("batch");
    } else {
      setMode(initialMode);
    }
  }, [connection, initialMode]);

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
  const invert = () =>
    setChecked(Object.fromEntries(discovered.map((m) => [m, !checked[m]])));

  const saveBatch = async () => {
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
    // 保存前最小 chat 实测（fail-closed）：key 留空沿用旧值时（isEdit）跳过——无从验证
    if (!isEdit || apiKey.trim()) {
      setLoading(true);
      try {
        const t = await testConnection({
          url: baseUrl.trim(),
          key: apiKey.trim(),
          model: models[0],
          wire_api: wireApi,
        });
        if (!t.ok) {
          toast("❌ 连接不可用，已阻断保存：" + (t.error || "最小 chat 测试失败"));
          return;
        }
      } catch (e) {
        toast("验证失败（未保存）：" + (e instanceof Error ? e.message : e));
        return;
      } finally {
        setLoading(false);
      }
    }
    try {
      await saveConnection(payload);
      toast(`已保存：${name}（${models.length} 个模型）`);
      onClose();
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : e));
    }
  };

  const saveQuick = async () => {
    if (!qUrl.trim().startsWith("http")) {
      toast("请填写完整的 Base URL（https://…/v1）");
      return;
    }
    if (!qModel.trim()) {
      toast("请填写模型名");
      return;
    }
    // 保存前最小 chat 实测（fail-closed）：key 留空 = 沿用同地址已存 key，仍可验证
    setLoading(true);
    try {
      const t = await testConnection({
        url: qUrl.trim(),
        key: qKey.trim(),
        model: qModel.trim(),
        wire_api: "chat",
      });
      if (!t.ok) {
        toast("❌ 模型不可用，已阻断保存：" + (t.error || "最小 chat 测试失败"));
        return;
      }
    } catch (e) {
      toast("验证失败（未添加）：" + (e instanceof Error ? e.message : e));
      return;
    } finally {
      setLoading(false);
    }
    const host = qUrl.trim().replace(/^https?:\/\//, "").split("/")[0];
    const id = `${slug(host)}/${qModel.trim()}`;
    try {
      await saveQuickModel({
        id,
        base_url: qUrl.trim(),
        api_key: qKey.trim(),
        model: qModel.trim(),
        label: qLabel.trim() || qModel.trim(),
      });
      toast(`已添加：${qModel.trim()}`);
      void loadCfg();
    } catch (e) {
      toast("添加失败：" + (e instanceof Error ? e.message : e));
    }
  };

  const currentPreset = findPreset(presetId);

  /* 独立「测试连接」按钮：只验证不保存（保存时仍会自动实测，此处供保存前/编辑态先探路）。
     - quick：URL+Key+模型名 完整实测；模型名留空退化为 discover（只验端点+Key）。
     - batch：URL+Key+端点类型 + 首个勾选模型（未拉取/未勾选时退化为 discover）。 */
  const testNow = async () => {
    const isQuick = mode === "quick" && !isEdit;
    const url = (isQuick ? qUrl : baseUrl).trim();
    const key = (isQuick ? qKey : apiKey).trim();
    if (!url) {
      toast(isQuick ? "请先填接口地址" : "请先填 Base URL");
      return;
    }
    if (isQuick && !url.startsWith("http")) {
      toast("接口地址需以 http(s):// 开头");
      return;
    }
    const model = isQuick ? qModel.trim() : selected[0];
    const label = model || "连接";
    setTesting(true);
    setTestResult(null);
    try {
      const t = await testConnection({
        url,
        key,
        model: model || undefined,
        wire_api: isQuick ? "chat" : wireApi,
      });
      setTestResult(
        t.ok
          ? { ok: true, text: `✅ ${label} 可用${t.latency_ms != null ? ` · ${t.latency_ms}ms` : ""}` }
          : { ok: false, text: `❌ ${label} 不可用：${t.error || "最小 chat 测试失败"}` },
      );
    } catch (e) {
      setTestResult({ ok: false, text: "❌ 测试失败：" + (e instanceof Error ? e.message : e) });
    } finally {
      setTesting(false);
    }
  };

  /* 表单字段变化后旧测试结果失效 */
  useEffect(() => {
    setTestResult(null);
  }, [baseUrl, apiKey, wireApi, qUrl, qKey, qModel, selected]);

  return (
    <div className="modal-mask center show">
      <div className="modal-lg" style={{ height: "auto", maxHeight: "86vh", overflowY: "auto" }}>
        <div className="modal-head">
          <h2>
            <span className="ic">🔌</span> {isEdit ? "编辑连接" : "添加模型"}
          </h2>
          <button className="modal-x" onClick={onClose}>
            ✕
          </button>
        </div>

        {!isEdit && (
          <div style={{ display: "flex", gap: 6, padding: "10px 14px 0" }}>
            {(
              [
                ["quick", "⚡ 快速添加"],
                ["batch", "📦 批量接入"],
              ] as const
            ).map(([m, label]) => (
              <button
                key={m}
                onClick={() => setMode(m)}
                style={{
                  flex: 1,
                  padding: "8px 0",
                  borderRadius: 10,
                  border: "1px solid " + (mode === m ? "rgba(240,166,208,0.5)" : "rgba(255,255,255,0.10)"),
                  background: mode === m ? "rgba(240,166,208,0.12)" : "transparent",
                  color: mode === m ? "#f0a6d0" : "#b9aede",
                  cursor: "pointer",
                  fontSize: 13,
                }}
              >
                {label}
              </button>
            ))}
          </div>
        )}

        {mode === "quick" && !isEdit ? (
          <div className="set-pane">
            <div className="tp-hint">
              三步接入一个模型：粘贴接口地址 → 填 Key → 填模型名。同地址的模型自动归到同一连接。
            </div>
            <div className="set-row">
              <label>接口地址（OpenAI 兼容，通常含 /v1）</label>
              <input
                className="inp"
                value={qUrl}
                onChange={(e) => setQUrl(e.target.value)}
                placeholder="https://api.deepseek.com/v1"
                autoFocus
              />
            </div>
            <div className="set-row">
              <label>API Key</label>
              <input
                className="inp"
                type="password"
                value={qKey}
                onChange={(e) => setQKey(e.target.value)}
                placeholder="sk-…（同地址已填过可留空）"
              />
            </div>
            <div className="set-row">
              <label>模型名</label>
              <input
                className="inp"
                value={qModel}
                onChange={(e) => setQModel(e.target.value)}
                placeholder="deepseek-chat"
              />
            </div>
            <div
              className="set-row"
              style={{ flexDirection: "row", alignItems: "center", gap: 8 }}
            >
              <button className="w-edit" onClick={() => void testNow()} disabled={loading || testing}>
                {testing ? "测试中…" : "🧪 测试连接"}
              </button>
              {testResult && (
                <span style={{ fontSize: 12, color: testResult.ok ? "#7bd88a" : "#ff7a85" }}>
                  {testResult.text}
                </span>
              )}
              <span className="foot-hint">只验证不保存</span>
            </div>
            <div className="set-row">
              <label>显示名（可选）</label>
              <input
                className="inp"
                value={qLabel}
                onChange={(e) => setQLabel(e.target.value)}
                placeholder="留空则与模型名相同"
              />
            </div>

            {cfg && cfg.models.length > 0 && (
              <div className="conn-pick-wrap" style={{ marginTop: 4 }}>
                <div
                  className="conn-pick-head"
                  style={{ fontSize: 12, opacity: 0.6 }}
                >
                  已启用模型（{cfg.models.length}）—— 点 🗑 删除
                </div>
                <div className="conn-pick">
                  {cfg.models.map((m) => (
                    <div className="pick-item" key={m.id} style={{ display: "flex", alignItems: "center" }}>
                      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {m.label || m.model}
                        {m.id === cfg.default_model ? (
                          <span style={{ marginLeft: 6, color: "#f0a6d0", fontSize: 11 }}>默认</span>
                        ) : null}
                      </span>
                      <span
                        className="att-cancel"
                        title="删除"
                        style={{ cursor: "pointer", padding: "0 6px" }}
                        onClick={() => {
                          askConfirm(`删除模型「${m.label || m.model}」？`, async () => {
                            await deleteModel(m.id);
                            void loadCfg();
                          });
                        }}
                      >
                        🗑
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {cfg && (
              <details style={{ marginTop: 8 }}>
                <summary style={{ cursor: "pointer", fontSize: 12, opacity: 0.55, userSelect: "none" }}>
                  连接与 Key 管理（{Object.keys(cfg.providers).length} 个来源）
                </summary>
                <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
                  {Object.entries(cfg.providers).map(([pid, p]) => (
                    <div
                      key={pid}
                      style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, opacity: 0.8 }}
                    >
                      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {p.name || pid} · {p.base_url}
                        {p.api_key || p.env_key ? " · 🔑" : " · ⚠ 无 Key"}
                      </span>
                      <button className="mini-btn" onClick={() => onEditConnection?.(pid)}>
                        编辑 Key
                      </button>
                    </div>
                  ))}
                </div>
              </details>
            )}
          </div>
        ) : (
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
              />
            </div>

            <div
              className="set-row"
              style={{ flexDirection: "row", alignItems: "center", gap: 8 }}
            >
              <button className="w-edit" onClick={() => void testNow()} disabled={loading || testing}>
                {testing ? "测试中…" : "🧪 测试连接"}
              </button>
              {testResult && (
                <span style={{ fontSize: 12, color: testResult.ok ? "#7bd88a" : "#ff7a85" }}>
                  {testResult.text}
                </span>
              )}
              <span className="foot-hint">只验证不保存（保存时仍会自动实测）</span>
            </div>

            {/* 端点类型 99% 场景由预设自带（chat）——收进高级折叠，表单只留必填 */}
            <details style={{ margin: "2px 0 4px" }}>
              <summary
                style={{
                  cursor: "pointer",
                  fontSize: 12,
                  opacity: 0.55,
                  userSelect: "none",
                }}
              >
                高级选项（端点类型）
              </summary>
              <div className="set-row" style={{ marginTop: 6 }}>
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
            </details>

            <div
              className="set-row"
              style={{ flexDirection: "row", alignItems: "center", gap: 8 }}
            >
              <button className="w-edit" onClick={doDiscover} disabled={loading || testing}>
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
                  <button type="button" className="mini-btn" onClick={() => setChecked({})}>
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
        )}

        <div className="modal-foot">
          <span className="foot-hint">
            {isEdit ? "编辑不会清空已存 Key" : "Key 可粘贴或留空走 env"}
          </span>
          <button
            className="modal-close"
            disabled={loading || testing}
            onClick={mode === "quick" && !isEdit ? saveQuick : saveBatch}
          >
            {loading ? "验证中…" : mode === "quick" && !isEdit ? "添加模型" : "保存连接"}
          </button>
        </div>
      </div>
    </div>
  );
}
