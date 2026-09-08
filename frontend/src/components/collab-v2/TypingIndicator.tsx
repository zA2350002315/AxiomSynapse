/**
 * 完整体多智能体协作 v2 - 正在输入指示器
 *
 * 显示当前正在发言/思考的 Agent，带打字动画。
 */

import React from "react";
import type { AgentStatus } from "../../lib/collabV2Api";

interface TypingIndicatorProps {
  agents: AgentStatus[];
  currentSpeaker: string | null;
}

export const TypingIndicator: React.FC<TypingIndicatorProps> = ({ agents, currentSpeaker }) => {
  // 找到当前发言的 Agent
  const speakingAgent = agents.find((a) => a.agent_id === currentSpeaker);

  // 找到正在思考的 Agent
  const thinkingAgents = agents.filter((a) => a.state === "thinking");

  if (!speakingAgent && thinkingAgents.length === 0) {
    return null;
  }

  return (
    <div className="collab-v2-typing-indicator">
      {speakingAgent && (
        <div className="collab-v2-typing-item">
          <div
            className="collab-v2-typing-avatar"
            style={{ backgroundColor: speakingAgent.color }}
          >
            {speakingAgent.avatar}
          </div>
          <div className="collab-v2-typing-content">
            <div className="collab-v2-typing-name" style={{ color: speakingAgent.color }}>
              {speakingAgent.name} 正在发言
            </div>
            <div className="collab-v2-typing-dots">
              <span></span>
              <span></span>
              <span></span>
            </div>
          </div>
        </div>
      )}

      {thinkingAgents.map((agent) => (
        <div key={agent.agent_id} className="collab-v2-typing-item thinking">
          <div
            className="collab-v2-typing-avatar"
            style={{ backgroundColor: agent.color, opacity: 0.7 }}
          >
            {agent.avatar}
          </div>
          <div className="collab-v2-typing-content">
            <div className="collab-v2-typing-name" style={{ color: agent.color, opacity: 0.7 }}>
              {agent.name} 正在思考
            </div>
            <div className="collab-v2-typing-dots subtle">
              <span></span>
              <span></span>
              <span></span>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
};
