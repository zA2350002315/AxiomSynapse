import { lazy, Suspense, useMemo, useRef, useState } from "react";
import { useUi } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { Button, Skeleton } from "./ui";
import type { SettingsTab } from "../store/ui";
/* 设置面板懒加载：20+ Pane 各自独立 chunk，用户点到哪个才加载哪个，
   首屏 bundle 减少约 40%（重型 Pane 如 MemoryGraph/Eval/Rag 延迟加载）。 */
const WorkersPane = lazy(() => import("./settings/WorkersPane"));
const ModelPane = lazy(() => import("./settings/ModelPane"));
const AbilityPane = lazy(() => import("./settings/AbilityPane"));
const AutomationPane = lazy(() => import("./settings/AutomationPane"));
const MemoriesPane = lazy(() => import("./settings/MemoriesPane"));
const TasksPane = lazy(() => import("./settings/TasksPane"));
const A2aPane = lazy(() => import("./settings/A2aPane"));
const GeneralPane = lazy(() => import("./settings/GeneralPane"));
const LogsPane = lazy(() => import("./settings/LogsPane"));
const RuntimeLogsPane = lazy(() => import("./settings/RuntimeLogsPane"));
const RagPane = lazy(() => import("./settings/RagPane"));
const OrchestrationPane = lazy(() => import("./settings/OrchestrationPane"));
const RealtimeCollabPane = lazy(() => import("./settings/RealtimeCollabPane"));
const EvalPane = lazy(() => import("./settings/EvalPane"));
const ApiKeysPane = lazy(() => import("./settings/ApiKeysPane"));
const ReplaysPane = lazy(() => import("./settings/ReplaysPane"));
const SnapshotsPane = lazy(() => import("./settings/SnapshotsPane"));
const ArtifactsPanel = lazy(() => import("./ArtifactsPanel"));
const SkillsPane = lazy(() => import("./settings/SkillsPane"));
const PluginsPane = lazy(() => import("./settings/PluginsPane"));
const UsagePane = lazy(() => import("./settings/UsagePane").then(m => ({ default: m.UsagePane })));

/** 懒加载占位：与面板背景一致，避免切换时白屏闪烁 */
function PaneFallback() {
  return (
    <div className="pane-loading-pane">
      <Skeleton variant="list" rows={4} />
    </div>
  );
}
import {
  Brain,
  Plug,
  Dna,
  Clock,
  Settings,
  BookOpen,
  ListTodo,
  Link,
  Bot,
  ScrollText,
  X,
  Search,
  Activity,
  Database,
  Layers,
  Key,
  UserRound,
  Wrench,
  AlertCircle,
  Sparkles,
  FileText,
  Network,
  Handshake,
  Archive,
  Terminal} from "../lib/icons";
import type { ReactNode } from "react";

/* ================= 一级 Tab（豆包风格：简洁分组） ================= */
const TAB_GROUPS: { label: string; tabs: { id: SettingsTab; icon: ReactNode; label: string }[] }[] = [
  {
    label: "常用",
    tabs: [
      { id: "model", icon: <Brain size={14} />, label: "模型" },
      { id: "connectors", icon: <Plug size={14} />, label: "连接器" },
      { id: "memory", icon: <Dna size={14} />, label: "记忆" },
      { id: "system", icon: <Wrench size={14} />, label: "通用" },
    ],
  },
  {
    label: "高级",
    tabs: [
      { id: "extensions", icon: <Sparkles size={14} />, label: "技能插件" },
      { id: "knowledge", icon: <Database size={14} />, label: "知识库" },
      { id: "tasks", icon: <Clock size={14} />, label: "任务" },
      { id: "multi-agent", icon: <UserRound size={14} />, label: "多智能体" },
      { id: "a2a", icon: <Link size={14} />, label: "A2A 互联" },
      { id: "diagnosis", icon: <AlertCircle size={14} />, label: "诊断" },
    ],
  },
];

/* ================= 二级导航（左侧垂直，仅多面板域有） ================= */
const SUB: Partial<Record<SettingsTab, { id: string; label: string; icon: ReactNode; desc?: string }[]>> = {
  knowledge: [
    { id: "documents", label: "文档管理", icon: <Database size={14} />, desc: "上传、删除、向量化文档" },
    { id: "search", label: "语义搜索", icon: <Search size={14} />, desc: "测试知识库检索效果" },
  ],

  model: [
    { id: "models", label: "模型列表", icon: <Brain size={14} />, desc: "已启用模型，设默认/删除" },
    { id: "connections", label: "连接管理", icon: <Key size={14} />, desc: "API 连接与密钥管理" },
  ],

  memory: [
    { id: "memories", label: "长期记忆", icon: <Dna size={14} />, desc: "偏好、事实、经验记忆" },
    { id: "graph", label: "记忆图谱", icon: <Network size={14} />, desc: "场景时间线 + 记忆关系图谱" },
    { id: "brief", label: "记忆摘要", icon: <FileText size={14} />, desc: "AI 蒸馏的长期记忆档案" },
    { id: "advanced", label: "高级操作", icon: <Settings size={14} />, desc: "关联图重建、画像合成" },
  ],

  extensions: [
    { id: "skills", label: "技能", icon: <BookOpen size={14} />, desc: "Prompt 模板与工作流" },
    { id: "plugins", label: "插件", icon: <Layers size={14} />, desc: "功能扩展插件" },
  ],
  tasks: [
    { id: "tasks", label: "长程任务", icon: <ListTodo size={14} />, desc: "多步骤任务执行" },
    { id: "automations", label: "定时任务", icon: <Clock size={14} />, desc: "自动化排程" },
  ],
  "multi-agent": [
    { id: "realtime", label: "实时协作", icon: <Handshake size={14} />, desc: "多智能体并行分工，实时协作房间" },
    { id: "orchestration", label: "预定义编排", icon: <Layers size={14} />, desc: "顺序/并行/辩论/投票/层级编排" },
  ],
  a2a: [
    { id: "a2a", label: "A2A 互联", icon: <Link size={14} />, desc: "连接其他 AI，帮你干活" },
  ],
  system: [
    { id: "general", label: "通用", icon: <Settings size={14} />, desc: "全局参数配置" },
    { id: "workers", label: "子 Agent", icon: <Bot size={14} />, desc: "专用子 Agent 管理" },
    { id: "api-keys", label: "API 密钥", icon: <Key size={14} />, desc: "API 密钥管理" },
    { id: "artifacts", label: "产出物", icon: <Archive size={14} />, desc: "图片/文档/代码/应用管理" },
    { id: "snapshots", label: "文件快照", icon: <FileText size={14} />, desc: "改动前自动备份，一键回滚" },
  ],
  diagnosis: [
    { id: "runtime", label: "运行日志", icon: <Terminal size={14} />, desc: "引擎实时日志（WS 推送）" },
    { id: "logs", label: "审计日志", icon: <ScrollText size={14} />, desc: "安全审计日志" },
    { id: "eval", label: "评估", icon: <Activity size={14} />, desc: "模型评估框架" },
    { id: "replays", label: "会话回放", icon: <Clock size={14} />, desc: "历史会话回放" },
    { id: "usage", label: "用量", icon: <Activity size={14} />, desc: "用量监控统计" },
  ],
};

/* 有二级导航的域 */
const HAS_SUB = new Set(Object.keys(SUB));

/* ================= 设置内搜索索引 ================= */
type SearchEntry = {
  tab: SettingsTab;
  sub?: string;
  label: string;
  icon: ReactNode;
  keywords: string[];
};

const SEARCH_INDEX: SearchEntry[] = [
  {
    tab: "model", sub: "models", label: "模型列表", icon: <Brain size={14} />,
    keywords: ["模型", "model", "默认模型", "模型列表", "新增模型", "删除模型"],
  },
  {
    tab: "model", sub: "connections", label: "连接管理", icon: <Key size={14} />,
    keywords: ["连接", "connection", "api key", "密钥", "provider", "厂商", "base url", "接口地址"],
  },
  {
    tab: "connectors", sub: "", label: "连接器管理", icon: <Plug size={14} />,
    keywords: ["连接器", "mcp", "已接入", "工具", "tool", "服务器", "挂载", "市场", "安装", "自定义", "stdio"],
  },
  {
    tab: "extensions", sub: "skills", label: "技能", icon: <BookOpen size={14} />,
    keywords: ["技能", "skill", "prompt", "模板", "工作流", "扩展"],
  },
  {
    tab: "extensions", sub: "plugins", label: "插件", icon: <Layers size={14} />,
    keywords: ["插件", "plugin", "扩展", "启用", "禁用", "卸载"],
  },
  {
    tab: "memory", sub: "memories", label: "长期记忆", icon: <Dna size={14} />,
    keywords: ["记忆", "memory", "长期记忆", "偏好", "事实", "preference", "fact", "反馈", "撤回", "删除"],
  },
  {
    tab: "memory", sub: "graph", label: "记忆图谱", icon: <Network size={14} />,
    keywords: ["图谱", "graph", "关系图", "场景", "时间线", "关联", "记忆网络", "scenes", "links"],
  },
  {
    tab: "memory", sub: "brief", label: "记忆摘要", icon: <FileText size={14} />,
    keywords: ["摘要", "brief", "蒸馏", "记忆档案", "长期记忆正文", "AI 蒸馏"],
  },
  {
    tab: "memory", sub: "advanced", label: "记忆高级操作", icon: <Settings size={14} />,
    keywords: ["关联图", "重建关联", "画像", "合成画像", "高级", "advanced"],
  },
  {
    tab: "knowledge", sub: "documents", label: "文档管理", icon: <Database size={14} />,
    keywords: ["知识库", "rag", "文档", "document", "上传", "删除", "向量化", "分块", "embedding"],
  },
  {
    tab: "knowledge", sub: "search", label: "语义搜索", icon: <Search size={14} />,
    keywords: ["搜索", "search", "检索", "语义搜索", "知识库", "rag"],
  },
  {
    tab: "tasks", sub: "tasks", label: "长程任务", icon: <ListTodo size={14} />,
    keywords: ["任务", "task", "长程任务", "计划", "plan", "进度", "步骤", "done", "running"],
  },
  {
    tab: "tasks", sub: "automations", label: "定时任务（自动化）", icon: <Clock size={14} />,
    keywords: ["自动化", "automation", "定时任务", "排程", "schedule", "触发器", "cron", "每天", "每小时", "立即执行"],
  },
  {
    tab: "a2a", sub: "a2a", label: "A2A 互联", icon: <Link size={14} />,
    keywords: ["a2a", "伙伴", "partner", "远程agent", "agent card", "收件箱", "inbox", "实例", "端点", "token"],
  },
  {
    tab: "multi-agent", sub: "orchestration", label: "多智能体编排", icon: <Layers size={14} />,
    keywords: ["编排", "orchestration", "多智能体", "角色", "researcher", "writer", "reviewer", "模式", "协作"],
  },
  {
    tab: "system", sub: "general", label: "通用设置", icon: <Settings size={14} />,
    keywords: ["通用", "general", "最大步数", "max steps", "上下文", "context", "预算", "budget", "工作目录", "workdir", "审批", "hitl", "模式", "保存"],
  },
  {
    tab: "system", sub: "workers", label: "子 Agent", icon: <Bot size={14} />,
    keywords: ["子agent", "worker", "委派", "专用agent", "工具", "模型", "启用", "停用", "运行中"],
  },
  {
    tab: "system", sub: "api-keys", label: "API 密钥", icon: <Key size={14} />,
    keywords: ["api密钥", "api key", "密钥", "key", "创建", "轮换", "删除", "速率限制", "用量"],
  },
  {
    tab: "diagnosis", sub: "runtime", label: "运行日志", icon: <Terminal size={14} />,
    keywords: ["运行日志", "实时日志", "引擎日志", "log", "实时", "ws", "websocket", "llm调用", "工具执行", "耗时", "token", "错误", "error", "警告", "warn", "调试", "debug", "过滤", "搜索"],
  },
  {
    tab: "diagnosis", sub: "logs", label: "审计日志", icon: <ScrollText size={14} />,
    keywords: ["审计日志", "安全审计", "audit", "操作记录", "日志", "log"],
  },
  {
    tab: "diagnosis", sub: "eval", label: "评估框架", icon: <Activity size={14} />,
    keywords: ["评估", "eval", "评测", "数据集", "dataset", "评分", "scorer", "报告", "report", "指标"],
  },
  {
    tab: "diagnosis", sub: "replays", label: "会话回放", icon: <Clock size={14} />,
    keywords: ["回放", "replay", "历史会话", "会话记录", "时间线", "消息"],
  },
  {
    tab: "diagnosis", sub: "usage", label: "用量监控", icon: <Activity size={14} />,
    keywords: ["用量", "usage", "统计", "token", "成本", "花费", "趋势"],
  },
  {
    tab: "system", sub: "snapshots", label: "文件快照", icon: <FileText size={14} />,
    keywords: ["快照", "snapshot", "回滚", "还原", "备份", "撤销改动", "rollback"],
  },
];

/* ================= 内容渲染映射 ================= */
function renderContent(tab: SettingsTab, sub: string) {
  const content = (() => {
  if (tab === "connectors") return <AbilityPane />;

  if (tab === "knowledge") {
    if (sub === "documents") return <RagPane view="documents" />;
    if (sub === "search") return <RagPane view="search" />;
  }

  if (tab === "model") {
    if (sub === "models") return <ModelPane view="models" />;
    if (sub === "connections") return <ModelPane view="connections" />;
  }

  if (tab === "memory") {
    if (sub === "memories") return <MemoriesPane view="memories" />;
    if (sub === "graph") return <MemoriesPane view="graph" />;
    if (sub === "brief") return <MemoriesPane view="brief" />;
    if (sub === "advanced") return <MemoriesPane view="advanced" />;
  }

  if (tab === "extensions") {
    if (sub === "skills") return <SkillsPane />;
    if (sub === "plugins") return <PluginsPane />;
  }
  if (tab === "tasks") {
    if (sub === "tasks") return <TasksPane />;
    if (sub === "automations") return <AutomationPane />;
  }
  if (tab === "multi-agent") {
    if (sub === "realtime") return <RealtimeCollabPane />;
    if (sub === "orchestration") return <OrchestrationPane />;
  }
  if (tab === "a2a") {
    if (sub === "a2a") return <A2aPane />;
  }
  if (tab === "system") {
    if (sub === "general") return <GeneralPane />;
    if (sub === "workers") return <WorkersPane />;
    if (sub === "api-keys") return <ApiKeysPane />;
    if (sub === "artifacts") return <div style={{ height: "100%", minHeight: 500 }}><ArtifactsPanel /></div>;
    if (sub === "snapshots") return <SnapshotsPane />;
  }
  if (tab === "diagnosis") {
    if (sub === "runtime") return <RuntimeLogsPane />;
    if (sub === "logs") return <LogsPane />;
    if (sub === "eval") return <EvalPane />;
    if (sub === "replays") return <ReplaysPane />;
    if (sub === "usage") return <UsagePane />;
  }
  return null;
  })();
  return <Suspense fallback={<PaneFallback />}>{content}</Suspense>;
}

/* ================= 设置弹窗 ================= */
export default function SettingsModal() {
  const open = useUi((s) => s.settingsOpen);
  const tab = useUi((s) => s.tab);
  const closeSettings = useUi((s) => s.closeSettings);
  const switchTab = useUi((s) => s.switchTab);
  const footHint = useUi((s) => s.footHint);
  const subRaw = useUi((s) => s.settingsSub);
  const setSettingsSub = useUi((s) => s.setSettingsSub);
  const sub = subRaw || (SUB[tab as SettingsTab]?.[0]?.id ?? "");

  const modalRef = useRef<HTMLDivElement>(null);
  useFocusTrap(modalRef, open);

  const [searchQ, setSearchQ] = useState("");
  const [searchFocus, setSearchFocus] = useState(false);

  /* 搜索过滤：匹配 label 或 keywords */
  const searchResults = useMemo(() => {
    const q = searchQ.trim().toLowerCase();
    if (!q) return [];
    return SEARCH_INDEX.filter((e) =>
      e.label.toLowerCase().includes(q) ||
      e.keywords.some((k) => k.toLowerCase().includes(q)),
    );
  }, [searchQ]);

  const jumpTo = (entry: SearchEntry) => {
    switchTab(entry.tab);
    if (entry.sub) setSettingsSub(entry.sub);
    setSearchQ("");
    setSearchFocus(false);
  };

  const hasSub = HAS_SUB.has(tab as string);
  const subItems = SUB[tab as SettingsTab] || [];

  return (
    <div className={"settings-mask" + (open ? " show" : "")} onClick={closeSettings}>
      <div className="settings-modal" ref={modalRef} role="dialog" aria-modal="true" aria-label="控制台设置" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>
            <Settings size={18} /> 控制台设置
          </h2>
          <Button variant="ghost" size="icon" icon={<X />} onClick={closeSettings} title="关闭" />
        </div>

        {/* 设置内搜索 */}
        <div className="settings-search-wrap">
          <div className={"settings-search" + (searchFocus ? " focus" : "")}>
            <Search size={14} />
            <input
              type="text"
              placeholder="搜索设置…（如 token、步数、自动化、日志）"
              value={searchQ}
              onChange={(e) => setSearchQ(e.target.value)}
              onFocus={() => setSearchFocus(true)}
              onBlur={() => setTimeout(() => setSearchFocus(false), 150)}
            />
            {searchQ && (
              <button className="settings-search-clear" onClick={() => setSearchQ("")}>✕</button>
            )}
          </div>
          {/* 搜索结果下拉 */}
          {searchFocus && searchQ && (
            <div className="settings-search-results">
              {searchResults.length === 0 ? (
                <div className="settings-search-empty">没有匹配「{searchQ}」的设置项</div>
              ) : (
                searchResults.map((e) => (
                  <button
                    key={e.tab + (e.sub || "")}
                    className="settings-search-item"
                    onMouseDown={(ev) => { ev.preventDefault(); jumpTo(e); }}
                  >
                    <span className="ss-icon">{e.icon}</span>
                    <span className="ss-label">{e.label}</span>
                  </button>
                ))
              )}
            </div>
          )}
        </div>

        {/* 一级 Tabs（分组） */}
        <div className="settings-tab-groups">
          {TAB_GROUPS.map((g) => (
            <div key={g.label} className="stg-group">
              <span className="stg-label">{g.label}</span>
              <div className="stg-tabs">
                {g.tabs.map((t) => (
                  <button
                    key={t.id}
                    className={"stg-tab" + (tab === t.id ? " active" : "")}
                    aria-current={tab === t.id ? "page" : undefined}
                    onClick={() => switchTab(t.id)}
                  >
                    {t.icon}
                    <span>{t.label}</span>
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>

        {/* 内容区域：关闭时不渲染，避免后台持续轮询 */}
        {open && (
        <div className="modal-body">
          {hasSub ? (
            <div className="settings-sublayout">
              {/* 左侧垂直二级导航 */}
              <nav className="settings-sidenav">
                {subItems.map((item) => (
                  <button
                    key={item.id}
                    className={"settings-sidenav-item" + (sub === item.id ? " active" : "")}
                    aria-current={sub === item.id ? "page" : undefined}
                    onClick={() => setSettingsSub(item.id)}
                  >
                    <span className="ssn-icon">{item.icon}</span>
                    <span className="ssn-text">
                      <span className="ssn-label">{item.label}</span>
                      {item.desc && <span className="ssn-desc">{item.desc}</span>}
                    </span>
                  </button>
                ))}
              </nav>
              {/* 右侧内容 */}
              <div className="settings-subcontent">
                {renderContent(tab, sub)}
              </div>
            </div>
          ) : (
            renderContent(tab, sub)
          )}
        </div>
        )}

        <div className="modal-foot">
          <span className="foot-hint">{footHint}</span>
          <Button variant="primary" onClick={closeSettings}>完成</Button>
        </div>
      </div>
    </div>
  );
}
