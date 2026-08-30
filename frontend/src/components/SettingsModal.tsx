import { useUi } from "../store/ui";
import type { SettingsTab } from "../store/ui";
import GroupsPane from "./settings/GroupsPane";
import WorkersPane from "./settings/WorkersPane";
import ModelPane from "./settings/ModelPane";
import AutomationPane from "./settings/AutomationPane";
import MemoriesPane from "./settings/MemoriesPane";
import SkillsPane from "./settings/SkillsPane";
import TasksPane from "./settings/TasksPane";
import A2aPane from "./settings/A2aPane";
import GeneralPane from "./settings/GeneralPane";
import RulesPane from "./settings/RulesPane";

const TABS: { id: SettingsTab; icon: string; label: string }[] = [
  { id: "groups", icon: "🧩", label: "工具组" },
  { id: "workers", icon: "🤖", label: "子 Agent" },
  { id: "model", icon: "🧠", label: "模型" },
  { id: "automations", icon: "⏰", label: "定时任务" },
  { id: "memories", icon: "📚", label: "记忆" },
  { id: "skills", icon: "📖", label: "技能" },
  { id: "rules", icon: "🧭", label: "自我改进" },
  { id: "tasks", icon: "📋", label: "长程任务" },
  { id: "a2a", icon: "🔗", label: "A2A 伙伴" },
  { id: "general", icon: "⚙️", label: "通用" },
];

/* ================= 设置抽屉（右侧滑出） =================
   外壳只负责 tab 路由；各 tab 内容由其独立 pane 组件懒加载渲染。 */
export default function SettingsModal() {
  const open = useUi((s) => s.settingsOpen);
  const tab = useUi((s) => s.tab);
  const closeSettings = useUi((s) => s.closeSettings);
  const switchTab = useUi((s) => s.switchTab);
  const footHint = useUi((s) => s.footHint);

  return (
    <div className={"modal-mask" + (open ? " show" : "")}>
      <div className="modal-lg">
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
          {tab === "groups" && <GroupsPane />}
          {tab === "workers" && <WorkersPane />}
          {tab === "model" && <ModelPane />}
          {tab === "automations" && <AutomationPane />}
          {tab === "memories" && <MemoriesPane />}
          {tab === "skills" && <SkillsPane />}
          {tab === "tasks" && <TasksPane />}
          {tab === "a2a" && <A2aPane />}
          {tab === "general" && <GeneralPane />}
          {tab === "rules" && <RulesPane />}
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
