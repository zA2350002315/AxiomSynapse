# 自定义工具指南

## 1. 基础概念

AxiomSynapse 的工具系统基于 OpenAI Function Calling 协议，工具通过 JSON Schema 描述参数，LLM 自动决定是否调用工具。

## 2. 创建简单工具

### 2.1 使用装饰器注册


```
from app.tools_builtin import register_tool

@register_tool(

    "calculate_bmi",

    description="计算 BMI（身体质量指数）",

)

def calculate_bmi(weight_kg: float, height_m: float) -> str:

    """

    计算 BMI 指数。

    Args:

        weight_kg: 体重（千克）

        height_m: 身高（米）

    Returns:

        BMI 计算结果和分类

    """

    if height_m <= 0:

        return "错误：身高必须大于 0"

    if weight_kg <= 0:

        return "错误：体重必须大于 0"

    bmi = weight_kg / (height_m \*\* 2)

    if bmi < 18.5:

        category = "偏瘦"

    elif bmi < 24:

        category = "正常"

    elif bmi < 28:

        category = "偏胖"

    else:

        category = "肥胖"

    return f"BMI: {bmi:.1f}\n分类: {category}"
```

### 2.2 手动注册


```
from app.tools_builtin import ToolRegistry

def my_tool(param1: str, param2: int = 0) -> str:

    return f"result: {param1} {param2}"

registry = ToolRegistry()

registry.register(

    name="my_tool",

    func=my_tool,

    description="我的自定义工具",

    parameters={

        "type": "object",

        "properties": {

            "param1": {"type": "string", "description": "参数1"},

            "param2": {"type": "integer", "description": "参数2", "default": 0},

        },

        "required": ["param1"],

    },

)
```

## 3. 异步工具


```
import asyncio

from app.tools_builtin import register_tool

@register_tool("fetch_data", description="从远程 API 获取数据")

async def fetch_data(url: str) -> str:

    """

    异步获取 URL 内容。

    Args:

        url: 目标 URL

    Returns:

        URL 内容

    """

    import aiohttp

    async with aiohttp.ClientSession() as session:

        async with session.get(url) as response:

            return await response.text()
```

## 4. 工具分类和分组


```
from app.tools_builtin import register_tool

# 工具可以通过 tags 分类

@register_tool(

    "web_search",

    description="搜索网页",

    tags=["web", "search"],

    group="web_tools",

)

def web_search(query: str) -> str:

    # 搜索逻辑

    return f"搜索结果: {query}"
```

## 5. 敏感工具和 HITL

标记为敏感的工具会触发人工审批：


```
from app.tools_builtin import register_tool

@register_tool(

    "delete_file",

    description="删除文件（敏感操作）",

    sensitive=True,  # 标记为敏感工具

)

def delete_file(filepath: str) -> str:

    import os

    os.remove(filepath)

    return f"已删除: {filepath}"
```

## 6. 工具缓存


```
from app.tools_builtin import register_tool

@register_tool(

    "get_weather",

    description="获取天气",

    cache_ttl=300,  # 缓存 5 分钟

)

def get_weather(city: str) -> str:

    # 调用天气 API

    return f"{city} 天气: 晴 25°C"
```

## 7. MCP 外部工具

AxiomSynapse 支持 Model Context Protocol (MCP) 外部工具：


```
from app.mcp_client import MCPClient

# 连接 MCP 服务器

mcp = MCPClient("http://localhost:3000/mcp")

tools = await mcp.list_tools()

# 注册到 ToolAgent

agent = ToolAgent()

for tool in tools:

    agent.registry.register_mcp_tool(tool, mcp)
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
from app.tools_builtin import ToolRegistry

registry = ToolRegistry()

# 列出所有工具

tools = registry.list_tools()

for tool in tools:

    print(f"{tool.name}: {tool.description}")

# 查看工具 Schema

schema = registry.get_schema("my_tool")

print(schema)

# 手动调用工具

result = registry.execute("my_tool", {"param1": "test"})

print(result)
```

## 10. 相关文档


* [架构详解](../architecture.md) - 了解工具系统在整体架构中的位置

* [生产部署](./production-deployment.md) - 部署包含自定义工具的应用

* [API 参考](../api/README.md) - 完整的工具 API 文档