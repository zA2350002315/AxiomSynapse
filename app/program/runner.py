"""工件执行器 + 登记处（编译范式运行期）。

执行器：把工件（ProgramArtifact）直接喂给现有引擎——
  materialize(agent) -> build_graph(agent, spec=artifact.to_graph_spec())
  execute(agent, ...) -> agent.run(...)
interrupt/resume、命令熔断、写承诺门、预算机制**全部继承**，零 handler 改动。

验收门（防毒回路的全部所在）：程序能否登记，只看它过不过确定性测试
（acceptance.tests 跑 pass^N）。信号源是测试通过与否，不是模型自述——和
你们砍掉的 distill.py（回流模型自述 = 毒回路）正好相反。

登记处：synapse_artifacts.db 记录每个程序的状态（candidate/active/deprecated）
+ 运行统计。程序从「提示词包」升级成「带守卫的执行形状」，可组合、可被调用。
"""

from __future__ import annotations

import asyncio
import os
import shlex
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.program.schema import NodeSpec, ProgramArtifact, load_artifact
from app.sandbox import SandboxError, run_command, run_file

logger = __import__("logging").getLogger("synapse.program")

from app.storage import db_path as _db_path

_ARTIFACT_DB = str(_db_path("artifacts"))
_REPO_ROOT = Path(__file__).resolve().parents[2]


class ProgramRunner:
    def __init__(self, artifact: Optional[ProgramArtifact] = None) -> None:
        self.artifact = artifact

    # ---------- 加载 / 校验 ----------

    @classmethod
    def load(cls, path: str | Path) -> "ProgramRunner":
        return cls(load_artifact(path))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ProgramRunner":
        return cls(ProgramArtifact.model_validate(data))

    def validate(self) -> List[str]:
        if self.artifact is None:
            return ["no artifact loaded"]
        errs = self.artifact.validate_topology()
        if not self.artifact.nodes:
            errs.append("artifact has no nodes")
        return errs

    # ---------- 物化 / 执行（复用现有引擎）----------

    def materialize(self, agent) -> None:
        """把工件翻译成引擎拓扑并重建图。不改任何 handler。

        2026-09-11 并发修复：拓扑经 ``spec=`` 参数显式传入，不再改写
        ``agent.graph_spec`` 全局——否则并发会话的默认 loop 会读到程序拓扑。
        """
        if self.artifact is None:
            raise RuntimeError("no artifact loaded")
        from app.graph_runtime import build_graph
        build_graph(agent, spec=self.artifact.to_graph_spec())

    async def execute(self, agent, thread_id: str, user_message: str,
                      *, model: Optional[str] = None,
                      materialize: bool = True) -> Dict[str, Any]:
        if materialize:
            self.materialize(agent)
        # 把 program_id 标进 thread meta，供账本按程序聚合摊销
        state = agent.sessions.get(thread_id)
        if state is not None:
            (getattr(state, "meta", None) or {}).setdefault(
                "program_id", self.artifact.id if self.artifact else thread_id)
        return await agent.run(thread_id, user_message, model=model)

    # ---------- 验收门（确定性测试是裁判）----------

    def accept(self, thread_id: Optional[str] = None,
               timeout_s: int = 120) -> Dict[str, Any]:
        """跑 acceptance.tests；全过则视为可登记。信号客观、可复现。

        返回 {passed, details:[{test, returncode, ok}], pass_n, met}。
        pass^N 的「N 次连续」是调用方在多次运行间施加的策略；本方法对单次
        运行做「全测试通过」判定（met = 单次达标）。
        """
        if self.artifact is None:
            return {"passed": False, "details": [], "error": "no artifact"}
        tests = self.artifact.acceptance.tests
        if not tests:
            return {"passed": False, "details": [], "met": False,
                    "reason": "artifact 未声明 acceptance.tests"}
        details: List[Dict[str, Any]] = []
        all_ok = True
        for t in tests:
            t = t.strip()
            try:
                # 文件形式（.py / 已存在路径）→ 沙箱 run_file（AST 扫描 + 最小 env）
                # 命令形式（pytest / python -c ...）→ shlex 拆分走 run_command（无 shell）
                # 彻底去除原 subprocess.run(..., shell=True) 的任意命令执行面。
                # 相对路径相对仓库根解析（工件随仓库走；调用方 cwd 可能是沙箱工作区）。
                tp = Path(t)
                if not tp.is_absolute():
                    tp = _REPO_ROOT / tp
                if tp.exists():
                    res = run_file(tp, timeout=timeout_s)
                else:
                    res = run_command(shlex.split(t), timeout=timeout_s)
                rc = res.exit_code
                out = (res.output or "") + (res.error or "")
                if res.is_timeout:
                    rc = -1
            except SandboxError as exc:
                rc = -1
                out = f"[沙箱拦截] {exc}"
            except Exception as exc:  # noqa: BLE001
                rc = -1
                out = f"[执行异常] {exc}"
            ok = (rc == 0)
            all_ok = all_ok and ok
            details.append({"test": t, "returncode": rc, "ok": ok,
                            "output": out[:500]})
        return {
            "passed": all_ok,
            "met": all_ok,  # 单次达标；多次连续达标由调用方循环判定
            "details": details,
            "pass_n": self.artifact.acceptance.pass_n,
        }


class ProgramRegistry:
    """登记处：程序状态机 + 运行统计。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db = db_path or os.getenv("SA_ARTIFACT_DB", _ARTIFACT_DB)
        self._lock = threading.Lock()
        self._init()

    def _init(self) -> None:
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    """CREATE TABLE IF NOT EXISTS programs (
                        id TEXT, version INT, status TEXT,
                        created_at TEXT, acceptance_passed INT,
                        note TEXT, PRIMARY KEY (id, version)
                    )"""
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] init failed: %s", exc)

    def register(self, artifact: ProgramArtifact,
                 status: str = "candidate", note: str = "",
                 acceptance_passed: int = 0) -> None:
        """登记一个工件版本（best-effort，状态库不可用不影响内存路由）。

        状态保留语义：已非 candidate 的行（active/deprecated——用户曾 promote/
        deprecate 过）在重注册（升级/重启 scan 恢复）时**不被重置**，保证
        「下线」等用户管理动作跨重启仍生效；candidate 行可被新 status 覆盖。
        """
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    """INSERT INTO programs
                       (id, version, status, created_at, acceptance_passed, note)
                       VALUES (?,?,?,?,?,?)
                       ON CONFLICT(id, version) DO UPDATE SET
                         acceptance_passed=excluded.acceptance_passed,
                         note=excluded.note,
                         status=CASE WHEN programs.status='candidate'
                                     THEN excluded.status ELSE programs.status END""",
                    (artifact.id, artifact.version, status,
                     time.strftime("%Y-%m-%dT%H:%M:%S"), acceptance_passed, note),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] register failed: %s", exc)

    def delete(self, pid: str) -> None:
        """从登记处删除某程序的全部版本行。"""
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute("DELETE FROM programs WHERE id=?", (pid,))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] delete failed: %s", exc)

    def get(self, pid: str, version: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """读某程序的状态行（无 version = 最新一版）。"""
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.row_factory = sqlite3.Row
                if version is not None:
                    rows = c.execute(
                        "SELECT * FROM programs WHERE id=? AND version=?",
                        (pid, version)).fetchall()
                else:
                    rows = c.execute(
                        "SELECT * FROM programs WHERE id=? ORDER BY version DESC LIMIT 1",
                        (pid,)).fetchall()
                return dict(rows[0]) if rows else None
        except Exception:  # noqa: BLE001
            return None

    def promote(self, pid: str, version: int) -> None:
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    "UPDATE programs SET status='active' WHERE id=? AND version=?",
                    (pid, version),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] promote failed: %s", exc)

    def deprecate(self, pid: str, version: int) -> None:
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    "UPDATE programs SET status='deprecated' WHERE id=? AND version=?",
                    (pid, version),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] deprecate failed: %s", exc)

    def list(self) -> List[Dict[str, Any]]:
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.row_factory = sqlite3.Row
                return [dict(r) for r in c.execute(
                    "SELECT * FROM programs ORDER BY created_at DESC")]
        except Exception:  # noqa: BLE001
            return []
