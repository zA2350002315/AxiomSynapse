"""
全量接口功能测试脚本
用法：.venv\\Scripts\\python.exe scripts/test_all_apis.py
"""
import urllib.request
import json
import sys
import os

BASE = os.environ.get("API_BASE", "http://127.0.0.1:8765")
TIMEOUT = 15
results = []

def api_call(method, path, body=None, timeout=TIMEOUT):
    """通用 API 调用"""
    try:
        url = f"{BASE}{path}"
        data = json.dumps(body).encode("utf-8") if body else None
        req = urllib.request.Request(url, data=data, method=method)
        if body:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
                payload = parsed.get("data", parsed)
                return status, payload, parsed.get("error", ""), ""
            except:
                return status, raw, "", "JSON 解析失败"
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode("utf-8", errors="replace"))
            return e.code, None, err_body.get("error", str(e)), ""
        except:
            return e.code, None, str(e), ""
    except Exception as e:
        return 0, None, str(e), ""

def test(name, method, path, body=None, expect_status=200, expect_fields=None, timeout=TIMEOUT):
    """测试单个接口"""
    status, payload, error, parse_err = api_call(method, path, body, timeout)
    
    missing = []
    if expect_fields and isinstance(payload, dict):
        for f in expect_fields:
            if f not in payload:
                missing.append(f)
    
    ok = (status == expect_status) and not missing and not parse_err
    
    results.append({
        "name": name,
        "method": method,
        "path": path,
        "status": status,
        "ok": ok,
        "missing_fields": missing,
        "error": error[:150] if error else "",
        "parse_error": parse_err,
    })
    
    symbol = "✅" if ok else "❌"
    detail = f" status={status}"
    if missing:
        detail += f" missing={missing}"
    if error:
        detail += f" error={error[:80]}"
    print(f"  {symbol} {name} [{method} {path}]{detail}")
    return ok, payload

def main():
    print("="*70)
    print(f"全量接口功能测试  BASE={BASE}")
    print("="*70)

    # ========== 1. 系统基础 ==========
    print("\n【1. 系统基础】")
    test("健康检查", "GET", "/api/health", expect_fields=["status", "uptime_sec"])
    test("性能状态", "GET", "/api/performance", expect_fields=["cache", "pool"])
    test("运行日志", "GET", "/api/logs")
    test("执行轨迹", "GET", "/api/trace")

    # ========== 2. 模型与配置 ==========
    print("\n【2. 模型与配置】")
    test("模型列表", "GET", "/api/models", expect_fields=["models"])
    test("模型配置", "GET", "/api/models-config", expect_fields=["models"])
    test("系统设置", "GET", "/api/settings", expect_fields=["max_steps"])
    test("Worker 列表", "GET", "/api/workers", expect_fields=["workers"])
    test("自动化列表", "GET", "/api/automations", expect_fields=["automations"])
    test("图片配置", "GET", "/api/image-config")

    # ========== 3. 工具与技能 ==========
    print("\n【3. 工具与技能】")
    test("工具列表", "GET", "/api/tools", expect_fields=["tools"])
    test("技能列表", "GET", "/api/skills", expect_fields=["skills"])
    test("插件列表", "GET", "/api/plugins", expect_fields=["plugins"])
    test("MCP 列表", "GET", "/api/mcp", expect_fields=["servers"])
    test("连接器市场", "GET", "/api/market", expect_fields=["items"])
    test("程序注册表", "GET", "/api/program")
    test("插件管理器", "GET", "/api/plugins/manager", expect_fields=["plugins"])

    # ========== 4. 记忆系统 ==========
    print("\n【4. 记忆系统】")
    test("记忆摘要", "GET", "/api/memory/brief")
    test("记忆场景", "GET", "/api/memory/scenes", expect_fields=["scenes"])
    test("记忆列表", "GET", "/api/memories", expect_fields=["memories"])
    test("记忆链接", "GET", "/api/memory/links", expect_fields=["links"])
    test("反馈列表", "GET", "/api/feedback", expect_fields=["counts"])
    test("搜索", "GET", "/api/search")

    # ========== 5. 会话与产物 ==========
    print("\n【5. 会话与产物】")
    test("会话列表", "GET", "/api/sessions", expect_fields=["threads"])
    test("产物列表", "GET", "/api/artifacts", expect_fields=["items"])
    test("产物分类", "GET", "/api/artifacts/categories", expect_fields=["categories"])
    test("会话回放", "GET", "/api/replays", expect_fields=["sessions"])
    test("任务列表", "GET", "/api/tasks", expect_fields=["tasks"])

    # ========== 6. A2A ==========
    print("\n【6. A2A 伙伴】")
    test("A2A 目录", "GET", "/api/a2a", expect_fields=["agents"])
    test("A2A 收件箱", "GET", "/api/a2a/inbox", expect_fields=["items"])

    # ========== 7. RAG ==========
    print("\n【7. RAG 知识库】")
    test("RAG 文档列表", "GET", "/api/rag/documents", expect_fields=["documents"])

    # ========== 8. 多智能体编排 ==========
    print("\n【8. 多智能体编排】")
    test("编排 Agent 列表", "GET", "/api/orchestration/agents", expect_fields=["agents"])
    test("编排模式", "GET", "/api/orchestration/modes", expect_fields=["modes"])
    test("编排历史", "GET", "/api/orchestration/history", expect_fields=["items"])

    # ========== 9. 评估框架 ==========
    print("\n【9. 评估框架】")
    test("评估数据集", "GET", "/api/eval/datasets", expect_fields=["datasets"])
    test("评估报告", "GET", "/api/eval/reports", expect_fields=["reports"])

    # ========== 10. 安全与合规 ==========
    print("\n【10. 安全与合规】")
    test("RBAC 角色", "GET", "/api/security/rbac", expect_fields=["roles"])
    test("API 密钥列表", "GET", "/api/security/api-keys", expect_fields=["keys"])
    test("审计日志", "GET", "/api/security/audit", expect_fields=["logs"])
    test("持久化任务", "GET", "/api/durable/tasks", expect_fields=["tasks"])

    # ========== 11. 错误处理 ==========
    print("\n【11. 错误处理】")
    test("错误分类", "GET", "/api/errors/categories", expect_fields=["categories"])
    test("错误代码", "GET", "/api/errors/codes", expect_fields=["codes"])

    # ========== 12. POST 接口（使用正确请求体） ==========
    print("\n【12. POST 接口功能测试】")

    # 设置操作
    test("更新设置", "POST", "/api/settings", {"max_steps": 25})

    # Worker 操作
    test("创建 Worker", "POST", "/api/workers",
         {"id": "test-worker-001", "name": "Test Worker", "model": "ark/glm-5.3-flash", "prompt": "You are a test worker.", "enabled": True},
         expect_fields=["worker"])

    # 自动化操作
    test("创建自动化", "POST", "/api/automations",
         {"id": "test-auto-001", "name": "test_automation", "prompt": "test", "schedule": "every:30m", "enabled": True})

    # 技能操作
    test("创建技能", "POST", "/api/skills",
         {"name": "test-skill-001", "body": "---\nname: test-skill\ndescription: A test skill\n---\n# Test Skill\nThis is a test."},
         expect_fields=["skill"])

    # MCP 操作
    test("添加 MCP", "POST", "/api/mcp",
         {"name": "test-mcp-001", "command": "echo", "args": ["test"], "enabled": False},
         expect_fields=["ok"])

    # 记忆操作
    test("记忆合成", "POST", "/api/memory/synthesize", {"thread_id": "test"}, timeout=60)
    test("重建记忆链接", "POST", "/api/memory/rebuild-links", {"thread_id": "test"})

    # 评估运行（echo agent，不调用 LLM）
    test("运行评估（echo）", "POST", "/api/eval/run",
         {"agent_type": "echo", "max_samples": 2},
         expect_fields=["report"], timeout=30)

    # 评估数据集创建
    test("创建评估数据集", "POST", "/api/eval/datasets",
         {"name": "test-dataset-001", "description": "test",
          "samples": [{"input": "test", "expected": "test"}]})

    # API 密钥创建
    test("创建 API 密钥", "POST", "/api/security/api-keys",
         {"name": "test-key-001", "scopes": ["read"]},
         expect_fields=["key_id"])

    # 持久化任务创建
    test("创建持久化任务", "POST", "/api/durable/tasks",
         {"name": "test-task-001", "payload": {"test": True}},
         expect_fields=["task"])

    # Schema 验证
    test("Schema 验证", "POST", "/api/schema/validate",
         {"schema": {"type": "object", "properties": {}}, "data": {"test": True}},
         expect_fields=["valid"])

    # 错误分类
    test("错误分类", "POST", "/api/errors/classify",
         {"error_type": "Test error message"},
         expect_fields=["category"])

    # 审计清理
    test("审计日志清理", "POST", "/api/security/audit/cleanup", {"days": 30})

    # 多智能体编排运行
    test("多智能体编排运行", "POST", "/api/orchestration/run",
         {"mode": "parallel", "agents": ["echo"], "task": "test", "agent_type": "echo"},
         expect_fields=["id"], timeout=30)

    # ========== 13. DELETE 接口（只测试接口存在，不实际删除） ==========
    print("\n【13. DELETE 接口（测试接口存在，返回 400/404 正常）】")
    delete_endpoints = [
        "/api/a2a", "/api/tasks", "/api/plugins", "/api/mcp",
        "/api/market", "/api/image-config", "/api/automations",
        "/api/models-config", "/api/memories",
    ]
    for path in delete_endpoints:
        status, _, error, _ = api_call("DELETE", path)
        # DELETE 接口需要 ID，返回 400/404 是正常的
        ok = status in (200, 400, 404)
        results.append({
            "name": f"DELETE {path}",
            "method": "DELETE",
            "path": path,
            "status": status,
            "ok": ok,
            "missing_fields": [],
            "error": error[:100] if error else "",
            "parse_error": "",
        })
        symbol = "✅" if ok else "❌"
        print(f"  {symbol} DELETE {path} status={status}")

    # ========== 输出结果 ==========
    print("\n" + "="*70)
    print("测试结果汇总")
    print("="*70)

    total = len(results)
    passed = sum(1 for r in results if r["ok"])
    failed = total - passed

    print(f"\n总计: {total} 个接口")
    print(f"通过: {passed} 个")
    print(f"失败: {failed} 个")
    print(f"通过率: {passed/total*100:.1f}%")

    if failed > 0:
        print(f"\n{'='*70}")
        print("失败的接口详情：")
        print(f"{'='*70}")
        for r in results:
            if not r["ok"]:
                print(f"\n  [{r['method']}] {r['path']}")
                print(f"    名称: {r['name']}")
                print(f"    状态: {r['status']}")
                if r["missing_fields"]:
                    print(f"    缺少字段: {r['missing_fields']}")
                if r["error"]:
                    print(f"    错误: {r['error'][:150]}")
                if r["parse_error"]:
                    print(f"    解析错误: {r['parse_error']}")

    # 保存完整结果
    output_dir = os.path.join(os.path.dirname(__file__), "..", "test_results")
    os.makedirs(output_dir, exist_ok=True)
    output_file = os.path.join(output_dir, "api_test_results.json")
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump({
            "total": total,
            "passed": passed,
            "failed": failed,
            "pass_rate": f"{passed/total*100:.1f}%",
            "results": results,
        }, f, ensure_ascii=False, indent=2)

    print(f"\n完整结果已保存到 {output_file}")
    return 0 if failed == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
