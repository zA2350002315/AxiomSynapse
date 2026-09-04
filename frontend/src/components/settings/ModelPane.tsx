import { useEffect, useState } from "react";
import { fetchModelsConfig } from "../../lib/api";
import type { ModelsConfig, ProviderDef } from "../../types";
import ConnectionModal from "../ConnectionModal";

/* ================= 模型设置（WorkBuddy 式极简） =================
   面板只做一件事：＋ 新增自定义模型按钮 → 弹窗内完成配置
   （快速添加三字段 / 已启用模型管理 / 连接 Key 管理全在弹窗里）。
   日常切换模型走对话输入区的 🧠 快捷切换器。 */
export default function ModelPane() {
  const [cfg, setCfg] = useState<ModelsConfig | null>(null);
  const [connOpen, setConnOpen] = useState(false);
  const [connEditing, setConnEditing] = useState<ProviderDef | null>(null);

  const load = () =>
    fetchModelsConfig().then(setCfg).catch(() => setCfg({ providers: {}, models: [] }));

  useEffect(() => {
    void load();
  }, []);

  const model = cfg?.default_model || "";
  const currentLabel = model
    ? cfg?.models.find((x) => x.id === model)?.label || model
    : "未设置（点下方按钮添加）";

  return (
    <div className="set-pane">
      <div className="set-head">
        <span>
          模型{" "}
          <span className="sub">
            当前对话默认：{currentLabel}
            {model ? "（切换单击输入区 🧠 即可）" : ""}
          </span>
        </span>
      </div>

      <button
        className="w-edit"
        style={{ width: "100%", padding: "12px 0", fontSize: 14 }}
        onClick={() => setConnOpen(true)}
      >
        ＋ 新增自定义模型 / 管理已有模型
      </button>
      <div className="tp-hint" style={{ marginTop: 8 }}>
        三字段接入：粘贴接口地址 → 填 Key → 填模型名。已有模型的删除与 Key 管理也在弹窗里。
      </div>

      {connOpen && (
        <ConnectionModal
          connection={connEditing}
          onEditConnection={(pid) => {
            const p = cfg?.providers[pid];
            if (!p) return;
            setConnOpen(false); // 先关再开：切到编辑模式（batch 表单，可改 Key）
            setTimeout(() => {
              setConnEditing({
                id: pid,
                name: p.name || pid,
                base_url: p.base_url || "",
                env_key: p.env_key || "",
              } as ProviderDef);
              setConnOpen(true);
            }, 0);
          }}
          onClose={() => {
            setConnOpen(false);
            setConnEditing(null);
            void load();
          }}
        />
      )}
    </div>
  );
}
