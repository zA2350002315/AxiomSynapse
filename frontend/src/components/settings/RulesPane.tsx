import { useEffect, useState } from "react";
import { deleteRule, fetchRules } from "../../lib/api";
import type { RuleMeta } from "../../types";
import { toast } from "../../store/ui";

/* ================= 自我改进规则 =================
   引擎从历史失败中学习自动生成（同类失败 ≥2 次 → 规则 → 注入系统提示强制遵守），
   带生命周期（同源限制/失效淘汰/时间衰减）。本面板可查看生效中的规则并手动移除。 */
export default function RulesPane() {
  const [rules, setRules] = useState<RuleMeta[] | null>(null);

  const load = () => fetchRules().then((d) => setRules(d.rules || []))
    .catch(() => setRules([]));
  useEffect(() => { void load(); }, []);

  if (!rules) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const del = async (et: string) => {
    await deleteRule(et);
    toast("已移除规则");
    load();
  };

  return (
    <div className="set-pane">
      <div className="set-hint">
        引擎从历史失败中归因出的教训，同类失败重复出现后自动升级为强制规则并注入系统提示生效。
        规则带生命周期：被证明无效自动淘汰、长期未验证自动衰减。这里可查看并手动移除过时的规则。
      </div>
      {rules.length === 0 && <div className="tp-empty">还没有自我改进规则——出现重复失败后会自动生成</div>}
      {rules.map((r) => (
        <div className="grp-card plain" key={r.error_type}>
          <div className="g-head">
            <span className="g-ic">🧭</span>
            <div className="g-info">
              <div className="g-name">
                {r.error_type}
                <span className="g-desc"> · 命中 {r.hits ?? 0} 次</span>
              </div>
              <div className="g-desc">{r.text}</div>
            </div>
            <button className="w-edit danger" onClick={() => del(r.error_type)}>
              移除
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
