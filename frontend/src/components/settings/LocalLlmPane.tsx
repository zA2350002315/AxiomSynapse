import { useEffect, useRef, useState } from "react";
import {
  addLocalModel,
  downloadLocalModel,
  fetchLocalLlmStatus,
  removeLocalModel,
  startLocalLlm,
  stopLocalLlm,
  type LocalLlmStatus,
} from "../../lib/api";
import { toast } from "../../store/ui";
import { Skeleton, ErrorState } from "../ui";

/* ================= 本地大模型推理面板 =================
   - 状态指示（运行中/已停止）
   - llama-server 二进制检测
   - 预置模型下载（带进度）
   - 本地模型启停 + 配置（端口/GPU层/上下文） */

export default function LocalLlmPane() {
  const [data, setData] = useState<LocalLlmStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [port, setPort] = useState(18080);
  const [gpuLayers, setGpuLayers] = useState(-1);
  const [nCtx, setNCtx] = useState(4096);
  const [showAddForm, setShowAddForm] = useState(false);
  const [newModel, setNewModel] = useState({ id: "", name: "", url: "", filename: "", size: "", desc: "" });
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = () => {
    setError(null);
    return fetchLocalLlmStatus().then(setData).catch((e) => setError(e?.message || "加载失败"));
  };

  useEffect(() => {
    void load();
    // 下载期间轮询进度
    pollRef.current = setInterval(() => {
      fetchLocalLlmStatus().then((d) => {
        setData(d);
        // 如果没有正在下载的，停止轮询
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
      // 启动轮询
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
      if (r.ok) {
        toast(r.message || "本地推理已启动");
      } else {
        toast(`启动失败: ${r.error || r.message}`);
      }
    } catch (e: any) {
      toast(`启动失败: ${e?.message || e}`);
    } finally {
      setBusy(null);
      setTimeout(() => void load(), 2000);
    }
  };

  const doStop = async () => {
    setBusy("stop");
    try {
      await stopLocalLlm();
      toast("已停止");
    } catch (e: any) {
      toast(`停止失败: ${e?.message || e}`);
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

  return (
    <div className="set-pane">
      {/* 状态卡片 */}
      <div className="grp-card" style={{ marginBottom: 16 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <span style={{
            width: 10, height: 10, borderRadius: "50%",
            background: data.running ? "#22c55e" : "#9ca3af",
            boxShadow: data.running ? "0 0 8px #22c55e" : "none",
          }} />
          <span style={{ fontWeight: 600, fontSize: 15 }}>
            {data.running ? `运行中 · 端口 ${data.port} · ${data.model}` : "未运行"}
          </span>
          {data.running && (
            <button className="w-edit danger" onClick={() => void doStop()} disabled={busy === "stop"}>
              停止
            </button>
          )}
        </div>
        <div className="set-hint" style={{ marginTop: 8 }}>
          本地推理使用 llama-server（GGUF 模型），启动后自动注册为模型 provider，可在模型选择器中切换。
        </div>
      </div>

      {/* 二进制状态 */}
      {!data.binary_exists && (
        <div className="grp-card" style={{ marginBottom: 16, borderColor: "#f59e0b", background: "rgba(245,158,11,0.05)" }}>
          <div style={{ fontWeight: 600, color: "#f59e0b", marginBottom: 6 }}>⚠ llama-server 未安装</div>
          <div className="set-hint">
            请下载 llama-server Windows 版，解压后将 <code>llama-server.exe</code> 放到：
            <br /><code style={{ fontSize: 11 }}>{data.models_dir.replace("models", "bin")}</code>
          </div>
        </div>
      )}

      {/* 配置 */}
      <div className="inline-box" style={{ marginBottom: 16 }}>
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

      {/* 添加自定义模型 */}
      <div style={{ marginBottom: 12 }}>
        <button className="w-edit" onClick={() => setShowAddForm(!showAddForm)}>
          {showAddForm ? "取消" : "+ 添加自定义模型"}
        </button>
      </div>
      {showAddForm && (
        <div className="inline-box" style={{ marginBottom: 16 }}>
          <div className="set-hint">自定义 GGUF 模型（HuggingFace 直链）</div>
          <input className="inp" placeholder="模型 ID（如 qwen2.5-14b）" value={newModel.id}
            onChange={(e) => setNewModel({ ...newModel, id: e.target.value })} />
          <input className="inp" placeholder="显示名称（如 Qwen2.5 14B）" value={newModel.name}
            onChange={(e) => setNewModel({ ...newModel, name: e.target.value })} />
          <input className="inp" placeholder="GGUF 下载地址（https://...gguf）" value={newModel.url}
            onChange={(e) => setNewModel({ ...newModel, url: e.target.value })} />
          <input className="inp" placeholder="文件名（如 qwen2.5-14b-q4_k_m.gguf）" value={newModel.filename}
            onChange={(e) => setNewModel({ ...newModel, filename: e.target.value })} />
          <div style={{ display: "flex", gap: 8 }}>
            <input className="inp" placeholder="大小（可选，如 9GB）" value={newModel.size}
              onChange={(e) => setNewModel({ ...newModel, size: e.target.value })} style={{ width: 120 }} />
            <input className="inp" placeholder="描述（可选）" value={newModel.desc}
              onChange={(e) => setNewModel({ ...newModel, desc: e.target.value })} style={{ flex: 1 }} />
          </div>
          <button className="c-ok" onClick={() => void doAddModel()} disabled={busy === "add-model"}>
            添加
          </button>
        </div>
      )}

      {/* 模型列表（预置 + 自定义） */}
      <div className="set-hint" style={{ marginBottom: 8 }}>模型列表（点击下载）</div>
      {data.preset_models.map((m) => {
        const dl = data.downloads[m.id];
        const isDownloading = dl?.status === "downloading";
        const isDone = dl?.status === "done" || data.local_models.some((lm) => lm.filename === m.filename);
        return (
          <div key={m.id} className="grp-card" style={{ marginBottom: 8 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
              <div style={{ flex: 1 }}>
                <div style={{ fontWeight: 600, fontSize: 14 }}>{m.name}</div>
                <div className="set-hint">{m.desc} · {m.size}</div>
                {isDownloading && (
                  <div style={{ marginTop: 8 }}>
                    <div style={{ height: 6, background: "var(--border)", borderRadius: 3, overflow: "hidden" }}>
                      <div style={{ height: "100%", width: `${pct(dl)}%`, background: "#3b82f6", transition: "width 0.3s" }} />
                    </div>
                    <div style={{ fontSize: 11, opacity: 0.6, marginTop: 4 }}>
                      {pct(dl)}% · {(dl.downloaded / 1024 / 1024).toFixed(0)} / {(dl.total / 1024 / 1024).toFixed(0)} MB
                    </div>
                  </div>
                )}
                {dl?.status === "error" && (
                  <div style={{ fontSize: 12, color: "#ef4444", marginTop: 4 }}>下载失败: {dl.error}</div>
                )}
              </div>
              <div>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  {isDone ? (
                    <span style={{ fontSize: 12, color: "#22c55e" }}>✓ 已下载</span>
                  ) : isDownloading ? (
                    <span style={{ fontSize: 12, opacity: 0.6 }}>下载中…</span>
                  ) : (
                    <button className="w-edit" onClick={() => void doDownload(m.id)} disabled={!!busy}>
                      下载
                    </button>
                  )}
                  <button className="w-edit danger" style={{ fontSize: 11, padding: "2px 8px" }}
                    onClick={() => void doRemoveModel(m.id, m.name)} title="从列表移除">
                    ✕
                  </button>
                </div>
              </div>
            </div>
          </div>
        );
      })}

      {/* 本地模型列表 */}
      {data.local_models.length > 0 && (
        <>
          <div className="set-hint" style={{ margin: "16px 0 8px" }}>已下载模型（点击启动）</div>
          {data.local_models.map((m) => (
            <div key={m.filename} className="grp-card" style={{ marginBottom: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
                <div>
                  <div style={{ fontWeight: 600, fontSize: 14 }}>📦 {m.filename}</div>
                  <div className="set-hint">{m.size}</div>
                </div>
                {data.running && data.model === m.filename ? (
                  <span style={{ fontSize: 12, color: "#22c55e" }}>● 运行中</span>
                ) : (
                  <button className="w-primary" onClick={() => void doStart(m.filename)}
                    disabled={!!busy || !data.binary_exists}>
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
