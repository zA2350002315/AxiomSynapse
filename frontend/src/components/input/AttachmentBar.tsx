import { Loader2, X } from "../../lib/icons";
import { ATTACH_ICON } from "../../lib/toolIcon";
import type { PendingUpload, UploadedFile } from "../../types";

/* 附件栏：显示上传中的文件和已上传的附件，可取消/移除 */
export function AttachmentBar({
  pendingUploads,
  attachments,
  onCancelUpload,
  onRemoveAttachment,
}: {
  pendingUploads: PendingUpload[];
  attachments: UploadedFile[];
  onCancelUpload: (key: number) => void;
  onRemoveAttachment: (index: number) => void;
}) {
  if (pendingUploads.length === 0 && attachments.length === 0) return null;
  return (
    <div id="attachBar" className="attach-bar">
      {pendingUploads.map((p) => (
        <span className="att-chip uploading" key={p.key}>
          <Loader2 size={12} className="spin" />
          {p.name}
          <button type="button" className="att-cancel" onClick={() => onCancelUpload(p.key)} title="取消上传" aria-label="取消上传">
            <X size={10} />
          </button>
        </span>
      ))}
      {attachments.map((f, i) => (
        <span className="att-chip" key={i}>
          <span dangerouslySetInnerHTML={{ __html: ATTACH_ICON[f.kind] || "📎" }} />
          {f.name}
          <button type="button" className="att-cancel" onClick={() => onRemoveAttachment(i)} title="移除" aria-label="移除附件">
            <X size={10} />
          </button>
        </span>
      ))}
    </div>
  );
}
