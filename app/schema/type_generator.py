"""app/schema/type_generator.py — API 类型生成。

从 pydantic 模型或 JSON Schema 自动生成 TypeScript 类型，前后端类型一致。
"""
from __future__ import annotations

import json
from app.services.state_schema import sp
from typing import Any, Dict, List, Optional, Set


class TypeScriptGenerator:
    """TypeScript 类型生成器。

    从 JSON Schema 或 Python 类型注解生成 TypeScript 接口。
    """

    def __init__(self):
        self._generated_types: Set[str] = set()

    def from_json_schema(self, schema: Dict[str, Any], type_name: str = "Root") -> str:
        """从 JSON Schema 生成 TypeScript 类型。

        Args:
            schema: JSON Schema 定义
            type_name: 类型名称

        Returns:
            TypeScript 类型定义字符串
        """
        self._generated_types.clear()
        return self._generate_type(schema, type_name)

    def from_pydantic(self, model_class: Any, type_name: Optional[str] = None) -> str:
        """从 pydantic 模型生成 TypeScript 类型。

        Args:
            model_class: pydantic 模型类
            type_name: 类型名称（None=使用类名）

        Returns:
            TypeScript 类型定义字符串
        """
        try:
            schema = model_class.model_json_schema()
        except AttributeError:
            # 兼容旧版 pydantic
            schema = model_class.schema()

        name = type_name or model_class.__name__
        return self.from_json_schema(schema, name)

    def _generate_type(self, schema: Dict[str, Any], type_name: str) -> str:
        """生成类型定义。"""
        schema_type = schema.get("type", "object")

        if schema_type == "object":
            return self._generate_interface(schema, type_name)
        elif schema_type == "array":
            item_type = self._get_ts_type(schema.get("items", {}), "Item")
            return f"export type {type_name} = {item_type}[];\n"
        elif schema_type in ("string", "number", "integer", "boolean"):
            ts_type = self._primitive_type(schema_type)
            return f"export type {type_name} = {ts_type};\n"
        else:
            return f"export type {type_name} = any;\n"

    def _generate_interface(self, schema: Dict[str, Any], type_name: str) -> str:
        """生成接口定义。"""
        if type_name in self._generated_types:
            return ""
        self._generated_types.add(type_name)

        properties = schema.get("properties", {})
        required = set(schema.get("required", []))

        lines = [f"export interface {type_name} {{"]

        for prop_name, prop_schema in properties.items():
            is_optional = prop_name not in required
            optional_mark = "?" if is_optional else ""

            prop_type = self._get_ts_type(prop_schema, f"{type_name}_{prop_name}")
            lines.append(f"  {prop_name}{optional_mark}: {prop_type};")

        # 额外属性
        if schema.get("additionalProperties"):
            lines.append("  [key: string]: any;")

        lines.append("}")
        lines.append("")

        # 生成嵌套类型
        nested_types = []
        for prop_name, prop_schema in properties.items():
            if prop_schema.get("type") == "object":
                nested_name = f"{type_name}_{prop_name}"
                nested = self._generate_interface(prop_schema, nested_name)
                if nested:
                    nested_types.append(nested)

        result = "\n".join(lines) + "\n"
        if nested_types:
            result += "\n" + "\n".join(nested_types)

        return result

    def _get_ts_type(self, schema: Dict[str, Any], fallback_name: str) -> str:
        """获取 TypeScript 类型字符串。"""
        schema_type = schema.get("type")

        if schema_type == "array":
            item_type = self._get_ts_type(schema.get("items", {}), f"{fallback_name}Item")
            return f"{item_type}[]"

        if schema_type == "object":
            if "$ref" in schema:
                # 引用类型
                ref = schema["$ref"].split("/")[-1]
                return ref
            return fallback_name

        if "enum" in schema:
            enum_values = [f'"{v}"' for v in schema["enum"]]
            return " | ".join(enum_values)

        if "oneOf" in schema or "anyOf" in schema:
            union_types = []
            for i, sub_schema in enumerate(schema.get("oneOf", schema.get("anyOf", []))):
                union_types.append(self._get_ts_type(sub_schema, f"{fallback_name}_{i}"))
            return " | ".join(union_types)

        return self._primitive_type(schema_type or "any")

    @staticmethod
    def _primitive_type(schema_type: str) -> str:
        """获取原始类型。"""
        type_map = {
            "string": "string",
            "number": "number",
            "integer": "number",
            "boolean": "boolean",
            "null": "null",
            "any": "any",
        }
        return type_map.get(schema_type, "any")

    def generate_api_client(self, api_spec: Dict[str, Any], client_name: str = "ApiClient") -> str:
        """从 OpenAPI 规范生成 API 客户端。

        Args:
            api_spec: OpenAPI 规范
            client_name: 客户端类名

        Returns:
            TypeScript API 客户端代码
        """
        lines = [
            f"// Auto-generated API Client",
            f"// Do not edit manually",
            "",
            f"export class {client_name} {{",
            f"  private baseUrl: string;",
            f"  private headers: Record<string, string>;",
            "",
            f"  constructor(baseUrl: string, headers: Record<string, string> = {{}}) {{",
            f"    this.baseUrl = baseUrl;",
            f"    this.headers = headers;",
            f"  }}",
            "",
        ]

        paths = api_spec.get("paths", {})
        for path, methods in paths.items():
            for method, spec in methods.items():
                if method not in ("get", "post", "put", "delete", "patch"):
                    continue

                operation_id = spec.get("operationId", f"{method}_{path.replace('/', '_')}")
                summary = spec.get("summary", "")

                # 生成方法签名
                params = []
                for param in spec.get("parameters", []):
                    param_name = param.get("name", "param")
                    param_type = "string"
                    if param.get("schema"):
                        param_type = self._get_ts_type(param["schema"], param_name)
                    required = param.get("required", False)
                    optional = "?" if not required else ""
                    params.append(f"{param_name}{optional}: {param_type}")

                # 请求体
                request_body = spec.get("requestBody", {})
                if request_body:
                    content = request_body.get("content", {})
                    json_content = content.get("application/json", {})
                    if json_content.get("schema"):
                        body_type = self._get_ts_type(json_content["schema"], "RequestBody")
                        params.append(f"body: {body_type}")

                # 响应类型
                responses = spec.get("responses", {})
                success_response = responses.get("200", responses.get("201", {}))
                response_type = "void"
                if success_response.get("content"):
                    json_resp = success_response["content"].get("application/json", {})
                    if json_resp.get("schema"):
                        response_type = self._get_ts_type(json_resp["schema"], "Response")

                params_str = ", ".join(params)
                lines.append(f"  // {summary}")
                lines.append(f"  async {operation_id}({params_str}): Promise<{response_type}> {{")
                lines.append(f"    const url = `${{this.baseUrl}}{path}`;")
                lines.append(f"    const response = await fetch(url, {{")
                lines.append(f"      method: '{method.upper()}',")
                lines.append(f"      headers: {{ ...this.headers, 'Content-Type': 'application/json' }},")
                if request_body:
                    lines.append(f"      body: JSON.stringify(body),")
                lines.append(f"    }});")
                lines.append(f"    if (!response.ok) {{")
                lines.append(f"      throw new Error(`HTTP ${{response.status}}: ${{response.statusText}}`);")
                lines.append(f"    }}")
                if response_type != "void":
                    lines.append(f"    return response.json();")
                else:
                    lines.append(f"    return;")
                lines.append(f"  }}")
                lines.append("")

        lines.append("}")
        return "\n".join(lines)


def generate_types_from_schemas(schemas: Dict[str, Dict[str, Any]]) -> str:
    """从多个 JSON Schema 生成 TypeScript 类型文件。

    Args:
        schemas: {类型名: JSON Schema} 字典

    Returns:
        完整的 TypeScript 类型定义
    """
    generator = TypeScriptGenerator()
    parts = ["// Auto-generated TypeScript types", "// Do not edit manually", ""]

    for name, schema in schemas.items():
        parts.append(generator.from_json_schema(schema, name))

    return "\n".join(parts)
