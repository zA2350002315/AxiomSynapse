import { useEffect, useState } from "react";
import { createApiKey, deleteApiKey, fetchApiKeys, rotateApiKey } from "../../lib/api";
import { askConfirm, toast } from "../../store/ui";
import { Card, Chip, Empty, ErrorState, Skeleton, UsageBar } from "../ui";
import type { ApiKey, ApiKeyCreateRequest, ApiKeyCreateResponse } from "../../types";

/* ================= API 密钥管理 =================
   密钥列表 + 创建（折叠） + 删除 + 轮换 + 明文一次性显示 */

const STATUS_TONE: Record<string, "ok" | "muted" | "danger"> = {
  active: "ok",
  expired: "muted",
  revoked: "danger",
};

function formatDate(iso?: string): string {
  if (!iso) return "永不过期";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleDateString("zh-CN");
}

function PlaintextAlert({ data, onClose }: { data: ApiKeyCreateResponse; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    navigator.clipboard.writeText(data.plaintext).then(() => {
      setCopied(true);
      toast("✓ 已复制");
      setTimeout(() => setCopied(false), 2000);
    }).catch(() => toast("复制失败，请手动复制"));
  };
  return (
    <div style={{ padding: 14, borderRadius: 8, backgroundColor: "rgba(234,179,8,0.08)", border: "1px solid rgba(234,179,8,0.3)", marginBottom: 12 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
        <span style={{ fontSize: 13, fontWeight: 600, color: "#ca8a04" }}>⚠ 新密钥已创建（明文仅此次显示）</span>
        <button className="w-edit" style={{ fontSize: 11, padding: "2px 8px" }} onClick={onClose}>×</button>
      </div>
      <div style={{ padding: 10, borderRadius: 6, backgroundColor: "var(--bg-secondary)", fontFamily: "monospace", fontSize: 12, wordBreak: "break-all", marginBottom: 8, border: "1px solid var(--border)" }}>
        {data.plaintext}
      </div>
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <button className="c-ok" style={{ fontSize: 12 }} onClick={copy}>{copied ? "✓ 已复制" : "📋 复制"}</button>
        <span style={{ fontSize: 11, opacity: 0.5 }}>{data.key_id}</span>
      </div>
    </div>
  );
}

export default function ApiKeysPane() {
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actioning, setActioning] = useState<string | null>(null);
  const [newKey, setNewKey] = useState<ApiKeyCreateResponse | null>(null);
  const [showCreate, setShowCreate] = useState(false);

  // 创建表单
  const [name, setName] = useState("");
  const [expiresInDays, setExpiresInDays] = useState("");
  const [rateLimit, setRateLimit] = useState("100");
  const [dailyLimit, setDailyLimit] = useState("10000");
  const [creating, setCreating] = useState(false);

  const load = () => {
    setLoading(true);
    setError(null);
    fetchApiKeys()
      .then((d) => setKeys(d.keys || []))
      .catch((e) => setError((e as Error)?.message || "加载失败"))
      .finally(() => setLoading(false));
  };

  useEffect(load, []);

  const doCreate = () => {
    if (!name.trim()) { toast("请输入密钥名称"); return; }
    setCreating(true);
    const params: ApiKeyCreateRequest = {
      name: name.trim(),
      rate_limit: parseInt(rateLimit) || 100,
      daily_limit: parseInt(dailyLimit) || 10000,
    };
    if (expiresInDays) {
      const n = parseInt(expiresInDays);
      if (n > 0) params.expires_in_days = n;
    }
    createApiKey(params)
      .then((r) => {
        if (r.ok) {
          setNewKey(r);
          toast("✓ 密钥已创建，请保存明文");
          setName(""); setExpiresInDays(""); setShowCreate(false);
          load();
        }
      })
      .catch((e) => toast(`创建失败：${(e as Error)?.message || e}`))
      .finally(() => setCreating(false));
  };

  const doDelete = (id: string) => {
    const k = keys.find((x) => x.id === id);
    askConfirm(`删除密钥「${k?.name || id}」？使用该密钥的请求将立即失效。`, async () => {
      setActioning(id);
      try { await deleteApiKey(id); toast("✓ 已删除"); load(); }
      catch (e) { toast(`删除失败：${(e as Error)?.message || e}`); }
      finally { setActioning(null); }
    });
  };

  const doRotate = (id: string) => {
    const k = keys.find((x) => x.id === id);
    askConfirm(`轮换密钥「${k?.name || id}」？旧密钥将立即失效。`, async () => {
      setActioning(id);
      try {
        const r = await rotateApiKey(id);
        if (r.ok) {
          setNewKey({ ok: true, key_id: r.new_key_id, plaintext: r.new_plaintext, key_info: r.new_key_info, warning: r.warning || "新密钥明文仅此次显示" });
          toast("✓ 已轮换，请保存新明文");
          load();
        }
      }
      catch (e) { toast(`轮换失败：${(e as Error)?.message || e}`); }
      finally { setActioning(null); }
    });
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={3} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={load} /></div>;

  const activeCount = keys.filter((k) => k.status === "active").length;

  return (
    <div className="set-pane">
      {newKey && <PlaintextAlert data={newKey} onClose={() => setNewKey(null)} />}

      <Card
        title="API 密钥"
        desc={`${keys.length} 个密钥，${activeCount} 个有效`}
        actions={
          <div style={{ display: "flex", gap: 6 }}>
            <button className="c-ok" style={{ fontSize: 12 }} onClick={() => setShowCreate(!showCreate)}>
              {showCreate ? "收起" : "＋ 新建"}
            </button>
            <button className="w-edit" style={{ fontSize: 12 }} onClick={load}>↻</button>
          </div>
        }
      >
        {showCreate && (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 10, padding: 12, borderRadius: 8, backgroundColor: "var(--bg-secondary)", marginBottom: 12 }}>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>名称 *</label>
              <input className="inp" value={name} onChange={(e) => setName(e.target.value)} placeholder="如：生产环境" />
            </div>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>过期天数</label>
              <input className="inp" type="number" min={1} value={expiresInDays} onChange={(e) => setExpiresInDays(e.target.value)} placeholder="永不过期" />
            </div>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>速率/分钟</label>
              <input className="inp" type="number" min={1} value={rateLimit} onChange={(e) => setRateLimit(e.target.value)} />
            </div>
            <div>
              <label style={{ fontSize: 11, opacity: 0.7, display: "block", marginBottom: 3 }}>日限额</label>
              <input className="inp" type="number" min={1} value={dailyLimit} onChange={(e) => setDailyLimit(e.target.value)} />
            </div>
            <div style={{ gridColumn: "1 / -1", display: "flex", gap: 8 }}>
              <button className="c-ok" onClick={doCreate} disabled={creating}>{creating ? "创建中…" : "创建"}</button>
              <button className="w-edit" onClick={() => setShowCreate(false)}>取消</button>
            </div>
          </div>
        )}

        {keys.length === 0 ? (
          <Empty icon="🔑" text="还没有 API 密钥" action={<button className="c-ok" style={{ fontSize: 12, marginTop: 8 }} onClick={() => setShowCreate(true)}>创建第一个密钥</button>} />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 500, overflowY: "auto" }}>
            {keys.map((k) => (
              <div key={k.id} style={{ padding: "10px 14px", borderRadius: 8, border: "1px solid var(--border)", opacity: k.status !== "active" ? 0.5 : 1 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 6 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
                    <span style={{ fontSize: 13, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{k.name}</span>
                    <Chip tone={STATUS_TONE[k.status] || "muted"}>{k.status}</Chip>
                    {k.key_prefix && <span style={{ fontSize: 11, fontFamily: "monospace", opacity: 0.4 }}>{k.key_prefix}…</span>}
                  </div>
                  <div style={{ display: "flex", gap: 4, flexShrink: 0 }}>
                    <button className="w-edit" style={{ fontSize: 11, padding: "2px 8px" }} onClick={() => doRotate(k.id)} disabled={actioning === k.id || k.status !== "active"}>轮换</button>
                    <button className="w-edit danger" style={{ fontSize: 11, padding: "2px 8px" }} onClick={() => doDelete(k.id)} disabled={actioning === k.id}>删除</button>
                  </div>
                </div>
                <div style={{ display: "flex", gap: 16, fontSize: 11, opacity: 0.5, marginBottom: k.status === "active" ? 6 : 0 }}>
                  <span>创建 {formatDate(k.created_at)}</span>
                  <span>过期 {formatDate(k.expires_at)}</span>
                  <span>{k.rate_limit}/分钟</span>
                </div>
                {k.status === "active" && (
                  <UsageBar value={k.usage_today || 0} max={k.daily_limit} label="今日用量" />
                )}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
