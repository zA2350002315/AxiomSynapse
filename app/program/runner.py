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
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.program.schema import NodeSpec, ProgramArtifact, load_artifact
from app.infra.sandbox import SandboxError, run_command, run_file

logger = __import__("logging").getLogger("synapse.program")

from app.infra.storage import db_path as _db_path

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
        """连续验证 pass_n 轮；只检查产物和验收测试，不重放业务工具。"""
        if self.artifact is None:
            return {"passed": False, "details": [], "error": "no artifact"}
        from app.program.lifecycle import check_artifacts
        acceptance = self.artifact.acceptance
        if not acceptance.tests and not acceptance.artifacts:
            return {"passed": False, "details": [], "met": False,
                    "passed_rounds": 0, "reason": "artifact 未声明 acceptance 验收测试或产物"}
        details: List[Dict[str, Any]] = []
        passed_rounds = 0
        recorded_workdir = self.artifact.provenance.environment.get("workdir")
        workdir = Path(recorded_workdir) if recorded_workdir else None
        if workdir and not workdir.is_dir():
            return {"passed": False, "details": [], "met": False,
                    "passed_rounds": 0, "reason": "任务工作目录不可用"}
        for round_index in range(acceptance.pass_n):
            current = check_artifacts(acceptance.artifacts)
            for test in acceptance.tests:
                try:
                    path = Path(test.strip())
                    if not path.is_absolute():
                        path = (workdir or _REPO_ROOT) / path
                    argv = test.split() if self.artifact.provenance.recorded_tests else shlex.split(test)
                    if argv:
                        argv[0] = shutil.which(argv[0]) or argv[0]
                    if workdir:
                        if not path.exists() and len(argv) >= 3 and Path(argv[0]).name.lower() in ("python", "python.exe") and argv[1:3] == ["-m", "pytest"]:
                            with tempfile.TemporaryDirectory(prefix="axiom-pytest-cache-") as cache:
                                result = run_command([argv[0], "-X", f"pycache_prefix={cache}", *argv[1:]], workdir=workdir, timeout=timeout_s)
                        else:
                            result = (run_file(path, workdir=workdir, timeout=timeout_s) if path.exists()
                                      else run_command(argv, workdir=workdir, timeout=timeout_s))
                    else:
                        result = (run_file(path, timeout=timeout_s) if path.exists()
                                  else run_command(argv, timeout=timeout_s))
                    rc = -1 if result.is_timeout else result.exit_code
                    output = (result.output or "") + (result.error or "")
                except Exception as exc:  # noqa: BLE001
                    rc, output = -1, f"验收执行失败：{exc}"
                current.append({"test": test, "returncode": rc, "ok": rc == 0,
                                "output": output[:500], "kind": "test"})
            if acceptance.tests and acceptance.artifacts:
                current.extend(check_artifacts(acceptance.artifacts))
            details.extend({**detail, "round": round_index + 1} for detail in current)
            if not all(detail["ok"] for detail in current):
                break
            passed_rounds += 1
        passed = passed_rounds == acceptance.pass_n
        return {"passed": passed, "met": passed, "details": details,
                "pass_n": acceptance.pass_n, "passed_rounds": passed_rounds}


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
                tables = {row[0] for row in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if "program_feedback" in tables:
                    columns = {row[1] for row in c.execute(
                        "PRAGMA table_info(program_feedback)")}
                    if "scope" not in columns:
                        c.execute("ALTER TABLE program_feedback RENAME TO program_feedback_legacy")
                        tables.remove("program_feedback")
                        tables.add("program_feedback_legacy")
                c.execute(
                    """CREATE TABLE IF NOT EXISTS program_feedback (
                        id TEXT, version INT, scope TEXT NOT NULL,
                        verified INT NOT NULL DEFAULT 0,
                        failed INT NOT NULL DEFAULT 0,
                        PRIMARY KEY (id, version, scope)
                    )"""
                )
                c.execute(
                    """CREATE TABLE IF NOT EXISTS program_runs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        program_id TEXT NOT NULL, version INT NOT NULL,
                        status TEXT NOT NULL, duration_ms REAL NOT NULL
                    )"""
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_program_runs_recent "
                    "ON program_runs(program_id, version, id DESC)"
                )
                c.execute("DROP INDEX IF EXISTS idx_program_runs_version")
                if "program_feedback_legacy" in tables:
                    c.execute(
                        """INSERT OR IGNORE INTO program_feedback
                           (id, version, scope, verified, failed)
                           SELECT id, version, 'business', verified, failed
                           FROM program_feedback_legacy"""
                    )
                    c.execute("DROP TABLE program_feedback_legacy")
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
                c.execute("DELETE FROM program_feedback WHERE id=?", (pid,))
                c.execute("DELETE FROM program_runs WHERE program_id=?", (pid,))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] delete failed: %s", exc)

    def record_run(self, pid: str, version: int, *, status: str,
                   duration_ms: float) -> None:
        """只保存程序版本、结果状态和墙钟耗时，不保存任务内容。"""
        if status not in ("verified", "failed", "pending"):
            return
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    "INSERT INTO program_runs (program_id, version, status, duration_ms) "
                    "VALUES (?, ?, ?, ?)",
                    (pid, int(version), status, max(0.0, float(duration_ms))),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] run metric write failed: %s", exc)

    def performance_many(self, program_versions: List[tuple[str, int]]) -> Dict[tuple[str, int], Dict[str, Any]]:
        """Read the latest 100 runs per version; only five verified runs expose latency."""
        keys = set((pid, int(version)) for pid, version in program_versions)
        result = {key: {"runs": 0, "verified_runs": 0,
                        "avg_latency_ms": None, "sample_sufficient": False}
                  for key in keys}
        if not keys:
            return {}
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                keys = list(keys)
                for start in range(0, len(keys), 400):
                    batch = keys[start:start + 400]
                    recent_queries = [
                        "SELECT program_id, version, status, duration_ms FROM ("
                        "SELECT program_id, version, status, duration_ms FROM program_runs "
                        "WHERE program_id=? AND version=? ORDER BY id DESC LIMIT 100)"
                        for _ in batch
                    ]
                    params = [value for key in batch for value in key]
                    rows = c.execute(
                        "SELECT program_id, version, status, COUNT(*), "
                        "AVG(CASE WHEN status='verified' THEN duration_ms END) "
                        f"FROM ({' UNION ALL '.join(recent_queries)}) "
                        "GROUP BY program_id, version, status",
                        params,
                    ).fetchall()
                    for pid, version, status, count, avg_latency in rows:
                        item = result[(pid, int(version))]
                        item["runs"] += int(count)
                        if status == "verified":
                            item["verified_runs"] += int(count)
                            item["avg_latency_ms"] = avg_latency
        except Exception:
            pass
        for item in result.values():
            item["avg_latency_ms"] = (round(item["avg_latency_ms"], 1)
                                      if item["avg_latency_ms"] is not None else None)
            item["sample_sufficient"] = item["verified_runs"] >= 5
        return result

    def record_feedback(self, pid: str, version: int, *, passed: bool,
                        scope: str = "business") -> None:
        """只累计验收结果，不保存输入或产物内容。"""
        if scope not in ("business", "structure"):
            return
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    """INSERT INTO program_feedback (id, version, scope, verified, failed)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(id, version, scope) DO UPDATE SET
                         verified=verified + excluded.verified,
                         failed=failed + excluded.failed""",
                    (pid, int(version), scope, int(passed), int(not passed)),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[registry] feedback write failed: %s", exc)

    def feedback(self, pid: str, version: int) -> Dict[str, Any]:
        """返回分开的业务与结构反馈；少于 5 次时不提供通过率作推荐依据。"""
        return self.feedback_many([(pid, int(version))])[(pid, int(version))]

    def feedback_many(self, program_versions: List[tuple[str, int]]) -> Dict[tuple[str, int], Dict[str, Any]]:
        """一次读取多个程序版本的反馈，供每轮提示目录使用。"""
        keys = set((pid, int(version)) for pid, version in program_versions)
        counts = {key: {scope: [0, 0] for scope in ("business", "structure")}
                  for key in keys}
        if not keys:
            return {}
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                keys = list(keys)
                for start in range(0, len(keys), 400):
                    batch = keys[start:start + 400]
                    where = " OR ".join("(id=? AND version=?)" for _ in batch)
                    params = [value for key in batch for value in key]
                    rows = c.execute(
                        "SELECT id, version, scope, verified, failed "
                        f"FROM program_feedback WHERE {where}", params
                    ).fetchall()
                    for row_pid, row_version, scope, verified, failed in rows:
                        key = (row_pid, int(row_version))
                        if key in counts and scope in counts[key]:
                            counts[key][scope] = [int(verified), int(failed)]
        except Exception:
            pass
        result = {}
        for key, scopes in counts.items():
            result[key] = {}
            for scope, (verified, failed) in scopes.items():
                runs = verified + failed
                sufficient = runs >= 5
                result[key][scope] = {
                    "verified": verified, "failed": failed, "runs": runs,
                    "success_rate": round(verified / runs, 4) if sufficient else None,
                    "sample_sufficient": sufficient,
                }
        return result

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
