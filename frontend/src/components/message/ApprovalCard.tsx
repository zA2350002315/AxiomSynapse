import { useState } from "react";
import { useConsole } from "../../store/console";
import { prettyJson } from "../../lib/format";
import { Button } from "../ui";
import { AlertTriangle } from "../../lib/icons";

/* 审批卡：工具调用需要用户批准时显示 */
export function ApprovalCard({ messageId, approvalId, toolCall }: {
  messageId: string;
  approvalId?: string;
  toolCall?: Record<string, unknown>;
}) {
  const resume = useConsole((s) => s.resume);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState(false);

  const send = async (decision: "approve" | "reject") => {
    if (pending) return;
    setPending(true);
    try {
      await resume(decision, note, messageId);
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="approval">
      <div className="ap-title">
        <AlertTriangle size={16} /> 需要你的批准
      </div>
      <pre className="ap-tool">{prettyJson(toolCall ?? {})}</pre>
      {!approvalId ? (
        <div className="ap-btns">
          <Button variant="primary" onClick={() => send("approve")} disabled={pending} loading={pending}>
            刷新审批
          </Button>
        </div>
      ) : (
        <>
          <textarea
            className="ap-note"
            placeholder="附言（可选）：给 Agent 的补充说明"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="ap-btns">
            <Button variant="danger" onClick={() => send("reject")} disabled={pending}>
              拒绝
            </Button>
            <Button variant="primary" onClick={() => send("approve")} disabled={pending} loading={pending}>
              {pending ? "处理中…" : "批准"}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
