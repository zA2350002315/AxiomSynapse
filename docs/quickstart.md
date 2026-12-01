# AxiomSynapse 快速上手（5 分钟）

## 1. 安装



```
\# 克隆项目

git clone https://github.com/zA2350002315/AxiomSynapse.git

cd AxiomSynapse

\# 创建虚拟环境

python -m venv .venv

source .venv/bin/activate  # Windows: .venv\Scripts\activate

\# 安装依赖

pip install --require-hashes -r requirements-lock.txt
pip install --no-deps -e .
```

## 2. 配置

复制环境变量示例文件：



```
cp .env.example .env
```

编辑 `.env` 文件，配置你的 API 密钥：



```
\# 默认模型

SA\_DEFAULT\_MODEL=ark/glm-5.3-flash

\# API 密钥

DEEPSEEK\_API\_KEY=your-deepseek-api-key

OPENAI\_API\_KEY=your-openai-api-key

\# 服务配置

SA\_HOST=0.0.0.0

SA\_PORT=8765

SA\_LOG\_LEVEL=info
```

## 3. 启动服务



```
\# 推荐：launcher 管理（启动 / 停止 / 重启 / 状态）

python launcher.py start      # 启动

python launcher.py stop       # 停止

python launcher.py restart    # 重启

python launcher.py status     # 查看状态

\# 或直接启动（默认启用全部集成）

python start\_with\_integrations.py

\# 或使用 Docker

docker-compose -f deploy/docker-compose.yml up -d
```

服务启动后：



* Web 控制台：[http://localhost:8765](http://localhost:8765)

* FastAPI 自动文档：[http://localhost:8765/docs](http://localhost:8765/docs)

* WebSocket 事件总线：`ws://localhost:8765/ws`

## 4. 快速使用

### 命令行

依赖安装完成后可直接使用 CLI，无需启动 Web 服务：

```bash
ax "你好"
ax --list-sessions
ax --session cli-12345678 "继续上次的对话"
```

不带消息运行 `ax` 会进入交互模式。输入 `/help` 查看会话和工作目录命令；工具审批会逐项询问，运行中按 `Ctrl+C` 中止。

### 4.1 简单对话



```
from app.agent\_engine import ToolAgent

\# 创建 Agent

agent = ToolAgent()

\# 运行对话

result = await agent.run("test-session", "你好，请介绍一下你自己")

print(result\["reply"])
```

### 4.2 工具调用



```
from app.agent\_engine import ToolAgent

agent = ToolAgent()

\# Agent 会自动调用工具

result = await agent.run("test-session", "帮我搜索一下今天的天气")

print("回复:", result\["reply"])

print("使用的工具:", result\["tools\_used"])
```

### 4.3 多轮对话



```
from app.agent\_engine import ToolAgent

agent = ToolAgent()

\# 第一轮

await agent.run("session-1", "我叫小明")

\# 第二轮（Agent 会记住上下文）

result = await agent.run("session-1", "我叫什么名字？")

print(result\["reply"])  # 你叫小明
```

## 5. 核心概念

### 5.1 图执行引擎

AxiomSynapse 基于图执行引擎，核心流程：



```
planner\_node → llm\_node → (敏感工具) approval\_node → tool\_node → llm\_node → final\_node
```

### 5.2 工具系统



* **内置工具**：文件操作、Shell 执行、HTTP 请求、数据库查询等

* **MCP 工具**：支持 Model Context Protocol 外部工具

* **自定义工具**：通过装饰器注册自定义工具

### 5.3 人机协同（HITL）

敏感工具调用会自动暂停，等待人工审批：



```
\# 审批模式：default / approve\_all / reject\_all

agent.hitl\_mode = "default"
```

## 6. 下一步



* [架构详解](./architecture.md) - 深入了解系统架构

* [自定义工具](./how-to/custom-tools.md) - 学习如何创建自定义工具

* [多智能体编排](./how-to/multi-agent.md) - 使用多智能体编排模式

* [RAG 集成](./how-to/rag-integration.md) - 集成检索增强生成

* [生产部署](./how-to/production-deployment.md) - 部署到生产环境

* [API 参考](./api/README.md) - 完整 API 文档

## 7. 常见问题

**Q: 如何切换模型？**

A: 设置环境变量 `SA_DEFAULT_MODEL`，或在代码中指定 `agent.model = "gpt-4"`。

**Q: 如何添加自定义工具？**

A: 参考 [自定义工具指南](./how-to/custom-tools.md)。

**Q: 支持哪些向量数据库？**

A: 支持 Memory（内存）、Chroma、Qdrant，可通过 `SA_VECTOR_BACKEND` 配置。

**Q: 如何查看日志？**

A: 访问 `http://localhost:8765/api/logs` 查看运行日志，或查看 `logs/` 目录下的日志文件。

**Q: 支持本地大模型吗？**

A: 支持。下载 llama-server Windows 版放到 `data/bin/llama-server.exe`，在模型配置中添加 OpenAI 兼容端点（默认 `http://127.0.0.1:8080/v1`），即可调用本地或局域网另一台机器的模型。

**Q: 上下文太长怎么办？**

A: 系统自动管理：超过阈值触发摘要压缩（LLM 蒸馏 ≤300 字），超长工具输出自动落盘 + read\_tool\_output 回读，预算 200K token，聊天界面顶部有实时用量进度条。
