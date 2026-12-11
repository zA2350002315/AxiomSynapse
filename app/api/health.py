"""app/api_health.py — 增强健康检查端点。

提供：
  GET /api/health/detailed  - 详细健康检查（数据库/Redis/磁盘/外部依赖）
  GET /api/health/live       - 存活探针（简单，不检查依赖）
  GET /api/health/ready     - 就绪探针（检查所有依赖）
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Dict, List

from fastapi import APIRouter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/health", tags=["health"])


# ===== 检查函数 =====

def check_database() -> Dict:
    """检查 SQLite 数据库连通性。"""
    data_dir = Path("./data")
    dbs = [
        "artifacts.db", "automation.db", "checkpoint.db",
        "durable_tasks.db", "ledger.db", "memory.db",
        "task.db", "transcripts.db", "auth.db",
    ]

    results = {}
    all_ok = True

    for db_name in dbs:
        db_path = data_dir / db_name
        if not db_path.exists():
            results[db_name] = {"status": "not_found", "exists": False}
            continue

        try:
            conn = sqlite3.connect(str(db_path), timeout=2)
            try:
                conn.execute("SELECT 1")
            finally:
                conn.close()
            size_mb = db_path.stat().st_size / 1024 / 1024
            results[db_name] = {
                "status": "ok",
                "exists": True,
                "size_mb": round(size_mb, 2),
            }
        except Exception as e:
            results[db_name] = {"status": "error", "exists": True, "error": str(e)}
            all_ok = False

    return {"status": "ok" if all_ok else "degraded", "databases": results}


def check_disk_space() -> Dict:
    """检查磁盘空间。"""
    try:
        total, used, free = shutil.disk_usage(".")
        total_gb = total / 1024 / 1024 / 1024
        used_gb = used / 1024 / 1024 / 1024
        free_gb = free / 1024 / 1024 / 1024
        used_percent = used / total * 100

        status = "ok"
        if used_percent > 90:
            status = "critical"
        elif used_percent > 80:
            status = "warning"

        return {
            "status": status,
            "total_gb": round(total_gb, 2),
            "used_gb": round(used_gb, 2),
            "free_gb": round(free_gb, 2),
            "used_percent": round(used_percent, 1),
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


def check_redis() -> Dict:
    """检查 Redis 连通性（如果配置了的话）。"""
    try:
        import redis
        redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        r = redis.from_url(redis_url, socket_connect_timeout=2)
        r.ping()
        return {"status": "ok", "url": redis_url}
    except ImportError:
        return {"status": "not_configured", "message": "redis 库未安装"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def check_llm_api() -> Dict:
    """检查 LLM API 连通性（轻量级检查）。"""
    try:
        from app.config import get_config
        cfg = get_config().api

        # 检查是否配置了任何 API Key
        has_any_key = any([
            cfg.deepseek_api_key,
            cfg.openai_api_key,
            cfg.anthropic_api_key,
        ])

        if not has_any_key:
            return {"status": "not_configured", "message": "未配置 LLM API Key"}

        # 只做配置检查，不实际调用 API（避免消耗额度）
        return {
            "status": "configured",
            "providers": {
                "deepseek": bool(cfg.deepseek_api_key),
                "openai": bool(cfg.openai_api_key),
                "anthropic": bool(cfg.anthropic_api_key),
            },
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


def check_auth() -> Dict:
    """检查认证系统状态。"""
    try:
        from app.security.auth import get_auth_manager
        auth = get_auth_manager()
        return {"status": "ok", "db_path": auth.db_path}
    except Exception as e:
        return {"status": "error", "error": str(e)}


# ===== 端点 =====

@router.get("/live")
async def liveness():
    """存活探针 - 简单检查，服务是否在运行。"""
    return {
        "status": "ok",
        "ts": time.time(),
        "pid": os.getpid(),
    }


@router.get("/ready")
async def readiness():
    """就绪探针 - 检查核心依赖是否可用（线程池执行，不阻塞事件循环）。"""
    db_check = await asyncio.to_thread(check_database)

    all_ok = db_check["status"] == "ok"

    return {
        "status": "ok" if all_ok else "not_ready",
        "ts": time.time(),
        "checks": {
            "database": db_check["status"],
        },
    }


@router.get("/detailed")
async def detailed():
    """详细健康检查 - 并发在线程池执行阻塞探测，避免卡顿事件循环。"""
    start = time.perf_counter()

    db_res, disk_res, redis_res, llm_res, auth_res = await asyncio.gather(
        asyncio.to_thread(check_database),
        asyncio.to_thread(check_disk_space),
        asyncio.to_thread(check_redis),
        asyncio.to_thread(check_llm_api),
        asyncio.to_thread(check_auth),
    )
    checks = {
        "database": db_res,
        "disk": disk_res,
        "redis": redis_res,
        "llm_api": llm_res,
        "auth": auth_res,
    }

    elapsed = (time.perf_counter() - start) * 1000

    # 总体状态
    statuses = [c.get("status", "unknown") for c in checks.values()]
    if "critical" in statuses:
        overall = "critical"
    elif "error" in statuses:
        overall = "error"
    elif "warning" in statuses or "degraded" in statuses:
        overall = "degraded"
    else:
        overall = "ok"

    return {
        "status": overall,
        "ts": time.time(),
        "elapsed_ms": round(elapsed, 1),
        "checks": checks,
    }
