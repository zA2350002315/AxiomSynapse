/**
 * 多智能体协作 V2 全局状态 store
 *
 * 解决：面板关闭再打开状态丢失。所有会话状态提升到 zustand，WS 客户端模块级单例，
 * 组件卸载不影响数据，重进自动重连。
 */

import { create } from "zustand";
import type { AgentStatus, CollabMessage, SessionStatus, PendingApprovals } from "../lib/collabV2Api";

interface CollabState {
  sessionId: string | null;
  status: SessionStatus | null;
  messages: CollabMessage[];
  agents: AgentStatus[];
  userRequest: string;
  currentSpeaker: string | null;
  isLoading: boolean;
  error: string | null;
  connected: boolean;
  acceptance: string;
  interrupted: boolean;
  pendingApprovals: PendingApprovals;
  roomOpen: boolean;

  // actions
  setSessionId: (id: string | null) => void;
  setStatus: (s: SessionStatus) => void;
  setMessages: (msgs: CollabMessage[]) => void;
  appendMessage: (msg: CollabMessage) => void;
  setAgents: (agents: AgentStatus[]) => void;
  updateAgent: (agent_id: string, patch: Partial<AgentStatus>) => void;
  setUserRequest: (r: string) => void;
  setCurrentSpeaker: (s: string | null) => void;
  setIsLoading: (v: boolean) => void;
  setError: (e: string | null) => void;
  setConnected: (v: boolean) => void;
  setAcceptance: (v: string) => void;
  setInterrupted: (v: boolean) => void;
  setPendingApprovals: (v: PendingApprovals) => void;
  clearError: () => void;
  setRoomOpen: (v: boolean) => void;
  reset: () => void;
}

export const useCollabStore = create<CollabState>((set) => ({
  sessionId: null,
  status: null,
  messages: [],
  agents: [],
  userRequest: "",
  currentSpeaker: null,
  isLoading: false,
  error: null,
  connected: false,
  acceptance: "not_configured",
  interrupted: false,
  pendingApprovals: {},
  roomOpen: false,

  setSessionId: (id) => set({ sessionId: id }),
  setStatus: (s) => set({ status: s }),
  setMessages: (msgs) => set({ messages: msgs }),
  appendMessage: (msg) =>
    set((state) => {
      if (state.messages.some((m) => m.msg_id === msg.msg_id)) return state;
      return { messages: [...state.messages, msg] };
    }),
  setAgents: (agents) => set({ agents }),
  updateAgent: (agent_id, patch) =>
    set((state) => ({
      agents: state.agents.map((a) =>
        a.agent_id === agent_id ? { ...a, ...patch } : a
      ),
    })),
  setUserRequest: (r) => set({ userRequest: r }),
  setCurrentSpeaker: (s) => set({ currentSpeaker: s }),
  setIsLoading: (v) => set({ isLoading: v }),
  setError: (e) => set({ error: e }),
  setConnected: (connected) => set({ connected }),
  setAcceptance: (acceptance) => set({ acceptance }),
  setInterrupted: (interrupted) => set({ interrupted }),
  setPendingApprovals: (pendingApprovals) => set({ pendingApprovals }),
  clearError: () => set({ error: null }),
  setRoomOpen: (v) => set({ roomOpen: v }),
  reset: () =>
    set({
      sessionId: null,
      status: null,
      messages: [],
      agents: [],
      userRequest: "",
      currentSpeaker: null,
      isLoading: false,
      error: null,
      connected: false,
      acceptance: "not_configured",
      interrupted: false,
      pendingApprovals: {},
    }),
}));
