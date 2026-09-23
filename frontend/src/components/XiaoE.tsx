/* 小E 状态吉祥物：头像即状态灯（空闲/思考/工具/出错），随引擎实时切换。
   纯展示组件，状态由调用方从 console/trace store 推导后传入。 */
import { useConsole } from "../store/console";
import { useTrace } from "../store/trace";

export type XiaoEState = "idle" | "thinking" | "tool" | "error";

const RING_COLOR: Record<XiaoEState, string> = {
  idle: "#6cb58f",
  thinking: "#8f86d8",
  tool: "#d4537e",
  error: "#d96a70",
};

export const XIAOE_STATE_LABEL: Record<XiaoEState, string> = {
  idle: "空闲中",
  thinking: "思考中",
  tool: "工具执行中",
  error: "出错了",
};

/** 从引擎状态推导小E当前状态（Sidebar 小头像与 ChatArea 大头像共用，勿写两份） */
export function useXiaoEState(): XiaoEState {
  // 小E 状态跟随当前会话：其他会话后台生成不影响当前视图的状态灯
  const busy = useConsole((s) => (s.active ? s.busyThreads.has(s.active) : false));
  const lastEvent = useTrace((s) => s.events[s.events.length - 1]);
  if (busy) {
    const node = lastEvent?.node || "";
    return node.includes("tool") ? "tool" : "thinking";
  }
  if (lastEvent && (lastEvent.status === "error" || lastEvent.tool?.ok === false)) return "error";
  return "idle";
}

export function XiaoE({ state, size = 34 }: { state: XiaoEState; size?: number }) {
  const ring = RING_COLOR[state];
  const droop = state === "error";
  return (
    <span className={"xe-wrap" + (state === "thinking" ? " thinking" : "")} style={{ width: size, height: size }}>
    <svg
      width={size}
      height={size}
      viewBox="0 0 120 120"
      role="img"
      aria-label={`小E ${XIAOE_STATE_LABEL[state]}`}
      className="xe-svg"
    >
      {/* 状态环 */}
      <g
        className={"xe-ring" + (state === "thinking" ? " fast" : "") + (state === "error" ? " blink" : "")}
        style={{ transformOrigin: "60px 62px" }}
      >
        <circle cx="60" cy="62" r="48" fill="none" stroke={ring} strokeWidth="2.5" strokeDasharray="6 7" opacity="0.75" />
      </g>

      {/* 耳朵（出错时耷拉：换低垂路径） */}
      {droop ? (
        <>
          <path d="M34 44 L22 22 L46 34 Z" fill="#fbeaf0" stroke="#d4537e" strokeWidth="1.6" strokeLinejoin="round" />
          <path d="M86 44 L98 22 L74 34 Z" fill="#fbeaf0" stroke="#d4537e" strokeWidth="1.6" strokeLinejoin="round" />
        </>
      ) : (
        <>
          <path d="M38 36 L30 10 L52 24 Z" fill="#fbeaf0" stroke="#d4537e" strokeWidth="1.6" strokeLinejoin="round" />
          <path d="M82 36 L90 10 L68 24 Z" fill="#fbeaf0" stroke="#d4537e" strokeWidth="1.6" strokeLinejoin="round" />
        </>
      )}

      {/* 头 */}
      <circle cx="60" cy="64" r="33" fill="#fbeaf0" stroke="#d4537e" strokeWidth="1.6" />

      {/* 眼睛 */}
      {state === "idle" && (
        <>
          <path d="M38 62 q6 -7 12 0" fill="none" stroke="#43222f" strokeWidth="2.4" strokeLinecap="round" />
          <path d="M70 62 q6 -7 12 0" fill="none" stroke="#43222f" strokeWidth="2.4" strokeLinecap="round" />
        </>
      )}
      {(state === "thinking" || state === "tool") && (
        <>
          <circle className="xe-eye" cx="44" cy="60" r="4.2" fill="#43222f" />
          <circle className="xe-eye" cx="76" cy="60" r="4.2" fill="#43222f" />
          <circle cx="45.5" cy="58.5" r="1.4" fill="#ffffff" />
          <circle cx="77.5" cy="58.5" r="1.4" fill="#ffffff" />
        </>
      )}
      {state === "error" && (
        <>
          <path d="M38 55 l12 12 M50 55 l-12 12" stroke="#43222f" strokeWidth="2.4" strokeLinecap="round" />
          <path d="M70 55 l12 12 M82 55 l-12 12" stroke="#43222f" strokeWidth="2.4" strokeLinecap="round" />
        </>
      )}

      {/* 嘴 */}
      {state === "tool" ? (
        <path d="M54 78 q6 -4 12 0" fill="none" stroke="#43222f" strokeWidth="2" strokeLinecap="round" />
      ) : state === "error" ? (
        <path d="M51 80 q4.5 -4 9 0 q4.5 4 9 0" fill="none" stroke="#43222f" strokeWidth="2" strokeLinecap="round" />
      ) : (
        <path d="M54 76 q6 5 12 0" fill="none" stroke="#43222f" strokeWidth="2" strokeLinecap="round" />
      )}

      {/* 腮红 */}
      <ellipse cx="37" cy="72" rx="6" ry="3.5" fill="#f0aecb" opacity="0.85" />
      <ellipse cx="83" cy="72" rx="6" ry="3.5" fill="#f0aecb" opacity="0.85" />

      {/* 思考点点（仅 thinking） */}
      {state === "thinking" && (
        <g>
          <circle className="xe-dot" cx="90" cy="16" r="3" fill="#8f86d8" />
          <circle className="xe-dot d2" cx="99" cy="9" r="4" fill="#8f86d8" opacity="0.8" />
          <circle className="xe-dot d3" cx="110" cy="3" r="5" fill="#8f86d8" opacity="0.6" />
        </g>
      )}

      {/* 齿轮（仅 tool） */}
      {state === "tool" && (
        <g className="xe-gear" style={{ transformOrigin: "98px 18px" }}>
          <circle cx="98" cy="18" r="8" fill="none" stroke="#d4537e" strokeWidth="2.2" />
          <path
            d="M98 6 L98 10 M98 26 L98 30 M86 18 L90 18 M106 18 L110 18"
            stroke="#d4537e"
            strokeWidth="2.2"
            strokeLinecap="round"
          />
        </g>
      )}
    </svg>
    </span>
  );
}
