"use client";
import { useEffect, useState } from "react";
import { useUi } from "../store/ui";

const TOAST_MS = 4500;

export default function Toast() {
  const raw = useUi((s) => s.toastMsg);
  const seq = useUi((s) => s.toastSeq);
  const [show, setShow] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    if (!seq) return;
    setShow(true);
    setExpanded(false);
    const t = window.setTimeout(() => setShow(false), TOAST_MS);
    return () => clearTimeout(t);
  }, [seq]);

  const msg = typeof raw === "string" ? raw : raw?.msg || "";
  const detail = typeof raw === "object" ? raw?.detail : undefined;
  const actionLabel = typeof raw === "object" ? raw?.actionLabel : undefined;
  const actionCb = typeof raw === "object" ? raw?.actionCb : undefined;
  const isError = typeof raw === "object" && raw?.type === "error";

  return (
    <div
      id="toast"
      className={"toast-" + (isError ? "error" : "info") + (show ? " show" : "")}
      aria-live={isError ? "assertive" : "polite"}
    >
      <span className="toast-msg">{msg}</span>
      {detail && (
        <button
          className="toast-detail-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? "收起" : "详情"}
        </button>
      )}
      {expanded && detail && (
        <pre className="toast-detail">{detail}</pre>
      )}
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
