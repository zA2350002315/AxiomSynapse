"""
瀹屾暣浣撳鏅鸿兘浣撳崗浣?v2 - 鍗忎綔浼氳瘽鏍稿績
"""

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from .agent import AgentInstance
from .message_bus import MessageBus
from .speech_scheduler import SpeechScheduler
from .types import (
    AgentRole,
    AgentState,
    CollabMessage,
    MessageType,
    PRESET_ROLES,
    SenderType,
    SessionConfig,
    SessionStatus,
    SpeechPriority,
)

logger = logging.getLogger(__name__)


class CollaborationSession:
    """鍗忎綔浼氳瘽

    鏁村悎鎵€鏈夌粍浠讹細
    - Agent 姹狅細绠＄悊鎵€鏈?Agent 瀹炰緥
    - 娑堟伅鎬荤嚎锛氭秷鎭殑鎺ユ敹銆佸箍鎾€佹寔涔呭寲
    - 鍙戣█璋冨害鍣細鍐冲畾鍝釜 Agent 鍙戣█
    - 浼氳瘽鐘舵€侊細杩愯/鏆傚仠/瀹屾垚/鍋滄
    - 缁堟鏉′欢锛氶潤榛樿秴鏃躲€佹渶澶ц疆娆°€佷汉绫诲仠姝?
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        config: Optional[SessionConfig] = None,
        roles: Optional[List[str]] = None,
    ):
        self.session_id = session_id or f"collab_{uuid.uuid4().hex[:12]}"
        self.config = config or SessionConfig()
        self.status: SessionStatus = SessionStatus.RUNNING

        # 鏍稿績缁勪欢
        self.message_bus = MessageBus(self.session_id)
        self.speech_scheduler = SpeechScheduler()
        self.agents: Dict[str, AgentInstance] = {}

        # 鍙戣█璋冨害
        self._speech_task: Optional[asyncio.Task] = None
        self._silence_timer: Optional[asyncio.Task] = None
        self._last_message_time: float = time.time()

        # 浜嬩欢鍥炶皟锛堢敱 API 灞傝缃紝鐢ㄤ簬 WebSocket 鎺ㄩ€侊級
        self.on_message: Optional[Callable] = None
        self.on_agent_state: Optional[Callable] = None
        self.on_tool_call_start: Optional[Callable] = None
        self.on_tool_call_end: Optional[Callable] = None
        self.on_session_state: Optional[Callable] = None

        # 鍏冩暟鎹?
        self.created_at: float = time.time()
        self.completed_at: Optional[float] = None
        self.user_request: str = ""

        # 鍒濆鍖?Agent
        self._init_agents(roles or self.config.default_roles)

    def _init_agents(self, role_ids: List[str]) -> None:
        """鍒濆鍖?Agent 瀹炰緥"""
        for role_id in role_ids:
            if role_id not in PRESET_ROLES:
                logger.warning(f"[collab-v2] Unknown role: {role_id}")
                continue

            role = PRESET_ROLES[role_id]
            agent_id = f"agent_{role_id}_{uuid.uuid4().hex[:8]}"

            agent = AgentInstance(
                agent_id=agent_id,
                role=role,
                session_id=self.session_id,
                working_memory_limit=self.config.working_memory_limit,
            )

            # 璁剧疆鍥炶皟
            agent.on_state_change = self._on_agent_state_change
            agent.on_tool_call_start = self._on_tool_call_start
            agent.on_tool_call_end = self._on_tool_call_end
            agent.on_speech_start = self._on_agent_request_speech

            self.agents[agent_id] = agent
            logger.info(f"[collab-v2] Agent initialized: {agent.name} ({agent_id})")

    # ========================================================================
    # 浼氳瘽鎺у埗
    # ========================================================================

    async def start(self, user_request: str) -> None:
        """鍚姩鍗忎綔浼氳瘽

        Args:
            user_request: 鐢ㄦ埛璇锋眰
        """
        self.user_request = user_request
        self.status = SessionStatus.RUNNING
        self._last_message_time = time.time()

        # 鍏堣闃呮秷鎭€荤嚎锛堢‘淇濈郴缁熸秷鎭兘琚?Agent 鏀跺埌锛?
        self.message_bus.subscribe(self._on_message)

        # 鍙戝竷绯荤粺娑堟伅锛氫細璇濆紑濮?
        await self.message_bus.publish(
            content=f"馃殌 鍗忎綔浼氳瘽寮€濮媆n\n**鐢ㄦ埛璇锋眰**锛歿user_request}\n\n鍙備笌鎴愬憳锛歿', '.join(a.name for a in self.agents.values())}",
            sender_type=SenderType.SYSTEM.value,
            sender_name="绯荤粺",
            msg_type=MessageType.SYSTEM.value,
        )

        # 鍚姩鍙戣█璋冨害寰幆
        self._speech_task = asyncio.create_task(self._speech_loop())

        # 鍚姩闈欓粯瓒呮椂妫€娴?
        self._silence_timer = asyncio.create_task(self._silence_watchdog())

        # 涓诲姩璁?Leader 棣栧厛鍙戣█锛堝洖搴旂敤鎴疯姹傦級
        leader_agent = next((a for a in self.agents.values() if a.role.role_id == 'leader'), None)
        if leader_agent:
            await self.speech_scheduler.request_speech(leader_agent.agent_id, priority=10)
            logger.info(f'[collab-v2] Leader triggered to speak first')

        # 鎺ㄩ€佷細璇濈姸鎬?
        await self._push_session_state()

        logger.info(f"[collab-v2] Session started: {self.session_id}")

    def _cleanup_agents(self) -> None:
        """娓呯悊鎵€鏈?agent 鍦ㄤ富寮曟搸涓婄殑绾跨▼绾ч厤缃紙宸ュ叿缁勮繃婊?+ no_plan锛夛紝闃插唴瀛樻硠婕忋€?""
        for agent in self.agents:
            try:
                agent.cleanup_engine_thread()
            except Exception:
                pass

    def _cancel_background_tasks(self) -> None:
        """瀹夊叏鍙栨秷鍚庡彴浠诲姟锛坰peech_task / silence_timer锛夈€?

        璺宠繃褰撳墠姝ｅ湪鎵ц鐨勪换鍔★紝閬垮厤鑷彇娑堝鑷?RecursionError锛?
        璋冪敤鏂归渶鍦ㄤ箣鍚?await asyncio.gather(..., return_exceptions=True) 绛夊緟缁撴潫銆?
        """
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None

        for task_attr in ("_speech_task", "_silence_timer"):
            task = getattr(self, task_attr, None)
            if task and not task.done() and task is not current:
                task.cancel()

    async def stop(self) -> None:
        """鍋滄鍗忎綔浼氳瘽"""
        self.status = SessionStatus.STOPPED
        self.completed_at = time.time()

        # 鍙栨秷鍚庡彴浠诲姟锛堣烦杩囧綋鍓嶄换鍔★紝閬垮厤鑷彇娑堥€掑綊锛?
        self._cancel_background_tasks()
        tasks_to_wait = [t for t in (self._speech_task, self._silence_timer) if t and not t.done()]
        if tasks_to_wait:
            await asyncio.gather(*tasks_to_wait, return_exceptions=True)

        # 鍙戝竷绯荤粺娑堟伅
        await self.message_bus.publish(
            content="鈴癸笍 鍗忎綔浼氳瘽宸插仠姝?,
            sender_type=SenderType.SYSTEM.value,
            sender_name="绯荤粺",
            msg_type=MessageType.SYSTEM.value,
        )

        await self._push_session_state()

        # 淇濆瓨鍒板巻鍙诧紙寮傛锛屼笉闃诲浜嬩欢寰幆锛?
        await asyncio.to_thread(self._save_to_history)

        self._cleanup_agents()
        logger.info(f"[collab-v2] Session stopped: {self.session_id}")

    async def pause(self) -> None:
        """鏆傚仠鍗忎綔浼氳瘽"""
        if self.status == SessionStatus.RUNNING:
            self.status = SessionStatus.PAUSED
            await self.message_bus.publish(
                content="鈴革笍 鍗忎綔浼氳瘽宸叉殏鍋?,
                sender_type=SenderType.SYSTEM.value,
                sender_name="绯荤粺",
                msg_type=MessageType.SYSTEM.value,
            )
            await self._push_session_state()
            logger.info(f"[collab-v2] Session paused: {self.session_id}")

    async def resume(self) -> None:
        """鎭㈠鍗忎綔浼氳瘽"""
        if self.status == SessionStatus.PAUSED:
            self.status = SessionStatus.RUNNING
            self._last_message_time = time.time()
            await self.message_bus.publish(
                content="鈻讹笍 鍗忎綔浼氳瘽宸叉仮澶?,
                sender_type=SenderType.SYSTEM.value,
                sender_name="绯荤粺",
                msg_type=MessageType.SYSTEM.value,
            )
            await self._push_session_state()
            logger.info(f"[collab-v2] Session resumed: {self.session_id}")

    # ========================================================================
    # 浜虹被娑堟伅
    # ========================================================================

    async def send_user_message(
        self,
        content: str,
        mentions: Optional[List[str]] = None,
    ) -> CollabMessage:
        """鍙戦€佺敤鎴锋秷鎭?

        Args:
            content: 娑堟伅鍐呭
            mentions: @鎻愬強鐨?Agent ID 鍒楄〃

        Returns:
            鍒涘缓鐨勬秷鎭?
        """
        message = await self.message_bus.publish(
            content=content,
            sender_type=SenderType.HUMAN.value,
            sender_id="user",
            sender_name="浣?,
            sender_avatar="馃懁",
            sender_color="#6b7280",
            msg_type=MessageType.TEXT.value,
            metadata={"mentions": mentions or []},
        )

        self._last_message_time = time.time()

        # 濡傛灉鏄仠姝㈡寚浠わ紙瀹芥澗鍖归厤锛?
        content_lower = content.strip().lower()
        stop_keywords = ("鍋?, "鍋滄", "stop", "缁撴潫", "缁堟", "quit", "exit")
        if any(content_lower.startswith(kw) for kw in stop_keywords) and len(content_lower) <= 10:
            await self.stop()

        return message

    async def interrupt(self) -> None:
        """鎵撴柇褰撳墠鍙戣█鑰?""
        current_speaker = self.speech_scheduler.get_current_speaker()
        if current_speaker:
            agent = self.agents.get(current_speaker)
            if agent:
                # 鍙栨秷 Agent 鐨?LLM 璋冪敤
                agent.cancel()
                await self.message_bus.publish(
                    content=f"鈴癸笍 {agent.name} 琚墦鏂?,
                    sender_type=SenderType.SYSTEM.value,
                    sender_name="绯荤粺",
                    msg_type=MessageType.SYSTEM.value,
                )
                await self.speech_scheduler.release_speech_lock(current_speaker)
                logger.info(f"[collab-v2] Agent {agent.name} interrupted")

    # ========================================================================
    # 娑堟伅澶勭悊
    # ========================================================================

    async def _on_message(self, message: CollabMessage) -> None:
        """鏀跺埌鏂版秷鎭椂鐨勫鐞?""
        # 鎺ㄩ€佸埌 WebSocket
        if self.on_message:
            try:
                result = self.on_message(message)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_message callback error: {e}")

        # 骞惰閫氱煡鎵€鏈?Agent
        async def _safe_agent_msg(agent, msg):
            try:
                await agent.on_message(msg)
            except Exception as e:
                logger.error(f"[collab-v2] Agent {agent.name} on_message error: {e}")
        await asyncio.gather(*[_safe_agent_msg(a, message) for a in self.agents.values()])

        self._last_message_time = time.time()

    # ========================================================================
    # 鍙戣█璋冨害
    # ========================================================================

    async def _on_agent_request_speech(self, agent_id: str, priority: int) -> None:
        """Agent 璇锋眰鍙戣█"""
        if self.status != SessionStatus.RUNNING:
            return

        await self.speech_scheduler.request_speech(agent_id, priority)

    async def _speech_loop(self) -> None:
        """鍙戣█璋冨害寰幆 - 骞惰鍒嗗伐妯″紡

        闃熷垪涓墍鏈夌瓑寰呯殑 Agent 鍚屾椂璋冪敤 LLM锛屽悇鑷畬鎴愬悗绔嬪嵆鎺ㄩ€佹秷鎭€?
        涓嶅啀浣跨敤鍙戣█閿侊紙缇よ亰涓茶锛夛紝鏀逛负鐪熸鐨勫苟琛屽崗浣溿€?
        """
        while self.status == SessionStatus.RUNNING:
            try:
                queue = self.speech_scheduler.get_waiting_queue()
                if not queue:
                    await self.speech_scheduler.wait_for_speech_opportunity(timeout=1.0)
                    continue

                # 鏀堕泦鎵€鏈夊彲鍙戣█鐨?Agent锛堣烦杩囧凡鍦ㄥ鐞嗕腑/瓒呴檺/涓嶅瓨鍦ㄧ殑锛?
                agents_to_speak = []
                for req in queue:
                    agent = self.agents.get(req.agent_id)
                    if not agent:
                        self.speech_scheduler.cancel_request(req.agent_id)
                        continue
                    if agent.speech_count >= agent.max_speeches:
                        logger.info(f"[collab-v2] Agent {agent.name} reached max speeches")
                        self.speech_scheduler.cancel_request(agent.agent_id)
                        continue
                    if getattr(agent, "_is_processing", False):
                        continue  # 宸插湪骞惰鎵ц涓紝璺宠繃
                    agents_to_speak.append(agent)

                if not agents_to_speak:
                    await asyncio.sleep(0.5)
                    continue

                # 骞惰鎵ц鎵€鏈?Agent 鐨勫彂瑷€
                published_count = 0
                async def _speak(agent):
                    nonlocal published_count
                    self.speech_scheduler.cancel_request(agent.agent_id)
                    self.speech_scheduler._total_speeches += 1
                    try:
                        content = await agent.generate_speech()
                        if content and content.strip():
                            await self.message_bus.publish(
                                content=content,
                                sender_type=SenderType.AGENT.value,
                                sender_id=agent.agent_id,
                                sender_name=agent.name,
                                sender_avatar=agent.avatar,
                                sender_color=agent.color,
                                msg_type=MessageType.TEXT.value,
                            )
                            published_count += 1
                    except Exception as e:
                        logger.error(f"[collab-v2] Agent {agent.name} speech error: {e}")

                logger.info(f"[collab-v2] Parallel speech: {len(agents_to_speak)} agents -> {[a.name for a in agents_to_speak]}")
                await asyncio.gather(*[_speak(a) for a in agents_to_speak])

                # 鏀舵暃锛氭暣鎵归兘娌℃湁瀹炶川鍙戣█锛堝叏 PASS锛夛紝涓旈槦鍒楀凡绌?-> 瀹屾垚
                if published_count == 0 and self.speech_scheduler.get_waiting_count() == 0:
                    logger.info("[collab-v2] Whole batch PASSed, converging -> complete")
                    await self._complete()
                    return  # 鐩存帴杩斿洖锛岃浠诲姟鑷劧缁撴潫锛坃complete 涓凡璺宠繃鑷彇娑堬級

                # 妫€鏌ユ€诲彂瑷€杞
                if self.speech_scheduler.get_total_speeches() >= self.config.max_speech_rounds:
                    logger.info("[collab-v2] Reached max speech rounds, completing")
                    await self._complete()
                    return  # 鐩存帴杩斿洖

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[collab-v2] Speech loop error: {e}")
                await asyncio.sleep(1)

    # ========================================================================
    # 闈欓粯瓒呮椂妫€娴?
    # ========================================================================

    async def _silence_watchdog(self) -> None:
        """闈欓粯瓒呮椂妫€娴?

        濡傛灉杩炵画 silence_timeout 绉掓病鏈夋柊娑堟伅锛岃涓轰换鍔″畬鎴愩€?
        """
        while self.status == SessionStatus.RUNNING:
            try:
                await asyncio.sleep(5)  # 姣?绉掓鏌ヤ竴娆?

                if self.status != SessionStatus.RUNNING:
                    break

                elapsed = time.time() - self._last_message_time
                if elapsed >= self.config.silence_timeout:
                    # 妫€鏌ユ槸鍚﹁繕鏈?Agent 鍦ㄥ彂瑷€鎴栫瓑寰?
                    if (
                        not self.speech_scheduler.is_speaking()
                        and self.speech_scheduler.get_waiting_count() == 0
                        and not any(a.is_busy() for a in self.agents.values())
                    ):
                        logger.info(f"[collab-v2] Silence timeout ({elapsed:.1f}s), completing")
                        await self._complete()
                        return  # 鐩存帴杩斿洖

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[collab-v2] Silence watchdog error: {e}")

    # ========================================================================
    # 浼氳瘽瀹屾垚
    # ========================================================================

    async def _complete(self) -> None:
        """瀹屾垚鍗忎綔浼氳瘽"""
        self.status = SessionStatus.COMPLETED
        self.completed_at = time.time()

        # 鍙戝竷绯荤粺娑堟伅
        await self.message_bus.publish(
            content="鉁?鍗忎綔浼氳瘽瀹屾垚",
            sender_type=SenderType.SYSTEM.value,
            sender_name="绯荤粺",
            msg_type=MessageType.SYSTEM.value,
        )

        # 鍙栨秷鍚庡彴浠诲姟锛堣烦杩囧綋鍓嶄换鍔★紝閬垮厤鑷彇娑堥€掑綊锛?
        self._cancel_background_tasks()
        tasks_to_wait = [t for t in (self._speech_task, self._silence_timer) if t and not t.done()]
        if tasks_to_wait:
            await asyncio.gather(*tasks_to_wait, return_exceptions=True)

        await self._push_session_state()

        # 鎸佷箙鍖栵紙寮傛锛屼笉闃诲浜嬩欢寰幆锛?
        await asyncio.to_thread(self._save_to_history)

        self._cleanup_agents()
        logger.info(f"[collab-v2] Session completed: {self.session_id}")

    # ========================================================================
    # Agent 鐘舵€佸洖璋?
    # ========================================================================

    async def _on_agent_state_change(
        self, agent_id: str, state: AgentState, action: Optional[str]
    ) -> None:
        """Agent 鐘舵€佸彉鍖栧洖璋?""
        if self.on_agent_state:
            try:
                result = self.on_agent_state(agent_id, state, action)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_agent_state callback error: {e}")

    async def _on_tool_call_start(
        self, agent_id: str, tool_name: str, tool_args: Dict[str, Any]
    ) -> None:
        """宸ュ叿璋冪敤寮€濮嬪洖璋?""
        if self.on_tool_call_start:
            try:
                result = self.on_tool_call_start(agent_id, tool_name, tool_args)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_tool_call_start callback error: {e}")

    async def _on_tool_call_end(
        self,
        agent_id: str,
        tool_name: str,
        result: Any,
        success: bool,
    ) -> None:
        """宸ュ叿璋冪敤缁撴潫鍥炶皟"""
        if self.on_tool_call_end:
            try:
                result_coro = self.on_tool_call_end(agent_id, tool_name, result, success)
                if asyncio.iscoroutine(result_coro):
                    await result_coro
            except Exception as e:
                logger.error(f"[collab-v2] on_tool_call_end callback error: {e}")

    async def _push_session_state(self) -> None:
        """鎺ㄩ€佷細璇濈姸鎬?""
        if self.on_session_state:
            try:
                state_data = self.get_status()
                result = self.on_session_state(state_data)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_session_state callback error: {e}")

    # ========================================================================
    # 鎸佷箙鍖?
    # ========================================================================

    def _save_to_history(self) -> None:
        """淇濆瓨浼氳瘽鍒板巻鍙?""
        try:
            history_dir = "data/collab_v2"
            os.makedirs(history_dir, exist_ok=True)

            data = {
                "session_id": self.session_id,
                "user_request": self.user_request,
                "status": self.status.value,
                "created_at": self.created_at,
                "completed_at": self.completed_at,
                "message_count": self.message_bus.get_message_count(),
                "agents": [a.get_status() for a in self.agents.values()],
                "messages": [m.to_dict() for m in self.message_bus.get_messages(limit=500)],
            }

            filepath = os.path.join(history_dir, f"{self.session_id}.json")
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            logger.info(f"[collab-v2] Session saved to history: {filepath}")
        except Exception as e:
            logger.error(f"[collab-v2] Save history error: {e}")

    # ========================================================================
    # 鏌ヨ鏂规硶
    # ========================================================================

    def get_status(self) -> Dict[str, Any]:
        """鑾峰彇浼氳瘽鐘舵€?""
        return {
            "session_id": self.session_id,
            "status": self.status.value,
            "user_request": self.user_request,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "message_count": self.message_bus.get_message_count(),
            "agent_count": len(self.agents),
            "total_speeches": self.speech_scheduler.get_total_speeches(),
            "current_speaker": self.speech_scheduler.get_current_speaker(),
            "waiting_count": self.speech_scheduler.get_waiting_count(),
            "agents": [a.get_status() for a in self.agents.values()],
        }

    def get_agents(self) -> List[Dict[str, Any]]:
        """鑾峰彇鎵€鏈?Agent 鐘舵€?""
        return [a.get_status() for a in self.agents.values()]

    def get_messages(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """鑾峰彇娑堟伅鍒楄〃"""
        messages = self.message_bus.get_messages(limit=limit, offset=offset)
        return [m.to_dict() for m in messages]

# fix: 2026-09-09 鍗忎綔鍔熻兘 RecursionError 淇鈥斺€斾换鍔¤嚜鍙栨秷瀵艰嚧鏃犻檺閫掑綊


# end of file
