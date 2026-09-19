import { useEffect, useRef, useState } from "react";
import {
  addLocalModel,
  downloadLocalModel,
  fetchLocalLlmStatus,
  removeLocalModel,
  startLocalLlm,
  stopLocalLlm,
  setLocalLlmAutoStart,
  type LocalLlmStatus,
} from "../../lib/api";
import { toast } from "../../store/ui";
import { Skeleton, ErrorState } from "../ui";

/* ================= 本地大模型推理 =================
   - LocalLlmStatusBar: 紧凑状态栏（嵌入 ModelPane 顶部）
   - LocalLlmManager: 完整管理面板（弹窗内使用）
   - 默认导出 LocalLlmManager 保持向后兼容 */

/* ---------- 完整管理面板 ---------- */
export function LocalLlmManager() {
  const [data, setData] = useState<LocalLlmStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [port, setPort] = useState(18080);
  const [gpuLayers, setGpuLayers] = useState(-1);
  const [nCtx, setNCtx] = useState(4096);
  const [autoStart, setAutoStart] = useState(false);
  const [idleTimeout, setIdleTimeout] = useState(30);
  const [showAddForm, setShowAddForm] = useState(false);
  const [newModel, setNewModel] = useState({ id: "", name: "", url: "", filename: "", size: "", desc: "" });
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = () => {
    setError(null);
    return fetchLocalLlmStatus().then((d) => {
      setData(d);
      setAutoStart(d.auto_start_enabled ?? false);
      setIdleTimeout(d.idle_timeout_minutes ?? 30);
    }).catch((e) => setError(e?.message || "加载失败"));
  };

  useEffect(() => {
    void load();
    pollRef.current = setInterval(() => {
      fetchLocalLlmStatus().then((d) => {
        setData(d);
        const downloading = Object.values(d.downloads).some((x) => x.status === "downloading");
        if (!downloading && pollRef.current) {
          clearInterval(pollRef.current);
          pollRef.current = null;
        }
      }).catch(() => {});
    }, 1500);
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  const doDownload = async (modelId: string) => {
    setBusy(`dl:${modelId}`);
    try {
      const r = await downloadLocalModel(modelId);
      toast(r.message || "开始下载");
      if (!pollRef.current) {
        pollRef.current = setInterval(() => {
          fetchLocalLlmStatus().then(setData).catch(() => {});
        }, 1500);
      }
    } catch (e: any) {
      toast(`下载失败: ${e?.message || e}`);
    } finally {
      setBusy(null);
      void load();
    }
  };

  const doStart = async (filename: string) => {
    setBusy(`start:${filename}`);
    try {
      const r = await startLocalLlm(filename, port, gpuLayers, nCtx);
      if (r.ok) toast(r.message || "本地推理已启动");
      else toast(`启动失败: ${r.error || r.message}`);
    } catch (e: any) {
      toast(`启动失败: ${e?.message || e}`);
    } finally {
      setBusy(null);
      setTimeout(() => void load(), 2000);
    }
  };

  const doToggleAutoStart = async (enabled: boolean) => {
    setBusy("auto-start");
    try {
      const r = await setLocalLlmAutoStart(enabled, idleTimeout);
      if (r.ok) {
        toast(enabled ? "自动启动已开启" : "自动启动已关闭");
        setAutoStart(enabled);
      } else {
        toast(`设置失败: ${r.message || "未知错误"}`);
      }
    } catch (e: any) {
      toast(`设置失败: ${e?.message || e}`);
    } finally {
      setBusy(null);
      void load();
    }
  };

  const doUpdateIdleTimeout = async (minutes: number) => {
    setIdleTimeout(minutes);
    setBusy("idle-timeout");
    try {
      const r = await setLocalLlmAutoStart(autoStart, minutes);
      if (r.ok) {
        toast(`空闲超时已设为 ${minutes} 分钟`);
      } else {
        toast(`设置失败: ${r.message || "未知错误"}`);
      }
    } catch (e: any) {
      toast(`设置失败: ${e?.message || e}`);
    } finally {
      setBusy(null);
      void load();
    }
  };

  const doAddModel = async () => {
    if (!newModel.id.trim() || !newModel.name.trim() || !newModel.url.trim() || !newModel.filename.trim()) {
      toast("请填写 ID、名称、下载地址、文件名");
      return;
    }
    setBusy("add-model");
    try {
      const r = await addLocalModel(newModel);
      if (r.ok) {
        toast(r.message || "已添加");
        setShowAddForm(false);
        setNewModel({ id: "", name: "", url: "", filename: "", size: "", desc: "" });
      } else {
        toast(`添加失败: ${r.error || r.message}`);
      }
    } catch (e: any) {
      toast(`添加失败: ${e?.message || e}`);
    } finally {
      setBusy(null);
      void load();
    }
  };

  const doRemoveModel = async (modelId: string, name: string) => {
    if (!confirm(`确定删除模型「${name}」？（已下载的文件不会被删除）`)) return;
    try {
      await removeLocalModel(modelId);
      toast("已删除");
      void load();
    } catch (e: any) {
      toast(`删除失败: ${e?.message || e}`);
    }
  };

  if (!data && !error) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!data) return null;

  const pct = (dl: { total: number; downloaded: number }) =>
    dl.total > 0 ? Math.round((dl.downloaded / dl.total) * 100) : 0;

  const formatLastRequest = (sec: number | null | undefined) => {
    if (sec === null || sec === undefined) return "从未请求";
    if (sec < 60) return `${sec} 秒前`;
    if (sec < 3600) return `${Math.round(sec / 60)} 分钟前`;
    return `${Math.round(sec / 3600)} 小时前`;
  };

  return (
    <div className="set-pane" style={{ maxHeight: "70vh", overflowY: "auto" }}>
      {/* 二进制状态 */}
      {!data.binary_exists && (
        <div className="grp-card" style={{ marginBottom: 12, borderColor: "#f59e0b", background: "rgba(245,158,11,0.05)" }}>
          <div style={{ fontWeight: 600, color: "#f59e0b", marginBottom: 6, fontSize: 13 }}>⚠ llama-server 未安装</div>
          <div className="set-hint">
            请下载 llama-server Windows 版，解压后将 <code>llama-server.exe</code> 放到：
            <br /><code style={{ fontSize: 11 }}>{data.models_dir.replace("models", "bin")}</code>
          </div>
        </div>
      )}

      {/* 启动配置 */}
      <div className="inline-box" style={{ marginBottom: 12 }}>
        <div className="set-hint">启动配置</div>
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
          <label style={{ fontSize: 12 }}>
            端口
            <input className="inp" type="number" value={port} onChange={(e) => setPort(Number(e.target.value))}
              style={{ width: 80, marginTop: 4 }} />
          </label>
          <label style={{ fontSize: 12 }}>
            GPU 层（-1=全部）
            <input className="inp" type="number" value={gpuLayers} onChange={(e) => setGpuLayers(Number(e.target.value))}
              style={{ width: 80, marginTop: 4 }} />
          </label>
          <label style={{ fontSize: 12 }}>
            上下文长度
            <input className="inp" type="number" value={nCtx} onChange={(e) => setNCtx(Number(e.target.value))}
              style={{ width: 90, marginTop: 4 }} />
          </label>
        </div>
      </div>

      {/* 自动启动配置 */}
      <div className="inline-box" style={{ marginBottom: 12, borderColor: autoStart ? "#22c55e" : undefined }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
          <div>
            <div style={{ fontWeight: 600, fontSize: 13 }}>⚡ 自动启动（懒加载）</div>
            <div className="set-hint" style={{ marginTop: 2 }}>
              服务启动时不自动启动 llama-server，第一次调用时才启动
            </div>
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={autoStart}
              onChange={(e) => void doToggleAutoStart(e.target.checked)}
              disabled={busy === "auto-start"}
              style={{ width: 16, height: 16, cursor: "pointer" }}
            />
            <span style={{ fontSize: 12, color: autoStart ? "#22c55e" : "var(--text-muted)" }}>
              {autoStart ? "已开启" : "已关闭"}
            </span>
          </label>
        </div>

        {autoStart && (
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--border)" }}>
            <label style={{ fontSize: 12 }}>
              空闲超时（分钟）
              <input
                className="inp"
                type="number"
                value={idleTimeout}
                onChange={(e) => void doUpdateIdleTimeout(Number(e.target.value))}
                disabled={busy === "idle-timeout"}
                style={{ width: 80, marginTop: 4 }}
                min={5}
                max={240}
                step={5}
              />
            </label>
            <div style={{ fontSize: 11, opacity: 0.6, alignSelf: "flex-end", marginBottom: 6 }}>
              最后请求：{formatLastRequest(data.last_request_ago_sec)}
            </div>
          </div>
        )}
      </div>

      {/* 添加自定义模型 */}
      <div style={{ marginBottom: 8 }}>
        <button className="w-edit" onClick={() => setShowAddForm(!showAddForm)} style={{ fontSize: 12, padding: "4px 12px" }}>
          {showAddForm ? "取消" : "+ 添加自定义模型"}
        </button>
      </div>
      {showAddForm && (
        <div className="inline-box" style={{ marginBottom: 12 }}>
          <div className="set-hint">自定义 GGUF 模型（HuggingFace 直链）</div>
          <input className="inp" placeholder="模型 ID" value={newModel.id}
            onChange={(e) => setNewModel({ ...newModel, id: e.target.value })} />
          <input className="inp" placeholder="显示名称" value={newModel.name}
            onChange={(e) => setNewModel({ ...newModel, name: e.target.value })} />
          <input className="inp" placeholder="GGUF 下载地址" value={newModel.url}
            onChange={(e) => setNewModel({ ...newModel, url: e.target.value })} />
          <input className="inp" placeholder="文件名" value={newModel.filename}
            onChange={(e) => setNewModel({ ...newModel, filename: e.target.value })} />
          <div style={{ display: "flex", gap: 8 }}>
            <input className="inp" placeholder="大小（可选）" value={newModel.size}
              onChange={(e) => setNewModel({ ...newModel, size: e.target.value })} style={{ width: 120 }} />
            <input className="inp" placeholder="描述（可选）" value={newModel.desc}
              onChange={(e) => setNewModel({ ...newModel, desc: e.target.value })} style={{ flex: 1 }} />
          </div>
          <button className="c-ok" onClick={() => void doAddModel()} disabled={busy === "add-model"}>添加</button>
        </div>
      )}

      {/* 模型列表 */}
      <div className="set-hint" style={{ marginBottom: 6 }}>模型列表（点击下载）</div>
      {data.preset_models.map((m) => {
        const dl = data.downloads[m.id];
        const isDownloading = dl?.status === "downloading";
        const isDone = dl?.status === "done" || data.local_models.some((lm) => lm.filename === m.filename);
        return (
          <div key={m.id} className="grp-card" style={{ marginBottom: 6 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
              <div style={{ flex: 1 }}>
                <div style={{ fontWeight: 600, fontSize: 13 }}>{m.name}</div>
                <div className="set-hint">{m.desc} · {m.size}</div>
                {isDownloading && (
                  <div style={{ marginTop: 6 }}>
                    <div style={{ height: 5, background: "var(--border)", borderRadius: 3, overflow: "hidden" }}>
                      <div style={{ height: "100%", width: `${pct(dl)}%`, background: "#3b82f6", transition: "width 0.3s" }} />
                    </div>
                    <div style={{ fontSize: 11, opacity: 0.6, marginTop: 3 }}>
                      {pct(dl)}% · {(dl.downloaded / 1024 / 1024).toFixed(0)} / {(dl.total / 1024 / 1024).toFixed(0)} MB
                    </div>
                  </div>
                )}
                {dl?.status === "error" && (
                  <div style={{ fontSize: 11, color: "#ef4444", marginTop: 3 }}>下载失败: {dl.error}</div>
                )}
              </div>
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                {isDone ? (
                  <span style={{ fontSize: 11, color: "#22c55e" }}>✓ 已下载</span>
                ) : isDownloading ? (
                  <span style={{ fontSize: 11, opacity: 0.6 }}>下载中…</span>
                ) : (
                  <button className="w-edit" onClick={() => void doDownload(m.id)} disabled={!!busy} style={{ fontSize: 11, padding: "3px 10px" }}>下载</button>
                )}
                <button className="w-edit danger" style={{ fontSize: 10, padding: "2px 6px" }}
                  onClick={() => void doRemoveModel(m.id, m.name)} title="从列表移除">✕</button>
              </div>
            </div>
          </div>
        );
      })}

      {/* 已下载模型 */}
      {data.local_models.length > 0 && (
        <>
          <div className="set-hint" style={{ margin: "12px 0 6px" }}>已下载模型（点击启动）</div>
          {data.local_models.map((m) => (
            <div key={m.filename} className="grp-card" style={{ marginBottom: 6 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
                <div>
                  <div style={{ fontWeight: 600, fontSize: 13 }}>📦 {m.filename}</div>
                  <div className="set-hint">{m.size}</div>
                </div>
                {data.running && data.model === m.filename ? (
                  <span style={{ fontSize: 11, color: "#22c55e" }}>● 运行中</span>
                ) : (
                  <button className="w-primary" onClick={() => void doStart(m.filename)}
                    disabled={!!busy || !data.binary_exists} style={{ fontSize: 12, padding: "4px 12px" }}>
                    {data.running ? "切换" : "启动"}
                  </button>
                )}
              </div>
            </div>
          ))}
        </>
      )}
    </div>
  );
}

/* ---------- 紧凑状态栏 ---------- */
export function LocalLlmStatusBar({ onOpenManager }: { onOpenManager: () => void }) {
  const [data, setData] = useState<LocalLlmStatus | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetchLocalLlmStatus().then(setData).catch(() => {});
    const timer = setInterval(() => {
      fetchLocalLlmStatus().then(setData).catch(() => {});
    }, 3000);
    return () => clearInterval(timer);
  }, []);

  const doStop = async () => {
    setBusy(true);
    try {
      await stopLocalLlm();
      toast("已停止");
      setTimeout(() => fetchLocalLlmStatus().then(setData).catch(() => {}), 1000);
    } catch (e: any) {
      toast(`停止失败: ${e?.message || e}`);
    } finally {
      setBusy(false);
    }
  };

  if (!data) return null;

  const downloading = Object.values(data.downloads).some((x) => x.status === "downloading");

  return (
    <div
      className="grp-card"
      style={{
        marginBottom: 12,
        padding: "10px 14px",
        display: "flex",
        alignItems: "center",
        gap: 10,
        borderLeft: data.running ? "3px solid #22c55e" : "3px solid var(--border)",
      }}
    >
      <span style={{
        width: 8, height: 8, borderRadius: "50%", flexShrink: 0,
        background: data.running ? "#22c55e" : "#9ca3af",
        boxShadow: data.running ? "0 0 6px #22c55e" : "none",
      }} />
      <span style={{ fontSize: 13, fontWeight: 500, flex: 1, opacity: 0.85 }}>
        {data.running
          ? `本地推理 · ${data.model} · 端口 ${data.port}`
          : downloading
            ? "本地推理 · 下载中…"
            : "本地推理 · 未运行"}
      </span>
      {data.auto_start_enabled && (
        <span style={{ fontSize: 10, color: "#3b82f6", opacity: 0.8 }}>自动启动已开</span>
      )}
      {data.running && (
        <button
          className="w-edit danger"
          onClick={() => void doStop()}
          disabled={busy}
          style={{ fontSize: 11, padding: "3px 10px" }}
        >
          停止
        </button>
      )}
      <button
        className="w-edit"
        onClick={onOpenManager}
        style={{ fontSize: 11, padding: "3px 10px" }}
      >
        管理
      </button>
    </div>
  );
}

/* ---------- 默认导出（保持向后兼容）---------- */
export default LocalLlmManager;
