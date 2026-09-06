import { useState } from "react";
import { prettyJson } from "../../lib/format";
import { Send, Reply, Bot, Wrench, Handshake, ChevronDown, ChevronRight, ListTodo } from "../../lib/icons";
import type { A2aDelegation, A2aTranscriptMsg } from "../../types";

/* 单条转录消息的精简渲染（对方 Agent 会话流） */
function Truncated({ text, max = 600 }: { text: string; max?: number }) {
  const [open, setOpen] = useState(false);
  if (text.length <= max) return <div className="dlg-line">{text}</div>;
  return (
    <div className="dlg-line">
      {open ? text : text.slice(0, max) + "…"}
      <button className="dlg-more" onClick={() => setOpen(!open)}>
        {open ? "收起" : "展开全文"}
      </button>
    </div>
  );
}

function TrMsg({ m }: { m: A2aTranscriptMsg }) {
  const role = m.role;
  if (role === "user") {
    const c = typeof m.content === "string" ? m.content : prettyJson(m.content ?? {});
    return (
      <div className="dlg-msg dlg-user">
        <span className="dlg-role"><Send size={12} /> 委派任务</span>
        <Truncated text={c} />
      </div>
    );
  }
  if (role === "tool") {
    const c = typeof m.content === "string" ? m.content : prettyJson(m.content ?? {});
    return (
      <div className="dlg-msg dlg-tool">
        <span className="dlg-role"><Reply size={12} /> 工具 {m.name ?? ""}</span>
        <Truncated text={c} />
      </div>
    );
  }
  // assistant
  const c = typeof m.content === "string" ? m.content : "";
  return (
    <div className="dlg-msg dlg-assistant">
      <span className="dlg-role"><Bot size={12} /> 对方</span>
      {c ? <Truncated text={c} /> : null}
      {Array.isArray(m.tool_calls) && m.tool_calls.length > 0 && (
        <div className="dlg-tools">
          {m.tool_calls.map((tc, i) => (
            <div className="dlg-toolcall" key={i}>
              <Wrench size={12} /> 调用 {tc.name ?? "?"}
              {tc.args != null && <pre className="dlg-args">{prettyJson(tc.args)}</pre>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/* 一次 A2A 委派转录的可折叠展开块 */
export function A2aDelegationBlock({ dlg }: { dlg: A2aDelegation }) {
  const [open, setOpen] = useState(false);
  const n = dlg.transcript?.length ?? 0;
  return (
    <div className="a2a-dlg">
      <button className="a2a-dlg-toggle" onClick={() => setOpen(!open)}>
        <Handshake size={14} /> 远程协作对话 · {dlg.peer}（{n} 条）
        <span className="a2a-dlg-caret">{open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}</span>
      </button>
      {open && (
        <div className="a2a-dlg-body">
          {dlg.task ? (
            <div className="dlg-msg dlg-task">
              <span className="dlg-role"><ListTodo size={12} /> 委派指令</span>
              <div className="dlg-line">{dlg.task}</div>
            </div>
          ) : null}
          {(dlg.transcript ?? []).map((m, i) => (
            <TrMsg key={i} m={m} />
          ))}
        </div>
      )}
    </div>
  );
}
