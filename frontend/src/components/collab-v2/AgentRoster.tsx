/**
 * 完整体多智能体协作 v2 - Agent 列表组件
 *
 * 显示所有 Agent 的状态：头像、名字、当前状态、正在做什么。
 */

import React from "react";
import type { AgentStatus, CollabMessage } from "../../lib/collabV2Api";

interface AgentRosterProps {
  agents: AgentStatus[];
  currentSpeaker: string | null;
  selected: string | null;
  onSelect: (id: string | null) => void;
  messages: CollabMessage[];
}

const stateConfig: Record<string, { label: string; icon: string }> = {
  idle: { label: "空闲", icon: "●" },
  thinking: { label: "思考中", icon: "💭" },
  typing: { label: "发言中", icon: "💬" },
  working: { label: "调用工具", icon: "🔧" },
  waiting: { label: "等待中", icon: "⏳" },
};

export const AgentRoster: React.FC<AgentRosterProps> = ({ agents, currentSpeaker, selected, onSelect, messages }) => {
  return (
    <div className="collab-v2-roster">
      <div className="collab-v2-roster-title">
        <span>👥</span>
        <span>参与成员</span>
        <span className="collab-v2-roster-count">{agents.length}</span>
      </div>

      <div className="collab-v2-roster-list">
        <button className="collab-roster-all" aria-pressed={!selected} onClick={() => onSelect(null)}>全部动态</button>
        {agents.map((agent) => {
          const state = stateConfig[agent.state] || stateConfig.idle;
          const isSpeaking = currentSpeaker === agent.agent_id;
          const latest = [...messages].reverse().find((message) => message.sender_id === agent.agent_id && (message.msg_type === "text" || message.msg_type === "tool_result"));

          return (
            <button type="button"
              key={agent.agent_id}
              className={`collab-v2-roster-item ${isSpeaking ? "speaking" : ""}`}
              aria-pressed={selected === agent.agent_id} onClick={() => onSelect(selected === agent.agent_id ? null : agent.agent_id)}
            >
              <div className="collab-v2-roster-avatar">
                {agent.avatar}
              </div>

              <div className="collab-v2-roster-info">
                <div className="collab-v2-roster-name">
                  {agent.name}
                  {isSpeaking && <span className="collab-v2-roster-speaking-badge">发言中</span>}
                </div>
                <small>{agent.role}</small>
                <div className="collab-v2-roster-state">
                  <span className="collab-v2-roster-state-icon">{state.icon}</span>
                  <span>{state.label}</span>
                  {agent.current_action && (
                    <span className="collab-v2-roster-action">: {agent.current_action}</span>
                  )}
                </div>
                {latest && <small className="collab-roster-latest">{latest.content}</small>}
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
};
