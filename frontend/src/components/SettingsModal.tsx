import { useMemo, useState } from "react";
import { useUi } from "../store/ui";
import { Tabs, Button } from "./ui";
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
import RuntimeLogsPane from "./settings/RuntimeLogsPane";
import RagPane from "./settings/RagPane";
import OrchestrationPane from "./settings/OrchestrationPane";
import EvalPane from "./settings/EvalPane";
import ApiKeysPane from "./settings/ApiKeysPane";
import ReplaysPane from "./settings/ReplaysPane";
import ArtifactsPanel from "./ArtifactsPanel";
import SkillsPane from "./settings/SkillsPane";
import PluginsPane from "./settings/PluginsPane";
import { UsagePane } from "./settings/UsagePane";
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
  Globe,
  Plus,
  AlertCircle,
  Sparkles,
  FileText,
  Network,
  Archive,
  Terminal,
} from "../lib/icons";
import type { ReactNode } from "react";

/* ================= 一级 Tab（9个域，连接器/知识库提升为一级） ================= */
const TABS: { id: SettingsTab; icon: ReactNode; label: string }[] = [
  { id: "model", icon: <Brain size={14} />, label: "模型" },
  { id: "connectors", icon: <Plug size={14} />, label: "连接器" },
  { id: "extensions", icon: <Sparkles size={14} />, label: "扩展" },
  { id: "memory", icon: <Dna size={14} />, label: "记忆" },
  { id: "knowledge", icon: <Database size={14} />, label: "知识库" },
  { id: "tasks", icon: <Clock size={14} />, label: "任务" },
  { id: "multi-agent", icon: <UserRound size={14} />, label: "多智能体" },
  { id: "system", icon: <Wrench size={14} />, label: "系统" },
  { id: "diagnosis", icon: <AlertCircle size={14} />, label: "诊断" },
];

/* ================= 二级导航（左侧垂直，仅多面板域有） ================= */
const SUB: Partial<Record<SettingsTab, { id: string; label: string; icon: ReactNode; desc?: string }[]>> = {
  connectors: [
    { id: "installed", label: "已接入", icon: <Plug size={14} />, desc: "已安装的 MCP 服务器" },
    { id: "market", label: "连接器市场", icon: <Globe size={14} />, desc: "浏览并安装连接器" },
    { id: "custom", label: "手动添加", icon: <Plus size={14} />, desc: "自定义 MCP 服务器" },
  ],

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
    { id: "a2a", label: "A2A 伙伴", icon: <Link size={14} />, desc: "远程 Agent 协作" },
    { id: "orchestration", label: "编排", icon: <Layers size={14} />, desc: "多智能体编排" },
  ],
  system: [
    { id: "general", label: "通用", icon: <Settings size={14} />, desc: "全局参数配置" },
    { id: "workers", label: "子 Agent", icon: <Bot size={14} />, desc: "专用子 Agent 管理" },
    { id: "api-keys", label: "API 密钥", icon: <Key size={14} />, desc: "API 密钥管理" },
    { id: "artifacts", label: "产出物", icon: <Archive size={14} />, desc: "图片/文档/代码/应用管理" },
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
    tab: "connectors", sub: "installed", label: "已接入连接器", icon: <Plug size={14} />,
    keywords: ["连接器", "mcp", "已接入", "工具", "tool", "服务器", "挂载", "可见"],
  },
  {
    tab: "connectors", sub: "market", label: "连接器市场", icon: <Globe size={14} />,
    keywords: ["市场", "market", "连接器", "安装", "浏览", "mcp"],
  },
  {
    tab: "connectors", sub: "custom", label: "手动添加连接器", icon: <Plus size={14} />,
    keywords: ["手动添加", "自定义", "custom", "mcp", "stdio", "命令", "连接器"],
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
    tab: "multi-agent", sub: "a2a", label: "A2A 伙伴", icon: <Link size={14} />,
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
];

/* ================= 内容渲染映射 ================= */
function renderContent(tab: SettingsTab, sub: string) {
  // 无二级导航的域
  // 有二级导航的域
  if (tab === "connectors") {
    if (sub === "installed") return <AbilityPane view="installed" />;
    if (sub === "market") return <AbilityPane view="market" />;
    if (sub === "custom") return <AbilityPane view="custom" />;
  }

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
    if (sub === "a2a") return <A2aPane />;
    if (sub === "orchestration") return <OrchestrationPane />;
  }
  if (tab === "system") {
    if (sub === "general") return <GeneralPane />;
    if (sub === "workers") return <WorkersPane />;
    if (sub === "api-keys") return <ApiKeysPane />;
    if (sub === "artifacts") return <div style={{ height: "100%", minHeight: 500 }}><ArtifactsPanel /></div>;
  }
  if (tab === "diagnosis") {
    if (sub === "runtime") return <RuntimeLogsPane />;
    if (sub === "logs") return <LogsPane />;
    if (sub === "eval") return <EvalPane />;
    if (sub === "replays") return <ReplaysPane />;
    if (sub === "usage") return <UsagePane />;
  }
  return null;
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
      <div className="settings-modal" onClick={(e) => e.stopPropagation()}>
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

        {/* 一级 Tabs */}
        <Tabs
          value={tab}
          onChange={switchTab}
          variant="line"
          options={TABS.map((t) => ({ id: t.id, label: t.label, icon: t.icon }))}
        />

        {/* 内容区域：有二级导航 → 左侧垂直导航 + 右侧内容；无二级导航 → 直接内容 */}
        <div className="modal-body">
          {hasSub ? (
            <div className="settings-sublayout">
              {/* 左侧垂直二级导航 */}
              <nav className="settings-sidenav">
                {subItems.map((item) => (
                  <button
                    key={item.id}
                    className={"settings-sidenav-item" + (sub === item.id ? " active" : "")}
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

        <div className="modal-foot">
          <span className="foot-hint">{footHint}</span>
          <Button variant="primary" onClick={closeSettings}>完成</Button>
        </div>
      </div>
    </div>
  );
}
