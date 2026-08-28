"""本机双实例真实联调（不调用图片生成）。

- 测试 1：registry id 路径 → A(8765) 经 a2a_registry 解析 B(8766) → SendMessage → B 跑真实 LLM
- 测试 2：完整 URL 路径 → 同上，但 agent_ref 直接给卡片 URL
- 测试 3：A(8765) 端真实 LLM 经 a2a_delegate 工具委派 B(8766)，两端都跑真实 LLM

ZZZ 标记用于区分「B 真实执行」与「A 自己回答」。
"""
from __future__ import annotations
import json
import sys
import uuid
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
# 复用运行中的 A(8765) 进程所用的 registry 文件
from app.a2a_client import delegate_to_agent

A_BASE = "http://127.0.0.1:8765"
# 注册 id 随 SA_HOST 变化：0.0.0.0 绑定下 self 注册为 0.0.0.0:876X（卡片 url 仍回落 127.0.0.1）
B_ID = "0.0.0.0:8766"
B_CARD = "http://127.0.0.1:8766/.well-known/agent-card.json"

results = []


def mark(name, ok, detail):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


# ---- 测试 1：registry id 路径 ----
try:
    r1 = delegate_to_agent(B_ID, "请用一句话回答：中国的首都是哪座城市？", timeout=120)
    mark("T1 registry-id 委派 B(真实LLM)", "北京" in r1, repr(r1[:80]))
except Exception as e:
    mark("T1 registry-id 委派 B(真实LLM)", False, f"异常: {e}")

# ---- 测试 2：完整 URL 路径 ----
try:
    r2 = delegate_to_agent(B_CARD, "请用一句话回答：世界上最高的山峰是哪座？", timeout=120)
    mark("T2 完整URL 委派 B(真实LLM)", "珠穆朗玛" in r2 or "珠峰" in r2 or " Everest" in r2, repr(r2[:80]))
except Exception as e:
    mark("T2 完整URL 委派 B(真实LLM)", False, f"异常: {e}")

# ---- 测试 3：A 端真实 LLM 经 a2a_delegate 工具委派 B ----
# a2a_delegate 在 FORCE_APPROVE 名单中，会被 HITL 闸挂起（pending），需审批放行后真正执行。
# 这里自动走完「挂起 → 审批 → 执行」全链路，既验证委派也验证强制审批设计。
prompt = (
    "请使用 a2a_delegate 工具：agent_ref 填 '0.0.0.0:8766'，"
    "task 填 '回复开头必须带 ZZZ 三个字母，然后一句话回答：中国的首都是哪里'。"
    "不要自己直接回答，必须走 a2a_delegate 工具。"
)
try:
    payload = json.dumps({
        "messages": [{"role": "user", "content": prompt}],
        "thread_id": "a2a-e2e-" + uuid.uuid4().hex[:10],
        "model": "deepseek-v4-flash",
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{A_BASE}/api/chat", data=payload, method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        chat = json.loads(resp.read().decode("utf-8"))

    # 若被强制审批挂起（pending），自动放行以完成真实委派
    if chat.get("pending") and chat.get("task") == "tool_approval":
        tc = chat.get("tool_call") or {}
        print(f"  · 检测到 HITL 挂起：{tc.get('action')} → 自动审批放行")
        r2 = urllib.request.Request(
            f"{A_BASE}/api/resume",
            data=json.dumps({"thread_id": chat.get("thread_id"), "decision": "approve"}).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(r2, timeout=300) as resp2:
            chat = json.loads(resp2.read().decode("utf-8"))

    reply = chat.get("reply", "") or ""
    tools = chat.get("tools_used", [])
    # ZZZ 出现在回复里 ⇒ 文本确实流经 B 的真实执行（1.0 SendMessage → 根路径 /）
    ok = ("ZZZ" in reply) and ("北京" in reply) and ("a2a_delegate" in tools)
    mark("T3 A端LLM→a2a_delegate→B(真实LLM,含HITL审批)", ok,
         f"tools_used={tools} reply={reply[:120]!r}")
except Exception as e:
    mark("T3 A端LLM→a2a_delegate→B(真实LLM,含HITL审批)", False, f"异常: {e}")

print("\n=== 汇总 ===")
passed = sum(1 for _, ok, _ in results if ok)
print(f"{passed}/{len(results)} PASS")
sys.exit(0 if passed == len(results) else 1)
