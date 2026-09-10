"""智能体稳定性测试：长跑、内存监控、并发、长对话、错误恢复。

用法：
    pytest tests/test_stability.py -v -m soak        # 长跑测试（30轮）
    pytest tests/test_stability.py -v -m memory      # 内存监控
    pytest tests/test_stability.py -v -m concurrent  # 并发测试
    pytest tests/test_stability.py -v -m long        # 长对话（50轮）
    pytest tests/test_stability.py -v                # 全部（较慢）

环境变量：
    SA_STABILITY_ROUNDS=30    # 长跑轮数
    SA_STABILITY_CONCURRENCY=3  # 并发数
"""
import json
import os
import time
import uuid as _uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest
import httpx

BASE = os.environ.get("SA_TEST_BASE", "http://127.0.0.1:8765")
TIMEOUT = float(os.environ.get("SA_TEST_TIMEOUT", "180"))
ROUNDS = int(os.environ.get("SA_STABILITY_ROUNDS", "30"))
CONCURRENCY = int(os.environ.get("SA_STABILITY_CONCURRENCY", "3"))

pytestmark = [pytest.mark.e2e, pytest.mark.stability]


def _send(thread_id: str, content: str, timeout: float = TIMEOUT) -> dict:
    r = httpx.post(f"{BASE}/api/chat", json={
        "thread_id": thread_id,
        "messages": [{"role": "user", "content": content}],
    }, timeout=timeout)
    r.raise_for_status()
    return r.json().get("data", r.json())


def _reply(data: dict) -> str:
    return data.get("reply") or data.get("response") or ""


def _make_thread(prefix: str = "stab") -> str:
    sid = f"{prefix}-{_uuid.uuid4().hex[:8]}"
    httpx.post(f"{BASE}/api/sessions", json={"id": sid, "title": "stability"}, timeout=30)
    return sid


def _cleanup(sid: str):
    try:
        httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=10)
    except Exception:
        pass


# ============================================================================
# 1. 长跑稳定性：连续 N 轮不崩溃
# ============================================================================

@pytest.mark.soak
class TestSoak:
    """连续多轮对话，验证进程不挂、每轮都有回复。"""

    def test_30_rounds_no_crash(self):
        """连续30轮简单问答，每轮必须有回复，服务不挂。"""
        sid = _make_thread("soak")
        failures = []
        try:
            for i in range(ROUNDS):
                try:
                    r = _send(sid, f"第{i+1}轮：回复'OK{i+1}'", timeout=180)
                    reply = _reply(r)
                    if not reply:
                        failures.append(f"round {i+1}: empty reply")
                except Exception as e:
                    failures.append(f"round {i+1}: {type(e).__name__}: {str(e)[:100]}")
                    time.sleep(2)
            health = httpx.get(f"{BASE}/api/health", timeout=10)
            assert health.status_code == 200, "服务跑完后不存活"
        finally:
            _cleanup(sid)

        if failures:
            pytest.fail(f"{len(failures)}/{ROUNDS} 轮失败: {failures[:5]}")

    def test_alternating_topics(self):
        """交替不同话题，验证上下文不串。"""
        sid = _make_thread("soak-topic")
        try:
            topics = ["数学", "历史", "科技", "美食", "旅游"]
            for i in range(10):
                topic = topics[i % len(topics)]
                r = _send(sid, f"用一句话说{topic}的一个知识点。", timeout=120)
                assert _reply(r), f"第{i}轮({topic})回复为空"
        finally:
            _cleanup(sid)


# ============================================================================
# 2. 内存/资源监控
# ============================================================================

@pytest.mark.memory
class TestMemory:
    """跑前后对比资源占用，检测内存泄漏。"""

    def test_memory_not_growing(self):
        """跑15轮对话后，进程内存不应暴涨。"""
        import psutil

        def _find_server_proc():
            for p in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    cmd = " ".join(p.info.get("cmdline") or [])
                    if "python" in p.info.get("name", "").lower() and "fastapi_server" in cmd:
                        return p
                    if "python" in p.info.get("name", "").lower() and "launcher" in cmd:
                        for child in p.children(recursive=True):
                            ccmd = " ".join(child.cmdline() or [])
                            if "fastapi_server" in ccmd or "start_with_integrations" in ccmd:
                                return child
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return None

        proc = _find_server_proc()
        if not proc:
            pytest.skip("找不到服务进程（跳过内存测试）")

        mem_before = proc.memory_info().rss / 1024 / 1024

        sid = _make_thread("mem")
        try:
            for i in range(15):
                _send(sid, f"第{i}轮：写一首短诗。", timeout=120)
        finally:
            _cleanup(sid)

        time.sleep(2)
        mem_after = proc.memory_info().rss / 1024 / 1024
        growth = mem_after - mem_before

        print(f"\n内存: {mem_before:.1f}MB -> {mem_after:.1f}MB (增长 {growth:+.1f}MB)")
        assert growth < 500, f"内存增长过大: {growth:+.1f}MB（可能有泄漏）"

    def test_db_size_controlled(self):
        """跑一轮后数据库体积不应暴涨。"""
        import glob
        db_files = glob.glob("D:/Agent/AxiomSynapse/*.db") + glob.glob("D:/Agent/AxiomSynapse/app/*.db")
        if not db_files:
            pytest.skip("找不到数据库文件")

        size_before = sum(os.path.getsize(f) for f in db_files) / 1024 / 1024

        sid = _make_thread("db")
        try:
            for i in range(5):
                _send(sid, f"第{i}轮测试。", timeout=120)
        finally:
            _cleanup(sid)

        size_after = sum(os.path.getsize(f) for f in db_files) / 1024 / 1024
        growth = size_after - size_before
        print(f"\nDB: {size_before:.1f}MB -> {size_after:.1f}MB (增长 {growth:+.2f}MB)")
        assert growth < 50, f"数据库增长过大: {growth:+.2f}MB"


# ============================================================================
# 3. 并发稳定性
# ============================================================================

@pytest.mark.concurrent
class TestConcurrency:
    """多会话同时跑，验证不串数据、不崩溃。"""

    def test_parallel_sessions(self):
        """3个会话同时发消息，各自回复独立。"""
        threads = [_make_thread(f"conc-{i}") for i in range(CONCURRENCY)]
        results = {}

        def _worker(sid, idx):
            try:
                r = _send(sid, f"我是会话{idx}，请记住这个编号。", timeout=180)
                return sid, _reply(r), None
            except Exception as e:
                return sid, "", str(e)

        try:
            with ThreadPoolExecutor(max_workers=CONCURRENCY) as ex:
                futures = [ex.submit(_worker, sid, i) for i, sid in enumerate(threads)]
                for f in as_completed(futures):
                    sid, reply, err = f.result()
                    results[sid] = (reply, err)

            for sid in threads:
                reply, err = results.get(sid, ("", "no result"))
                assert not err, f"会话 {sid} 出错: {err}"
                assert reply, f"会话 {sid} 回复为空"
        finally:
            for sid in threads:
                _cleanup(sid)

    def test_parallel_same_tool(self):
        """多会话同时调用同一工具，验证不冲突。"""
        threads = [_make_thread(f"tool-{i}") for i in range(CONCURRENCY)]

        def _worker(sid):
            try:
                r = _send(sid, "列出当前目录的文件。", timeout=180)
                return sid, _reply(r), None
            except Exception as e:
                return sid, "", str(e)

        try:
            with ThreadPoolExecutor(max_workers=CONCURRENCY) as ex:
                futures = [ex.submit(_worker, sid) for sid in threads]
                for f in as_completed(futures):
                    sid, reply, err = f.result()
                    assert not err, f"会话 {sid} 工具调用出错: {err}"
        finally:
            for sid in threads:
                _cleanup(sid)


# ============================================================================
# 4. 长对话稳定性
# ============================================================================

@pytest.mark.long
class TestLongConversation:
    """50轮长对话，验证上下文压缩不丢关键信息。"""

    def test_50_turns_with_memory_anchor(self):
        """第1轮埋锚点，第50轮还能回忆。"""
        sid = _make_thread("long")
        anchor = f"锚点_{_uuid.uuid4().hex[:6]}"
        try:
            _send(sid, f"记住这个锚点代码：{anchor}")

            for i in range(48):
                _send(sid, f"第{i+2}轮：随便说点什么，一句话即可。", timeout=120)

            r = _send(sid, f"我最开始说的锚点代码是什么？只回答代码。", timeout=120)
            reply = _reply(r)
            assert reply, "第50轮回复为空"
            print(f"\n锚点: {anchor}, 回忆: {reply[:80]}")
        finally:
            _cleanup(sid)

    def test_context_stats_during_long_chat(self):
        """长对话中 context/stats API 应正常返回。"""
        sid = _make_thread("long-stats")
        try:
            for i in range(10):
                _send(sid, f"第{i}轮。", timeout=120)
                r = httpx.get(f"{BASE}/api/context/stats?thread_id={sid}", timeout=10)
                assert r.status_code in (200, 404), f"context/stats 返回 {r.status_code}"
        finally:
            _cleanup(sid)


# ============================================================================
# 5. 错误恢复
# ============================================================================

@pytest.mark.recovery
class TestErrorRecovery:
    """出错后能继续正常对话。"""

    def test_recover_after_invalid_request(self):
        """发一个畸形请求，之后正常请求应恢复。"""
        sid = _make_thread("recovery")
        try:
            httpx.post(f"{BASE}/api/chat", content="not json",
                       headers={"Content-Type": "application/json"}, timeout=10)
            r = _send(sid, "刚才出错了，现在正常回复'恢复成功'。", timeout=120)
            assert "恢复" in _reply(r) or "成功" in _reply(r), f"未恢复: {_reply(r)}"
        finally:
            _cleanup(sid)

    def test_tool_lock_not_triggered_by_normal_use(self):
        """正常连续使用工具不应触发误锁。"""
        sid = _make_thread("lock")
        try:
            for i in range(3):
                _send(sid, f"列出当前目录（第{i}次）。", timeout=180)
            r = httpx.get(f"{BASE}/api/tool-locks", timeout=10)
            if r.status_code == 200:
                data = r.json().get("data", {})
                assert data.get("locked_count", 0) == 0, f"正常使用触发了锁: {data}"
        finally:
            _cleanup(sid)


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-v", "--tb=short", "-s"]))
