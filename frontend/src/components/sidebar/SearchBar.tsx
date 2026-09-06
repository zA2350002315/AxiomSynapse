import { Search, CheckSquare } from "../../lib/icons";

/* 会话搜索框 + 批量管理切换按钮 */
export function SearchBar({
  query,
  onQueryChange,
  selectMode,
  onToggleSelectMode,
}: {
  query: string;
  onQueryChange: (q: string) => void;
  selectMode: boolean;
  onToggleSelectMode: () => void;
}) {
  return (
    <div className="sb-search">
      <Search size={14} className="sb-search-icon" />
      <input
        className="sb-search-input"
        placeholder="搜索会话…"
        aria-label="搜索会话"
        value={query}
        onChange={(e) => onQueryChange(e.target.value)}
      />
      <button
        className={"sb-selbtn" + (selectMode ? " on" : "")}
        title={selectMode ? "完成" : "批量管理"}
        onClick={onToggleSelectMode}
      >
        {selectMode ? "完成" : <CheckSquare size={14} />}
      </button>
    </div>
  );
}
