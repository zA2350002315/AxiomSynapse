"""内建本机命令执行工具（shell）测试：执行 / 退出码 / 超时杀树 / 输出截断 / 注册 + 敏感名单。

离线；实际调用系统 shell（Windows PowerShell）。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import DEFAULT_SENSITIVE  # noqa: E402
from app.tools_builtin import powershell  # noqa: E402

# 本机命令执行工具基于 Windows PowerShell，仅 Windows 平台可测；
# CI 跑在 Ubuntu runner 上无 powershell，跳过避免误红。
_win = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only: requires PowerShell")


class TestShellTool:
    @_win
    def test_shell_uses_configured_working_directory(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
        assert str(tmp_path).lower() in powershell("(Get-Location).Path").lower()

    @_win
    def test_echo(self):
        out = powershell("Write-Output hello-from-shell")
        assert "hello-from-shell" in out
        assert "exit=" not in out  # 成功无 exit 前缀

    @_win
    def test_nonzero_exit_code(self):
        out = powershell("exit 7")
        assert "[exit=7]" in out

    @_win
    def test_timeout_kills_tree(self):
        """超时杀树：TimeoutError（错误契约——raise 带退出语义，进程树已清理）。"""
        with pytest.raises(TimeoutError, match="已被终止"):
            powershell("Start-Sleep -Seconds 5", timeout=1)

    @_win
    def test_empty_output(self):
        out = powershell("$null")
        assert "(无输出)" in out

    def test_registered_and_sensitive(self):
        assert "powershell" in DEFAULT_SENSITIVE
        # 主 Agent 注册：构造 registry 调 register_builtin_tools，断言已注册（注册面收敛到 tools_builtin）
        from synapse_agent.tools import ToolRegistry
        from app.tools_builtin import register_builtin_tools
        reg = ToolRegistry(name="selftest")
        reg = register_builtin_tools(reg)
        assert "powershell" in reg
