"""produce_and_run（重编译回路接真 run）适配器单测：用 MagicMock agent 零 token 验证
引擎把 router.chat + _artifact_run_check 正确接线进生产者重编译回路。

不接真模型/真运行——router.chat 与 _artifact_run_check 都用 stub；只验证接线与闭环语义。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))

from app.agent_engine import ToolAgent

_VALID = {
    "id": "demo-prod", "version": 1,
    "task": {"description": "d", "intent": "i"},
    "budget": {"max_tokens": 0, "max_steps": 0, "deadline_s": 0},
    "nodes": [
        {"id": "plan", "kind": "llm", "tier": "strong", "prompt": "计划"},
        {"id": "do", "kind": "tool", "tool": "filesystem_write", "args": {}},
        {"id": "check", "kind": "verify", "condition": "ok"},
    ],
    "edges": [["plan", "do"], ["do", "check"]],
    "acceptance": {"tests": [], "pass_n": 1},
    "provenance": {"compiled_by": "manual", "source_task": ""},
    "match": None,
}


def _valid_json():
    return json.dumps(_VALID, ensure_ascii=False)


def _run(coro):
    return asyncio.run(coro)


def _bind(eng, fn):
    # 把未绑定方法绑定到 SimpleNamespace 伪引擎（避免实例化整个 ToolAgent）
    return fn.__get__(eng)


def test_produce_and_run_executes_once():
    seq = [_valid_json(), _valid_json()]
    calls, run_checks = [], []

    class _LLMResult:
        def __init__(self, content):
            self.content = content

    async def chat(messages, model=None):
        calls.append(messages)
        return _LLMResult(seq.pop(0))

    async def run_check(art, thread_id, user_message, model):
        run_checks.append(art.id)
        return {"reply": "done"}

    eng = SimpleNamespace()
    eng.router = SimpleNamespace(chat=chat)
    eng._active_model = lambda: "stub-model"
    eng._run_artifact_once = run_check
    eng._program_run_failed = lambda result, tid: result.get("error")
    eng.register_program = lambda a: a.id
    eng.produce_and_run = _bind(eng, ToolAgent.produce_and_run)

    out = _run(eng.produce_and_run(
        "做点什么", tools=None, model=None,
        run_thread_id="t1", run_user_message="m", register=False, max_retries=3))

    assert out["_produced"] is True
    assert out["_run_verified"] is True          # 至少一次真跑通过
    assert len(calls) == 1                        # 只编译一次
    assert len(run_checks) == 1                   # 真实副作用只发生一次
    assert out["attempts"] == 1


def test_produce_and_run_exhaustion_returns_error():
    async def chat(messages, model=None):
        return SimpleNamespace(content=_valid_json())

    async def run_check(art, thread_id, user_message, model):
        return {"reply": "", "error": "程序运行失败：始终不过"}

    eng = SimpleNamespace()
    eng.router = SimpleNamespace(chat=chat)
    eng._active_model = lambda: "stub-model"
    eng._run_artifact_once = run_check
    eng._program_run_failed = lambda result, tid: result.get("error")
    eng.register_program = lambda a: a.id
    eng.produce_and_run = _bind(eng, ToolAgent.produce_and_run)

    out = _run(eng.produce_and_run(
        "做点什么", run_thread_id="t", run_user_message="m", max_retries=2))

    assert out["_run_verified"] is False
    assert "运行失败" in out["last_run_error"]
    assert "error" in out["_run_result"]
    assert out["attempts"] >= 1


if __name__ == "__main__":
    import traceback
    funcs = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in funcs:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(funcs) - failed}/{len(funcs)} passed")
    sys.exit(1 if failed else 0)
