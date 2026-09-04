import { useEffect, useState } from "react";
import { useUi } from "../store/ui";
import { Segmented } from "./ui";
import type { SettingsTab } from "../store/ui";
import WorkersPane from "./settings/WorkersPane";
import ModelPane from "./settings/ModelPane";
import AbilityPane from "./settings/AbilityPane";
import AutomationPane from "./settings/AutomationPane";
import MemoriesPane from "./settings/MemoriesPane";
import TasksPane from "./settings/TasksPane";
import A2aPane from "./settings/A2aPane";
import GeneralPane from "./settings/GeneralPane";
import LogsPane from "./settings/LogsPane";

const TABS: { id: SettingsTab; icon: string; label: string }[] = [
  { id: "model", icon: "🧠", label: "模型" },
  { id: "ability", icon: "🔌", label: "能力" },
  { id: "memory", icon: "🧬", label: "记忆与人格" },
  { id: "tasks", icon: "⏰", label: "任务" },
  { id: "general", icon: "⚙️", label: "通用与诊断" },
];

/* 组内二级分段：原 12 个一级 tab 收编为 5 个域，低频面板在域内切换 */
const SUB: Partial<Record<SettingsTab, { id: string; label: string; icon: string }[]>> = {
  memory: [
    { id: "memories", label: "记忆", icon: "📚" },
  ],
  tasks: [
    { id: "tasks", label: "长程任务", icon: "📋" },
    { id: "automations", label: "定时任务", icon: "⏰" },
    { id: "a2a", label: "A2A 伙伴", icon: "🔗" },
  ],
  general: [
    { id: "general", label: "通用", icon: "⚙️" },
    { id: "workers", label: "子 Agent", icon: "🤖" },
    { id: "logs", label: "日志", icon: "📜" },
  ],
};

/* ================= 设置弹窗（WorkBuddy 式：点击即居中弹出） =================
   外壳只负责 tab 路由；各 tab 内容由其独立 pane 组件懒加载渲染。 */
export default function SettingsModal() {
  const open = useUi((s) => s.settingsOpen);
  const tab = useUi((s) => s.tab);
  const closeSettings = useUi((s) => s.closeSettings);
  const switchTab = useUi((s) => s.switchTab);
  const footHint = useUi((s) => s.footHint);
  const [sub, setSub] = useState(
    (SUB[tab as SettingsTab]?.[0]?.id as string) ?? "");
  useEffect(() => {
    setSub((SUB[tab as SettingsTab]?.[0]?.id as string) ?? "");
  }, [tab]);

  return (
    <div className={"settings-mask" + (open ? " show" : "")}>
      <div className="settings-modal">
        <div className="modal-head">
          <h2>
            <span className="ic">⚙</span> 控制台设置
          </h2>
          <button className="modal-x" onClick={closeSettings}>
            ✕
          </button>
        </div>

        <div className="set-tabs">
          {TABS.map((t) => (
            <div
              key={t.id}
              className={"set-tab" + (tab === t.id ? " active" : "")}
              onClick={() => switchTab(t.id)}
            >
              <span>{t.icon}</span>
              <span>{t.label}</span>
            </div>
          ))}
        </div>

        <div className="modal-body">
          {tab === "model" && <ModelPane />}
          {tab === "ability" && <AbilityPane />}
          {(tab === "memory" || tab === "tasks" || tab === "general") && (
            <>
              <Segmented
                value={sub}
                onChange={setSub}
                options={(SUB[tab] ?? []).map((o) => ({ ...o }))}
              />
              {tab === "memory" && sub === "memories" && <MemoriesPane />}
              {tab === "tasks" && sub === "tasks" && <TasksPane />}
              {tab === "tasks" && sub === "automations" && <AutomationPane />}
              {tab === "tasks" && sub === "a2a" && <A2aPane />}
              {tab === "general" && sub === "general" && <GeneralPane />}
              {tab === "general" && sub === "workers" && <WorkersPane />}
              {tab === "general" && sub === "logs" && <LogsPane />}
            </>
          )}
        </div>

        <div className="modal-foot">
          <span className="foot-hint">{footHint}</span>
          <button className="modal-close" onClick={closeSettings}>
            完成
          </button>
        </div>
      </div>
    </div>
  );
}
