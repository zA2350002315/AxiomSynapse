import { useEffect, useState } from "react";
import {
  disableManagerPlugin,
  enableManagerPlugin,
  fetchManagerPlugins,
  uninstallManagerPlugin,
} from "../../lib/api";
import { askConfirm, toast } from "../../store/ui";
import { Card, Empty, ErrorState, Skeleton } from "../ui";
import type { ManagerPlugin } from "../../types";

/* ================= 插件管理（新系统） =================
   列表：名称 / 版本 / 描述 / 启用状态 / 加载状态
   操作：启用/禁用切换 / 卸载（带确认）
   统计：总数 / 已启用 / 已加载 */

export default function PluginsPane() {
  const [plugins, setPlugins] = useState<ManagerPlugin[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actioning, setActioning] = useState<string | null>(null);

  const load = () => {
    setLoading(true);
    setError(null);
    fetchManagerPlugins()
      .then((d) => setPlugins(d.plugins || []))
      .catch((e) => setError((e as Error)?.message || "加载插件列表失败"))
      .finally(() => setLoading(false));
  };

  useEffect(load, []);

  const toggleEnable = async (p: ManagerPlugin) => {
    setActioning(p.name);
    try {
      const fn = p.enabled ? disableManagerPlugin : enableManagerPlugin;
      const r = await fn(p.name);
      if (r.ok) {
        toast(`✓ 已${p.enabled ? "禁用" : "启用"} ${p.name}`);
        load();
      } else {
        toast(`操作失败：${p.name} 不存在`);
      }
    } catch (e) {
      toast(`操作失败：${(e as Error)?.message || String(e)}`);
    } finally {
      setActioning(null);
    }
  };

  const doUninstall = (p: ManagerPlugin) => {
    askConfirm(
      `确定要卸载插件「${p.name}」吗？此操作不可恢复。`,
      async () => {
        setActioning(p.name);
        try {
          const r = await uninstallManagerPlugin(p.name);
          if (r.ok) {
            toast(`✓ 已卸载 ${p.name}`);
            load();
          } else {
            toast(`卸载失败：${p.name} 不存在`);
          }
        } catch (e) {
          toast(`卸载失败：${(e as Error)?.message || String(e)}`);
        } finally {
          setActioning(null);
        }
      }
    );
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={load} /></div>;

  const enabledCount = plugins.filter((p) => p.enabled).length;
  const loadedCount = plugins.filter((p) => p.loaded).length;

  return (
    <div className="set-pane">
      {/* 统计卡片 */}
      <Card title="插件概览" desc="新插件系统（Plugin Manager）">
        <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 12, marginBottom: 12 }}>
          <div style={{ textAlign: "center", padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div style={{ fontSize: 24, fontWeight: 700 }}>{plugins.length}</div>
            <div style={{ fontSize: 11, opacity: 0.6 }}>总数</div>
          </div>
          <div style={{ textAlign: "center", padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div style={{ fontSize: 24, fontWeight: 700, color: "#22c55e" }}>{enabledCount}</div>
            <div style={{ fontSize: 11, opacity: 0.6 }}>已启用</div>
          </div>
          <div style={{ textAlign: "center", padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)" }}>
            <div style={{ fontSize: 24, fontWeight: 700, color: "#3b82f6" }}>{loadedCount}</div>
            <div style={{ fontSize: 11, opacity: 0.6 }}>已加载</div>
          </div>
        </div>
        <button className="w-edit" onClick={load}>↻ 刷新列表</button>
      </Card>

      {/* 插件列表 */}
      <Card title="插件列表" desc={`共 ${plugins.length} 个插件`}>
        {plugins.length === 0 ? (
          <Empty icon="🧩" text="还没有安装任何插件" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {plugins.map((p) => {
              const isActioning = actioning === p.name;
              return (
                <div
                  key={p.name}
                  style={{
                    padding: 12,
                    borderRadius: 8,
                    border: "1px solid var(--border)",
                    backgroundColor: p.enabled ? "transparent" : "rgba(0,0,0,0.02)",
                    opacity: p.enabled ? 1 : 0.6,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                        <span style={{ fontWeight: 600, fontSize: 14 }}>{p.name}</span>
                        <span style={{ fontSize: 11, opacity: 0.5 }}>v{p.version}</span>
                        {p.enabled ? (
                          <span style={{ fontSize: 10, padding: "2px 6px", borderRadius: 4, backgroundColor: "rgba(34,197,94,0.15)", color: "#22c55e" }}>已启用</span>
                        ) : (
                          <span style={{ fontSize: 10, padding: "2px 6px", borderRadius: 4, backgroundColor: "rgba(107,114,128,0.15)", color: "#6b7280" }}>已禁用</span>
                        )}
                        {p.loaded ? (
                          <span style={{ fontSize: 10, padding: "2px 6px", borderRadius: 4, backgroundColor: "rgba(59,130,246,0.15)", color: "#3b82f6" }}>已加载</span>
                        ) : (
                          <span style={{ fontSize: 10, padding: "2px 6px", borderRadius: 4, backgroundColor: "rgba(239,68,68,0.15)", color: "#ef4444" }}>未加载</span>
                        )}
                      </div>
                      <div style={{ fontSize: 12, opacity: 0.7, lineHeight: 1.5 }}>
                        {p.description || "（无描述）"}
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
                      <button
                        className={p.enabled ? "w-edit" : "c-ok"}
                        onClick={() => toggleEnable(p)}
                        disabled={isActioning}
                        style={{ fontSize: 12 }}
                      >
                        {isActioning ? "…" : p.enabled ? "禁用" : "启用"}
                      </button>
                      <button
                        className="w-edit danger"
                        onClick={() => doUninstall(p)}
                        disabled={isActioning}
                        style={{ fontSize: 12 }}
                      >
                        卸载
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
