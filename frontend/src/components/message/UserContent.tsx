import { FileText, Image } from "../../lib/icons";
import type { ChatMessage } from "../../types";

export function UserContent({ msg }: { msg: ChatMessage }) {
  if (typeof msg.content === "string") {
    return <div className="user-text">{msg.content}</div>;
  }
  const parts = msg.content ?? [];
  return (
    <div className="user-parts">
      {parts.map((p, i) => {
        if (p.type === "text") {
          return <div className="user-text" key={i}>{p.text}</div>;
        }
        const f = p.file;
        const isImage = f.kind === "image";
        return (
          <div className="user-attach" key={i}>
            {isImage ? <Image size={14} /> : <FileText size={14} />}
            <span>{f.name}</span>
            {isImage && f.path && <img src={f.path} alt={f.name} className="user-img" loading="lazy" />}
          </div>
        );
      })}
    </div>
  );
}
