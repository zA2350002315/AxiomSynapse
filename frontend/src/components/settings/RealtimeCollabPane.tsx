import { Button } from "../ui";
import { Handshake, Play } from "../../lib/icons";
import { useCollabStore } from "../../store/collab";

/* 实时协作（设置内入口）：仅保留启动按钮 */
export default function RealtimeCollabPane() {
  const setRoomOpen = useCollabStore((s) => s.setRoomOpen);

  return (
    <div className="settings-pane">
      <div className="pane-header">
        <div className="pane-title"><Handshake size={16} /> 实时协作</div>
      </div>

      <div className="pane-section">
        <Button
          variant="primary"
          icon={<Play size={14} />}
          onClick={() => setRoomOpen(true)}
        >
          启动协作房间
        </Button>
      </div>
    </div>
  );
}
