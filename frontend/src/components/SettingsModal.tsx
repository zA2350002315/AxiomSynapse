import { lazy, Suspense, useMemo, useRef, useState } from "react";
import { useUi } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { Button, Skeleton } from "./ui";
import type { SettingsTab } from "../store/ui";
import {
  Brain, Plug, Dna, Settings, X, Search, Key,
  FileText, Archive, Terminal, Wrench,
} from "../lib/icons";
import type { ReactNode } from "react";

const ModelPane = lazy(() => import("./settings/ModelPane"));
const AbilityPane = lazy(() => import("./settings/AbilityPane"));
const MemoriesPane = lazy(() => import("./settings/MemoriesPane"));
const GeneralPane = lazy(() => import("./settings/GeneralPane"));
const LogsPane = lazy(() => import("./settings/RuntimeLogsPane"));
const ArtifactsPanel = lazy(() => import("./ArtifactsPanel"));

function PaneFallback() {
  return (
    <div className="pane-loading-pane">
      <Skeleton variant="list" rows={4} />
    </div>
  );
}

interface NavItem {
  tab: SettingsTab;
  sub: string;
  label: string;
  desc: string;
  icon: ReactNode;
  keywords: string[];
}

interface NavGroup {
  title: string;
  items: NavItem[];
}

const NAV_GROUPS: NavGroup[] = [
  {
    title: "模型",
    items: [
      { tab: "model", sub: "models", label: "模型列表", desc: "默认对话模型与生图模型配置", icon: <Brain size={15} />, keywords: ["模型", "model", "默认", "生图"] },
      { tab: "model", sub: "connections", label: "连接管理", desc: "API 服务商、Base URL 与密钥", icon: <Key size={15} />, keywords: ["连接", "api", "key", "provider", "base url"] },
    ],
  },
  {
    title: "扩展能力",
    items: [
      { tab: "connectors", sub: "", label: "MCP 与技能", desc: "按需挂载外部 MCP 连接器与本地 SKILL.md", icon: <Plug size={15} />, keywords: ["mcp", "连接器", "工具", "技能", "skill"] },
    ],
  },
  {
    title: "记忆",
    items: [
      { tab: "memory", sub: "memories", label: "长期记忆", desc: "管理偏好、事实与经验记忆", icon: <Dna size={15} />, keywords: ["记忆", "memory", "偏好", "事实"] },
      { tab: "memory", sub: "brief", label: "记忆摘要", desc: "自动蒸馏的长期记忆档案", icon: <FileText size={15} />, keywords: ["摘要", "brief", "蒸馏"] },
      { tab: "memory", sub: "advanced", label: "高级维护", desc: "记忆关联重建与画像合成", icon: <Wrench size={15} />, keywords: ["高级", "画像", "合成", "关联"] },
    ],
  },
  {
    title: "系统",
    items: [
      { tab: "system", sub: "general", label: "常规与安全", desc: "工作目录、步数上限、审批策略与搜索密钥", icon: <Settings size={15} />, keywords: ["系统", "步数", "workdir", "工作目录", "审批", "hitl", "快照", "tavily"] },
      { tab: "system", sub: "logs", label: "运行日志", desc: "运行概览、实时日志与诊断", icon: <Terminal size={15} />, keywords: ["日志", "log", "诊断", "错误"] },
      { tab: "system", sub: "artifacts", label: "产出物", desc: "会话生成的图片、文档、代码与应用", icon: <Archive size={15} />, keywords: ["产物", "artifact", "文件", "图片"] },
    ],
  },
];

const ALL_ITEMS: NavItem[] = NAV_GROUPS.flatMap((g) => g.items);

function resolveActiveItem(tab: SettingsTab, subRaw: string): NavItem {
  const byBoth = ALL_ITEMS.find((i) => i.tab === tab && i.sub === subRaw);
  if (byBoth) return byBoth;
  return ALL_ITEMS.find((i) => i.tab === tab) || ALL_ITEMS[0];
}

function renderContent(item: NavItem) {
  const content = (() => {
    if (item.tab === "connectors") return <AbilityPane />;
    if (item.tab === "model") return <ModelPane view={item.sub === "connections" ? "connections" : "models"} />;
    if (item.tab === "memory") {
      if (item.sub === "brief") return <MemoriesPane view="brief" />;
      if (item.sub === "advanced") return <MemoriesPane view="advanced" />;
      return <MemoriesPane view="memories" />;
    }
    if (item.tab === "system") {
      if (item.sub === "logs") return <LogsPane />;
      if (item.sub === "artifacts") return <div style={{ height: "100%", minHeight: 500 }}><ArtifactsPanel /></div>;
      return <GeneralPane />;
    }
    return null;
  })();
  return <Suspense fallback={<PaneFallback />}>{content}</Suspense>;
}

export default function SettingsModal() {
  const open = useUi((s) => s.settingsOpen);
  const tab = useUi((s) => s.tab);
  const subRaw = useUi((s) => s.settingsSub);
  const closeSettings = useUi((s) => s.closeSettings);
  const switchTab = useUi((s) => s.switchTab);
  const setSettingsSub = useUi((s) => s.setSettingsSub);

  const modalRef = useRef<HTMLDivElement>(null);
  useFocusTrap(modalRef, open);

  const [query, setQuery] = useState("");
  const activeItem = resolveActiveItem(tab, subRaw);

  const filteredGroups = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return NAV_GROUPS;
    return NAV_GROUPS
      .map((g) => ({
        ...g,
        items: g.items.filter(
          (i) =>
            i.label.toLowerCase().includes(q) ||
            i.desc.toLowerCase().includes(q) ||
            i.keywords.some((k) => k.toLowerCase().includes(q)),
        ),
      }))
      .filter((g) => g.items.length > 0);
  }, [query]);

  const selectItem = (item: NavItem) => {
    if (item.tab !== tab) switchTab(item.tab);
    setSettingsSub(item.sub);
  };

  return (
    <div className={"settings-mask" + (open ? " show" : "")} onClick={closeSettings}>
      <div
        className="settings-modal settings-v2"
        ref={modalRef}
        role="dialog"
        aria-modal="true"
        aria-label="控制台设置"
        onClick={(e) => e.stopPropagation()}
      >
        <aside className="stg-rail" aria-label="设置导航">
          <div className="stg-rail-title">
            <Settings size={15} />
            <span>设置</span>
          </div>

          <label className="stg-rail-filter">
            <Search size={13} aria-hidden="true" />
            <input
              type="text"
              placeholder="筛选设置…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query && (
              <button type="button" className="stg-rail-clear" onClick={() => setQuery("")} aria-label="清空筛选">
                <X size={12} />
              </button>
            )}
          </label>

          <nav className="stg-rail-nav">
            {filteredGroups.length === 0 ? (
              <div className="stg-rail-empty">无匹配设置项</div>
            ) : (
              filteredGroups.map((group) => (
                <div className="stg-rail-group" key={group.title}>
                  <div className="stg-rail-group-label">{group.title}</div>
                  {group.items.map((item) => {
                    const isActive = item.tab === activeItem.tab && item.sub === activeItem.sub;
                    return (
                      <button
                        type="button"
                        key={item.tab + ":" + item.sub}
                        className={"stg-rail-item" + (isActive ? " active" : "")}
                        aria-current={isActive ? "page" : undefined}
                        onClick={() => selectItem(item)}
                      >
                        <span className="stg-rail-icon">{item.icon}</span>
                        <span className="stg-rail-label">{item.label}</span>
                      </button>
                    );
                  })}
                </div>
              ))
            )}
          </nav>
        </aside>

        <section className="stg-main">
          <header className="stg-main-head">
            <div className="stg-main-title">
              <h2>{activeItem.label}</h2>
              <p>{activeItem.desc}</p>
            </div>
            <Button variant="ghost" size="icon" icon={<X size={16} />} onClick={closeSettings} title="关闭 (Esc)" />
          </header>

          {open && (
            <div className="stg-main-body" key={activeItem.tab + ":" + activeItem.sub}>
              {renderContent(activeItem)}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
