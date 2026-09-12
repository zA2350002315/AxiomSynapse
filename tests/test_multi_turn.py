"""多轮对话场景测试：覆盖上下文保持、工具链式调用、长对话、纠错、话题切换等。

用法：
    pytest tests/test_multi_turn.py -v              # 全部（调 LLM，较慢）
    pytest tests/test_multi_turn.py -v -k "context" # 只跑上下文相关
    pytest tests/test_multi_turn.py -v -k "long"    # 只跑长对话
"""
import json
import os
import time
import uuid as _uuid

import pytest
import httpx

BASE = os.environ.get("SA_TEST_BASE", "http://127.0.0.1:8765")
TIMEOUT = float(os.environ.get("SA_TEST_TIMEOUT", "240"))

pytestmark = [pytest.mark.e2e, pytest.mark.chat]


@pytest.fixture
def thread():
    """每个测试新建会话，结束后清理。"""
    sid = f"mt-{_uuid.uuid4().hex[:8]}"
    r = httpx.post(f"{BASE}/api/sessions", json={"id": sid, "title": "multi-turn"}, timeout=30)
    assert r.status_code == 200
    yield sid
    try:
        httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=10)
    except Exception:
        pass


def _send(thread_id: str, content: str, timeout: float = TIMEOUT) -> dict:
    """发一轮消息，返回回复 dict。"""
    r = httpx.post(f"{BASE}/api/chat", json={
        "thread_id": thread_id,
        "messages": [{"role": "user", "content": content}],
    }, timeout=timeout)
    assert r.status_code == 200, f"chat failed ({r.status_code}): {r.text[:300]}"
    d = r.json()
    return d.get("data", d)


def _reply(data: dict) -> str:
    return data.get("reply") or data.get("response") or ""


# ============================================================================
# 1. 上下文保持
# ============================================================================

class TestContextRetention:
    """多轮对话中模型应能记住之前提到的信息。"""

    def test_remember_name(self, thread):
        """第1轮说名字，第2轮问名字。"""
        _send(thread, "记住：我叫王小明，今年28岁，做前端开发。")
        r = _send(thread, "我叫什么？做什么工作？只回答名字和职业。")
        reply = _reply(r)
        assert "王小明" in reply or "小明" in reply, f"没记住名字: {reply}"
        assert "前端" in reply or "开发" in reply, f"没记住职业: {reply}"

    def test_remember_number(self, thread):
        """第1轮说数字，第2轮做计算。"""
        _send(thread, "我有3个苹果和5个橘子。")
        r = _send(thread, "我一共有多少个水果？只回答数字。")
        reply = _reply(r)
        assert "8" in reply, f"计算错误: {reply}"

    def test_remember_preferences(self, thread):
        """多轮后仍记得偏好。"""
        _send(thread, "我喜欢简洁的回答，不要废话。")
        _send(thread, "我喜欢用 Python。")
        r = _send(thread, "我之前说过我有什么偏好？只回答偏好内容。")
        reply = _reply(r)
        # 应该提到 Python 或简洁
        assert "python" in reply.lower() or "简洁" in reply, f"没记住偏好: {reply}"

    def test_cross_turn_reference(self, thread):
        """第3轮引用第1轮的内容。"""
        _send(thread, "我最喜欢的颜色是蓝色。")
        _send(thread, "今天天气不错。")
        r = _send(thread, "我之前说最喜欢什么颜色？只回答颜色。")
        reply = _reply(r)
        assert "蓝" in reply, f"跨轮遗忘: {reply}"


# ============================================================================
# 2. 工具链式调用
# ============================================================================

class TestToolChaining:
    """多轮中工具调用的连贯性。"""

    def test_write_then_read(self, thread):
        """写文件 → 读文件，验证内容一致。"""
        test_content = f"e2e测试内容_{int(time.time())}"
        r1 = _send(thread, f"用 write_file 工具把下面内容写到 /tmp/e2e_test.txt：{test_content}")
        assert r1 is not None
        r2 = _send(thread, "用 read_file 工具读取 /tmp/e2e_test.txt，告诉我文件内容是什么。")
        reply = _reply(r2)
        # 模型应该能读到刚写的内容
        assert test_content in reply or "e2e测试" in reply, f"读写不一致: {reply[:200]}"

    def test_search_then_summarize(self, thread):
        """搜索 → 总结，验证信息传递。"""
        r1 = _send(thread, "用 tavily_search 搜索'Python 3.14 新特性'，只告诉我搜索到了什么。")
        assert r1 is not None
        r2 = _send(thread, "基于刚才的搜索结果，用3个要点总结 Python 3.14 的新特性。")
        reply = _reply(r2)
        # 应该有总结内容（不强制具体内容，因为搜索结果可变）
        assert len(reply) > 20, f"总结为空: {reply}"

    def test_multi_step_file_ops(self, thread):
        """创建目录 → 写文件 → 列目录，验证多步工具链。"""
        _send(thread, "用 filesystem 工具在 /tmp 创建 e2e_multi 目录。")
        _send(thread, "在 /tmp/e2e_multi 里写一个 hello.txt，内容是 hello。")
        r = _send(thread, "列出 /tmp/e2e_multi 目录的内容。")
        reply = _reply(r)
        assert "hello.txt" in reply or "hello" in reply.lower(), f"多步操作失败: {reply[:200]}"


# ============================================================================
# 3. 长对话稳定性
# ============================================================================

class TestLongConversation:
    """长对话不崩溃、上下文不丢失。"""

    def test_10_turns_stable(self, thread):
        """连续10轮问答，每轮都应有回复。"""
        for i in range(10):
            r = _send(thread, f"第{i+1}轮：请回复'收到{i+1}'。")
            reply = _reply(r)
            assert reply, f"第{i+1}轮回复为空"
            # 不强制精确匹配（模型可能加语气词），只要非空即可

    def test_long_context_not_lost(self, thread):
        """第1轮埋信息，第10轮还能回忆。"""
        secret = f"秘密代码_{_uuid.uuid4().hex[:6]}"
        _send(thread, f"记住这个秘密代码：{secret}")
        # 中间插几轮无关对话
        for i in range(5):
            _send(thread, f"随便说点什么，第{i}轮。")
        # 第7轮问秘密
        r = _send(thread, f"我最开始说的秘密代码是什么？只回答代码。")
        reply = _reply(r)
        assert secret in reply or secret[-4:] in reply, f"长对话上下文丢失: {reply}"

    def test_cumulative_reasoning(self, thread):
        """多轮累加推理。"""
        _send(thread, "我有10块钱。")
        _send(thread, "我花了3块买水。")
        _send(thread, "我又赚了5块。")
        r = _send(thread, "我现在有多少钱？只回答数字。")
        reply = _reply(r)
        assert "12" in reply, f"累加推理错误: {reply}"


# ============================================================================
# 4. 纠错与修正
# ============================================================================

class TestCorrection:
    """用户纠正后模型应能修正。"""

    def test_correct_fact(self, thread):
        """模型说错后用户纠正，下一轮应采纳。"""
        _send(thread, "地球是方的对吗？")
        r = _send(thread, "不对，地球是圆的。记住这个事实。")
        r2 = _send(thread, "地球是什么形状的？只回答形状。")
        reply = _reply(r2)
        assert "圆" in reply or "球" in reply, f"纠错失败: {reply}"

    def test_correct_preference(self, thread):
        """改变偏好后应更新。"""
        _send(thread, "我喜欢喝茶。")
        _send(thread, "改一下，我其实喜欢喝咖啡。")
        r = _send(thread, "我喜欢喝什么？只回答饮品。")
        reply = _reply(r)
        assert "咖啡" in reply, f"偏好更新失败: {reply}"


# ============================================================================
# 5. 话题切换
# ============================================================================

class TestTopicSwitch:
    """话题切换后不应混淆上下文。"""

    def test_switch_topic_cleanly(self, thread):
        """从技术话题切到生活话题。"""
        _send(thread, "Python 的 GIL 是什么？")
        r = _send(thread, "别聊技术了，推荐一部好看的电影。")
        reply = _reply(r)
        # 应该推荐电影，不应该还在讲 GIL
        assert "GIL" not in reply or "电影" in reply or "影" in reply, f"话题没切换: {reply[:100]}"

    def test_return_to_topic(self, thread):
        """切走后切回来还能继续。"""
        _send(thread, "我在学 React。")
        _send(thread, "今天吃什么好？")
        r = _send(thread, "回到之前的话题，我在学什么？只回答技术栈。")
        reply = _reply(r)
        assert "react" in reply.lower() or "react" in reply, f"话题回退失败: {reply}"


# ============================================================================
# 6. 复杂任务多步
# ============================================================================

class TestComplexTask:
    """需要多轮多工具的复杂任务。"""

    def test_research_then_write(self, thread):
        """搜索研究 → 写报告，多轮完成。"""
        _send(thread, "搜索'2024年AI大模型发展趋势'，整理3个关键点。")
        r = _send(thread, "基于上面的要点，写一段50字的总结。")
        reply = _reply(r)
        assert len(reply) > 20, f"总结太短: {reply}"

    def test_iterative_refinement(self, thread):
        """迭代优化输出。"""
        r1 = _send(thread, "写一句关于春天的话。")
        first = _reply(r1)
        assert first
        r2 = _send(thread, "把上面那句话改得更有诗意。")
        second = _reply(r2)
        assert second, "第二轮为空"
        # 第二轮应该和第一轮不同（优化过）
        assert second != first, "迭代没有变化"


# ============================================================================
# 7. 边界场景
# ============================================================================

class TestEdgeCases:
    """多轮中的边界情况。"""

    def test_empty_followup(self, thread):
        """第一轮正常，第二轮空消息应报错不崩溃。"""
        _send(thread, "你好。")
        r = httpx.post(f"{BASE}/api/chat", json={
            "thread_id": thread,
            "messages": [{"role": "user", "content": ""}],
        }, timeout=30)
        # 空消息可能 400 或 200（取决于后端处理），不应 500
        assert r.status_code in (200, 400), f"空消息返回 {r.status_code}"

    def test_very_long_message(self, thread):
        """超长消息不崩溃。"""
        long_text = "测试" * 5000  # ~10000 字
        r = httpx.post(f"{BASE}/api/chat", json={
            "thread_id": thread,
            "messages": [{"role": "user", "content": f"总结下面内容：{long_text}"}],
        }, timeout=180)
        assert r.status_code in (200, 400, 413), f"长消息返回 {r.status_code}"

    def test_rapid_fire(self, thread):
        """快速连续发消息不崩溃。"""
        replies = []
        for i in range(3):
            r = _send(thread, f"快速消息{i}", timeout=60)
            replies.append(_reply(r))
        assert all(r is not None for r in replies)


# ============================================================================
# 入口
# ============================================================================

if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-v", "--tb=short"]))
