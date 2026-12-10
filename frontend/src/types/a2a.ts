export interface A2aCard {
  skills?: unknown[];
  protocolVersion?: string;
  supportedInterfaces?: { protocolVersion?: string }[];
}

export interface A2aAgent {
  id: string;
  name?: string;
  card_url?: string;
  card?: A2aCard;
}

export interface A2aResponse {
  agents: A2aAgent[];
  count: number;
  self_id: string;
  /** 本机 A2A 是否启用（服务端已挂载 /a2a 与 /.well-known/agent-card.json） */
  enabled?: boolean;
  /** 本机 AgentCard 发现地址（供对端登记本端） */
  agent_card_url?: string;
  /** 本机 A2A JSON-RPC 接收端点（对端 SendMessage 目标） */
  a2a_endpoint?: string;
  /** 协议版本（A2A 1.0） */
  protocol_version?: string;
  /** 是否已配置 SA_A2A_TOKEN（影响对外鉴权与出站 Bearer） */
  token_configured?: boolean;
}

/* ---------- A2A 委派转录（UI 内联展开块） ---------- */

/** 远程 Agent 会话中的单条消息（来自对方 state.messages，已 JSON 安全化） */
export interface A2aTranscriptMsg {
  role: string;
  content?: string;
  /** assistant 消息可能携带的工具调用意图 */
  tool_calls?: { name?: string; args?: unknown }[];
  /** tool 消息的工具名 */
  name?: string;
  tool_call_id?: string;
  [k: string]: unknown;
}

/** 一次委派转录：对方 Agent 的完整协作对话，含委派任务与最终回复 */
export interface A2aDelegation {
  id: string;
  /** 对方 agent 引用（id 或 URL） */
  peer: string;
  agent_ref?: string;
  /** 委派给对方的原始任务文本 */
  task?: string;
  /** 对方最终回复（已含在气泡正文，此处冗余保存便于展开块独立展示） */
  reply?: string;
  /** 对方的会话消息流（user / assistant / tool 交错） */
  transcript: A2aTranscriptMsg[];
}

/* ---------- A2A 收件箱（别的智能体发来的消息） ---------- */
export interface A2aInboxItem {
  id: string;
  /** 时间戳（秒） */
  ts: number;
  /** 发件人显示名 */
  sender: string;
  /** 发件人 id（通常为对端 host:port 或 agent 名） */
  sender_id?: string;
  /** 入站消息正文（对端 SendMessage 的纯文本） */
  content: string;
  /** 本端为这次入站新建的会话 id（a2a-<uuid>），可跳转查看完整对话 */
  thread_id: string;
  /** 是否已读 */
  read: boolean;
}
export interface A2aInboxResponse {
  items: A2aInboxItem[];
  /** 未读数（徽标用） */
  unread: number;
  count: number;
}

/* ---------- 目录浏览 ---------- */


// ==================== 多智能体编排 ====================

export interface OrchestrationAgent {
  name: string;
  description: string;
}

export interface OrchestrationAgentsResponse {
  agents: OrchestrationAgent[];
  count: number;
}

export interface OrchestrationModesResponse {
  modes: string[];
}

export interface OrchestrationRunRequest {
  task: string;
  mode: string;
  roles: string[];
}

export interface OrchestrationRunResponse {
  mode: string;
  roles: string[];
  final_answer: string;
  errors: string[];
  step_count: number;
}
