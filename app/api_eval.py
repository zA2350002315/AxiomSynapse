"""评估域 HTTP 路由处理器（从 api_system.py 按业务域拆分而来）：数据集 / 运行 / 报告。"""
import json
import logging
import time
from urllib.parse import urlparse, parse_qs

logger = logging.getLogger("synapse_agent.api_eval")


# ============================================================================
# 评估框架接口
# ============================================================================

def handle_eval_datasets(h):
    """GET /api/eval/datasets —— 列出评估数据集。"""
    try:
        import os
        from pathlib import Path
        datasets_dir = Path("data") / "eval_datasets"
        datasets = []
        if datasets_dir.exists():
            for f in datasets_dir.glob("*.jsonl"):
                datasets.append({"name": f.stem, "path": str(f), "size": f.stat().st_size})
        h._success({"datasets": datasets, "count": len(datasets),
                      "note": "数据集存储于 data/eval_datasets/，可用 app.eval.dataset.EvalDataset 创建"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_eval_run(h, body):
    """POST /api/eval/run —— 运行评估任务。

    参数：
    - dataset_name: 数据集名称（可选，默认使用示例数据集）
    - scorer_type: 评分器类型（rule/llm/human，默认 rule）
    - agent_type: 使用的 agent（real/echo，默认 real）
    - max_samples: 最大样本数（可选，默认全部）
    - max_concurrent: 最大并发数（默认 4）
    """
    import json
    import time
    from pathlib import Path
    try:
        from app.eval.dataset import create_example_dataset, EvalDataset
        from app.eval.runner import run_evaluation

        dataset_name = body.get("dataset_name")
        scorer_type = body.get("scorer_type", "rule")
        agent_type = body.get("agent_type", "real")
        max_samples = body.get("max_samples")
        max_concurrent = int(body.get("max_concurrent", 4))

        # 加载数据集
        if dataset_name:
            dataset_path = Path("data") / "eval_datasets" / f"{dataset_name}.jsonl"
            if not dataset_path.exists():
                h._error(404, f"数据集不存在: {dataset_name}", "NOT_FOUND")
                return
            dataset = EvalDataset.load(str(dataset_path))
        else:
            dataset = create_example_dataset()

        # 限制样本数（通过 run_evaluation 的 limit 参数传递）

        # 选择 agent
        if agent_type == "echo":
            def agent_fn(query: str) -> str:
                return f"示例回复: {query}"
        else:
            # 使用真实 agent
            err = h.svc.ensure_agent()
            if err:
                h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
                return
            agent = h.svc.AGENT

            def agent_fn(query: str) -> str:
                import asyncio
                try:
                    result = asyncio.run(agent.run(f"eval_{int(time.time())}", query))
                    return result.get("reply", "") or str(result)
                except Exception as e:
                    return f"[agent error] {e}"

        # 运行评估
        report = run_evaluation(
            agent_fn=agent_fn,
            dataset=dataset,
            scorer_type=scorer_type,
            max_concurrent=max_concurrent,
            limit=max_samples if max_samples and max_samples > 0 else None,
        )

        # 自动保存报告
        reports_dir = Path("data") / "eval_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        report_name = f"{dataset_name or 'example'}_{int(time.time())}"
        report_path = reports_dir / f"{report_name}.json"
        report_dict = report.to_dict() if hasattr(report, "to_dict") else {"result": str(report)}
        report_dict["meta"] = {
            "dataset_name": dataset_name or "example",
            "scorer_type": scorer_type,
            "agent_type": agent_type,
            "sample_count": dataset.sample_count,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report_dict, f, ensure_ascii=False, indent=2)

        h._success({
            "ok": True,
            "report": report_dict,
            "saved_to": str(report_path),
            "report_name": report_name,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_report_detail(h, report_name):
    """GET /api/eval/reports/{name} —— 查看单个评估报告详情。"""
    from pathlib import Path
    try:
        report_path = Path("data") / "eval_reports" / f"{report_name}.json"
        if not report_path.exists():
            h._error(404, f"报告不存在: {report_name}", "NOT_FOUND")
            return
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
        h._success({"report": report, "name": report_name})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_dataset_create(h, body):
    """POST /api/eval/datasets —— 创建/上传评估数据集。

    参数：
    - name: 数据集名称
    - description: 描述（可选）
    - samples: 样本列表 [{id, input, expected_output, category, tags}]
    """
    import json
    from pathlib import Path
    try:
        name = body.get("name", "")
        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        samples = body.get("samples", [])
        if not samples:
            h._error(400, "缺少 samples 字段", "INVALID_PARAM")
            return

        datasets_dir = Path("data") / "eval_datasets"
        datasets_dir.mkdir(parents=True, exist_ok=True)
        dataset_path = datasets_dir / f"{name}.jsonl"

        with open(dataset_path, "w", encoding="utf-8") as f:
            for i, sample in enumerate(samples):
                sample.setdefault("id", f"{name}_{i}")
                f.write(json.dumps(sample, ensure_ascii=False) + "\n")

        h._success({
            "name": name,
            "sample_count": len(samples),
            "path": str(dataset_path),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_datasets_list(h):
    """GET /api/eval/datasets —— 列出评估数据集（分页、搜索）。"""
    from pathlib import Path
    try:
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(100, max(1, int((q.get("page_size") or ["20"])[0])))
        search = (q.get("q") or [""])[0]

        datasets_dir = Path("data") / "eval_datasets"
        datasets = []
        if datasets_dir.exists():
            for f in datasets_dir.glob("*.jsonl"):
                name = f.stem
                if search and search.lower() not in name.lower():
                    continue
                # 统计样本数
                sample_count = 0
                try:
                    with open(f, "r", encoding="utf-8") as fp:
                        sample_count = sum(1 for _ in fp)
                except Exception:
                    pass
                datasets.append({
                    "name": name,
                    "path": str(f),
                    "size": f.stat().st_size,
                    "sample_count": sample_count,
                    "created_at": f.stat().st_ctime,
                })

        total = len(datasets)
        start = (page - 1) * page_size
        end = start + page_size
        page_datasets = datasets[start:end]

        h._success({
            "items": page_datasets,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_report_delete(h, report_name: str):
    """DELETE /api/eval/reports/{name} —— 删除评估报告。"""
    from pathlib import Path
    try:
        report_path = Path("data") / "eval_reports" / f"{report_name}.json"
        if not report_path.exists():
            h._error(404, f"报告不存在: {report_name}", "NOT_FOUND")
            return
        report_path.unlink()
        h._success({"name": report_name, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_dataset_delete(h, dataset_name: str):
    """DELETE /api/eval/datasets/{name} —— 删除评估数据集。"""
    from pathlib import Path
    try:
        dataset_path = Path("data") / "eval_datasets" / f"{dataset_name}.jsonl"
        if not dataset_path.exists():
            h._error(404, f"数据集不存在: {dataset_name}", "NOT_FOUND")
            return
        dataset_path.unlink()
        h._success({"name": dataset_name, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_reports_prefix_get(h, remaining: str):
    """GET /api/eval/reports/{name} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少报告名称", "INVALID_PARAM")
        return
    handle_eval_report_detail(h, parts[0])


def handle_eval_reports_prefix_delete(h, remaining: str):
    """DELETE /api/eval/reports/{name} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少报告名称", "INVALID_PARAM")
        return
    handle_eval_report_delete(h, parts[0])


def handle_eval_datasets_prefix_delete(h, remaining: str):
    """DELETE /api/eval/datasets/{name} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少数据集名称", "INVALID_PARAM")
        return
    handle_eval_dataset_delete(h, parts[0])


def handle_eval_reports(h):
    """GET /api/eval/reports —— 列出评估报告（支持分页和搜索）。

    参数：
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 50）
    - q: 搜索关键词（可选）
    """
    try:
        from pathlib import Path
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(500, max(1, int((q.get("page_size") or ["50"])[0])))
        search = (q.get("q") or [""])[0].lower()
        reports_dir = Path("data") / "eval_reports"
        reports = []
        if reports_dir.exists():
            for f in reports_dir.glob("*.json"):
                reports.append({"name": f.stem, "path": str(f), "size": f.stat().st_size})
        # 搜索过滤
        if search:
            reports = [r for r in reports if search in r["name"].lower()]
        total = len(reports)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_reports = reports[start:end]
        h._success({
            "reports": page_reports,
            "count": len(page_reports),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
