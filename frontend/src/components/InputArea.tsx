import { useEffect, useRef } from "react";
import { useConsole } from "../store/console";
import { useUi } from "../store/ui";
import { ATTACH_ICON } from "../lib/toolIcon";

/* ================= 底部输入区 =================
   文本框（Enter 发送 / Shift+Enter 换行）+ 附件 + 工作目录按钮 + 发送/停止 + 拖拽上传。 */
export default function InputArea() {
  const busy = useConsole((s) => s.busy);
  const attachments = useConsole((s) => s.attachments);
  const pendingUploads = useConsole((s) => s.pendingUploads);
  const send = useConsole((s) => s.send);
  const stop = useConsole((s) => s.stop);
  const addFiles = useConsole((s) => s.addFiles);
  const removeAttachment = useConsole((s) => s.removeAttachment);
  const cancelUpload = useConsole((s) => s.cancelUpload);
  const openDirPicker = useUi((s) => s.openDirPicker);

  const taRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  const autoSize = () => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 190) + "px";
  };

  /* 快捷指令 chips（空状态欢迎屏）预填：监听全局 xe-prefill 事件 */
  useEffect(() => {
    const onPrefill = (e: Event) => {
      const text = (e as CustomEvent<string>).detail;
      const ta = taRef.current;
      if (!text || !ta) return;
      ta.value = text;
      ta.focus();
      autoSize();
    };
    window.addEventListener("xe-prefill", onPrefill);
    return () => window.removeEventListener("xe-prefill", onPrefill);
  }, []);

  const doSend = () => {
    const ta = taRef.current;
    if (!ta) return;
    const text = ta.value;
    if ((!text.trim() && attachments.length === 0) || busy) return;
    void send(text);
    ta.value = "";
    autoSize();
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      doSend();
    }
  };

  const onFiles = (files: FileList | null) => {
    if (files && files.length) void addFiles(files);
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    wrapRef.current?.classList.remove("drag-over");
    onFiles(e.dataTransfer.files);
  };

  return (
    <div
      id="inputArea"
      ref={wrapRef}
      onDragOver={(e) => {
        e.preventDefault();
        wrapRef.current?.classList.add("drag-over");
      }}
      onDragLeave={() => wrapRef.current?.classList.remove("drag-over")}
      onDrop={onDrop}
    >
      <input
        ref={fileRef}
        type="file"
        multiple
        style={{ display: "none" }}
        onChange={(e) => {
          onFiles(e.target.files);
          e.target.value = "";
        }}
      />

      {(pendingUploads.length > 0 || attachments.length > 0) && (
        <div id="attachBar" style={{ display: "flex", flexWrap: "wrap" }}>
          {pendingUploads.map((p) => (
            <span className="att-chip uploading" key={p.key}>
              <b>⏳</b>
              {p.name}
              <span className="att-cancel" onClick={() => cancelUpload(p.key)} title="取消上传">
                ✕
              </span>
            </span>
          ))}
          {attachments.map((f, i) => (
            <span className="att-chip" key={i}>
              <b>{ATTACH_ICON[f.kind] || "📎"}</b>
              {f.name}
              <span className="att-cancel" onClick={() => removeAttachment(i)} title="移除">
                ✕
              </span>
            </span>
          ))}
        </div>
      )}

      <div className="input-wrap">
        <button id="dirBtn" onClick={openDirPicker} title="选择工作目录">
          📂<span className="btn-label"> 工作目录</span>
        </button>
        <textarea
          id="msgInput"
          ref={taRef}
          placeholder="发消息给 Synapse…（Enter 发送，Shift+Enter 换行，可拖拽文件）"
          onInput={autoSize}
          onKeyDown={onKeyDown}
          rows={1}
        />
        <button id="attachBtn" onClick={() => fileRef.current?.click()} title="添加附件">
          📎
        </button>
        {busy ? (
          <button id="sendBtn" className="stop" onClick={() => void stop()} title="停止生成">
            ■
          </button>
        ) : (
          <button id="sendBtn" onClick={doSend} title="发送">
            ➤
          </button>
        )}
      </div>
    </div>
  );
}
