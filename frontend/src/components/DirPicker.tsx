import { useEffect, useRef, useState } from "react";
import { browseDir, fetchSettings, saveSettings, mkdirPath } from "../lib/api";
import { useUi } from "../store/ui";
import { toast } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";
import { Skeleton } from "./ui";

/* ================= 工作目录选择器（卡片式弹出） =================
   紧凑卡片：当前路径 + 面包屑 + 快捷位置 + 目录列表 + 路径输入。
   点击遮罩或 ✕ 关闭；选定后即时写入运行时设置。 */

// 快捷位置：Windows 常见目录。USERPROFILE 在浏览器端不可直接读取，
// 用后端 browse 接口返回的盘符拼接常见路径（不存在时 browse 会报错，UI 兜底）。
const QUICK_DIRS = [
  { label: "桌面", suffix: "Desktop" },
  { label: "文档", suffix: "Documents" },
  { label: "下载", suffix: "Downloads" },
];

function quickPath(suffix: string, drive: string): string {
  return drive + "Users\\" + suffix;
}

export default function DirPicker() {
  const open = useUi((s) => s.dirPickerOpen);
  const close = useUi((s) => s.closeDirPicker);
  const [current, setCurrent] = useState("");
  const [parent, setParent] = useState<string | undefined>();
  const [dirs, setDirs] = useState<string[]>([]);
  const [isRoot, setIsRoot] = useState(false);
  const [pathInput, setPathInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedWorkdir, setSavedWorkdir] = useState("");
  const cardRef = useRef<HTMLDivElement>(null);
  const navigationTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useFocusTrap(cardRef, open);

  useEffect(() => () => {
    if (navigationTimer.current !== null) clearTimeout(navigationTimer.current);
  }, [open]);

  // Esc 关闭目录选择器
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);

  const load = async (p: string) => {
    setLoading(true);
    try {
      const d = await browseDir(p);
      setCurrent(d.path);
      setParent(d.parent);
      setDirs(d.dirs);
      setIsRoot(!!d.is_root);
      setPathInput(d.path);
    } catch (e) {
      // 路径不可访问（如快捷目录不存在、乱码路径）→ 兜底回根目录
      if (p !== "") {
        toast("路径不可访问，已返回根目录");
        load("");
      } else {
        toast("浏览失败：" + (e instanceof Error ? e.message : e));
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      load("");
      // 读取当前已保存的 workdir 用于高亮
      fetchSettings().then(d => {
        const wd = d?.workdir || "";
        setSavedWorkdir(wd);
      }).catch(() => {});
    }
  }, [open]);

  // 点击遮罩关闭
  const onMaskClick = (e: React.MouseEvent) => {
    if (e.target === e.currentTarget) close();
  };

  const navigateToInput = () => {
    if (pathInput.trim()) load(pathInput.trim());
  };

  const choose = async (path: string) => {
    if (saving) return;
    setSaving(true);
    try {
      const settings = await saveSettings({ workdir: path });
      toast("工作目录已设为 " + settings.workdir);
      close();
    } catch (e) {
      toast("工作目录保存失败：" + (e instanceof Error ? e.message : e));
    } finally {
      setSaving(false);
    }
  };

  const makeDir = async () => {
    const name = prompt("新建文件夹名：");
    if (!name) return;
    try {
      await mkdirPath(`${current}/${name}`);
      load(current);
      toast("已创建 " + name);
    } catch (e) {
      toast("创建失败：" + (e instanceof Error ? e.message : e));
    }
  };

  // 面包屑：路径分段可点击
  const breadcrumbs = current ? current.replace(/\\/g, "/").split("/").filter(Boolean) : [];

  if (!open) return null;

  return (
    <div className="dir-card-mask" onClick={onMaskClick}>
      <div className="dir-card" ref={cardRef} role="dialog" aria-modal="true" aria-label="工作目录选择器" onClick={(e) => e.stopPropagation()}>
        {/* 头部 */}
        <div className="dir-card-head">
          <div className="dir-card-title">
            <span className="dir-card-ic">📂</span>
            <span>工作目录</span>
          </div>
          <button className="dir-card-x" onClick={close}>✕</button>
        </div>

        {/* 当前已设置 */}
        {savedWorkdir && (
          <div className="dir-card-current">
            <span className="dir-card-current-label">当前</span>
            <span className="dir-card-current-path" title={savedWorkdir}>{savedWorkdir}</span>
          </div>
        )}

        {/* 路径输入 */}
        <div className="dir-card-pathrow">
          <input
            className="dir-card-input"
            aria-label="输入目录路径"
            value={pathInput}
            onChange={(e) => setPathInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") navigateToInput(); }}
            placeholder="输入路径后回车跳转"
            spellCheck={false}
          />
          <button className="dir-card-btn" onClick={navigateToInput} title="跳转">前往</button>
          <button className="dir-card-btn ghost" onClick={makeDir} title="在当前目录新建文件夹">+ 新建</button>
        </div>

        {/* 面包屑 */}
        {breadcrumbs.length > 0 && (
          <div className="dir-card-crumbs">
            {!isRoot && parent && (
              <button type="button" className="dir-crumb up" onClick={() => load(parent)} title="上级目录" aria-label="上级目录">↩</button>
            )}
            {breadcrumbs.map((seg, i) => {
              const subPath = breadcrumbs.slice(0, i + 1).join("/");
              const isLast = i === breadcrumbs.length - 1;
              return (
                <span key={i} className="dir-crumb-sep">
                  <button
                    type="button"
                    className={"dir-crumb" + (isLast ? " last" : "")}
                    onClick={() => !isLast && load(subPath)}
                    disabled={isLast}
                    aria-label={isLast ? seg : `跳转到 ${seg}`}
                  >
                    {seg}
                  </button>
                  {!isLast && <span className="dir-crumb-slash">/</span>}
                </span>
              );
            })}
          </div>
        )}

        {/* 快捷位置 */}
        <div className="dir-card-quick">
          {QUICK_DIRS.map((q) => {
            const drive = current ? current.replace(/\\/g, "/").split("/")[0] + "\\" : "C:\\";
            const p = quickPath(q.suffix, drive);
            return (
              <button key={q.label} className="dir-quick-btn" onClick={() => load(p)}>
                {q.label}
              </button>
            );
          })}
        </div>

        {/* 目录列表 */}
        <div className="dir-card-list">
          {loading && <div style={{ padding: "4px 0" }}><Skeleton variant="list" rows={4} /></div>}
          {!loading && dirs.length === 0 && (
            <div className="dir-card-empty">没有子目录</div>
          )}
          {!loading && dirs.map((d) => {
            const name = d.replace(/\\/g, "/").split("/").pop() || d;
            const isActive = d === savedWorkdir;
            return (
              <div
                className={"dir-card-item" + (isActive ? " active" : "")}
                key={d}
                onClick={() => {
                  if (navigationTimer.current !== null) clearTimeout(navigationTimer.current);
                  navigationTimer.current = setTimeout(() => void load(d), 300);
                }}
                onDoubleClick={() => {
                  if (navigationTimer.current !== null) clearTimeout(navigationTimer.current);
                  void choose(d);
                }}
                title={d}
              >
                <span className="dir-card-item-ic">📁</span>
                <span className="dir-card-item-name">{name}</span>
                {isActive && <span className="dir-card-item-badge">当前</span>}
              </div>
            );
          })}
        </div>

        {/* 底部 */}
        <div className="dir-card-foot">
          <span className="dir-card-hint">双击目录或点「选择」确认 · 即时生效</span>
          <div className="dir-card-actions">
            <button className="dir-card-btn ghost" onClick={close}>取消</button>
            <button className="dir-card-btn primary" onClick={() => void choose(current)} disabled={!current || loading || saving}>
              {saving ? "保存中…" : "选择此目录"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
