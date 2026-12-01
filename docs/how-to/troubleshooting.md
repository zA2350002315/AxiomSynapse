# 故障排查指南

## 1. 启动问题

### 1.1 服务启动失败

**症状：** 服务无法启动，报错或立即退出。

**排查步骤：**

1. **查看日志**
   ```bash
   # Docker Compose
   docker-compose logs app

   # Systemd
   journalctl -u axiom-synapse -n 100

   # 直接运行
   python start_with_integrations.py
   ```

2. **检查环境变量**
   ```bash
   # 检查必需的环境变量
   echo $SA_DEFAULT_MODEL
   echo $DEEPSEEK_API_KEY
   echo $OPENAI_API_KEY
   ```

3. **检查端口占用**
   ```bash
   # Linux/macOS
   lsof -i :8765
   netstat -tlnp | grep 8765

   # Windows
   netstat -ano | findstr :8765
   ```

4. **检查依赖安装**
   ```bash
   pip list | grep -E "fastapi|uvicorn|pydantic"
   ```

**常见原因：**
- 端口被占用 → 修改 `SA_PORT` 或停止占用进程
- API 密钥无效 → 检查密钥是否正确
- 依赖缺失 → 重新安装 `pip install --require-hashes -r requirements-lock.txt`
- 配置文件错误 → 检查 `.env` 文件格式

### 1.2 导入错误

**症状：** `ModuleNotFoundError` 或 `ImportError`。

**解决方法：**

```bash
# 确认在项目根目录
cd /path/to/axiom-synapse

# 确认虚拟环境已激活
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# 重新安装依赖
pip install --require-hashes -r requirements-lock.txt

# 检查 Python 路径
python -c "import sys; print(sys.path)"
```

## 2. LLM 调用问题

### 2.1 API 调用失败

**症状：** LLM 调用返回错误或超时。

**排查步骤：**

1. **检查 API 密钥**
   ```bash
   # 测试 API 密钥
   curl https://api.deepseek.com/v1/models \
     -H "Authorization: Bearer $DEEPSEEK_API_KEY"
   ```

2. **检查网络连接**
   ```bash
   # 测试 API 端点连通性
   curl -v https://api.deepseek.com
   ping api.deepseek.com
   ```

3. **检查配额和余额**
   - 登录 API 服务商控制台
   - 检查账户余额和配额

4. **增加超时时间**
   ```env
   SA_NODE_TIMEOUT=120
   SA_TOOL_TIMEOUT=60
   ```

**常见错误：**

| 错误 | 原因 | 解决方法 |
|------|------|----------|
| 401 Unauthorized | API 密钥无效 | 检查密钥是否正确 |
| 429 Too Many Requests | 频率限制 | 降低请求频率，增加重试 |
| 500 Internal Server Error | 服务端错误 | 稍后重试，联系服务商 |
| Timeout | 网络超时 | 增加超时时间，检查网络 |

### 2.2 模型输出质量差

**症状：** 模型输出不相关、重复或无意义。

**解决方法：**

1. **优化系统提示词**
   ```python
   agent.system_prompt = """你是一个专业的助手。
   请准确、简洁地回答问题。
   如果不确定，请说明。"""
   ```

2. **调整温度参数**
   ```python
   # 创造性任务：高温度 (0.7-1.0)
   # 分析任务：低温度 (0.1-0.3)
   agent.temperature = 0.3
   ```

3. **增加上下文**
   - 使用 RAG 检索相关上下文
   - 提供示例（few-shot learning）

4. **切换模型**
   ```env
   SA_DEFAULT_MODEL=gpt-4
   ```

## 3. 工具调用问题

### 3.1 工具不被调用

**症状：** LLM 应该调用工具但直接返回文本答案。

**解决方法：**

1. **检查工具是否注册**
   ```python
   tools = agent.registry.list_tools()
   print([t.name for t in tools])
   ```

2. **优化工具描述**
   ```python
   @register_tool(
       "web_search",
       description="搜索互联网获取最新信息。当需要实时数据、新闻、或模型知识截止后的信息时使用。",
   )
   def web_search(query: str) -> str:
       ...
   ```

3. **在提示词中明确要求使用工具**
   ```python
   agent.system_prompt += "\n\n请优先使用工具获取准确信息。"
   ```

### 3.2 工具执行失败

**症状：** 工具调用返回错误。

**排查步骤：**

1. **检查工具参数**
   - 确认参数类型正确
   - 确认必填参数已提供

2. **手动测试工具**
   ```python
   result = agent.registry.execute("tool_name", {"param": "value"})
   print(result)
   ```

3. **检查权限和路径**
   - 文件操作工具：检查文件路径和权限
   - Shell 工具：检查命令是否允许执行
   - HTTP 工具：检查网络连接和 URL

### 3.3 敏感工具审批

**症状：** 工具调用被暂停，等待审批。

**解决方法：**

1. **通过 API 审批**
   ```bash
   curl -X POST http://localhost:8765/api/approve \
     -H "Content-Type: application/json" \
     -d '{"thread_id": "session-1", "approved": true}'
   ```

2. **调整 HITL 模式**
   ```env
   # 全部审批
   SA_HITL_MODE=approve_all

   # 全部拒绝
   SA_HITL_MODE=reject_all

   # 默认（仅敏感工具）
   SA_HITL_MODE=default
   ```

3. **配置敏感工具名单**
   ```python
   agent.sensitive = {"run_shell", "delete_file", "write_file"}
   ```

## 4. 记忆和检索问题

### 4.1 记忆检索不到相关内容

**症状：** RAG 检索返回不相关或空结果。

**解决方法：**

1. **检查文档是否已添加**
   ```python
   count = rag.vector_store.count()
   print(f"文档数: {count}")
   ```

2. **调整分块策略**
   ```python
   from app.rag import create_chunker

   # 减小块大小，增加重叠
   chunker = create_chunker("recursive", chunk_size=256, overlap=50)
   ```

3. **启用混合检索**
   ```python
   rag = create_rag_pipeline(use_hybrid=True, top_k=10)
   ```

4. **启用查询改写**
   ```python
   result = rag.search("查询", rewrite=True)
   ```

5. **检查嵌入模型**
   ```bash
   # 测试嵌入模型
   python -c "from app.embed_client import get_embedder; e = get_embedder(); print(e.embed(['test']))"
   ```

### 4.2 记忆丢失

**症状：** 重启后记忆消失。

**解决方法：**

1. **使用持久化存储**
   ```env
   SA_VECTOR_BACKEND=chroma
   SA_CHROMA_PERSIST_DIR=./data/chroma
   ```

2. **定期备份**
   ```bash
   # 备份记忆数据
   tar czf memory-backup-$(date +%Y%m%d).tar.gz ./data
   ```

3. **检查存储路径权限**
   ```bash
   ls -la ./data
   chmod -R 755 ./data
   ```

## 5. 性能问题

### 5.1 响应慢

**症状：** 请求响应时间过长。

**排查步骤：**

1. **查看指标**
   ```bash
   curl http://localhost:8765/metrics | grep request_duration
   ```

2. **分析瓶颈**
   - LLM 调用慢 → 检查网络，切换模型
   - 工具执行慢 → 优化工具实现，增加超时
   - 检索慢 → 使用更快的向量存储，减少 top_k

3. **增加并发**
   ```env
   SA_WORKERS=4
   SA_MAX_BG_TASKS=32
   ```

4. **启用缓存**
   ```env
   SA_TOOL_CACHE_TTL=300
   ```

### 5.2 内存占用高

**症状：** 内存占用持续增长。

**解决方法：**

1. **限制会话历史**
   ```python
   agent.max_history_tokens = 4000
   ```

2. **启用记忆蒸馏**
   ```env
   SA_MEMORY_DISTILL=true
   SA_MEM_CONV_DISTILL=10
   ```

3. **减少后台任务**
   ```env
   SA_MAX_BG_TASKS=8
   ```

4. **定期重启**
   - 使用 Systemd 或 Kubernetes 自动重启
   - 配置内存限制和 OOM 策略

### 5.3 CPU 占用高

**症状：** CPU 使用率持续 100%。

**解决方法：**

1. **限制工作进程数**
   ```env
   SA_WORKERS=2
   ```

2. **使用本地模型时限制线程**
   ```env
   OMP_NUM_THREADS=4
   ```

3. **检查死循环**
   - 查看日志是否有循环调用
   - 增加循环防护 `SA_EXPLORE_NUDGE=6`

## 6. 多智能体编排问题

### 6.1 编排执行失败

**症状：** 多智能体编排返回错误。

**排查步骤：**

1. **检查 Agent 配置**
   ```python
   for agent in agents:
       print(f"{agent.name}: remote={agent.is_remote}")
   ```

2. **检查远程 Agent 连通性**
   ```bash
   curl http://remote-agent:8765/healthz
   ```

3. **查看详细错误**
   ```python
   result = await orch.run("task")
   print("错误:", result.errors)
   print("各 Agent 结果:", result.agent_results)
   ```

### 6.2 远程 Agent 调用超时

**症状：** A2A 远程调用超时。

**解决方法：**

1. **增加超时时间**
   ```python
   from app.a2a_client import A2AClient
   client = A2AClient(url, timeout=120)
   ```

2. **检查网络延迟**
   ```bash
   ping remote-agent
   traceroute remote-agent
   ```

3. **使用本地 Agent 替代**
   - 对于简单任务，优先使用本地 Agent
   - 远程 Agent 适合复杂的、专用的任务

## 7. 部署问题

### 7.1 Docker 容器启动失败

**症状：** Docker 容器启动后立即退出。

**排查步骤：**

1. **查看容器日志**
   ```bash
   docker logs axiom-synapse
   docker-compose logs app
   ```

2. **检查镜像构建**
   ```bash
   docker build -f deploy/Dockerfile -t axiom-synapse .
   ```

3. **检查环境变量**
   ```bash
   docker-compose config
   ```

4. **检查端口映射**
   ```yaml
   ports:
     - "8765:8765"  # 确保主机端口未被占用
   ```

### 7.2 Kubernetes Pod 重启

**症状：** Pod 频繁重启（CrashLoopBackOff）。

**排查步骤：**

1. **查看 Pod 状态**
   ```bash
   kubectl get pods -n synapse
   kubectl describe pod <pod-name> -n synapse
   ```

2. **查看容器日志**
   ```bash
   kubectl logs <pod-name> -n synapse
   kubectl logs <pod-name> -n synapse --previous  # 查看上一次崩溃的日志
   ```

3. **检查资源限制**
   ```yaml
   resources:
     requests:
       cpu: 500m
       memory: 512Mi
     limits:
       cpu: 2000m
       memory: 2Gi
   ```

4. **检查健康检查**
   ```bash
   # 手动测试健康检查端点
   kubectl exec -it <pod-name> -n synapse -- curl http://localhost:8765/healthz
   ```

## 8. 日志和调试

### 8.1 启用调试日志

```env
SA_LOG_LEVEL=debug
SA_DEBUG=true
```

### 8.2 查看运行日志

```bash
# API 日志
curl http://localhost:8765/api/logs?limit=100

# 文件日志
tail -f logs/axiom-synapse.log

# Docker 日志
docker-compose logs -f app
```

### 8.3 性能分析

```python
import cProfile

profiler = cProfile.Profile()
profiler.enable()

# 运行你的代码
result = await agent.run("session", "test")

profiler.disable()
profiler.print_stats(sort="cumulative")
```

## 9. 常见问题速查

### 9.1 MCP server 启动超时

**症状：** `MCPRPCError: MCP initialize 失败: 连接超时/关闭（server 无响应或已退出）`

**原因：** MCP 子进程启动慢或崩溃，initialize 握手超时。

**解决：**
1. 检查该 MCP server 的命令是否正确（`data/mcp_servers.json` 或设置面板）
2. 手动运行该命令验证是否能正常启动
3. 增加 MCP 启动超时（`SA_MCP_TIMEOUT=30`）
4. 持续失败的 server 会被自动下线（`_dead_groups`），不影响其他工具

### 9.2 多轮对话后 LLM HTTP 400 / 参数无效

**症状：** 新会话正常，多轮后报 `LLM HTTP 400: A parameter specified in the request is not valid`

**原因：** 上下文累积导致请求超限或参数异常。

**解决：**
1. 系统已自动做摘要压缩（超阈值时 LLM 蒸馏 ≤300 字摘要），检查聊天界面顶部上下文用量条
2. 确认模型支持的最大上下文长度（`ark/glm-5.3-flash` 支持 128K）
3. 工具参数校验已做激进类型转换（bool→int、None→兜底、枚举模糊匹配），invalid_params 不会触发工具锁

### 9.3 后端进程退出 / 端口无响应

**症状：** 前端全部 `ERR_CONNECTION_REFUSED`

**排查：**
```bash
python launcher.py status          # 查看是否在运行
python launcher.py restart         # 重启
# 查看崩溃原因：直接前台运行看报错
python start_with_integrations.py
```

**常见原因：**
- 代码语法错误 → 检查最近修改的文件
- 端口被占用 → `netstat -ano | findstr :8765`
- 依赖缺失 → `pip install --require-hashes -r requirements-lock.txt`

### 9.4 刷新页面后消息丢失

**症状：** 浏览器刷新后对话历史清空

**原因：** 前端 localStorage 与服务端会话状态不同步。

**解决：**
- 系统已做保守合并：本地有非空消息的会话保留并补传服务端
- active 会话即使为空也保留（防"会话不可用"误报）
- pagehide 事件双保险刷写 localStorage
- 如仍丢失，检查浏览器是否禁用了 localStorage

### 9.5 前端样式刷新后异常

**症状：** 刷新页面后样式错乱、功能异常

**原因：** 前端构建产物缓存（Vite hash 文件名变更后旧缓存失效）。

**解决：**
- 硬刷新（Ctrl+Shift+R）清除缓存
- 重新构建：`cd frontend && npm run build`
- 确认 `web/` 目录是最新构建产物

### 9.6 工具被锁定无法调用

**症状：** `工具「xxx」已被引擎锁定（失败重试/重复调用/语义循环）`

**说明：** 工具锁是保护机制，三档可配：
- weak：失败 5 次 / 同参 5 次 / 语义 7 次
- medium（默认）：4 / 4 / 6
- strict：3 / 3 / 5

**解决：**
- 在设置面板调整工具锁档位
- 换用其他工具或策略，不要反复调用同一失败工具
- `invalid_params`（参数校验失败）不触发锁定

## 10. 获取帮助

如果以上方法无法解决问题：

1. **查看完整文档**
   - [架构详解](./architecture.md)
   - [生产部署](./production-deployment.md)

2. **检查已知问题**
   - 查看 GitHub Issues
   - 查看变更日志

3. **提交 Issue**
   - 提供详细的错误信息
   - 提供复现步骤
   - 提供环境信息（OS、Python 版本、依赖版本）
   - 提供日志片段

## 11. 相关文档

- [快速上手](../quickstart.md)
- [架构详解](../architecture.md)
- [生产部署](./production-deployment.md)
- [自定义工具](./custom-tools.md)
- [多智能体编排](./multi-agent.md)
- [RAG 集成](./rag-integration.md)
