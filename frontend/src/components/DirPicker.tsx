import { useEffect, useState } from "react";
import { browseDir, saveSettings } from "../lib/api";
import { useUi } from "../store/ui";
import { toast } from "../store/ui";

/* ================= 工作目录选择器（#dirModal 全高抽屉） =================
   受 ui.dirPickerOpen 控制；选定后写入运行时设置 workdir。 */
export default function DirPicker() {
  const open = useUi((s) => s.dirPickerOpen);
  const close = useUi((s) => s.closeDirPicker);
  const [current, setCurrent] = useState("");
  const [parent, setParent] = useState<string | undefined>();
  const [dirs, setDirs] = useState<string[]>([]);
  const [isRoot, setIsRoot] = useState(false);

  const load = async (p: string) => {
    try {
      const d = await browseDir(p);
      setCurrent(d.path);
      setParent(d.parent);
      setDirs(d.dirs);
      setIsRoot(!!d.is_root);
    } catch (e) {
      toast("浏览失败：" + (e instanceof Error ? e.message : e));
    }
  };

  useEffect(() => {
    if (open) load("");
  }, [open]);

  if (!open) return null;

  const choose = async () => {
    await saveSettings({ workdir: current });
    toast("工作目录已设为 " + current);
    close();
  };

  return (
    <div id="dirModal" className="modal-mask show">
      <div className="modal-lg">
        <div className="modal-head">
          <h2>
            <span className="ic">📂</span> 选择工作目录
          </h2>
          <button className="modal-x" onClick={close}>
            ✕
          </button>
        </div>

        <div className="dir-loc">
          <span className="dir-loc-ic">📁</span>
          <span className="dir-loc-path">{current || "(根)"}</span>
          <button className="c-ok" onClick={choose}>
            选择此目录
          </button>
        </div>

        <div className="dir-list">
          {!isRoot && parent && (
            <div className="dir-item up" onClick={() => load(parent)}>
              <span className="di-ic">↩</span>
              <span className="di-name">上级目录</span>
            </div>
          )}
          {dirs.length === 0 && (
            <div className="tp-empty" style={{ padding: 20 }}>
              没有子目录
            </div>
          )}
          {dirs.map((d) => (
            <div className="dir-item" key={d} onClick={() => load(d)}>
              <span className="di-ic">📂</span>
              <span className="di-name">{d.split("/").pop() || d}</span>
              <span className="di-path">{d}</span>
            </div>
          ))}
        </div>

        <div className="modal-foot">
          <span className="foot-hint">选择后工作目录会写入运行时设置（重启生效）</span>
          <button className="modal-close ghost" onClick={close}>
            取消
          </button>
        </div>
      </div>
    </div>
  );
}
