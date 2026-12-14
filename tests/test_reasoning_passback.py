"""回归测试：推理模型思考+工具模式的 reasoning_content 回传护栏。

问题背景：DeepSeek / Kimi / GLM 等推理模型在 thinking+tool 模式下，要求历史中
「工具调用轮」的 assistant 消息在后续所有请求都回传 reasoning_content，否则返回 400。
修复点：
- normalize_input（发送边界）：工具调用轮 assistant 缺 reasoning_content 时补占位。
- graph_runtime.llm_node / agent_worker：工具调用轮当 result.reasoning 为空但本轮回提取
  CoT 非空时，仍写入 reasoning_content（尽量保留真实思考），再空则补占位（源头保证
  工具轮消息始终带 reasoning_content）。
- repair_tool_pairs（app/session_io）：剥离半配对工具轮的 tool_calls 时显式补
  reasoning_content——否则该消息在 normalize_input 眼中变成"非工具轮且无 reasoning"，
  不再补占位，下一轮请求对 DeepSeek 等直接 400。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from synapse_agent import DeepSeekAdapter
from synapse_agent.llm import _REASONING_FALLBACK
from app.memory.session_io import repair_tool_pairs


def test_toolcall_assistant_missing_reasoning_gets_fallback():
    """工具调用轮 assistant 缺 reasoning_content -> normalize_input 补占位（防 400）。"""
    adapter = DeepSeekAdapter(api_key="dummy", model="deepseek-v4-flash")
    msgs = [
        {"role": "user", "content": "北京天气？"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "get_weather", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "晴 25C"},
        {"role": "user", "content": "那上海呢？"},
    ]
    out = adapter.normalize_input(msgs)
    asst = next(m for m in out if m.get("role") == "assistant")
    assert asst.get("tool_calls"), "tool_calls 必须保留"
    assert asst.get("reasoning_content") == _REASONING_FALLBACK, (
        "缺 reasoning_content 的工具调用轮必须补占位，否则推理模型 400"
    )


def test_toolcall_assistant_with_reasoning_keeps_real_value():
    """工具调用轮 assistant 已有 reasoning_content -> 保留真实值，不被占位覆盖。"""
    adapter = DeepSeekAdapter(api_key="dummy", model="deepseek-v4-flash")
    msgs = [
        {"role": "user", "content": "北京天气？"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "模型真实思考轨迹",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "get_weather", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "晴 25C"},
    ]
    out = adapter.normalize_input(msgs)
    asst = next(m for m in out if m.get("role") == "assistant")
    assert asst.get("reasoning_content") == "模型真实思考轨迹"


def test_non_toolcall_assistant_missing_reasoning_no_fallback():
    """非工具轮 assistant 缺 reasoning_content -> 不补占位（规则：非工具轮可选回传）。"""
    adapter = DeepSeekAdapter(api_key="dummy", model="deepseek-v4-flash")
    msgs = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "你好"}]
    out = adapter.normalize_input(msgs)
    asst = out[1]
    assert "reasoning_content" not in asst


def test_non_toolcall_assistant_with_reasoning_kept():
    """非工具轮 assistant 带 reasoning_content -> 原样回传。"""
    adapter = DeepSeekAdapter(api_key="dummy", model="deepseek-v4-flash")
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": "你好", "reasoning_content": "思考"}]
    out = adapter.normalize_input(msgs)
    assert out[1].get("reasoning_content") == "思考"


def test_repair_stripped_toolcall_keeps_reasoning_passback():
    """半配对工具轮被 repair_tool_pairs 剥离 tool_calls 后仍带 reasoning_content。

    回归 2026-08-26 线上 400：并行工具调用 + 审批/中断恢复产生
    assistant(tool_calls=[A,B]) 后只跟部分 tool 响应 -> 剥离 tool_calls 降级为普通轮；
    若不补 reasoning_content，normalize_input 无法再识别为工具轮 -> 缺回传 -> DeepSeek 400。
    """
    msgs = [
        {"role": "user", "content": "查天气和汇率"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "a1", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
                        {"id": "a2", "type": "function", "function": {"name": "get_fx", "arguments": "{}"}}]},
        # 只回了 a1，a2 缺失（审批/中断打断）——半配对
        {"role": "tool", "tool_call_id": "a1", "content": "晴 25C"},
        {"role": "user", "content": "继续"},
    ]
    out = repair_tool_pairs(msgs)
    # 半配对 assistant 被剥离 tool_calls，降级为普通 assistant 轮
    asst = next(m for m in out if m.get("role") == "assistant" and m.get("content", "") == "")
    assert not asst.get("tool_calls"), "半配对 assistant 的 tool_calls 应被剥离"
    assert asst.get("reasoning_content") == _REASONING_FALLBACK, (
        "剥离 tool_calls 后必须补 reasoning_content 占位，否则后续请求对推理模型 400"
    )
    # 再经发送边界 normalize_input：非工具轮但带 reasoning -> 原样回传
    adapter = DeepSeekAdapter(api_key="dummy", model="deepseek-v4-flash")
    sent = adapter.normalize_input(out)
    sent_asst = next(m for m in sent if m.get("role") == "assistant")
    assert sent_asst.get("reasoning_content") == _REASONING_FALLBACK


def test_repair_keeps_existing_reasoning_when_stripping():
    """半配对工具轮已有 reasoning_content -> 剥离 tool_calls 时保留原值，不覆盖。"""
    msgs = [
        {"role": "assistant", "content": "",
         "reasoning_content": "先查天气再查汇率",
         "tool_calls": [{"id": "a1", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}},
                        {"id": "a2", "type": "function", "function": {"name": "get_fx", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a1", "content": "晴 25C"},
    ]
    out = repair_tool_pairs(msgs)
    asst = out[0]
    assert not asst.get("tool_calls")
    assert asst.get("reasoning_content") == "先查天气再查汇率"
