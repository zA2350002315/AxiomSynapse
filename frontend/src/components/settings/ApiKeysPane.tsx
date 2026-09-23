import { useEffect, useState } from "react";
import { createApiKey, deleteApiKey, fetchApiKeys, rotateApiKey } from "../../lib/api";
import { askConfirm, toast } from "../../store/ui";
import { Card, Chip, Empty, ErrorState, Skeleton, UsageBar } from "../ui";
import type { ApiKey, ApiKeyCreateRequest, ApiKeyCreateResponse } from "../../types";

/* ================= API 密钥管理 =================
   密钥列表 + 创建（模态框） + 删除 + 轮换 + 明文一次性显示 */

const STATUS_TONE: Record<string, "ok" | "muted" | "danger"> = {
  active: "ok",
  expired: "muted",
  revoked: "danger",
};

const STATUS_LABEL: Record<string, string> = {
  active: "有效",
  expired: "已过期",
  revoked: "已撤销",
};

function formatDate(iso?: string): string {
  if (!iso) return "永不过期";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleDateString("zh-CN");
}

/* ---------- 明文密钥模态框 ---------- */
function KeyCreatedModal({ data, onClose }: { data: ApiKeyCreateResponse; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const [saved, setSaved] = useState(false);

  const copy = () => {
    navigator.clipboard.writeText(data.plaintext).then(() => {
      setCopied(true);
      toast("✓ 已复制到剪贴板");
      setTimeout(() => setCopied(false), 2000);
    }).catch(() => toast("复制失败，请手动复制"));
  };

  const handleClose = () => {
    if (!saved) {
      askConfirm("确认已保存密钥？关闭后将无法再次查看明文。", () => onClose());
      return;
    }
    onClose();
  };

  return (
    <div style={{
      position: "fixed", inset: 0, zIndex: 9999,
      backgroundColor: "rgba(0,0,0,0.6)", backdropFilter: "blur(4px)",
      display: "flex", alignItems: "center", justifyContent: "center",
    }} onClick={handleClose}>
      <div style={{
        width: 480, maxWidth: "90vw",
        backgroundColor: "var(--bg-primary)", borderRadius: 12,
        border: "1px solid var(--border)", boxShadow: "0 20px 60px rgba(0,0,0,0.4)",
        overflow: "hidden",
      }} onClick={(e) => e.stopPropagation()}>
        {/* 头部 */}
        <div style={{
          padding: "20px 24px",
          background: "linear-gradient(135deg, rgba(34,197,94,0.1), rgba(34,197,94,0.02))",
          borderBottom: "1px solid var(--border)",
        }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
            <span style={{ fontSize: 24 }}>🔑</span>
            <span style={{ fontSize: 16, fontWeight: 700, color: "var(--text-primary)" }}>密钥创建成功</span>
          </div>
          <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
            请立即复制并安全保存，<span style={{ color: "#ef4444", fontWeight: 600 }}>关闭后将无法再次查看</span>
          </div>
        </div>

        {/* 密钥展示 */}
        <div style={{ padding: "20px 24px" }}>
          <div style={{ fontSize: 11, color: "var(--text-tertiary)", marginBottom: 6, textTransform: "uppercase", letterSpacing: 0.5 }}>
            API Key
          </div>
          <div style={{
            padding: "12px 14px", borderRadius: 8,
            backgroundColor: "var(--bg-secondary)",
            border: "1px solid var(--border)",
            fontFamily: "monospace", fontSize: 13,
            wordBreak: "break-all", lineHeight: 1.5,
            color: "var(--text-primary)",
            marginBottom: 12,
          }}>
            {data.plaintext}
          </div>

          <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
            <button
              className="c-ok"
              style={{ flex: 1, fontSize: 13, padding: "8px 16px" }}
              onClick={copy}
            >
              {copied ? "✓ 已复制" : "📋 复制密钥"}
            </button>
          </div>

          <label style={{
            display: "flex", alignItems: "center", gap: 8,
            fontSize: 12, color: "var(--text-secondary)",
            cursor: "pointer", userSelect: "none",
          }}>
            <input
              type="checkbox"
              checked={saved}
              onChange={(e) => setSaved(e.target.checked)}
              style={{ width: 16, height: 16, accentColor: "var(--accent)" }}
            />
            我已安全保存此密钥
          </label>
        </div>

        {/* 底部 */}
        <div style={{
          padding: "16px 24px",
          borderTop: "1px solid var(--border)",
          display: "flex", justifyContent: "flex-end",
        }}>
          <button
            className="c-ok"
            style={{ fontSize: 13, padding: "8px 20px", opacity: saved ? 1 : 0.6 }}
            onClick={handleClose}
          >
            完成
          </button>
        </div>
      </div>
    </div>
  );
}

/* ---------- 密钥列表项 ---------- */
function KeyItem({ k, onRotate, onDelete, actioning }: {
  k: ApiKey;
  onRotate: () => void;
  onDelete: () => void;
  actioning: boolean;
}) {
  const isActive = k.status === "active";
  return (
    <div style={{
      padding: "14px 16px", borderRadius: 10,
      border: "1px solid var(--border)",
      backgroundColor: "var(--bg-secondary)",
      opacity: isActive ? 1 : 0.55,
      transition: "all 0.15s ease",
    }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, marginBottom: 10 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
            <span style={{ fontSize: 14, fontWeight: 600, color: "var(--text-primary)" }}>{k.name}</span>
            <Chip tone={STATUS_TONE[k.status] || "muted"}>{STATUS_LABEL[k.status] || k.status}</Chip>
          </div>
          {k.key_prefix && (
            <div style={{ fontSize: 12, fontFamily: "monospace", color: "var(--text-tertiary)" }}>
              {k.key_prefix}…
            </div>
          )}
        </div>
        <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
          {isActive && (
            <button
              className="w-edit"
              style={{ fontSize: 12, padding: "4px 10px" }}
              onClick={onRotate}
              disabled={actioning}
            >
              轮换
            </button>
          )}
          <button
            className="w-edit danger"
            style={{ fontSize: 12, padding: "4px 10px" }}
            onClick={onDelete}
            disabled={actioning}
          >
            删除
          </button>
        </div>
      </div>

      <div style={{ display: "flex", gap: 16, fontSize: 11, color: "var(--text-tertiary)", marginBottom: isActive ? 8 : 0 }}>
        <span>创建 {formatDate(k.created_at)}</span>
        <span>过期 {formatDate(k.expires_at)}</span>
        <span>{k.rate_limit}/分钟</span>
      </div>

      {isActive && (
        <UsageBar value={k.usage_today || 0} max={k.daily_limit} label="今日用量" />
      )}
    </div>
  );
}

/* ---------- 主组件 ---------- */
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
    const rl = parseInt(rateLimit, 10);
    if (!Number.isFinite(rl) || rl < 1) { toast("速率限制需为不小于 1 的整数"); return; }
    const dl = parseInt(dailyLimit, 10);
    if (!Number.isFinite(dl) || dl < 1) { toast("日限额需为不小于 1 的整数"); return; }
    let expires: number | undefined;
    if (expiresInDays.trim()) {
      const n = parseInt(expiresInDays, 10);
      if (!Number.isFinite(n) || n < 1) { toast("过期天数需为不小于 1 的整数"); return; }
      expires = n;
    }
    setCreating(true);
    const params: ApiKeyCreateRequest = {
      name: name.trim(),
      rate_limit: rl,
      daily_limit: dl,
    };
    if (expires) params.expires_in_days = expires;
    createApiKey(params)
      .then((r) => {
        setNewKey(r);
        setName(""); setExpiresInDays(""); setShowCreate(false);
        load();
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
        setNewKey({ key_id: r.new_key_id, plaintext: r.new_plaintext, key_info: r.new_key_info, warning: r.warning || "新密钥明文仅此次显示" });
        load();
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
      {/* 明文密钥模态框 */}
      {newKey && <KeyCreatedModal data={newKey} onClose={() => setNewKey(null)} />}

      <Card
        title="API 密钥"
        desc={`${keys.length} 个密钥，${activeCount} 个有效`}
        actions={
          <div style={{ display: "flex", gap: 6 }}>
            <button className="c-ok" style={{ fontSize: 13, padding: "6px 14px" }} onClick={() => setShowCreate(!showCreate)}>
              {showCreate ? "收起" : "＋ 新建密钥"}
            </button>
            <button className="w-edit" style={{ fontSize: 13, padding: "6px 10px" }} onClick={load} title="刷新">↻</button>
          </div>
        }
      >
        {showCreate && (
          <div style={{
            padding: 16, borderRadius: 10,
            backgroundColor: "var(--bg-secondary)",
            border: "1px solid var(--border)",
            marginBottom: 16,
          }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: "var(--text-primary)", marginBottom: 12 }}>新建 API 密钥</div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: 12, marginBottom: 12 }}>
              <div>
                <label style={{ fontSize: 11, color: "var(--text-secondary)", display: "block", marginBottom: 4 }}>名称 *</label>
                <input className="inp" value={name} onChange={(e) => setName(e.target.value)} placeholder="如：生产环境、CI/CD" />
              </div>
              <div>
                <label style={{ fontSize: 11, color: "var(--text-secondary)", display: "block", marginBottom: 4 }}>过期天数</label>
                <input className="inp" type="number" min={1} value={expiresInDays} onChange={(e) => setExpiresInDays(e.target.value)} placeholder="永不过期" />
              </div>
              <div>
                <label style={{ fontSize: 11, color: "var(--text-secondary)", display: "block", marginBottom: 4 }}>速率限制（次/分钟）</label>
                <input className="inp" type="number" min={1} value={rateLimit} onChange={(e) => setRateLimit(e.target.value)} />
              </div>
              <div>
                <label style={{ fontSize: 11, color: "var(--text-secondary)", display: "block", marginBottom: 4 }}>日限额（次/天）</label>
                <input className="inp" type="number" min={1} value={dailyLimit} onChange={(e) => setDailyLimit(e.target.value)} />
              </div>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <button className="c-ok" onClick={doCreate} disabled={creating || !name.trim()} style={{ fontSize: 13, padding: "8px 20px" }}>
                {creating ? "创建中…" : "创建密钥"}
              </button>
              <button className="w-edit" onClick={() => setShowCreate(false)} style={{ fontSize: 13, padding: "8px 16px" }}>取消</button>
            </div>
          </div>
        )}

        {keys.length === 0 ? (
          <Empty
            icon="🔑"
            text="还没有 API 密钥，创建后可通过 HTTP API 程序化调用本平台"
            action={<button className="c-ok" style={{ fontSize: 13, marginTop: 12 }} onClick={() => setShowCreate(true)}>创建第一个密钥</button>}
          />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 500, overflowY: "auto", paddingRight: 4 }}>
            {keys.map((k) => (
              <KeyItem
                key={k.id}
                k={k}
                onRotate={() => doRotate(k.id)}
                onDelete={() => doDelete(k.id)}
                actioning={actioning === k.id}
              />
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
