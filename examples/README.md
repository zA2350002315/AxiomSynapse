# AxiomSynapse 示例

本目录包含 AxiomSynapse 的可运行示例代码。

## 示例列表

| 示例 | 文件 | 说明 |
|------|------|------|
| 简单对话 | [01_simple_chat.py](./01_simple_chat.py) | 基本对话、多轮对话、会话管理 |
| 工具调用 | [02_tool_calling.py](./02_tool_calling.py) | 内置工具、自定义工具、HTTP 工具 |
| 多智能体编排 | [03_multi_agent.py](./03_multi_agent.py) | 顺序/并行/辩论/投票/层级编排 |
| RAG 检索 | [04_rag.py](./04_rag.py) | 文档分块、向量存储、检索、问答 |

## 运行示例

### 前置要求

1. 安装依赖
   ```bash
   pip install --require-hashes -r requirements-lock.txt
   pip install --no-deps -e .
   ```

2. 配置环境变量
   ```bash
   cp .env.example .env
   # 编辑 .env，配置 API 密钥
   ```

### 运行示例

```bash
# 简单对话
python examples/01_simple_chat.py

# 工具调用
python examples/02_tool_calling.py

# 多智能体编排
python examples/03_multi_agent.py

# RAG 检索
python examples/04_rag.py
```

## 示例说明

### 01_simple_chat.py

演示基本的对话功能：
- 创建 Agent
- 发送消息并获取回复
- 多轮对话（上下文记忆）
- 会话管理（不同 thread_id 隔离）

### 02_tool_calling.py

演示工具系统：
- 列出可用工具
- 注册自定义工具（BMI 计算器）
- 使用内置工具（HTTP 请求）
- 查看工具调用结果

### 03_multi_agent.py

演示多智能体编排：
- 顺序编排（Sequential）：A→B→C 流水线
- 并行编排（Parallel）：A/B/C 并行执行
- 辩论编排（Debate）：正方 vs 反方，裁判裁决
- 投票编排（Vote）：多 Agent 投票，多数决
- 层级编排（Hierarchical）：Manager 分解任务，Worker 执行
- 工厂函数创建编排器

### 04_rag.py

演示 RAG 流水线：
- 创建 RAG 流水线（内存存储 + 递归分块 + 简单重排）
- 添加文档到知识库
- 检索相关文档
- 分块策略对比（固定长度 vs 递归）
- 重排序策略说明
- 查询改写（原样 vs 扩展）

## 更多示例

查看 [文档目录](../docs/) 获取更多使用指南：
- [快速上手](../docs/quickstart.md)
- [架构详解](../docs/architecture.md)
- [自定义工具](../docs/how-to/custom-tools.md)
- [多智能体编排](../docs/how-to/multi-agent.md)
- [RAG 集成](../docs/how-to/rag-integration.md)
- [生产部署](../docs/how-to/production-deployment.md)
- [故障排查](../docs/how-to/troubleshooting.md)
