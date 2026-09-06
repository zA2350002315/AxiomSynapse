export type SlashCmd = { cmd: string; desc: string; run: () => void };

/* 斜杠命令弹层：/help 全量列表 或 输入 /xxx 时的匹配列表 */
export function SlashMenu({
  helpOpen,
  slashMatches,
  slashIdx,
  allCmds,
  onPickHelp,
  onPickSlash,
  onHoverSlash,
}: {
  helpOpen: boolean;
  slashMatches: SlashCmd[];
  slashIdx: number;
  allCmds: SlashCmd[];
  onPickHelp: (cmd: SlashCmd) => void;
  onPickSlash: (cmd: SlashCmd) => void;
  onHoverSlash: (idx: number) => void;
}) {
  if (helpOpen) {
    return (
      <div className="slash-pop">
        <div className="slash-head">可用命令</div>
        {allCmds.map((c) => (
          <button key={c.cmd} className="slash-item" onClick={() => onPickHelp(c)}>
            <b>{c.cmd}</b>
            <span>{c.desc}</span>
          </button>
        ))}
      </div>
    );
  }
  if (slashMatches.length === 0) return null;
  return (
    <div className="slash-pop">
      {slashMatches.map((c, i) => (
        <button key={c.cmd}
          className={"slash-item" + (i === slashIdx ? " sel" : "")}
          onMouseEnter={() => onHoverSlash(i)}
          onClick={() => onPickSlash(c)}>
          <b>{c.cmd}</b>
          <span>{c.desc}</span>
        </button>
      ))}
    </div>
  );
}
