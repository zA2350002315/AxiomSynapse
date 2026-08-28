import { useEffect, useState } from "react";
import { useUi } from "../store/ui";

const TOAST_MS = 2200;

export default function Toast() {
  const msg = useUi((s) => s.toastMsg);
  const seq = useUi((s) => s.toastSeq);
  const [show, setShow] = useState(false);

  useEffect(() => {
    if (!seq) return;
    setShow(true);
    const t = window.setTimeout(() => setShow(false), TOAST_MS);
    return () => clearTimeout(t);
  }, [seq]);

  return (
    <div id="toast" className={show ? "show" : ""}>
      {msg}
    </div>
  );
}
