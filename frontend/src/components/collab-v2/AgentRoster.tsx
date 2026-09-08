/**
 * 完整体多智能体协作 v2 - Agent 列表组件
 *
 * 显示所有 Agent 的状态：头像、名字、当前状态、正在做什么。
 */

import React from "react";
import type { AgentStatus } from "../../lib/collabV2Api";

interface AgentRosterProps {
  agents: AgentStatus[];
  currentSpeaker: string | null;
}

const stateConfig: Record<string, { label: string; icon: string; color: string }> = {
  idle: { label: "空闲", icon: "●", color: "#9ca3af" },
  thinking: { label: "思考中", icon: "💭", color: "#f59e0b" },
  typing: { label: "发言中", icon: "💬", color: "#10b981" },
  working: { label: "调用工具", icon: "🔧", color: "#3b82f6" },
  waiting: { label: "等待中", icon: "⏳", color: "#8b5cf6" },
};

export const AgentRoster: React.FC<AgentRosterProps> = ({ agents, currentSpeaker }) => {
  return (
    <div className="collab-v2-roster">
      <div className="collab-v2-roster-title">
        <span>👥</span>
        <span>参与成员</span>
        <span className="collab-v2-roster-count">{agents.length}</span>
      </div>

      <div className="collab-v2-roster-list">
        {agents.map((agent) => {
          const state = stateConfig[agent.state] || stateConfig.idle;
          const isSpeaking = currentSpeaker === agent.agent_id;

          return (
            <div
              key={agent.agent_id}
              className={`collab-v2-roster-item ${isSpeaking ? "speaking" : ""}`}
              style={{ borderLeftColor: agent.color }}
            >
              <div className="collab-v2-roster-avatar" style={{ backgroundColor: agent.color }}>
                {agent.avatar}
              </div>

              <div className="collab-v2-roster-info">
                <div className="collab-v2-roster-name">
                  {agent.name}
                  {isSpeaking && <span className="collab-v2-roster-speaking-badge">发言中</span>}
                </div>
                <div className="collab-v2-roster-state" style={{ color: state.color }}>
                  <span className="collab-v2-roster-state-icon">{state.icon}</span>
                  <span>{state.label}</span>
                  {agent.current_action && (
                    <span className="collab-v2-roster-action">: {agent.current_action}</span>
                  )}
                </div>
              </div>

              <div className="collab-v2-roster-speeches">{agent.speech_count}次</div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
