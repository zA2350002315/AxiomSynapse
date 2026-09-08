"""多智能体协作 - Leader任务分配"""
import asyncio
import json
import logging
import re
from typing import Dict, List, Optional, Tuple, Any, Callable

from .types import (
    AgentInstance, AgentState, CollabMessage, CollabTask,
    TaskState, MessageType, PRESET_ROLES,
)
from .shared_context import SharedContext
from .agent_pool import AgentPool
from .message_router import MessageRouter

logger = logging.getLogger(__name__)


class LeaderOrchestrator:
    """Leader编排器

    负责：
    - 接收用户请求，分解为子任务
    - 分配子任务给合适的角色
    - 监控任务进度
    - 汇总子任务结果，形成最终结论
    - 决定是否需要进一步行动
    """

    # 任务分解Prompt
    TASK_DECOMPOSE_PROMPT = """你是项目Leader。用户提出了以下任务：

【用户请求】{user_request}

请将这个任务分解为2-5个子任务，每个子任务分配给合适的角色。

可选角色：
- researcher（研究员）：搜集数据、行业趋势、竞品信息
- analyst（分析师）：分析数据、发现趋势、给出战略建议
- writer（写手）：将分析结果写成结构化报告
- surveyor（调研员）：用户调研、痛点分析、需求洞察

输出JSON格式（不要输出其他内容）：
{{
  "tasks": [
    {{
      "title": "子任务标题",
      "description": "子任务详细描述，包括需要做什么、交付什么",
      "assignee_role": "researcher",
      "dependencies": []
    }}
  ],
  "summary": "任务分解说明"
}}

规则：
1. 子任务数量2-5个，不要太多
2. 可以并行的任务dependencies为空数组
3. 有依赖关系的任务，dependencies填写依赖的任务标题（从0开始的索引，如["0", "1"]）
4. 每个子任务必须有明确的交付物
5. 如果任务很简单，不需要分解，直接返回1个任务分配给合适的角色
"""

    # 汇总Prompt
    SUMMARY_PROMPT = """你是项目Leader。以下是各Agent完成的子任务结果：

{task_results}

【用户原始请求】{user_request}

请基于以上子任务结果，汇总形成最终结论：

1. 关键发现（3-5条）
2. 核心结论
3. 建议的下一步行动（如果需要）
4. 是否需要补充信息或进一步任务

输出结构化的总结，重点突出，不要重复各Agent已经说过的细节。"""

    def __init__(self, context: SharedContext, agent_pool: AgentPool,
                 message_router: MessageRouter):
        self.context = context
        self.agent_pool = agent_pool
        self.message_router = message_router
        self._leader_agent: Optional[AgentInstance] = None
        self._on_task_update: Optional[Callable[[CollabTask], None]] = None

    def set_task_update_callback(self, callback: Callable[[CollabTask], None]):
        self._on_task_update = callback

    # ========================================================================
    # 初始化
    # ========================================================================

    def initialize(self, role_ids: Optional[List[str]] = None) -> AgentInstance:
        """初始化Leader和其他角色

        Args:
            role_ids: 指定要创建的角色ID列表。如果为None，只创建Leader，
                     后续根据任务分解动态创建需要的角色。

        Returns:
            Leader Agent实例
        """
        # 创建Leader
        self._leader_agent = self.agent_pool.create_agent("leader")
        logger.info(f"[collab] Leader created: {self._leader_agent.agent_id}")

        # 如果指定了角色，批量创建
        if role_ids:
            for rid in role_ids:
                if rid != "leader" and rid in PRESET_ROLES:
                    self.agent_pool.create_agent(rid)

        return self._leader_agent

    # ========================================================================
    # 任务分解
    # ========================================================================

    async def decompose_task(self, user_request: str) -> Tuple[List[Dict], str]:
        """调用LLM分解任务

        Returns:
            (tasks, summary) - 任务列表和分解说明
        """
        if not self._leader_agent:
            raise RuntimeError("Leader not initialized")

        prompt = self.TASK_DECOMPOSE_PROMPT.format(user_request=user_request)

        # 构建对话
        conversation = [
            {"role": "system", "content": self._leader_agent.role.system_prompt},
            {"role": "user", "content": prompt},
        ]

        # 调用LLM（TODO: 接入实际LLM接口）
        result = await self._call_leader_llm(conversation)

        # 解析JSON结果
        tasks, summary = self._parse_decompose_result(result)

        return tasks, summary

    def _parse_decompose_result(self, result: str) -> Tuple[List[Dict], str]:
        """解析任务分解结果

        尝试从结果中提取JSON，如果失败则回退到简单解析。
        """
        # 尝试提取JSON块
        json_match = re.search(r'\{[\s\S]*\}', result)
        if json_match:
            try:
                data = json.loads(json_match.group())
                tasks = data.get("tasks", [])
                summary = data.get("summary", "")
                if tasks:
                    return tasks, summary
            except json.JSONDecodeError:
                pass

        # 回退：创建一个默认任务
        logger.warning(f"[collab] Failed to parse decompose result, using fallback")
        tasks = [{
            "title": "完成任务",
            "description": result[:500] if result else "请完成用户请求的任务",
            "assignee_role": "analyst",
            "dependencies": [],
        }]
        return tasks, "（自动分解失败，使用默认任务）"

    # ========================================================================
    # 任务分配与执行
    # ========================================================================

    async def assign_and_execute_tasks(self, tasks: List[Dict]) -> List[CollabTask]:
        """分配并执行任务

        1. 为每个任务创建CollabTask
        2. 确保对应角色的Agent存在（不存在则创建）
        3. 发送任务分配消息到群聊
        4. 按依赖关系并行/顺序执行任务
        """
        created_tasks: List[CollabTask] = []
        task_by_index: Dict[int, CollabTask] = {}

        # 第一步：创建所有任务
        for i, task_def in enumerate(tasks):
            role_id = task_def.get("assignee_role", "analyst")
            role = PRESET_ROLES.get(role_id)

            # 确保Agent存在
            agent = self.context.get_agent_by_role(role_id)
            if not agent:
                agent = self.agent_pool.create_agent(role_id)

            # 创建任务
            task = CollabTask(
                title=task_def.get("title", f"任务{i+1}"),
                description=task_def.get("description", ""),
                assignee_id=agent.agent_id,
                assignee_name=role.name if role else role_id,
                assignee_role=role_id,
                state=TaskState.PENDING,
                dependencies=task_def.get("dependencies", []),
            )
            self.context.add_task(task)
            task_by_index[i] = task
            created_tasks.append(task)

            # 发送任务分配消息
            assign_msg = CollabMessage(
                sender_type="agent",
                sender_id=self._leader_agent.agent_id,
                sender_name=self._leader_agent.role.name,
                sender_avatar=self._leader_agent.role.avatar,
                sender_color=self._leader_agent.role.color,
                content=f"📋 **任务分配**：@{role.name if role else role_id}\n\n"
                        f"**{task.title}**\n{task.description}",
                msg_type=MessageType.TASK_ASSIGN.value,
                task_id=task.task_id,
                metadata={"task_index": i},
            )
            self.context.add_message(assign_msg)
            self.message_router._on_message(assign_msg) if self.message_router._on_message else None

        # 第二步：按依赖关系执行任务
        await self._execute_tasks_with_dependencies(task_by_index)

        return created_tasks

    async def _execute_tasks_with_dependencies(self,
                                                 task_by_index: Dict[int, CollabTask]):
        """按依赖关系执行任务

        - 无依赖的任务并行执行
        - 有依赖的任务等待依赖完成后执行
        """
        completed: set = set()
        pending = set(task_by_index.keys())

        while pending:
            # 找出所有依赖已满足的任务
            ready = []
            for idx in list(pending):
                task = task_by_index[idx]
                deps = task.dependencies
                # 解析依赖（dependencies是任务索引的字符串列表）
                dep_indices = []
                for d in deps:
                    try:
                        dep_indices.append(int(d))
                    except (ValueError, TypeError):
                        pass
                if all(dep_idx in completed for dep_idx in dep_indices):
                    ready.append(idx)

            if not ready:
                # 死锁检测：没有可执行的任务但还有pending
                logger.error(f"[collab] Task deadlock detected! pending: {pending}")
                break

            # 并行执行ready任务
            # 限制并发数：最多2个任务并行（防止LLM调用并发卡住）
            semaphore = asyncio.Semaphore(2)
            async def _execute_with_limit(idx):
                async with semaphore:
                    await self._execute_single_task(task_by_index[idx])
            await asyncio.gather(*[_execute_with_limit(idx) for idx in ready])

            # 更新状态
            for idx in ready:
                completed.add(idx)
                pending.discard(idx)

    async def _execute_single_task(self, task: CollabTask):
        """执行单个任务"""
        # 更新任务状态
        task.state = TaskState.RUNNING
        task.started_at = asyncio.get_event_loop().time()
        if self._on_task_update:
            self._on_task_update(task)

        # 发送任务开始消息
        start_msg = CollabMessage(
            sender_type="system",
            sender_id="system",
            sender_name="系统",
            sender_avatar="⚙️",
            sender_color="#999",
            content=f"▶️ 任务开始：{task.title}（@{task.assignee_name}）",
            msg_type=MessageType.TASK_START.value,
            task_id=task.task_id,
        )
        self.context.add_message(start_msg)
        if self.message_router._on_message:
            self.message_router._on_message(start_msg)

        # 执行任务
        try:
            try:
                result = await asyncio.wait_for(
                    self.agent_pool.execute_task(
                        task.assignee_id,
                        task.description,
                        task.task_id,
                    ),
                    timeout=180  # 单个任务超时3分钟
                )
                # 更新任务状态
                task.state = TaskState.COMPLETED
                task.result = result
                task.completed_at = asyncio.get_event_loop().time()
            except asyncio.TimeoutError:
                logger.warning(f"[collab] Task {task.task_id} timeout (180s)")
                task.state = TaskState.FAILED
                task.result = "[任务超时] 执行超过180秒，已强制终止"
                task.error = "timeout"
                task.completed_at = asyncio.get_event_loop().time()
            if self._on_task_update:
                self._on_task_update(task)

            # 发送任务完成消息（Agent自己发）
            agent = self.context.get_agent(task.assignee_id)
            complete_msg = CollabMessage(
                sender_type="agent",
                sender_id=task.assignee_id,
                sender_name=agent.role.name if agent and agent.role else "Agent",
                sender_avatar=agent.role.avatar if agent and agent.role else "🤖",
                sender_color=agent.role.color if agent and agent.role else "#999",
                content=f"✅ **任务完成**：{task.title}\n\n{result}",
                msg_type=MessageType.TASK_COMPLETE.value,
                task_id=task.task_id,
            )
            self.context.add_message(complete_msg)
            if self.message_router._on_message:
                self.message_router._on_message(complete_msg)

            # 处理完成消息中的@提及
            await self.message_router.process_message(complete_msg)

        except Exception as e:
            logger.error(f"[collab] Task {task.task_id} failed: {e}")
            task.state = TaskState.FAILED
            task.error = str(e)
            if self._on_task_update:
                self._on_task_update(task)

            # 发送失败消息
            fail_msg = CollabMessage(
                sender_type="system",
                sender_id="system",
                sender_name="系统",
                sender_avatar="⚠️",
                sender_color="#e24b4a",
                content=f"❌ 任务失败：{task.title}\n错误：{e}",
                msg_type=MessageType.TASK_FAILED.value,
                task_id=task.task_id,
            )
            self.context.add_message(fail_msg)
            if self.message_router._on_message:
                self.message_router._on_message(fail_msg)

    # ========================================================================
    # 汇总
    # ========================================================================

    async def summarize_results(self, user_request: str) -> str:
        """汇总所有子任务结果，形成最终结论"""
        if not self._leader_agent:
            raise RuntimeError("Leader not initialized")

        # 收集所有已完成任务的结果
        task_results = []
        for i, task in enumerate(self.context.list_tasks()):
            status = "✅ 完成" if task.state == TaskState.COMPLETED else "❌ 失败"
            result = task.result or task.error or "（无结果）"
            task_results.append(
                f"【任务{i+1}：{task.title}】（@{task.assignee_name}，{status}）\n{result}"
            )

        task_results_text = "\n\n".join(task_results)

        prompt = self.SUMMARY_PROMPT.format(
            task_results=task_results_text,
            user_request=user_request,
        )

        conversation = [
            {"role": "system", "content": self._leader_agent.role.system_prompt},
            {"role": "user", "content": prompt},
        ]

        summary = await self._call_leader_llm(conversation)

        # 发送汇总消息
        summary_msg = CollabMessage(
            sender_type="agent",
            sender_id=self._leader_agent.agent_id,
            sender_name=self._leader_agent.role.name,
            sender_avatar=self._leader_agent.role.avatar,
            sender_color=self._leader_agent.role.color,
            content=f"📊 **最终汇总**\n\n{summary}",
            msg_type=MessageType.SUMMARY.value,
        )
        self.context.add_message(summary_msg)
        if self.message_router._on_message:
            self.message_router._on_message(summary_msg)

        return summary

    # ========================================================================
    # 主流程
    # ========================================================================

    async def run(self, user_request: str,
                  role_ids: Optional[List[str]] = None) -> str:
        """运行完整的协作流程

        1. 初始化Leader和角色
        2. 分解任务
        3. 分配并执行任务
        4. 汇总结果
        """
        # 1. 初始化
        self.initialize(role_ids)

        # 发送开始消息
        start_msg = CollabMessage(
            sender_type="system",
            sender_id="system",
            sender_name="系统",
            sender_avatar="🚀",
            sender_color="#1f9d61",
            content=f"🚀 协作会话开始\n\n**用户请求**：{user_request}\n\nLeader正在分解任务...",
            msg_type=MessageType.SYSTEM.value,
        )
        self.context.add_message(start_msg)
        if self.message_router._on_message:
            self.message_router._on_message(start_msg)

        # 2. 分解任务
        self.agent_pool.update_state(
            self._leader_agent.agent_id, AgentState.THINKING, "正在分解任务..."
        )
        tasks, decompose_summary = await self.decompose_task(user_request)
        self.agent_pool.update_state(
            self._leader_agent.agent_id, AgentState.IDLE, None
        )

        # 发送分解结果
        if decompose_summary:
            decompose_msg = CollabMessage(
                sender_type="agent",
                sender_id=self._leader_agent.agent_id,
                sender_name=self._leader_agent.role.name,
                sender_avatar=self._leader_agent.role.avatar,
                sender_color=self._leader_agent.role.color,
                content=f"📋 **任务分解**：{decompose_summary}\n\n共分解为 {len(tasks)} 个子任务。",
                msg_type=MessageType.TEXT.value,
            )
            self.context.add_message(decompose_msg)
            if self.message_router._on_message:
                self.message_router._on_message(decompose_msg)

        # 3. 分配并执行任务
        await self.assign_and_execute_tasks(tasks)

        # 4. 汇总结果
        self.agent_pool.update_state(
            self._leader_agent.agent_id, AgentState.THINKING, "正在汇总结果..."
        )
        summary = await self.summarize_results(user_request)
        self.agent_pool.update_state(
            self._leader_agent.agent_id, AgentState.COMPLETED, None
        )

        # 标记会话完成
        self.context.complete()

        # 发送完成消息
        complete_msg = CollabMessage(
            sender_type="system",
            sender_id="system",
            sender_name="系统",
            sender_avatar="✅",
            sender_color="#1f9d61",
            content="✅ 协作会话完成！",
            msg_type=MessageType.SYSTEM.value,
        )
        self.context.add_message(complete_msg)
        if self.message_router._on_message:
            self.message_router._on_message(complete_msg)

        return summary

    # ========================================================================
    # LLM调用（占位，需要接入实际接口）
    # ========================================================================

    async def _call_leader_llm(self, conversation: List[Dict]) -> str:
        """调用Leader的LLM（复用主 Agent 的 router.chat）

        暂时所有 Agent 共用同一个模型（主 Agent 默认模型），
        后续可在配置中单独指定 Leader 模型。
        """
        # 延迟导入避免循环依赖
        from app.bootstrap import AGENT

        # 调用主 Agent 的 LLM router
        result = await AGENT.router.chat(conversation, model=AGENT.model)
        text = result.content or ''

        # 尝试从返回文本中提取 JSON（LLM 可能用 ```json 包裹）
        import re as _re
        json_match = _re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text, _re.DOTALL)
        if json_match:
            return json_match.group(1)

        # 如果没有代码块包裹，直接返回原文（调用方会尝试解析）
        return text
