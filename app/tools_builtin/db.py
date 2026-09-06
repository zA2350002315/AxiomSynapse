"""db.py — SQLite 数据库工具（query/execute）。

db_query：只读 SELECT 查询（安全校验，拒绝写操作）；
db_execute：写操作（INSERT/UPDATE/DELETE/DDL），自动提交，支持 dry_run 幂等预演。
"""
from __future__ import annotations

from typing import Dict, List, Optional


def db_query(
    db_path: str,
    sql: str,
    params: Optional[List[object]] = None,
    max_rows: int = 50,
) -> Dict[str, object]:
    """对 SQLite 数据库执行只读查询。db_path: .db 文件路径；sql: SELECT 语句；params: 绑定参数（可选）；max_rows: 最多返回行数，默认 50。返回 {columns, rows, row_count}。

    安全校验：只允许 SELECT 语句，拒绝 INSERT/UPDATE/DELETE/DDL 等写操作。
    """
    import sqlite3

    # SQL 安全校验：只允许 SELECT 语句
    sql_stripped = sql.strip().upper()
    if not sql_stripped.startswith("SELECT"):
        return {"columns": [], "rows": [], "row_count": 0,
                "error": "安全限制：db_query 只允许 SELECT 查询语句"}

    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(sql, params or [])
        cols = [c[0] for c in cur.description] if cur.description else []
        rows = [dict(r) for r in cur.fetchmany(max_rows)]
        return {"columns": cols, "rows": rows, "row_count": len(rows)}
    finally:
        conn.close()


def db_execute(
    db_path: str,
    sql: str,
    params: Optional[List[object]] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """对 SQLite 数据库执行写操作（INSERT/UPDATE/DELETE/DDL），自动提交。

    db_path: .db 文件路径；sql: SQL 语句；params: 绑定参数（可选）。
    dry_run: true 时执行后立即回滚，只报告将影响的行数（幂等预演，不落库）。
    返回 {changes, last_rowid, dry_run}。写操作不可逆，会触发人工审批。
    """
    import sqlite3

    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(sql, params or [])
        changes, last_rowid = cur.rowcount, cur.lastrowid
        if dry_run:
            conn.rollback()
            return {"changes": changes, "last_rowid": last_rowid, "dry_run": True}
        conn.commit()
        return {"changes": changes, "last_rowid": last_rowid, "dry_run": False}
    except Exception:
        conn.rollback()  # 失败不留半提交状态（幂等底线）
        raise
    finally:
        conn.close()
