"""file_snapshot.py —— 文件级快照（改动前备份，可一键回滚）。"""
from __future__ import annotations

import contextvars
import json
import shutil
import time
import datetime as _dt
from pathlib import Path
from typing import Any, Optional

from app.app_paths import DATA_DIR

SNAP_ROOT = DATA_DIR / "snapshots"

_thread_var: "contextvars.ContextVar[str]" = contextvars.ContextVar("snap_thread", default="")

_counter = 0

def set_thread_id(thread_id: str) -> None:
    """供引擎在每轮 run 开始时设置当前会话 id。"""
    _thread_var.set(str(thread_id or ""))

def _enabled() -> bool:
    import os
    if os.environ.get("SA_SNAPSHOT_ENABLED", "1") == "0":
        return False
    try:
        from app.config import get_config
        return bool(get_config().snapshot.enabled)
    except Exception:  # noqa: BLE001
        return True

def _keep() -> int:
    try:
        from app.config import get_config
        return max(1, int(get_config().snapshot.keep))
    except Exception:  # noqa: BLE001
        return 100

def _new_id() -> str:
    global _counter
    _counter += 1
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{_counter:03d}"

def snapshot_target(target: Path | str, operation: str) -> Optional[dict[str, Any]]:
    """在改动前捕获 target 的当前状态。"""
    if not _enabled():
        return None
    try:
        src = Path(target)
        snap_id = _new_id()
        snap_dir = SNAP_ROOT / snap_id
        payload = snap_dir / "payload"
        snap_dir.mkdir(parents=True, exist_ok=True)

        if not src.exists():
            kind = "missing"
        elif src.is_dir():
            kind = "dir"
            shutil.copytree(src, payload)
        else:
            kind = "file"
            shutil.copy2(src, payload)

        meta = {
            "id": snap_id,
            "ts": _dt.datetime.now().isoformat(timespec="seconds"),
            "thread_id": _thread_var.get(),
            "operation": str(operation or ""),
            "target": str(src),
            "kind": kind,
            "restored": False,
        }
        (snap_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        _prune_locked()
        return meta
    except Exception as exc:  # noqa: BLE001 - 快照失败不阻断写操作
        try:
            import logging
            logging.getLogger("file_snapshot").warning("snapshot failed: %s", exc)
        except Exception:  # noqa: BLE001
            pass
        return None

def _load_meta(snap_dir: Path) -> Optional[dict[str, Any]]:
    mf = snap_dir / "meta.json"
    if not mf.is_file():
        return None
    try:
        return json.loads(mf.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None

def list_snapshots(thread_id: str = "") -> list[dict[str, Any]]:
    """列出快照元信息（不含 payload），按时间倒序。thread_id 非空时只列该会话。"""
    out: list[dict[str, Any]] = []
    if not SNAP_ROOT.is_dir():
        return out
    for d in SNAP_ROOT.iterdir():
        if not d.is_dir():
            continue
        meta = _load_meta(d)
        if meta is None:
            continue
        if thread_id and meta.get("thread_id") != thread_id:
            continue
        out.append(meta)
    out.sort(key=lambda m: m.get("id", ""), reverse=True)
    return out

def restore_snapshot(snap_id: str) -> dict[str, Any]:
    """把指定快照还原到其 target。返回结果说明 dict。"""
    snap_dir = SNAP_ROOT / str(snap_id)
    meta = _load_meta(snap_dir)
    if meta is None:
        return {"ok": False, "error": f"快照不存在: {snap_id}"}
    target = Path(meta["target"])
    payload = snap_dir / "payload"
    kind = meta.get("kind")
    try:
        if kind == "missing":
            if target.exists() and target.is_file():
                target.unlink()
        elif kind == "file":
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(payload, target)
        elif kind == "dir":
            target.mkdir(parents=True, exist_ok=True)
            for child in list(target.iterdir()):
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            for child in list(payload.iterdir()):
                dst = target / child.name
                if child.is_dir():
                    shutil.copytree(child, dst)
                else:
                    shutil.copy2(child, dst)
        else:
            return {"ok": False, "error": f"未知快照类型: {kind}"}

        meta["restored"] = True
        (snap_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "id": snap_id, "target": str(target), "kind": kind}
    except OSError as exc:
        return {"ok": False, "error": f"还原失败：{exc}"}

def _prune_locked() -> None:
    keep = _keep()
    metas = list_snapshots()
    if len(metas) <= keep:
        return
    for meta in metas[keep:]:
        try:
            shutil.rmtree(SNAP_ROOT / meta["id"])
        except OSError:
            pass
