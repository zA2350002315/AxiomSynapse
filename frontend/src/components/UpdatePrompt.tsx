import { useEffect, useState } from "react";
import { onUpdateAvailable, startWatch } from "../lib/versionWatch";

/* 新版本提示：检测到后端部署了新前端时，右下角弹一条可刷新提示（可关闭）。 */
export default function UpdatePrompt() {
  const [show, setShow] = useState(false);

  useEffect(() => {
    startWatch();
    const off = onUpdateAvailable(() => setShow(true));
    return off;
  }, []);

  if (!show) return null;

  const reload = () => window.location.reload();

  return (
    <div className="update-prompt" role="status">
      <span className="update-prompt-text">检测到新版本</span>
      <button className="update-prompt-go" onClick={reload}>刷新更新</button>
      <button className="update-prompt-x" onClick={() => setShow(false)} title="稍后">✕</button>
    </div>
  );
}
