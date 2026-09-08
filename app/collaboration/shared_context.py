"""多智能体协作 - 共享上下文"""
import re
from typing import Dict, List, Optional, Any
import time
import uuid

from .types import (
    AgentInstance, AgentState, CollabMessage, CollabTask,
    TaskState, MessageType, AgentRole, PRESET_ROLES,
)


class SharedContext:
    """协作会话的共享上下文

    所有Agent共享同一个上下文对象，包括：
    - 消息历史（所有Agent的发言）
    - 任务列表（Leader分配的子任务）
    - Agent列表（参与协作的Agent实例）
    - 共享文档（第2个月实现）
    """

    def __init__(self, session_id: str, user_request: str, title: str = ""):
        self.session_id = session_id
        self.title = title or user_request[:50]
        self.user_request = user_request
        self.status = "running"  # running / completed / failed / stopped
        self.messages: List[CollabMessage] = []
        self.tasks: Dict[str, CollabTask] = {}
        self.agents: Dict[str, AgentInstance] = {}
        self.shared_doc: str = ""
        self.blackboard: Dict[str, Dict[str, Any]] = {}  # 共享黑板：key -> {value, writer, ts}
        self.blackboard_history: List[Dict[str, Any]] = []  # 黑板操作历史
        self.created_at = time.time()
        self.completed_at: Optional[float] = None
        self.error: Optional[str] = None

    # ========================================================================
    # Agent 管理
    # ========================================================================

    def add_agent(self, role: AgentRole) -> AgentInstance:
        """添加一个Agent实例"""
        agent = AgentInstance(role=role)
        self.agents[agent.agent_id] = agent
        return agent

    def get_agent(self, agent_id: str) -> Optional[AgentInstance]:
        return self.agents.get(agent_id)

    def get_agent_by_role(self, role_id: str) -> Optional[AgentInstance]:
        """按角色ID查找Agent"""
        for agent in self.agents.values():
            if agent.role and agent.role.role_id == role_id:
                return agent
        return None

    def get_leader(self) -> Optional[AgentInstance]:
        return self.get_agent_by_role("leader")

    def update_agent_state(self, agent_id: str, state: AgentState,
                            current_task: Optional[str] = None,
                            current_task_id: Optional[str] = None):
        """更新Agent状态"""
        agent = self.agents.get(agent_id)
        if agent:
            agent.state = state
            if current_task is not None:
                agent.current_task = current_task
            if current_task_id is not None:
                agent.current_task_id = current_task_id
            agent.last_active = time.time()

    def list_agents(self) -> List[AgentInstance]:
        return list(self.agents.values())

    # ========================================================================
    # 消息管理
    # ========================================================================

    def add_message(self, message: CollabMessage) -> CollabMessage:
        """添加消息到历史，同时解析黑板操作"""
        message.session_id = self.session_id
        # 解析消息中的黑板操作：[黑板:写] key=value 或 [黑板:读] key
        if message.sender_type == "agent":
            self._parse_blackboard_ops(message)
        self.messages.append(message)
        # 更新Agent的消息计数
        if message.sender_type == "agent":
            agent = self.agents.get(message.sender_id)
            if agent:
                agent.message_count += 1
                agent.last_active = time.time()
        return message

    def get_messages(self, limit: Optional[int] = None) -> List[CollabMessage]:
        if limit:
            return self.messages[-limit:]
        return self.messages

    def get_recent_messages(self, count: int = 20) -> List[CollabMessage]:
        return self.messages[-count:]

    def build_conversation_for_agent(self, agent_id: str,
                                      include_system: bool = True) -> List[Dict[str, str]]:
        """为指定Agent构建对话历史（用于LLM调用）

        格式：[{"role": "user"/"assistant"/"system", "content": "..."}]
        """
        conversation = []
        agent = self.agents.get(agent_id)
        if not agent:
            return conversation

        # 系统提示
        if include_system and agent.role:
            system_content = agent.role.system_prompt
            # 注入黑板使用说明
            system_content += "\n\n【共享黑板】你可以通过在消息中写 `[黑板:写] 键=值` 来把中间结果写入共享黑板，其他Agent都能看到；写 `[黑板:读] 键` 来读取。黑板内容会自动注入到你的对话上下文中。"
            conversation.append({
                "role": "system",
                "content": system_content
            })

        # 注入当前黑板内容
        if self.blackboard:
            bb_lines = ["【共享黑板当前内容】"]
            for k, v in self.blackboard.items():
                writer_name = v.get("writer_name", "未知")
                bb_lines.append(f"- {k}: {str(v.get('value', ''))[:200]}（由 {writer_name} 写入）")
            conversation.append({
                "role": "user",
                "content": "\n".join(bb_lines)
            })

        # 用户原始请求
        conversation.append({
            "role": "user",
            "content": f"【协作任务】{self.user_request}"
        })

        # 历史消息（转换为对话格式）
        for msg in self.messages:
            if msg.sender_type == "system":
                # 系统消息作为用户消息注入
                conversation.append({
                    "role": "user",
                    "content": f"【系统】{msg.content}"
                })
            elif msg.sender_type == "user":
                conversation.append({
                    "role": "user",
                    "content": msg.content
                })
            elif msg.sender_type == "agent":
                sender = self.agents.get(msg.sender_id)
                sender_name = sender.role.name if sender and sender.role else "Agent"
                if msg.sender_id == agent_id:
                    # 自己的消息作为assistant
                    conversation.append({
                        "role": "assistant",
                        "content": msg.content
                    })
                else:
                    # 其他Agent的消息作为user（标注发送者）
                    prefix = f"【{sender_name}】"
                    conversation.append({
                        "role": "user",
                        "content": f"{prefix}\n{msg.content}"
                    })

        return conversation

    # ========================================================================
    # 任务管理
    # ========================================================================

    def add_task(self, task: CollabTask) -> CollabTask:
        task.session_id = self.session_id
        self.tasks[task.task_id] = task
        return task

    def get_task(self, task_id: str) -> Optional[CollabTask]:
        return self.tasks.get(task_id)

    def update_task_state(self, task_id: str, state: TaskState,
                          result: Optional[str] = None,
                          error: Optional[str] = None):
        task = self.tasks.get(task_id)
        if task:
            task.state = state
            if result is not None:
                task.result = result
            if error is not None:
                task.error = error
            if state == TaskState.RUNNING:
                task.started_at = time.time()
            elif state in (TaskState.COMPLETED, TaskState.FAILED):
                task.completed_at = time.time()

    def list_tasks(self) -> List[CollabTask]:
        return list(self.tasks.values())

    def get_pending_tasks(self) -> List[CollabTask]:
        return [t for t in self.tasks.values() if t.state == TaskState.PENDING]

    def get_running_tasks(self) -> List[CollabTask]:
        return [t for t in self.tasks.values() if t.state == TaskState.RUNNING]

    def get_completed_tasks(self) -> List[CollabTask]:
        return [t for t in self.tasks.values() if t.state == TaskState.COMPLETED]

    def all_tasks_completed(self) -> bool:
        """所有任务都完成了（没有pending/running的任务）"""
        for task in self.tasks.values():
            if task.state in (TaskState.PENDING, TaskState.ASSIGNED, TaskState.RUNNING):
                return False
        return len(self.tasks) > 0  # 至少有一个任务

    # ========================================================================
    # 会话状态
    # ========================================================================

    def complete(self):
        self.status = "completed"
        self.completed_at = time.time()

    def fail(self, error: str):
        self.status = "failed"
        self.error = error
        self.completed_at = time.time()

    def stop(self):
        self.status = "stopped"
        self.completed_at = time.time()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "title": self.title,
            "user_request": self.user_request,
            "status": self.status,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "error": self.error,
            "message_count": len(self.messages),
            "task_count": len(self.tasks),
            "agent_count": len(self.agents),
            "agents": [a.to_dict() for a in self.agents.values()],
            "tasks": [t.to_dict() for t in self.tasks.values()],
            "messages": [m.to_dict() for m in self.messages],
            "blackboard": self.blackboard,
            "blackboard_history": self.blackboard_history[-20:],
        }

    # ========================================================================
    # 共享黑板
    # ========================================================================

    BLACKBOARD_WRITE_PATTERN = re.compile(r'\[黑板:写\]\s*([^=\s]+)\s*=\s*(.+?)(?=\n|$)', re.MULTILINE)
    BLACKBOARD_READ_PATTERN = re.compile(r'\[黑板:读\]\s*([^\s\]]+)')

    def _parse_blackboard_ops(self, message: CollabMessage):
        """解析消息中的黑板操作并执行"""
        content = message.content or ""
        writer_name = message.sender_name or "Agent"

        # 写操作
        writes = self.BLACKBOARD_WRITE_PATTERN.findall(content)
        for key, value in writes:
            key = key.strip()
            value = value.strip()
            self.blackboard[key] = {
                "value": value,
                "writer": message.sender_id,
                "writer_name": writer_name,
                "ts": time.time(),
            }
            self.blackboard_history.append({
                "op": "write",
                "key": key,
                "value": value[:200],
                "writer": writer_name,
                "ts": time.time(),
            })

        # 读操作（读操作不需要实际执行，因为黑板内容已经注入到上下文中）
        reads = self.BLACKBOARD_READ_PATTERN.findall(content)
        for key in reads:
            self.blackboard_history.append({
                "op": "read",
                "key": key.strip(),
                "reader": writer_name,
                "ts": time.time(),
            })

    def set_blackboard(self, key: str, value: str, writer: str = "system", writer_name: str = "系统"):
        """直接写入黑板（系统调用）"""
        self.blackboard[key] = {
            "value": value,
            "writer": writer,
            "writer_name": writer_name,
            "ts": time.time(),
        }
        self.blackboard_history.append({
            "op": "write",
            "key": key,
            "value": value[:200],
            "writer": writer_name,
            "ts": time.time(),
        })

    def get_blackboard(self, key: str) -> Optional[str]:
        """读取黑板"""
        entry = self.blackboard.get(key)
        return entry["value"] if entry else None

    def list_blackboard(self) -> Dict[str, str]:
        """列出所有黑板键值"""
        return {k: v["value"] for k, v in self.blackboard.items()}
