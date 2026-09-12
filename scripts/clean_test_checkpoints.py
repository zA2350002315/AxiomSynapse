#!/usr/bin/env python3
"""清理 checkpoint 库中的 live 测试残留会话。

只有两个 live 测试会把会话写入真实运行后端的 checkpoint 库：
  - tests/test_e2e.py       线程 id 前缀  e2e-
  - tests/test_multi_turn.py 线程 id 前缀  mt-
离线测试经 conftest 隔离到临时目录，不会出现在这里。

安全策略：
  - 默认仅预演（dry-run），只打印将删除的行，不写库；
  - 加 --apply 才真正删除，删除前自动时间戳备份（--no-backup 可关）；
  - 仅按上述前缀精确匹配，绝不删除其它会话。

用法：
  python scripts/clean_test_checkpoints.py            # 预演
  python scripts/clean_test_checkpoints.py --apply    # 备份后删除并 VACUUM
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

TEST_PREFIXES = ("e2e-", "mt-")


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 live 测试 checkpoint 残留")
    ap.add_argument("--apply", action="store_true", help="真正执行删除（默认仅预演）")
    ap.add_argument("--no-backup", action="store_true", help="删除前不备份（默认会备份）")
    ap.add_argument("--db", default=None, help="checkpoint.db 路径（默认 <repo>/data/checkpoint.db）")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    db_path = Path(args.db) if args.db else repo_root / "data" / "checkpoint.db"
    if not db_path.exists():
        print(f"[skip] 找不到 checkpoint 库：{db_path}", file=sys.stderr)
        return 0

    clauses = " OR ".join("thread_id LIKE ?" for _ in TEST_PREFIXES)
    params = [f"{p}%" for p in TEST_PREFIXES]

    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            f"SELECT thread_id, updated_at FROM checkpoints WHERE {clauses} ORDER BY updated_at",
            params,
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
    finally:
        conn.close()

    print(f"库：{db_path}（共 {total} 行）；匹配测试前缀 {TEST_PREFIXES} → {len(rows)} 行")
    for tid, updated in rows:
        print(f"  - {tid}  {updated}")

    if not rows:
        print("无需清理。")
        return 0
    if not args.apply:
        print("\n[dry-run] 未写库；确认无误后加 --apply 执行。")
        return 0

    if not args.no_backup:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = db_path.with_name(f"checkpoint.db.bak-{stamp}")
        shutil.copy2(str(db_path), str(backup))
        print(f"已备份：{backup}")

    conn = sqlite3.connect(str(db_path))
    try:
        deleted = conn.execute(f"DELETE FROM checkpoints WHERE {clauses}", params).rowcount
        conn.commit()
        conn.execute("VACUUM")
        remaining = conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
    finally:
        conn.close()

    print(f"已删除 {deleted} 行，剩余 {remaining} 行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
