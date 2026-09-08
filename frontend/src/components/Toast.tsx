import { useEffect, useState } from "react";
import { useUi } from "../store/ui";

const TOAST_MS = 3500;

export default function Toast() {
  const raw = useUi((s) => s.toastMsg);
  const seq = useUi((s) => s.toastSeq);
  const [show, setShow] = useState(false);

  useEffect(() => {
    if (!seq) return;
    setShow(true);
    const t = window.setTimeout(() => setShow(false), TOAST_MS);
    return () => clearTimeout(t);
  }, [seq]);

  const msg = typeof raw === "string" ? raw : raw?.msg || "";
  const actionLabel = typeof raw === "object" ? raw?.actionLabel : undefined;
  const actionCb = typeof raw === "object" ? raw?.actionCb : undefined;

  return (
    <div id="toast" className={show ? "show" : ""}>
      <span>{msg}</span>
      {actionLabel && actionCb && (
        <button
          className="toast-action"
          onClick={() => { actionCb(); setShow(false); }}
        >
          {actionLabel}
        </button>
      )}
    </div>
  );
}
