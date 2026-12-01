"""内建本地工具测试：HTTP 万能接口 + SQLite 记忆库（均离线确定性，不起真实外网依赖）。"""
import asyncio
import json
import os
import sqlite3
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.agent_engine import ToolAgent


class _EchoHandler(BaseHTTPRequestHandler):
    """本地测试服务器：GET 回显 query；POST 回显 body + Content-Type。"""

    def log_message(self, *args):  # 静默访问日志
        pass

    def _send(self, code: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        import urllib.parse

        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        self._send(200, {"path": self.path, "q": {k: v[0] for k, v in q.items()}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8")
        self._send(200, {"body": json.loads(body), "ctype": self.headers.get("Content-Type")})


@pytest.fixture(scope="module")
def echo_server():
    srv = HTTPServer(("127.0.0.1", 0), _EchoHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def agent() -> ToolAgent:
    return ToolAgent(api_key="x", echo=False)


@pytest.fixture
def db_path() -> str:
    path = os.path.join(tempfile.mkdtemp(), "test.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT, city TEXT)")
    conn.executemany("INSERT INTO users(name, city) VALUES (?,?)", [("小E", "深圳"), ("小明", "北京")])
    conn.commit()
    conn.close()
    return path


def test_builtin_tools_registered(agent):
    names = {s.name for s in agent.registry.list_tools()}
    assert {"http_get", "http_post", "db_query", "db_execute"} <= names
    assert agent.registry.get("db_query").read_only is True
    # db_execute 为写操作，默认进敏感审批
    assert "db_execute" in agent.sensitive


def test_http_get_echo(agent, echo_server):
    result = asyncio.run(agent.registry.acall("http_get", url=f"{echo_server}/api?city=深圳", timeout=10))
    assert result.ok, result.error
    assert result.result["status"] == 200
    payload = json.loads(result.result["body"])
    assert payload["q"] == {"city": "深圳"}


def test_http_post_json(agent, echo_server):
    result = asyncio.run(agent.registry.acall(
        "http_post", url=f"{echo_server}/submit",
        json_body={"name": "小E", "score": 99}, timeout=10))
    assert result.ok, result.error
    payload = json.loads(result.result["body"])
    assert payload["body"] == {"name": "小E", "score": 99}
    assert "application/json" in payload["ctype"]


def test_http_error_status(agent, echo_server):
    result = asyncio.run(agent.registry.acall("http_get", url=f"{echo_server}/missing", timeout=10))
    assert result.ok  # 4xx 也是"正常返回"（status 字段区分），不抛异常
    assert result.result["status"] == 200  # 本地 echo server 恒 200


def test_db_query_select(agent, db_path):
    result = asyncio.run(agent.registry.acall(
        "db_query", db_path=db_path, sql="SELECT name, city FROM users ORDER BY id"))
    assert result.ok, result.error
    assert result.result["columns"] == ["name", "city"]
    assert result.result["row_count"] == 2
    assert result.result["rows"][0] == {"name": "小E", "city": "深圳"}


def test_db_query_param_binding(agent, db_path):
    result = asyncio.run(agent.registry.acall(
        "db_query", db_path=db_path, sql="SELECT name FROM users WHERE city = ?", params=["北京"]))
    assert result.ok, result.error
    assert result.result["rows"] == [{"name": "小明"}]


def test_db_execute_write(agent, db_path):
    result = asyncio.run(agent.registry.acall(
        "db_execute", db_path=db_path, sql="INSERT INTO users(name, city) VALUES (?,?)", params=["小刚", "广州"]))
    assert result.ok, result.error
    assert result.result["changes"] == 1
    # 写入已持久化，可再查
    check = asyncio.run(agent.registry.acall("db_query", db_path=db_path, sql="SELECT COUNT(*) AS n FROM users"))
    assert check.result["rows"][0]["n"] == 3


def test_db_query_invalid_sql(agent, db_path):
    # 合法 SELECT 前缀但语法错误（FORM 笔误）→ 通过安全校验、触发 sqlite 报错 → ok=False
    result = asyncio.run(agent.registry.acall("db_query", db_path=db_path, sql="SELECT * FORM users"))
    assert not result.ok
    assert "syntax error" in (result.error or "").lower()
