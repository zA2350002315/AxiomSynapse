import { useEffect, useState } from "react";
import { fetchTools, pushGroups } from "../../lib/api";
import type { ToolsResponse } from "../../types";
import { toast } from "../../store/ui";

/* ================= 工具组 =================
   全部/白名单切换；逐组开关。 */
export default function GroupsPane() {
  const [data, setData] = useState<ToolsResponse | null>(null);
  const [active, setActive] = useState<string[] | "all">("all");

  useEffect(() => {
    fetchTools()
      .then((d) => {
        setData(d);
        setActive(d.active_groups);
      })
      .catch(() => setData({ tools: [], active_groups: "all" }));
  }, []);

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  const groups = Array.from(new Set(data.tools.map((t) => t.source))).sort();
  const isAll = active === "all";

  const apply = (next: string[] | "all") => {
    setActive(next);
    pushGroups(next === "all" ? null : next)
      .then(() => toast("已更新工具组"))
      .catch((e) => toast("失败：" + e.message));
  };

  const toggleAll = () => apply(isAll ? groups : "all");

  const toggleGroup = (g: string) => {
    if (isAll) apply(groups.filter((x) => x !== g));
    else if ((active as string[]).includes(g)) apply((active as string[]).filter((x) => x !== g));
    else apply([...active, g]);
  };

  return (
    <div className="set-pane">
      <p className="set-hint">控制主 Agent 可调用哪些工具组。放开「全部」即注入所有已注册工具。</p>
      <div className="grp-all">
        <div className="t">
          <b>全部工具组</b>
          <span>{isAll ? "已放开：可调用全部工具" : "白名单模式：仅选中组"}</span>
        </div>
        <button className={"switch" + (isAll ? " on" : "")} onClick={toggleAll} />
      </div>

      {groups.length === 0 && <div className="tp-empty">还没有任何已注册工具</div>}

      {groups.map((g) => {
        const tools = data.tools.filter((t) => t.source === g);
        const on = isAll || (active as string[]).includes(g);
        return (
          <div className="grp-card plain" key={g}>
            <div className="g-head">
              <span className="g-ic">🧩</span>
              <div className="g-info">
                <div className="g-name">{g}</div>
                <div className="g-desc">{tools.length} 个工具</div>
              </div>
              <button className={"switch" + (on ? " on" : "")} onClick={() => toggleGroup(g)} />
            </div>
            <div className="g-tools" style={{ display: "flex" }}>
              {tools.map((t) => (
                <span
                  className={"g-chip" + (t.sensitive ? " lock" : "") + (t.active ? "" : " dim")}
                  key={t.name}
                  title={t.description + (t.active ? "" : "（未注入：开启该组后生效）")}
                >
                  {t.name}
                  {t.sensitive ? " 🔒" : ""}
                </span>
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}
