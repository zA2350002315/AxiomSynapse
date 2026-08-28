import { useUi } from "../store/ui";

/** 自定义确认弹层：沙箱 iframe 中浏览器原生 confirm 被禁，必须自实现 */
export default function ConfirmDialog() {
  const msg = useUi((s) => s.confirmMsg);
  const yes = useUi((s) => s.confirmYes);
  const no = useUi((s) => s.confirmNo);

  return (
    <div id="confirmMask" className={"confirm-mask" + (msg ? " show" : "")}>
      <div className="confirm-box">
        <div id="confirmText" className="confirm-text">
          {msg}
        </div>
        <div className="confirm-btns">
          <button className="c-no" onClick={no}>
            取消
          </button>
          <button className="c-ok" onClick={yes}>
            确认
          </button>
        </div>
      </div>
    </div>
  );
}
