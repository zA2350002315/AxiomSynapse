import type { CollabMessage } from "./collabV2Api";

type Item = { kind: "message"; message: CollabMessage } | { kind: "tool"; id: string; start?: CollabMessage; result?: CollabMessage };

export function groupCollabMessages(messages: CollabMessage[]): Item[] {
  const items: Item[] = [];
  const calls = new Map<string, Extract<Item, { kind: "tool" }>>();
  for (const message of messages) {
    const type = message.msg_type;
    const id = type === "tool_call" || type === "tool_result" ? message.metadata?.[type]?.tool_call_id : null;
    if (!id) { items.push({ kind: "message", message }); continue; }
    const key = `${message.sender_id}:${id}`;
    let item = calls.get(key);
    if (!item) { item = { kind: "tool", id: key }; calls.set(key, item); items.push(item); }
    if (type === "tool_call") item.start = message;
    else item.result = message;
  }
  return items;
}

export function mentionAtCursor(text: string, cursor: number) {
  const match = text.slice(0, cursor).match(/(?:^|\s)@([^\s@]*)$/);
  return match ? { start: cursor - match[1].length - 1, query: match[1] } : null;
}

export function nearBottom(scrollHeight: number, clientHeight: number, scrollTop: number) {
  return scrollHeight - clientHeight - scrollTop < 64;
}
