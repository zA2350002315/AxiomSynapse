# -*- coding: utf-8 -*-
"""评估域 HTTP 路由（原生 FastAPI）：数据集 / 运行 / 报告。"""
import asyncio
import json
import logging
import threading
import time
import uuid
from pathlib import Path
from app.safe_paths import child_path

from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_auth_ctx, ok

logger = logging.getLogger("synapse_agent.api_eval")
_EVAL_FILE_LOCK = threading.RLock()


async def handle_eval_datasets(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/eval/datasets —— 列出评估数据集。"""
    try:
        def _list_datasets():
            with _EVAL_FILE_LOCK:
                datasets_dir = Path("data") / "eval_datasets"
                datasets = []
                if datasets_dir.exists():
                    for f in datasets_dir.glob("*.jsonl"):
                        datasets.append({"name": f.stem, "path": str(f),
                                         "size": f.stat().st_size})
                return datasets
        datasets = await asyncio.to_thread(_list_datasets)
        return ok({"datasets": datasets, "count": len(datasets),
                   "note": "数据集存储于 data/eval_datasets/，可用 app.eval.dataset.EvalDataset 创建"})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_eval_run(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/eval/run —— 运行评估任务。"""
    body = await body_json(request)
    try:
        from app.eval.dataset import create_example_dataset, EvalDataset
        from app.eval.runner import EvalRunner
        from app.eval.scorer import create_scorer
        from app.bootstrap import await_engine

        dataset_name = body.get("dataset_name")
        scorer_type = body.get("scorer_type", "rule")
        agent_type = body.get("agent_type", "real")
        max_samples = body.get("max_samples")
        max_concurrent = int(body.get("max_concurrent", 4))

        if dataset_name:
            dataset_path = child_path(Path("data") / "eval_datasets", f"{dataset_name}.jsonl")
            def _load_dataset():
                with _EVAL_FILE_LOCK:
                    if not dataset_path.exists():
                        return None
                    return EvalDataset.load(str(dataset_path))
            dataset = await asyncio.to_thread(_load_dataset)
            if dataset is None:
                return fail(404, f"数据集不存在: {dataset_name}", "NOT_FOUND")
        else:
            dataset = create_example_dataset()

        if agent_type == "echo":
            def agent_fn(query: str) -> str:
                return f"示例回复: {query}"
        else:
            err = ctx.ensure_agent()
            if err:
                return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                            details={"detail": err})
            agent = ctx.agent

            async def agent_fn(query: str):
                return await await_engine(agent.run(f"eval_{uuid.uuid4().hex}", query))

        runner = EvalRunner(agent_fn=agent_fn, scorer=create_scorer(scorer_type),
                            max_concurrent=max(1, min(32, max_concurrent)))
        report = await runner.run(dataset, limit=max_samples if max_samples and max_samples > 0 else None)

        report_name = f"{dataset_name or 'example'}_{int(time.time())}"
        reports_dir = Path("data") / "eval_reports"
        report_path = reports_dir / f"{report_name}.json"
        report_dict = report.to_dict() if hasattr(report, "to_dict") else {"result": str(report)}
        report_dict["meta"] = {
            "dataset_name": dataset_name or "example",
            "scorer_type": scorer_type,
            "agent_type": agent_type,
            "sample_count": dataset.sample_count,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        }
        def _save_report():
            with _EVAL_FILE_LOCK:
                reports_dir.mkdir(parents=True, exist_ok=True)
                report_path.write_text(
                    json.dumps(report_dict, ensure_ascii=False, indent=2),
                    encoding="utf-8")
        await asyncio.to_thread(_save_report)
        return ok({"report": report_dict, "saved_to": str(report_path),
                   "report_name": report_name})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


async def handle_eval_report_detail(request: Request, report_name: str,
                                    ctx=Depends(get_auth_ctx)):
    """GET /api/eval/reports/{name} —— 查看单个评估报告。"""
    try:
        report_path = child_path(Path("data") / "eval_reports", f"{report_name}.json")
        def _read_report():
            with _EVAL_FILE_LOCK:
                if not report_path.exists():
                    return None
                return json.loads(report_path.read_text(encoding="utf-8"))
        report = await asyncio.to_thread(_read_report)
        if report is None:
            return fail(404, f"报告不存在: {report_name}", "NOT_FOUND")
        return ok({"report": report, "name": report_name})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


async def handle_eval_dataset_create(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/eval/datasets —— 创建/上传评估数据集。"""
    body = await body_json(request)
    name = body.get("name", "")
    if not name:
        return fail(400, "缺少 name 字段", "INVALID_PARAM")
    samples = body.get("samples", [])
    if not samples:
        return fail(400, "缺少 samples 字段", "INVALID_PARAM")
    try:
        datasets_dir = Path("data") / "eval_datasets"
        dataset_path = child_path(datasets_dir, f"{name}.jsonl")
        def _write_dataset():
            with _EVAL_FILE_LOCK:
                datasets_dir.mkdir(parents=True, exist_ok=True)
                with open(dataset_path, "w", encoding="utf-8") as f:
                    for i, sample in enumerate(samples):
                        sample.setdefault("id", f"{name}_{i}")
                        f.write(json.dumps(sample, ensure_ascii=False) + "\n")
        await asyncio.to_thread(_write_dataset)
        return ok({"name": name, "sample_count": len(samples),
                   "path": str(dataset_path)})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


async def handle_eval_datasets_list(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/eval/datasets —— 数据集列表（分页、搜索）。"""
    try:
        page = max(1, int(request.query_params.get("page", "1")))
        page_size = min(100, max(1, int(request.query_params.get("page_size", "20"))))
        search = request.query_params.get("q", "")
        def _list_datasets():
            with _EVAL_FILE_LOCK:
                datasets_dir = Path("data") / "eval_datasets"
                datasets = []
                if datasets_dir.exists():
                    for f in datasets_dir.glob("*.jsonl"):
                        name = f.stem
                        if search and search.lower() not in name.lower():
                            continue
                        sample_count = 0
                        try:
                            with open(f, "r", encoding="utf-8") as fp:
                                sample_count = sum(1 for _ in fp)
                        except Exception:  # noqa: BLE001
                            pass
                        datasets.append({"name": name, "path": str(f),
                                         "size": f.stat().st_size,
                                         "sample_count": sample_count,
                                         "created_at": f.stat().st_ctime})
                return datasets
        datasets = await asyncio.to_thread(_list_datasets)
        total = len(datasets)
        start = (page - 1) * page_size
        return ok({
            "items": datasets[start:start + page_size],
            "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


async def handle_eval_report_delete(request: Request, report_name: str,
                                    ctx=Depends(get_auth_ctx)):
    """DELETE /api/eval/reports/{name} —— 删除评估报告。"""
    try:
        report_path = child_path(Path("data") / "eval_reports", f"{report_name}.json")
        def _delete_report():
            with _EVAL_FILE_LOCK:
                if not report_path.exists():
                    return False
                report_path.unlink()
                return True
        if not await asyncio.to_thread(_delete_report):
            return fail(404, f"报告不存在: {report_name}", "NOT_FOUND")
        return ok({"name": report_name, "deleted": True})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


async def handle_eval_dataset_delete(request: Request, dataset_name: str,
                                     ctx=Depends(get_auth_ctx)):
    """DELETE /api/eval/datasets/{name} —— 删除评估数据集。"""
    try:
        dataset_path = child_path(Path("data") / "eval_datasets", f"{dataset_name}.jsonl")
        def _delete_dataset():
            with _EVAL_FILE_LOCK:
                if not dataset_path.exists():
                    return False
                dataset_path.unlink()
                return True
        if not await asyncio.to_thread(_delete_dataset):
            return fail(404, f"数据集不存在: {dataset_name}", "NOT_FOUND")
        return ok({"name": dataset_name, "deleted": True})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


async def handle_eval_reports(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/eval/reports —— 报告列表（分页、搜索）。"""
    try:
        page = max(1, int(request.query_params.get("page", "1")))
        page_size = min(500, max(1, int(request.query_params.get("page_size", "50"))))
        search = request.query_params.get("q", "").lower()
        def _list_reports():
            with _EVAL_FILE_LOCK:
                reports_dir = Path("data") / "eval_reports"
                reports = []
                if reports_dir.exists():
                    for f in reports_dir.glob("*.json"):
                        reports.append({"name": f.stem, "path": str(f),
                                        "size": f.stat().st_size})
                return reports
        reports = await asyncio.to_thread(_list_reports)
        if search:
            reports = [r for r in reports if search in r["name"].lower()]
        total = len(reports)
        start = (page - 1) * page_size
        return ok({
            "reports": reports[start:start + page_size],
            "count": len(reports[start:start + page_size]),
            "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
