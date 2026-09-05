"""Stage 1 生产者单测：用 async stub LLM 零 token 验证「prompt→解析→校验→重编译」全链路。

不接真模型——llm 回调可注入，单测用闭包 stub 即可覆盖：
1. 一次成功：合法 JSON → ProgramArtifact（compiled_by 兜底成 llm）
2. 失败重编译回路：首次非法（边引用不存在节点）→ 反馈错误后二次成功
3. 重试耗尽：持续非法 → 抛 ProduceError（带 errors）
4. 未配置 llm → 直接 ProduceError
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))

from app.program.producer import ProgramProducer, ProduceError
from app.program.schema import ProgramArtifact


def _valid_artifact(overrides=None):
    base = {
        "id": "demo-prod", "version": 1,
        "task": {"description": "d", "intent": "i"},
        "budget": {"max_tokens": 0, "max_steps": 0, "deadline_s": 0},
        "nodes": [
            {"id": "plan", "kind": "llm", "tier": "strong", "prompt": "计划"},
            {"id": "do", "kind": "tool", "tool": "filesystem_write", "args": {"x": 1}},
            {"id": "check", "kind": "verify", "condition": "ok"},
            {"id": "approve", "kind": "hitl"},
        ],
        "edges": [["plan", "do"], ["do", "check"], ["check", "approve"]],
        "acceptance": {"tests": [], "pass_n": 1},
        "provenance": {"compiled_by": "manual", "source_task": ""},
        "match": {"keywords": ["x"], "regex": None, "priority": 0},
    }
    if overrides:
        base.update(overrides)
    return json.dumps(base, ensure_ascii=False)


def _run(coro):
    return asyncio.run(coro)


def test_produce_happy_path():
    calls = []

    async def stub(messages, model=None):
        calls.append(messages)
        return _valid_artifact()

    art = _run(ProgramProducer(llm=stub, max_retries=2).produce("做点什么"))
    assert isinstance(art, ProgramArtifact)
    assert art.id == "demo-prod"
    assert art.provenance.compiled_by == "llm"   # 模型写 manual 被兜底成 llm
    assert art.provenance.source_task == "做点什么"
    assert len(calls) == 1           # 一次成功，不重编译


def test_produce_recompile_loop():
    # 首次返回非法工件（边引用不存在的节点）→ 二次返回合法
    seq = [
        _valid_artifact({"edges": [["plan", "ghost"]]}),  # 非法
        _valid_artifact(),                                 # 合法
    ]
    calls = []

    async def stub(messages, model=None):
        calls.append(messages)
        return seq.pop(0)

    art = _run(ProgramProducer(llm=stub, max_retries=3).produce("做点什么"))
    assert art.id == "demo-prod"
    assert len(calls) == 2                      # 重编译一次
    # 第二次调用必须带着首次的错误反馈（失败重编译回路的核心）
    last_user = calls[1][-1]["content"]
    assert "ghost" in last_user and "不合法" in last_user


def test_produce_exhaustion_raises():
    # 持续返回非法（空节点）
    async def stub(messages, model=None):
        return _valid_artifact({"nodes": []})

    try:
        _run(ProgramProducer(llm=stub, max_retries=2).produce("做点什么"))
        assert False, "应抛 ProduceError"
    except ProduceError as exc:
        assert exc.errors                       # 带错误清单
        assert any("节点" in e for e in exc.errors)


def test_produce_no_llm_raises():
    try:
        _run(ProgramProducer(max_retries=1).produce("x"))
        assert False, "未配置 llm 应抛 ProduceError"
    except ProduceError:
        pass


def test_produce_run_check_failure_then_success():
    # 两次都静态合法，但首次真跑失败 → 把运行错误反馈回模型重出 → 二次通过
    seq = [_valid_artifact(), _valid_artifact()]
    checks = []

    async def run_check(art):
        checks.append(art.id)
        return "程序运行失败：verify 节点未通过" if len(checks) == 1 else None

    calls = []

    async def stub(messages, model=None):
        calls.append(messages)
        return seq.pop(0)

    art = _run(ProgramProducer(llm=stub, max_retries=3)
               .produce("做点什么", run_check=run_check))
    assert art.id == "demo-prod"
    assert len(calls) == 2          # 编译两次（第二次因运行失败触发重编译）
    assert len(checks) == 2         # 每次静态合法后都真实跑一次
    # 第二次编译请求必须带着运行错误反馈（重编译回路接真 run 的核心）
    last_user = calls[1][-1]["content"]
    assert "verify 节点未通过" in last_user and "运行失败" in last_user


def test_produce_run_check_exhaustion():
    # 运行期始终失败 → 重试耗尽抛 ProduceError，错误清单含运行错误
    async def run_check(art):
        return "程序运行失败：始终不过"

    async def stub(messages, model=None):
        return _valid_artifact()

    try:
        _run(ProgramProducer(llm=stub, max_retries=2)
             .produce("做点什么", run_check=run_check))
        assert False, "应抛 ProduceError"
    except ProduceError as exc:
        assert exc.errors
        assert any("运行失败" in e for e in exc.errors)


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
