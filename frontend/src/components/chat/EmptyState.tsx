import { XiaoE } from "../XiaoE";
import { useUi } from "../../store/ui";
import type { XiaoEState } from "../XiaoE";

/* 空状态欢迎屏：XiaoE 大头像 + 问候语 + 能力说明 + 快捷提示 chips */
export function EmptyState({ xeState }: { xeState: XiaoEState }) {
  const setPrefillText = useUi((s) => s.setPrefillText);
  const quickPrompts = [
    "看看当前目录里有什么",
    "用一句话介绍你自己",
    "帮我写一个 Python 小脚本",
    "画一张粉紫色的小猫",
  ];

  return (
    <div className="hello">
      <div className="xe-hello-avatar">
        <XiaoE state={xeState} size={104} />
      </div>
      <div className="hello-bubble">
        <span className="wave">嗨～我是小E 喵～</span>
        <br />
        今天想让我帮你做点什么？✨
      </div>
      <div className="hello-sub">可以让我读写文件 · 联网查资料 · 画图 · 跑代码 · 管理记忆</div>
      <div className="hello-chips">
        {quickPrompts.map((t) => (
          <button
            key={t}
            className="hello-chip"
            onClick={() => setPrefillText(t)}
          >
            {t}
          </button>
        ))}
      </div>
    </div>
  );
}
