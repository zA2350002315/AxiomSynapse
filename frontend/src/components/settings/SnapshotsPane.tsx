import { useCallback, useEffect, useState } from "react";
import { fetchSnapshots, restoreSnapshot, type FileSnapshot } from "../../lib/api";
import { toast } from "../../store/ui";
import { Button, Card, Chip, Empty, ErrorState, Skeleton } from "../ui";

function formatTs(iso: string): string {
  const d = new Date(iso);
  return isNaN(d.getTime())
    ? iso
    : d.toLocaleString("zh-CN", {
        month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit",
      });
}

const KIND_LABEL: Record<FileSnapshot["kind"], string> = {
  file: "文件",
  dir: "目录",
  missing: "新建",
};

export default function SnapshotsPane() {
  const [items, setItems] = useState<FileSnapshot[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    fetchSnapshots()
      .then((d) => setItems(d || []))
      .catch((e) => setError((e as Error)?.message || "加载失败"))
      .finally(() => setLoading(false));
  }, []);

  useEffect(load, [load]);

  const onRestore = (s: FileSnapshot) => {
    setBusyId(s.id);
    restoreSnapshot(s.id)
      .then((r) => {
        toast(`已还原：${r.target}`);
        load();
      })
      .catch((e) => toast(`还原失败：${(e as Error)?.message || e}`))
      .finally(() => setBusyId(null));
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={6} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={load} /></div>;

  return (
    <div className="set-pane">
      <Card
        title={`文件快照（${items.length}）`}
        desc="写操作执行前自动备份磁盘文件，可一键还原到改动前"
      >
        <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
          <Button variant="ghost" size="sm" onClick={load}>↻ 刷新</Button>
        </div>

        {items.length === 0 ? (
          <Empty icon="💾" text="还没有文件快照，智能体修改文件后会自动记录到这里" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {items.map((s) => (
              <div
                key={s.id}
                style={{
                  display: "flex", alignItems: "center", gap: 10,
                  padding: "8px 10px",
                  border: "1px solid var(--border, #e5e7eb)",
                  borderRadius: 8,
                }}
              >
                <Chip tone="muted">{KIND_LABEL[s.kind]}</Chip>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{
                    fontSize: 13, fontFamily: "monospace",
                    overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
                  }}>
                    {s.target}
                  </div>
                  <div style={{ fontSize: 11, opacity: 0.55, marginTop: 2 }}>
                    {formatTs(s.ts)} · {s.operation}
                    {s.thread_id ? ` · ${s.thread_id.slice(-8)}` : ""}
                  </div>
                </div>
                <Button
                  variant="primary" size="sm"
                  disabled={busyId === s.id}
                  onClick={() => onRestore(s)}
                >
                  {busyId === s.id ? "还原中…" : "还原"}
                </Button>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
