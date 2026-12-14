"""工作目录 + 自研沙箱（app/sandbox.py + code_exec）测试。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.infra import sandbox# noqa: E402
from app.tools_builtin import code_exec  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_workdir_env(monkeypatch, tmp_path):
    """隔离 SA_WORKDIR：测试应自洽，不读用户配置。

    2026-08-28 修复：项目 .env 含用户设置面板写入的 SA_WORKDIR（如 E:\\新建文件夹），
    任何导入 app.server 的测试（test_browse）会加载 .env 并注入 os.environ，
    污染后续 test_workdir 使其断言 workspace 失败。此处强制指向 tmp 目录。
    """
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path / "workspace"))
    yield


def _run(code, wd, timeout=10):
    return sandbox.run_code(code, workdir=wd, timeout=timeout)


def _blocked(code, wd, **kw):
    """扫描拒绝 → SandboxError。"""
    with pytest.raises(sandbox.SandboxError, match=kw.get("match", "")):
        _run(code, wd)


class TestSandboxWorkdir:
    def test_writes_persist_in_workdir(self, tmp_path):
        wd = tmp_path / "ws"
        r = _run('open("a.txt","w").write("hello")', wd)
        assert r.exit_code == 0
        assert (wd / "a.txt").read_text(encoding="utf-8") == "hello"

    def test_second_call_reads_back(self, tmp_path):
        wd = tmp_path / "ws"
        _run('open("n.txt","w").write("42")', wd)
        r = _run('print(open("n.txt").read())', wd)
        assert r.exit_code == 0 and "42" in r.output

    def test_pathlib_write_text_ok(self, tmp_path):
        wd = tmp_path / "ws"
        r = _run('from pathlib import Path\nPath("sub").mkdir()\nPath("sub/d.txt").write_text("x")', wd)
        assert r.exit_code == 0
        assert (wd / "sub" / "d.txt").read_text(encoding="utf-8") == "x"

    def test_absolute_path_write_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked(f'open(r"{tmp_path}/evil.txt","w").write("x")', wd, match="绝对路径")

    def test_parent_escape_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked('open("../evil.txt","w").write("x")', wd, match="\\.\\.")

    def test_variable_path_write_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked('name="a.txt"\nopen(name,"w").write("x")', wd, match="变量")

    def test_dangerous_import_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked("import subprocess\nprint(1)", wd, match="subprocess")

    def test_os_system_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked("import os\nos.system('calc')", wd, match="system")

    def test_while_true_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked("while True:\n    pass", wd, match="死循环")

    def test_network_import_blocked(self, tmp_path):
        wd = tmp_path / "ws"
        _blocked("import socket\nprint(1)", wd, match="socket")

    def test_os_getcwd_ok_and_workdir_env(self, tmp_path):
        wd = tmp_path / "ws"
        r = _run("import os\nprint(os.getcwd())\nprint(os.environ.get('WORKDIR'))", wd)
        assert r.exit_code == 0
        assert str(wd) in r.output

    def test_no_api_keys_in_env(self, tmp_path):
        wd = tmp_path / "ws"
        import os
        os.environ["DEEPSEEK_API_KEY"] = "sk-secret-xyz"
        r = _run("import os\nprint(os.environ.get('DEEPSEEK_API_KEY'))", wd)
        assert "sk-secret-xyz" not in r.output

    def test_timeout_kills(self, tmp_path):
        wd = tmp_path / "ws"
        r = _run("import time\nwhile 1:\n    time.sleep(0.05)", wd, timeout=2)
        assert r.is_timeout


class TestCodeExecTool:
    def test_code_exec_uses_sandbox(self, tmp_path):
        # code_exec 默认工作目录为项目/workspace（不传 SA_WORKDIR 时）
        r = code_exec("print(1 + 1)", timeout=10)
        assert "exit=0" in r and "2" in r

    def test_code_exec_blocks_escape(self):
        r = code_exec('open("../x.txt","w").write("x")', timeout=10)
        assert "sandbox_denied" in r  # 错误契约：路径逃逸 → sandbox_denied 结构化返回

    def test_default_workdir_created(self):
        wd = sandbox._workdir()
        assert wd.is_dir()
        assert wd.name == "workspace"


class TestDeleteFile:
    """delete_file 工具：唯一的文件删除通道（code_exec 禁删、filesystem MCP 官方无删除工具）。

    支持绝对/相对工作目录路径、文件/目录（recursive）、审批兜底。
    """

    def test_delete_existing_file(self, tmp_path):
        from app.tools_builtin import delete_file
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        r = delete_file(str(f))
        assert "已删除" in r and not f.exists()

    def test_delete_missing_returns_hint(self, tmp_path):
        from app.tools_builtin import delete_file
        r = delete_file(str(tmp_path / "no-such.txt"))
        assert "不存在" in r

    def test_relative_path_resolves_to_workdir(self, tmp_path, monkeypatch):
        from app.tools_builtin import delete_file
        from app.infra import sandbox
        wd = tmp_path / "ws"
        wd.mkdir()
        monkeypatch.setattr(sandbox, "_workdir", lambda: wd)
        (wd / "r.txt").write_text("x", encoding="utf-8")
        r = delete_file("r.txt")
        assert "已删除" in r and not (wd / "r.txt").exists()

    def test_dir_without_recursive_prompts(self, tmp_path):
        from app.tools_builtin import delete_file
        d = tmp_path / "adir"
        d.mkdir()
        (d / "inner.txt").write_text("x", encoding="utf-8")
        r = delete_file(str(d))
        assert "recursive" in r and d.is_dir()

    def test_dir_recursive_deletes(self, tmp_path):
        from app.tools_builtin import delete_file
        d = tmp_path / "adir"
        (d / "sub").mkdir(parents=True)
        (d / "f1.txt").write_text("x", encoding="utf-8")
        (d / "sub" / "f2.txt").write_text("y", encoding="utf-8")
        r = delete_file(str(d), recursive=True)
        assert "已删除目录" in r and not d.exists()

    def test_registered_and_sensitive(self):
        from app.agent_engine import ToolAgent, DEFAULT_SENSITIVE
        from synapse_agent.llm import BaseLLMAdapter, LLMResult

        class _Mock(BaseLLMAdapter):
            async def chat(self, *a, **k):
                return LLMResult(content="ok", model="mock")

        agent = ToolAgent(model="deepseek-v4-flash", llm_adapter=_Mock(),
                          sensitive_tools=set(), enable_planning=False, echo=False)
        names = {s["name"] for s in agent.tool_specs()}
        assert "delete_file" in names
        assert "delete_file" in DEFAULT_SENSITIVE

