#!/usr/bin/env python3
"""
AxiomSynapse 数据库备份与恢复脚本

功能：
  1. backup  - 备份所有 SQLite 数据库
  2. restore - 从备份恢复数据库
  3. list    - 列出所有备份
  4. cleanup - 清理过期备份（保留最近 N 天）

使用方式：
  # 备份所有数据库
  python scripts/db_backup.py backup

  # 列出所有备份
  python scripts/db_backup.py list

  # 恢复指定备份
  python scripts/db_backup.py restore 20240101_120000

  # 清理 7 天前的备份
  python scripts/db_backup.py cleanup --days 7

  # 自定义备份目录
  python scripts/db_backup.py backup --dir /path/to/backups
"""
from __future__ import annotations

import argparse
import gzip
import logging
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

# 项目根目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_BACKUP_DIR = PROJECT_ROOT / "backups"

# 需要备份的数据库列表
DATABASES = [
    "artifacts.db",
    "automation.db",
    "checkpoint.db",
    "durable_tasks.db",
    "ledger.db",
    "memory.db",
    "task.db",
    "transcripts.db",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


def get_backup_dir(custom_dir: Optional[str] = None) -> Path:
    """获取备份目录"""
    if custom_dir:
        return Path(custom_dir).resolve()
    return DEFAULT_BACKUP_DIR


def backup_database(db_path: Path, backup_path: Path) -> bool:
    """备份单个 SQLite 数据库（使用 sqlite3 backup API 保证一致性）"""
    if not db_path.exists():
        logger.warning(f"数据库不存在，跳过: {db_path}")
        return False

    try:
        # 使用 SQLite 在线备份 API，保证一致性
        conn = sqlite3.connect(str(db_path))
        backup_conn = sqlite3.connect(str(backup_path))
        conn.backup(backup_conn)
        backup_conn.close()
        conn.close()

        # 压缩备份文件
        compressed_path = backup_path.with_suffix(".db.gz")
        with open(backup_path, "rb") as f_in:
            with gzip.open(compressed_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)

        # 删除未压缩的文件
        backup_path.unlink()

        size = compressed_path.stat().st_size / 1024
        logger.info(f"备份完成: {db_path.name} -> {compressed_path.name} ({size:.1f} KB)")
        return True

    except Exception as e:
        logger.error(f"备份失败 {db_path.name}: {e}")
        return False


def cmd_backup(args):
    """执行备份"""
    backup_dir = get_backup_dir(args.dir)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_subdir = backup_dir / timestamp
    backup_subdir.mkdir(parents=True, exist_ok=True)

    logger.info(f"开始备份，目标目录: {backup_subdir}")
    logger.info(f"数据目录: {DATA_DIR}")

    success_count = 0
    for db_name in DATABASES:
        db_path = DATA_DIR / db_name
        backup_path = backup_subdir / db_name
        if backup_database(db_path, backup_path):
            success_count += 1

    logger.info(f"备份完成: {success_count}/{len(DATABASES)} 个数据库成功")
    logger.info(f"备份位置: {backup_subdir}")

    # 自动清理旧备份
    if args.auto_cleanup:
        days = args.keep_days
        logger.info(f"自动清理 {days} 天前的备份...")
        cleanup_old_backups(backup_dir, days)


def cmd_restore(args):
    """从备份恢复"""
    backup_dir = get_backup_dir(args.dir)
    backup_subdir = backup_dir / args.backup_name

    if not backup_subdir.exists():
        logger.error(f"备份目录不存在: {backup_subdir}")
        sys.exit(1)

    # 确认操作
    logger.warning("=" * 60)
    logger.warning("⚠️  恢复操作会覆盖当前数据库！")
    logger.warning(f"备份目录: {backup_subdir}")
    logger.warning(f"目标目录: {DATA_DIR}")
    logger.warning("=" * 60)

    if not args.yes:
        confirm = input("确认恢复？输入 yes 继续: ")
        if confirm.lower() != "yes":
            logger.info("已取消")
            return

    # 先备份当前数据库（防止误操作）
    logger.info("先备份当前数据库...")
    pre_restore_dir = backup_dir / f"pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    pre_restore_dir.mkdir(parents=True, exist_ok=True)
    for db_name in DATABASES:
        db_path = DATA_DIR / db_name
        if db_path.exists():
            shutil.copy2(db_path, pre_restore_dir / db_name)
    logger.info(f"当前数据库已备份到: {pre_restore_dir}")

    # 恢复
    success_count = 0
    for db_name in DATABASES:
        compressed_path = backup_subdir / f"{db_name}.gz"
        db_path = DATA_DIR / db_name

        if not compressed_path.exists():
            logger.warning(f"备份文件不存在，跳过: {compressed_path}")
            continue

        try:
            # 解压并恢复
            with gzip.open(compressed_path, "rb") as f_in:
                with open(db_path, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out)
            logger.info(f"恢复完成: {db_name}")
            success_count += 1
        except Exception as e:
            logger.error(f"恢复失败 {db_name}: {e}")

    logger.info(f"恢复完成: {success_count}/{len(DATABASES)} 个数据库成功")
    logger.info(f"恢复前的备份: {pre_restore_dir}")


def cmd_list(args):
    """列出所有备份"""
    backup_dir = get_backup_dir(args.dir)

    if not backup_dir.exists():
        logger.info("备份目录不存在")
        return

    backups = sorted([d for d in backup_dir.iterdir() if d.is_dir()], reverse=True)

    if not backups:
        logger.info("没有找到备份")
        return

    print(f"{'备份时间':<20} {'文件数':<8} {'大小':<10}")
    print("-" * 40)

    for backup in backups:
        files = list(backup.glob("*.db.gz"))
        total_size = sum(f.stat().st_size for f in files) / 1024 / 1024
        print(f"{backup.name:<20} {len(files):<8} {total_size:.1f} MB")


def cleanup_old_backups(backup_dir: Path, days: int):
    """清理指定天数前的备份"""
    if not backup_dir.exists():
        return

    cutoff = datetime.now() - timedelta(days=days)
    cleaned = 0

    for backup in backup_dir.iterdir():
        if not backup.is_dir():
            continue

        # 跳过 pre_restore 备份
        if backup.name.startswith("pre_restore_"):
            continue

        try:
            backup_time = datetime.strptime(backup.name, "%Y%m%d_%H%M%S")
            if backup_time < cutoff:
                shutil.rmtree(backup)
                logger.info(f"清理旧备份: {backup.name}")
                cleaned += 1
        except ValueError:
            # 不是标准格式的备份目录，跳过
            continue

    logger.info(f"清理完成，共删除 {cleaned} 个旧备份")


def cmd_cleanup(args):
    """清理过期备份"""
    backup_dir = get_backup_dir(args.dir)
    cleanup_old_backups(backup_dir, args.days)


def main():
    parser = argparse.ArgumentParser(description="AxiomSynapse 数据库备份工具")
    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # backup 子命令
    backup_parser = subparsers.add_parser("backup", help="备份数据库")
    backup_parser.add_argument("--dir", help="备份目录（默认: ./backups）")
    backup_parser.add_argument("--auto-cleanup", action="store_true", help="备份后自动清理旧备份")
    backup_parser.add_argument("--keep-days", type=int, default=7, help="保留天数（默认: 7）")

    # restore 子命令
    restore_parser = subparsers.add_parser("restore", help="从备份恢复")
    restore_parser.add_argument("backup_name", help="备份名称（时间戳目录名）")
    restore_parser.add_argument("--dir", help="备份目录")
    restore_parser.add_argument("-y", "--yes", action="store_true", help="跳过确认")

    # list 子命令
    list_parser = subparsers.add_parser("list", help="列出所有备份")
    list_parser.add_argument("--dir", help="备份目录")

    # cleanup 子命令
    cleanup_parser = subparsers.add_parser("cleanup", help="清理过期备份")
    cleanup_parser.add_argument("--dir", help="备份目录")
    cleanup_parser.add_argument("--days", type=int, default=7, help="保留天数（默认: 7）")

    args = parser.parse_args()

    if args.command == "backup":
        cmd_backup(args)
    elif args.command == "restore":
        cmd_restore(args)
    elif args.command == "list":
        cmd_list(args)
    elif args.command == "cleanup":
        cmd_cleanup(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
