import { lazy, Suspense, useMemo, useRef, useState } from "react";
import { useUi } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { Button, Skeleton } from "./ui";
import type { SettingsTab } from "../store/ui";
import {
  Brain, Plug, Dna, Settings, X, Search, Key, Wrench,
  FileText, Network, Archive, Terminal,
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

const TABS: { id: SettingsTab; icon: ReactNode; label: string }[] = [
  { id: "model", icon: <Brain size={14} />, label: "模型" },
  { id: "connectors", icon: <Plug size={14} />, label: "MCP 与技能" },
  { id: "memory", icon: <Dna size={14} />, label: "记忆" },
  { id: "system", icon: <Wrench size={14} />, label: "系统与日志" },
];

const SUB: Partial<Record<SettingsTab, { id: string; label: string; icon: ReactNode; desc?: string }[]>> = {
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
  system: [
    { id: "general", label: "系统设置", icon: <Settings size={14} />, desc: "工作目录 / 步数 / 审批 / 快照" },
    { id: "logs", label: "运行日志", icon: <Terminal size={14} />, desc: "运行概览与实时日志" },
    { id: "artifacts", label: "产出物", icon: <Archive size={14} />, desc: "图片/文档/代码/应用管理" },
  ],
};

type SearchEntry = { tab: SettingsTab; sub?: string; label: string; icon: ReactNode; keywords: string[] };

const SEARCH_INDEX: SearchEntry[] = [
  { tab: "model", sub: "models", label: "模型列表", icon: <Brain size={14} />, keywords: ["模型", "model", "默认模型"] },
  { tab: "model", sub: "connections", label: "连接管理", icon: <Key size={14} />, keywords: ["连接", "api key", "provider", "base url"] },
  { tab: "connectors", sub: "", label: "MCP 与技能", icon: <Plug size={14} />, keywords: ["mcp", "连接器", "工具", "技能", "skill"] },
  { tab: "memory", sub: "memories", label: "长期记忆", icon: <Dna size={14} />, keywords: ["记忆", "memory", "偏好", "事实"] },
  { tab: "memory", sub: "graph", label: "记忆图谱", icon: <Network size={14} />, keywords: ["图谱", "graph", "场景"] },
  { tab: "memory", sub: "brief", label: "记忆摘要", icon: <FileText size={14} />, keywords: ["摘要", "brief", "蒸馏"] },
  { tab: "system", sub: "general", label: "系统设置", icon: <Settings size={14} />, keywords: ["步数", "workdir", "审批", "hitl", "快照", "tavily"] },
  { tab: "system", sub: "logs", label: "运行日志", icon: <Terminal size={14} />, keywords: ["日志", "log", "诊断", "错误"] },
  { tab: "system", sub: "artifacts", label: "产出物", icon: <Archive size={14} />, keywords: ["产物", "artifact", "文件"] },
];

function renderContent(tab: SettingsTab, sub: string) {
  const content = (() => {
    if (tab === "connectors") return <AbilityPane />;
    if (tab === "model") return <ModelPane view={sub === "connections" ? "connections" : "models"} />;
    if (tab === "memory") {
      if (sub === "graph") return <MemoriesPane view="graph" />;
      if (sub === "brief") return <MemoriesPane view="brief" />;
      if (sub === "advanced") return <MemoriesPane view="advanced" />;
      return <MemoriesPane view="memories" />;
    }
    if (tab === "system") {
      if (sub === "logs") return <LogsPane />;
      if (sub === "artifacts") return <div style={{ height: "100%", minHeight: 500 }}><ArtifactsPanel /></div>;
      return <GeneralPane />;
    }
    return null;
  })();
  return <Suspense fallback={<PaneFallback />}>{content}</Suspense>;
}

export default function SettingsModal() {
  const open = useUi((s) => s.settingsOpen);
  const tab = useUi((s) => s.tab);
  const closeSettings = useUi((s) => s.closeSettings);
  const switchTab = useUi((s) => s.switchTab);
  const footHint = useUi((s) => s.footHint);
  const subRaw = useUi((s) => s.settingsSub);
  const setSettingsSub = useUi((s) => s.setSettingsSub);
  const subItems = SUB[tab] || [];
  const sub = subRaw || (subItems[0]?.id ?? "");

  const modalRef = useRef<HTMLDivElement>(null);
  useFocusTrap(modalRef, open);

  const [searchQ, setSearchQ] = useState("");
  const [searchFocus, setSearchFocus] = useState(false);

  const searchResults = useMemo(() => {
    const q = searchQ.trim().toLowerCase();
    if (!q) return [];
    return SEARCH_INDEX.filter((e) =>
      e.label.toLowerCase().includes(q) || e.keywords.some((k) => k.toLowerCase().includes(q)),
    );
  }, [searchQ]);

  const jumpTo = (entry: SearchEntry) => {
    switchTab(entry.tab);
    if (entry.sub) setSettingsSub(entry.sub);
    setSearchQ("");
    setSearchFocus(false);
  };

  return (
    <div className={"settings-mask" + (open ? " show" : "")} onClick={closeSettings}>
      <div className="settings-modal" ref={modalRef} role="dialog" aria-modal="true" aria-label="控制台设置" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2><Settings size={18} /> 控制台设置</h2>
          <Button variant="ghost" size="icon" icon={<X />} onClick={closeSettings} title="关闭" />
        </div>

        <div className="settings-search-wrap">
          <div className={"settings-search" + (searchFocus ? " focus" : "")}>
            <Search size={14} />
            <input
              type="text"
              placeholder="搜索设置…（如 模型、MCP、记忆、日志）"
              value={searchQ}
              onChange={(e) => setSearchQ(e.target.value)}
              onFocus={() => setSearchFocus(true)}
              onBlur={() => setTimeout(() => setSearchFocus(false), 150)}
            />
            {searchQ && <button className="settings-search-clear" onClick={() => setSearchQ("")}>✕</button>}
          </div>
          {searchFocus && searchQ && (
            <div className="settings-search-results">
              {searchResults.length === 0 ? (
                <div className="settings-search-empty">没有匹配「{searchQ}」的设置项</div>
              ) : (
                searchResults.map((e) => (
                  <button key={e.tab + (e.sub || "")} className="settings-search-item" onMouseDown={(ev) => { ev.preventDefault(); jumpTo(e); }}>
                    <span className="ss-icon">{e.icon}</span>
                    <span className="ss-label">{e.label}</span>
                  </button>
                ))
              )}
            </div>
          )}
        </div>

        <div className="settings-tab-groups">
          <div className="stg-group">
            <div className="stg-tabs">
              {TABS.map((t) => (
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
        </div>

        {open && (
          <div className="modal-body">
            {subItems.length > 0 ? (
              <div className="settings-sublayout">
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
