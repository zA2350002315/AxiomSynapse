"""多智能体协作 - Agent池管理"""
import asyncio
import re
import asyncio as _asyncio_thread
from concurrent.futures import ThreadPoolExecutor

# 模块级线程池：用于隔离LLM调用的同步阻塞，防止卡住主事件循环
_llm_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="collab-llm")


def _run_llm_in_thread(messages, model, tools):
    """在单独线程中运行LLM调用，防止同步阻塞卡住主事件循环"""
    from app.bootstrap import AGENT
    loop = _asyncio_thread.new_event_loop()
    try:
        _asyncio_thread.set_event_loop(loop)
        return loop.run_until_complete(
            AGENT.router.chat(messages, model=model, tools=tools)
        )
    finally:
        loop.close()
import time
from typing import Dict, List, Optional, Callable, Awaitable, Any
import logging

from .types import AgentInstance, AgentState, AgentRole, PRESET_ROLES
from .shared_context import SharedContext

logger = logging.getLogger(__name__)


class AgentPool:
    """Agent池管理

    负责：
    - 创建/销毁Agent实例
    - 初始化AgentWorker（延迟初始化，首次任务时创建）
    - 管理Agent状态
    - 执行Agent任务（调用LLM + 工具）
    """

    def __init__(self, context: SharedContext):
        self.context = context
        self._agent_tasks: Dict[str, asyncio.Task] = {}  # agent_id -> running asyncio task
        self._on_state_change: Optional[Callable] = None  # 状态变化回调

    def set_state_change_callback(self, callback: Callable):
        """设置Agent状态变化回调（用于推送到前端）"""
        self._on_state_change = callback

    # ========================================================================
    # Agent 创建与销毁
    # ========================================================================

    def create_agent(self, role_id: str) -> AgentInstance:
        """按角色ID创建Agent实例"""
        role = PRESET_ROLES.get(role_id)
        if not role:
            raise ValueError(f"Unknown role: {role_id}")
        agent = self.context.add_agent(role)
        logger.info(f"[collab] Created agent {agent.agent_id} ({role.name})")
        return agent

    def create_agents(self, role_ids: List[str]) -> List[AgentInstance]:
        """批量创建Agent"""
        return [self.create_agent(rid) for rid in role_ids]

    async def destroy_agent(self, agent_id: str):
        """销毁Agent实例"""
        # 取消正在运行的任务
        task = self._agent_tasks.pop(agent_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        agent = self.context.agents.pop(agent_id, None)
        if agent:
            logger.info(f"[collab] Destroyed agent {agent_id}")

    async def destroy_all(self):
        """销毁所有Agent"""
        agent_ids = list(self.context.agents.keys())
        for aid in agent_ids:
            await self.destroy_agent(aid)

    # ========================================================================
    # 状态管理
    # ========================================================================

    def update_state(self, agent_id: str, state: AgentState,
                     current_task: Optional[str] = None,
                     current_task_id: Optional[str] = None):
        """更新Agent状态并触发回调"""
        self.context.update_agent_state(agent_id, state, current_task, current_task_id)
        if self._on_state_change:
            agent = self.context.get_agent(agent_id)
            if agent:
                self._on_state_change(agent.to_dict())

    def get_idle_agents(self) -> List[AgentInstance]:
        return [a for a in self.context.list_agents() if a.state == AgentState.IDLE]

    def get_busy_agents(self) -> List[AgentInstance]:
        return [a for a in self.context.list_agents()
                if a.state in (AgentState.THINKING, AgentState.WORKING, AgentState.WAITING)]

    # ========================================================================
    # 任务执行
    # ========================================================================

    async def execute_task(self, agent_id: str, task_description: str,
                           task_id: Optional[str] = None,
                           on_token: Optional[Callable[[str, str], None]] = None,
                           on_complete: Optional[Callable[[str], None]] = None) -> str:
        """执行Agent任务

        Args:
            agent_id: Agent ID
            task_description: 任务描述
            task_id: 关联的任务ID
            on_token: 流式token回调 (delta, full)
            on_complete: 完成回调 (result)

        Returns:
            任务结果文本
        """
        agent = self.context.get_agent(agent_id)
        if not agent:
            raise ValueError(f"Agent not found: {agent_id}")

        # 更新状态
        self.update_state(agent_id, AgentState.THINKING, task_description, task_id)

        try:
            # 构建对话历史
            conversation = self.context.build_conversation_for_agent(agent_id)

            # 添加当前任务（含自主决策说明）
            conversation.append({
                "role": "user",
                "content": (
                    f"【你的任务】{task_description}\n\n"
                    "请基于以上协作上下文完成任务。你有以下自主决策权：\n"
                    "- 如果任务信息不足，写 [追问] 你需要的具体信息\n"
                    "- 如果任务不适合你或无法完成，写 [拒绝] 原因\n"
                    "- 如果需要其他Agent帮助，写 [求助@角色名] 说明需要什么帮助\n"
                    "- 否则直接输出你的分析和结论"
                )
            })

            # 调用LLM（这里调用现有的LLM接口）
            # TODO: 接入实际的LLM调用（复用 app/llm_registry 或 agent_worker）
            result = await self._call_llm(agent, conversation, on_token)

            # 解析Agent自主决策
            decision = self._parse_agent_decision(result)
            if decision["type"] == "reject":
                self.update_state(agent_id, AgentState.IDLE, None, None)
                result = f"[任务被拒绝] {decision['reason']}"
            elif decision["type"] == "needs_info":
                self.update_state(agent_id, AgentState.WAITING, None, None)
                result = f"[需要更多信息] {decision['info']}"
            elif decision["type"] == "help":
                # 求助：触发@提及响应（异步）
                import asyncio
                asyncio.create_task(self._handle_help_request(agent_id, decision["target"], decision["reason"]))
                self.update_state(agent_id, AgentState.COMPLETED, None, None)
            else:
                # 正常完成
                self.update_state(agent_id, AgentState.COMPLETED, None, None)

            if on_complete:
                on_complete(result)

            return result

        except Exception as e:
            logger.error(f"[collab] Agent {agent_id} task failed: {e}", exc_info=True)
            self.update_state(agent_id, AgentState.IDLE, None, None)
            raise

    async def _call_llm(self, agent: AgentInstance,
                         conversation: List[Dict],
                         on_token: Optional[Callable] = None) -> str:
        """调用LLM（复用主 Agent 的 router.chat），支持工具调用循环。

        工具调用流程：LLM 返回 tool_calls → 执行工具 → 结果回传 → LLM 继续生成，
        直到没有 tool_calls 或达到最大轮次。所有 Agent 共用主 Agent 的工具集。
        """
        from app.bootstrap import AGENT
        import json as _json

        MAX_TOOL_ROUNDS = 15
        thread_id = f"collab-{agent.agent_id}"

        try:
            try:
                tools = AGENT._build_tools(thread_id)
            except Exception:
                tools = None

            messages = list(conversation)
            # 给system消息追加工具调用指导（防止无限工具调用循环）
            TOOL_GUIDANCE = """

工具调用原则：
- 收集到足够信息后立即停止调用工具，直接给出最终回答
- 不要反复调用同一个工具或做无意义的信息收集
- 如果工具结果已经能支撑结论，就不要再调用更多工具
- 每轮工具调用后问自己：我现在能给出最终回答了吗？如果能，就停止
"""
            if messages and messages[0].get('role') == 'system':
                messages[0]['content'] = messages[0]['content'] + TOOL_GUIDANCE
            final_text = ""

            import asyncio as _asyncio
            total_deadline = _asyncio.get_event_loop().time() + 300  # 总超时5分钟

            for round_idx in range(MAX_TOOL_ROUNDS):
                if _asyncio.get_event_loop().time() > total_deadline:
                    logger.warning(f"[collab] Agent {agent.agent_id} total timeout (300s), stopping")
                    break
                try:
                    # 线程隔离：在单独线程中执行LLM调用，防止同步阻塞卡住主事件循环
                    loop = _asyncio.get_event_loop()
                    result = await _asyncio.wait_for(
                        loop.run_in_executor(
                            _llm_executor,
                            lambda: _run_llm_in_thread(messages, AGENT.model, tools if tools else None)
                        ),
                        timeout=120  # 单次LLM调用超时2分钟
                    )
                except _asyncio.TimeoutError:
                    logger.warning(f"[collab] Agent {agent.agent_id} LLM call timeout (120s), round {round_idx}")
                    if final_text:
                        break
                    return f"[超时] LLM 响应超时（120秒），请稍后重试。"
                text = result.content or ""

                if not result.tool_calls:
                    final_text = text
                    if on_token and text:
                        on_token(text, text)
                    break

                assistant_msg = {"role": "assistant", "content": text}
                if result.tool_calls:
                    assistant_msg["tool_calls"] = result.tool_calls
                messages.append(assistant_msg)

                if on_token:
                    tool_names = [tc.get("function", {}).get("name", "?") for tc in result.tool_calls]
                    tool_hint = f"\n\n🔧 调用工具：{', '.join(tool_names)}"
                    on_token(tool_hint, tool_hint)

                for tc in result.tool_calls:
                    fn = tc.get("function", {})
                    fn_name = fn.get("name", "")
                    fn_args_raw = fn.get("arguments", "{}")
                    tc_id = tc.get("id", "")

                    try:
                        fn_args = _json.loads(fn_args_raw) if isinstance(fn_args_raw, str) else (fn_args_raw or {})
                    except Exception:
                        fn_args = {}

                    try:
                        tool_result = await AGENT.registry.acall_with(fn_name, dict(fn_args))
                        if tool_result.ok:
                            result_text = str(tool_result.result)
                        else:
                            result_text = f"[工具 {fn_name} 报错] {tool_result.error}"
                    except Exception as e:
                        result_text = f"[工具 {fn_name} 执行异常] {str(e)[:200]}"

                    if len(result_text) > 4000:
                        result_text = result_text[:4000] + "…（结果已截断）"

                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": result_text,
                    })

                if round_idx == MAX_TOOL_ROUNDS - 1:
                    final_text = text + "\n\n（已达到最大工具调用轮次，强制结束）"
                    if on_token:
                        on_token(final_text, final_text)
                    break

            return final_text

        except Exception as e:
            error_msg = f"（{agent.role.name if agent.role else 'Agent'}调用失败：{str(e)[:100]}）"
            logger.error(f"[collab] Agent {agent.agent_id} LLM call failed: {e}", exc_info=True)
            if on_token:
                on_token(error_msg, error_msg)
            return error_msg

    def execute_task_background(self, agent_id: str, task_description: str,
                                 task_id: Optional[str] = None,
                                 on_token: Optional[Callable] = None,
                                 on_complete: Optional[Callable] = None,
                                 on_error: Optional[Callable] = None) -> asyncio.Task:
        """在后台执行Agent任务（不阻塞）"""
        async def _run():
            try:
                result = await self.execute_task(
                    agent_id, task_description, task_id, on_token, on_complete
                )
                return result
            except Exception as e:
                if on_error:
                    on_error(str(e))
                return None

        task = asyncio.create_task(_run())
        self._agent_tasks[agent_id] = task
        # 任务完成后清理
        task.add_done_callback(lambda t: self._agent_tasks.pop(agent_id, None))
        return task

    # ========================================================================
    # @提及响应
    # ========================================================================

    async def respond_to_mention(self, agent_id: str, from_agent_name: str,
                                  message_content: str,
                                  on_token: Optional[Callable] = None) -> str:
        """响应@提及

        构建一个专门的Prompt，让Agent判断是否需要回应，以及回应什么。
        """
        agent = self.context.get_agent(agent_id)
        if not agent:
            return ""

        self.update_state(agent_id, AgentState.THINKING, f"回应{from_agent_name}的@提及", None)

        try:
            conversation = self.context.build_conversation_for_agent(agent_id)
            conversation.append({
                "role": "user",
                "content": f"""【{from_agent_name}在协作群聊中@了你】
{from_agent_name}说：
{message_content}

请根据你的角色和专业知识，判断：
1. 这条消息是否需要你回应？
2. 如果需要，你有什么增量信息或观点？
3. 如果没有增量信息，简短回应"收到"或"没有补充"即可。

请直接输出你的回应，不要解释你为什么这么回应。"""
            })

            result = await self._call_llm(agent, conversation, on_token)
            self.update_state(agent_id, AgentState.IDLE, None, None)
            return result

        except Exception as e:
            logger.error(f"[collab] Agent {agent_id} mention response failed: {e}")
            self.update_state(agent_id, AgentState.IDLE, None, None)
            return f"（回应失败：{e}）"

    # ========================================================================
    # 统计
    # ========================================================================


    # ========================================================================
    # Agent 自主决策解析
    # ========================================================================

    def _parse_agent_decision(self, text: str) -> Dict:
        """解析Agent的自主决策

        支持格式：
        - [拒绝] 原因
        - [追问] 需要的信息
        - [求助@角色名] 原因
        """
        if not text:
            return {"type": "normal"}

        # 拒绝
        reject_match = re.search(r'\[拒绝\]\s*(.+?)(?=\n|$)', text, re.MULTILINE)
        if reject_match:
            return {"type": "reject", "reason": reject_match.group(1).strip()}

        # 追问
        info_match = re.search(r'\[追问\]\s*(.+?)(?=\n|$)', text, re.MULTILINE)
        if info_match:
            return {"type": "needs_info", "info": info_match.group(1).strip()}

        # 求助
        help_match = re.search(r'\[求助@([^\]]+)\]\s*(.*?)(?=\n|$)', text, re.MULTILINE)
        if help_match:
            return {
                "type": "help",
                "target": help_match.group(1).strip(),
                "reason": help_match.group(2).strip() or "请求帮助",
            }

        return {"type": "normal"}

    async def _handle_help_request(self, from_agent_id: str, target_role: str, reason: str):
        """处理Agent的求助请求：找到目标Agent并触发响应"""
        from .message_router import MessageRouter

        # 查找目标Agent
        target_agent = None
        for agent in self.context.list_agents():
            if agent.role and (
                agent.role.role_id.lower() == target_role.lower() or
                agent.role.name.lower() == target_role.lower()
            ):
                target_agent = agent
                break

        if not target_agent:
            logger.warning(f"[collab] Help request target not found: {target_role}")
            return

        if target_agent.agent_id == from_agent_id:
            return  # 不能求助自己

        # 构建求助消息
        from_agent = self.context.get_agent(from_agent_id)
        from_name = from_agent.role.name if from_agent and from_agent.role else "Agent"

        help_msg = f"@{target_role} {from_name}请求帮助：{reason}"

        # 通过消息路由器处理（会触发目标Agent响应）
        try:
            from app.collaboration.types import CollabMessage, MessageType
            msg = CollabMessage(
                sender_type="agent",
                sender_id=from_agent_id,
                sender_name=from_name,
                sender_avatar=from_agent.role.avatar if from_agent and from_agent.role else "🤖",
                sender_color=from_agent.role.color if from_agent and from_agent.role else "#999",
                content=help_msg,
                msg_type=MessageType.TEXT.value,
            )
            self.context.add_message(msg)
            # 触发@提及响应
            router = MessageRouter(self.context, self)
            mentions, agents = router.resolve_mentions(help_msg)
            if agents:
                await router._trigger_mention_responses(msg, agents)
        except Exception as e:
            logger.error(f"[collab] Help request handling failed: {e}")

    def get_stats(self) -> Dict[str, Any]:
        """获取Agent池统计信息"""
        agents = self.context.list_agents()
        return {
            "total": len(agents),
            "idle": len([a for a in agents if a.state == AgentState.IDLE]),
            "thinking": len([a for a in agents if a.state == AgentState.THINKING]),
            "working": len([a for a in agents if a.state == AgentState.WORKING]),
            "waiting": len([a for a in agents if a.state == AgentState.WAITING]),
            "completed": len([a for a in agents if a.state == AgentState.COMPLETED]),
            "total_messages": sum(a.message_count for a in agents),
            "total_tasks": sum(a.task_count for a in agents),
        }
