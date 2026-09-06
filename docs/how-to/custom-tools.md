# 自定义工具指南

## 1. 基础概念

SynapseAxiom 的工具系统基于 OpenAI Function Calling 协议，工具通过 JSON Schema 描述参数，LLM 自动决定是否调用工具。

## 2. 创建简单工具

### 2.1 使用装饰器注册



```
from app.tools\_builtin import register\_tool

@register\_tool(

&#x20;   "calculate\_bmi",

&#x20;   description="计算 BMI（身体质量指数）",

)

def calculate\_bmi(weight\_kg: float, height\_m: float) -> str:

&#x20;   """

&#x20;   计算 BMI 指数。

&#x20;   Args:

&#x20;       weight\_kg: 体重（千克）

&#x20;       height\_m: 身高（米）

&#x20;   Returns:

&#x20;       BMI 计算结果和分类

&#x20;   """

&#x20;   if height\_m <= 0:

&#x20;       return "错误：身高必须大于 0"

&#x20;   if weight\_kg <= 0:

&#x20;       return "错误：体重必须大于 0"

&#x20;   bmi = weight\_kg / (height\_m \*\* 2)

&#x20;   if bmi < 18.5:

&#x20;       category = "偏瘦"

&#x20;   elif bmi < 24:

&#x20;       category = "正常"

&#x20;   elif bmi < 28:

&#x20;       category = "偏胖"

&#x20;   else:

&#x20;       category = "肥胖"

&#x20;   return f"BMI: {bmi:.1f}\n分类: {category}"
```

### 2.2 手动注册



```
from app.tools\_builtin import ToolRegistry

def my\_tool(param1: str, param2: int = 0) -> str:

&#x20;   return f"result: {param1} {param2}"

registry = ToolRegistry()

registry.register(

&#x20;   name="my\_tool",

&#x20;   func=my\_tool,

&#x20;   description="我的自定义工具",

&#x20;   parameters={

&#x20;       "type": "object",

&#x20;       "properties": {

&#x20;           "param1": {"type": "string", "description": "参数1"},

&#x20;           "param2": {"type": "integer", "description": "参数2", "default": 0},

&#x20;       },

&#x20;       "required": \["param1"],

&#x20;   },

)
```

## 3. 异步工具



```
import asyncio

from app.tools\_builtin import register\_tool

@register\_tool("fetch\_data", description="从远程 API 获取数据")

async def fetch\_data(url: str) -> str:

&#x20;   """

&#x20;   异步获取 URL 内容。

&#x20;   Args:

&#x20;       url: 目标 URL

&#x20;   Returns:

&#x20;       URL 内容

&#x20;   """

&#x20;   import aiohttp

&#x20;   async with aiohttp.ClientSession() as session:

&#x20;       async with session.get(url) as response:

&#x20;           return await response.text()
```

## 4. 工具分类和分组



```
from app.tools\_builtin import register\_tool

\# 工具可以通过 tags 分类

@register\_tool(

&#x20;   "web\_search",

&#x20;   description="搜索网页",

&#x20;   tags=\["web", "search"],

&#x20;   group="web\_tools",

)

def web\_search(query: str) -> str:

&#x20;   # 搜索逻辑

&#x20;   return f"搜索结果: {query}"
```

## 5. 敏感工具和 HITL

标记为敏感的工具会触发人工审批：



```
from app.tools\_builtin import register\_tool

@register\_tool(

&#x20;   "delete\_file",

&#x20;   description="删除文件（敏感操作）",

&#x20;   sensitive=True,  # 标记为敏感工具

)

def delete\_file(filepath: str) -> str:

&#x20;   import os

&#x20;   os.remove(filepath)

&#x20;   return f"已删除: {filepath}"
```

## 6. 工具缓存



```
from app.tools\_builtin import register\_tool

@register\_tool(

&#x20;   "get\_weather",

&#x20;   description="获取天气",

&#x20;   cache\_ttl=300,  # 缓存 5 分钟

)

def get\_weather(city: str) -> str:

&#x20;   # 调用天气 API

&#x20;   return f"{city} 天气: 晴 25°C"
```

## 7. MCP 外部工具

SynapseAxiom 支持 Model Context Protocol (MCP) 外部工具：



```
from app.mcp\_client import MCPClient

\# 连接 MCP 服务器

mcp = MCPClient("http://localhost:3000/mcp")

tools = await mcp.list\_tools()

\# 注册到 ToolAgent

agent = ToolAgent()

for tool in tools:

&#x20;   agent.registry.register\_mcp\_tool(tool, mcp)
```

## 8. 工具最佳实践

### 8.1 命名规范



* 使用小写字母和下划线

* 动词开头（如 `get_`, `create_`, `delete_`）

* 简洁明了

### 8.2 描述规范



* 清晰说明工具的用途

* 说明何时应该使用此工具

* 说明参数的含义和约束

### 8.3 参数规范



* 使用类型注解

* 提供默认值（可选参数）

* 添加参数描述

### 8.4 返回值规范



* 返回字符串（LLM 更容易理解）

* 包含关键信息

* 错误时返回明确的错误信息

## 9. 调试工具



```
from app.tools\_builtin import ToolRegistry

registry = ToolRegistry()

\# 列出所有工具

tools = registry.list\_tools()

for tool in tools:

&#x20;   print(f"{tool.name}: {tool.description}")

\# 查看工具 Schema

schema = registry.get\_schema("my\_tool")

print(schema)

\# 手动调用工具

result = registry.execute("my\_tool", {"param1": "test"})

print(result)
```

## 10. 相关文档



* [架构详解](../architecture.md) - 了解工具系统在整体架构中的位置

* [生产部署](./production-deployment.md) - 部署包含自定义工具的应用

* [API 参考](../api/README.md) - 完整的工具 API 文档