import { useEffect, useMemo, useState } from "react";
import type { ProviderDef } from "../types";
import {
  saveConnection,
  saveQuickModel,
  discoverModels,
  fetchModelsConfig,
  testConnection,
} from "../lib/api";
import { toast } from "../store/ui";
import type { ModelsConfig } from "../types";
import { PROVIDER_PRESETS, findPreset, parseModelInput, selectedModels } from "../lib/providerPresets";
import { Button } from "./ui";
import { Plug, X, Plus, RefreshCw, X as XIcon } from "../lib/icons";

/* ================= 模型连接弹窗（单一表单版） =================
   合并原「快速添加」和「批量接入」为一个表单：
   厂商预设 → 连接名 → URL → Key → 模型配置（手动添加 / 拉取列表勾选）→ 显示名 → 测试 → 保存。
   单模型走 saveQuickModel，多模型走 saveConnection；编辑模式回显已有模型为已选。 */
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
  const editId = connection?.id as string | undefined;

  // ---- 表单状态 ----
  const initialPreset = isEdit ? "custom" : "openrouter";
  const [presetId, setPresetId] = useState(initialPreset);
  const [name, setName] = useState(() => isEdit ? "" : findPreset(initialPreset)?.name || "");
  const [baseUrl, setBaseUrl] = useState(() => isEdit ? "" : findPreset(initialPreset)?.base_url || "");
  const [apiKey, setApiKey] = useState("");
  const [wireApi, setWireApi] = useState<"chat" | "responses" | "anthropic">("chat");

  // ---- 模型配置 ----
  const [manualInput, setManualInput] = useState("");
  const [manualModels, setManualModels] = useState<string[]>([]);
  const [discovered, setDiscovered] = useState<string[]>([]);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [filter, setFilter] = useState("");

  // ---- 显示名（仅单模型时可用） ----
  const [label, setLabel] = useState("");

  // ---- 加载/测试状态 ----
  const [loading, setLoading] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  /** 刚测试通过 → 保存时跳过重复实测 */
  const [testedOk, setTestedOk] = useState(false);

  // ---- 已有配置（编辑时回显模型列表） ----
  const [cfg, setCfg] = useState<ModelsConfig | null>(null);
  const [cfgError, setCfgError] = useState("");
  const loadCfg = () =>
    fetchModelsConfig()
      .then((value) => { setCfg(value); setCfgError(""); })
      .catch(() => setCfgError("无法读取已保存的模型，请重试后继续。"));

  useEffect(() => {
    void loadCfg();
  }, []);

  // 编辑模式：回显连接信息 + 已有模型
  useEffect(() => {
    if (!connection) return;
    setName(connection.name || connection.id || "");
    setBaseUrl(connection.base_url || "");
    setApiKey(""); // 不回显 key
    setWireApi((connection.wire_api as "chat" | "responses" | "anthropic") || "chat");
    const matched = PROVIDER_PRESETS.find(
      (p) => p.id !== "custom" && p.base_url === (connection.base_url || ""),
    );
    setPresetId(matched?.id || "custom");

  }, [connection]);

  useEffect(() => {
    // 回显已有模型为已选
    if (cfg && connection?.id) {
      const existing = cfg.models
        .filter((m) => m.provider === connection.id && (m.purpose || "chat") !== "image")
        .map((m) => m.model);
      if (existing.length) {
        setDiscovered(existing);
        setChecked(Object.fromEntries(existing.map((m) => [m, true])));
      }
    }
  }, [connection, cfg]);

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

  // 手动添加模型（支持逗号分隔批量）
  const addManual = () => {
    const parts = parseModelInput(manualInput);
    if (!parts.length) return;
    const newOnes = parts.filter((m) => !checked[m] && !manualModels.includes(m));
    if (newOnes.length) {
      setManualModels((prev) => [...prev, ...newOnes]);
      setChecked((prev) => {
        const n = { ...prev };
        newOnes.forEach((m) => (n[m] = true));
        return n;
      });
    }
    setManualInput("");
  };

  // 移除一个模型（从手动列表 + checked）
  const removeModel = (m: string) => {
    setManualModels((prev) => prev.filter((x) => x !== m));
    setManualInput((prev) => parseModelInput(prev).filter((x) => x !== m).join(", "));
    setChecked((prev) => {
      const n = { ...prev };
      delete n[m];
      return n;
    });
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
      // 合并已有（手动添加的 + 编辑回显的），不重复
      const merged = Array.from(new Set([...discovered, ...list]));
      setDiscovered(merged);
      if (list.length === 0) toast("未发现模型（端点可能不支持 /models）");
      else toast(`发现 ${list.length} 个模型，请选择需要使用的模型`);
    } catch (e) {
      toast("拉取失败：" + (e instanceof Error ? e.message : e));
    } finally {
      setLoading(false);
    }
  };

  // 所有已选模型（手动 + 拉取勾选）
  const selected = useMemo(() => selectedModels(manualModels, discovered, checked, manualInput),
    [manualModels, discovered, checked, manualInput]);

  const filtered = useMemo(
    () => discovered.filter((m) => m.toLowerCase().includes(filter.trim().toLowerCase())),
    [discovered, filter],
  );

  const selectAll = () =>
    setChecked(Object.fromEntries(discovered.map((m) => [m, true])));
  const invert = () =>
    setChecked(Object.fromEntries(discovered.map((m) => [m, !checked[m]])));
  const clearAll = () => { setChecked({}); setManualModels([]); setManualInput(""); };

  const singleModel = selected.length === 1;

  /* 测试连接：URL+Key+首个模型（模型留空退化为只验端点） */
  const testNow = async () => {
    if (!baseUrl.trim()) {
      toast("请先填 Base URL");
      return;
    }
    const model = selected[0];
    const label = model || "连接";
    setTesting(true);
    setTestResult(null);
    setTestedOk(false);
    try {
      const t = await testConnection({
        url: baseUrl.trim(),
        key: apiKey.trim(),
        model: model || undefined,
        wire_api: wireApi,
      });
      const ok = !!t.ok;
      setTestResult(
        ok
          ? { ok: true, text: `✅ ${label} 可用${t.latency_ms != null ? ` · ${t.latency_ms}ms` : ""}` }
          : { ok: false, text: `❌ ${label} 不可用：${t.error || "最小 chat 测试失败"}` },
      );
      if (ok) setTestedOk(true);
    } catch (e) {
      setTestResult({ ok: false, text: "❌ 测试失败：" + (e instanceof Error ? e.message : e) });
    } finally {
      setTesting(false);
    }
  };

  /* 表单字段变化后旧测试结果失效 */
  useEffect(() => {
    setTestResult(null);
    setTestedOk(false);
  }, [baseUrl, apiKey, wireApi, selected]);

  const save = async () => {
    if (!cfg) {
      toast("请先读取已保存的模型，避免覆盖现有配置");
      return;
    }
    if (!name.trim()) {
      toast("请填写连接名称");
      return;
    }
    if (!baseUrl.trim()) {
      toast("请填写 Base URL");
      return;
    }
    if (selected.length === 0) {
      toast("请至少添加 1 个模型（手动输入或拉取列表勾选）");
      return;
    }

    setLoading(true);
    try {
      // 保存前最小 chat 实测（fail-closed）；刚测试通过则跳过
      if (!testedOk) {
        const t = await testConnection({
          url: baseUrl.trim(),
          key: apiKey.trim(),
          model: selected[0],
          wire_api: wireApi,
        });
        if (!t.ok) {
          setTestResult({ ok: false, text: "连接测试失败：" + (t.error || "最小对话测试失败") });
          return;
        }
      }
      if (isEdit && editId) {
        // 编辑：走 saveConnection（更新已有连接的模型列表）
        await saveConnection({
          id: editId,
          name: name.trim(),
          base_url: baseUrl.trim(),
          api_key: apiKey.trim(),
          wire_api: wireApi,
          models: selected,
        });
        toast(`已更新：${name}（${selected.length} 个模型）${selected.length > 1 ? "；仅第一个模型已测试" : ""}`);
      } else if (selected.length === 1) {
        // 新增单模型：走 saveQuickModel
        const host = baseUrl.trim().replace(/^https?:\/\//, "").split("/")[0];
        const id = `${slug(host)}/${selected[0]}`;
        if (cfg.models.some((model) => model.id === id)) {
          setTestResult({ ok: false, text: "该模型已存在，请在模型列表中编辑其连接。" });
          return;
        }
        await saveQuickModel({
          id,
          base_url: baseUrl.trim(),
          api_key: apiKey.trim(),
          model: selected[0],
          label: label.trim() || selected[0],
          wire_api: wireApi,
          env_key: currentPreset?.env_key,
        });
        toast(`已添加：${label.trim() || selected[0]}`);
      } else {
        // 新增多模型：走 saveConnection
        const baseId = slug(name);
        let id = baseId;
        for (let suffix = 2; cfg.providers[id]; suffix++) id = `${baseId}-${suffix}`;
        await saveConnection({
          id,
          name: name.trim(),
          base_url: baseUrl.trim(),
          api_key: apiKey.trim(),
          wire_api: wireApi,
          env_key: currentPreset?.env_key,
          models: selected,
        });
        toast(`已保存：${name}（${selected.length} 个模型）${selected.length > 1 ? "；仅第一个模型已测试" : ""}`);
      }
      onClose();
    } catch (e) {
      setTestResult({ ok: false, text: "验证或保存失败：" + (e instanceof Error ? e.message : e) });
    } finally {
      setLoading(false);
    }
  };

  const currentPreset = findPreset(presetId);

  return (
    <div className="modal-mask center show">
      <div className="modal-lg" style={{ height: "auto", maxHeight: "86vh", overflowY: "auto" }}>
        <div className="modal-head">
          <h2>
            <Plug size={18} /> {isEdit ? "编辑连接" : "添加模型"}
          </h2>
          <Button variant="ghost" size="icon" icon={<X />} disabled={loading || testing} onClick={onClose} title="关闭" />
        </div>

        <div className="set-pane">
          {cfgError && <div role="alert" className="set-row">{cfgError} <button type="button" onClick={() => void loadCfg()}>重试</button></div>}
          <fieldset disabled={loading || testing || !cfg} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
          {/* ---- 厂商预设 ---- */}
          <div className="set-row">
            <label>模型服务商</label>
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

          {/* ---- 连接名称 ---- */}
          <div className="set-row">
            <label>连接名称（自动填写，可修改）</label>
            <input
              className="inp"
              value={name}
              disabled={isEdit}
              onChange={(e) => setName(e.target.value)}
              placeholder="OpenRouter / DeepSeek / 自定义…"
            />
          </div>

          {/* ---- Base URL ---- */}
          <div className="set-row">
            <label>接口地址</label>
            <input
              className="inp"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://api.deepseek.com/v1"
              autoFocus
            />
          </div>

          {/* ---- API Key ---- */}
          <div className="set-row">
            <label>
              API Key{isEdit ? "（留空则沿用已保存的 Key）" : ""}
            </label>
            <input
              className="inp"
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="输入 API Key；本地服务可留空"
            />
          </div>

          {/* ---- 端点类型（高级折叠） ---- */}
          <details style={{ margin: "2px 0 4px" }}>
            <summary style={{ cursor: "pointer", fontSize: 12, opacity: 0.55, userSelect: "none" }}>
              高级选项（接口类型）
            </summary>
            <div className="set-row" style={{ marginTop: 6 }}>
              <label>端点类型</label>
              <select
                className="inp"
                value={wireApi}
                onChange={(e) => setWireApi(e.target.value as "chat" | "responses" | "anthropic")}
              >
                <option value="chat">OpenAI 兼容 (chat completions)</option>
                <option value="responses">OpenAI Responses API</option>
                <option value="anthropic">Anthropic 原生 (/v1/messages)</option>
              </select>
            </div>
          </details>

          {/* ---- 模型配置区 ---- */}
          <div className="set-row">
            <label>模型 ID</label>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                className="inp"
                value={manualInput}
                onChange={(e) => setManualInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") { e.preventDefault(); addManual(); }
                }}
                placeholder="输入模型 ID，多个用逗号分隔"
                style={{ flex: 1 }}
              />
              <Button variant="ghost" size="sm" icon={<Plus size={14} />} onClick={addManual}>添加更多</Button>
              <Button variant="ghost" size="sm" icon={<RefreshCw size={14} />}
                onClick={() => void doDiscover()} disabled={loading || testing}>
                {loading ? "拉取中…" : "拉取列表"}
              </Button>
            </div>
            <div className="foot-hint">输入后可直接保存；也可拉取列表选择模型。</div>
          </div>

          {/* 已选模型 chips */}
          {selected.length > 0 && (
            <div className="cm-selected-wrap">
              <div className="cm-selected-head">
                已选 {selected.length} 个模型
              </div>
              <div className="cm-selected-chips">
                {selected.map((m) => (
                  <span className="cm-chip" key={m}>
                    {m} <small>{testedOk && m === selected[0] ? "已测试" : "未测试"}</small>
                    <button className="cm-chip-remove" onClick={() => removeModel(m)} title="移除">
                      <XIcon size={11} />
                    </button>
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* 拉取后的多选列表 */}
          {discovered.length > 0 && (
            <div className="conn-pick-wrap" style={{ marginTop: 4 }}>
              <div className="conn-pick-head">
                <input
                  className="conn-search"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="🔍 搜索模型…"
                />
                <button type="button" className="mini-btn" onClick={selectAll}>全选</button>
                <button type="button" className="mini-btn" onClick={invert}>反选</button>
                <button type="button" className="mini-btn" onClick={clearAll}>清空</button>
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

          {/* ---- 显示名（仅单模型时） ---- */}
          {singleModel && (
            <div className="set-row">
              <label>显示名（可选）</label>
              <input
                className="inp"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="留空则与模型名相同"
              />
            </div>
          )}

          {/* ---- 测试连接 ---- */}
          <div className="set-row" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
            <Button variant="ghost" size="sm" onClick={() => void testNow()} disabled={loading || testing}>
              {testing ? "测试中…" : "🧪 测试连接"}
            </Button>
            {testResult && (
              <span style={{ fontSize: 12, color: testResult.ok ? "var(--success)" : "var(--danger)" }}>
                {testResult.text}
              </span>
            )}
            <span className="foot-hint">
              {selected.length > 1 ? "仅测试第一个模型，其余模型保存后尚未测试" : testedOk ? "已验证通过，保存时不再重复测试" : "只验证不保存（保存时仍会自动实测）"}
            </span>
          </div>
          </fieldset>
        </div>

        <div className="modal-foot">
          <span className="foot-hint">
            {isEdit ? "密钥留空时沿用已保存的密钥" : "保存前会发送一次简短的对话测试"}
          </span>
          <button
            className="modal-close"
            disabled={loading || testing || !cfg}
            onClick={() => void save()}
          >
            {loading ? "验证中…" : isEdit ? "保存修改" : selected.length > 1 ? `保存（${selected.length} 个模型）` : "添加模型"}
          </button>
        </div>
      </div>
    </div>
  );
}
