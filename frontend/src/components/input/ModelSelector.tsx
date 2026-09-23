import { Button, Loading } from "../ui";
import { Brain } from "../../lib/icons";

/* 模型选择器：按钮 + 下拉菜单（显示所有连接的 chat 模型） */
export function ModelSelector({
  currentLabel,
  model,
  open,
  chatModels,
  onToggle,
  onPick,
}: {
  currentLabel: string;
  model: string;
  open: boolean;
  chatModels: { id: string; label: string; conn: string }[];
  onToggle: () => void;
  onPick: (m: { id: string; label: string }) => void;
}) {
  return (
    <div className="model-wrap">
      <Button variant="ghost" size="sm" icon={<Brain />} onClick={onToggle} title={`切换模型（当前：${model || "默认"}）`} ariaExpanded={open}>
        {currentLabel}
      </Button>
      {open && (
        <div className="model-menu">
          {chatModels.length === 0 ? (
            <div className="model-menu-empty">
              <Loading text="加载中…（或在「设置 → 模型连接」添加）" />
            </div>
          ) : (
            chatModels.map((m) => {
              const sel = m.id === model;
              return (
                <div
                  key={m.id}
                  className={"model-menu-item" + (sel ? " sel" : "")}
                  onClick={() => onPick(m)}
                >
                  <span className="model-dot">●</span>
                  <span className="model-name">{m.label}</span>
                  <span className="model-conn">{m.conn}</span>
                </div>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}
