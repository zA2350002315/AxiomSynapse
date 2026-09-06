"""app/schema/validator.py — 运行时 Schema 校验。

对所有外部输入（API / 工具 / LLM 输出）进行运行时校验。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union


@dataclass
class ValidationError:
    """校验错误。"""
    field: str
    message: str
    error_type: str = "invalid"
    value: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "field": self.field,
            "message": self.message,
            "error_type": self.error_type,
            "value": str(self.value)[:100] if self.value is not None else None,
        }


@dataclass
class ValidationResult:
    """校验结果。"""
    valid: bool
    errors: List[ValidationError] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid": self.valid,
            "errors": [e.to_dict() for e in self.errors],
            "error_count": len(self.errors),
        }

    def raise_if_invalid(self):
        """如果校验失败，抛出异常。"""
        if not self.valid:
            messages = [f"{e.field}: {e.message}" for e in self.errors]
            raise ValueError(f"Schema 校验失败: {'; '.join(messages)}")


class SchemaValidator:
    """Schema 校验器。

    支持 JSON Schema 风格的校验。
    """

    def __init__(self, schema: Dict[str, Any]):
        """初始化校验器。

        Args:
            schema: JSON Schema 定义
        """
        self.schema = schema

    def validate(self, data: Any, path: str = "") -> ValidationResult:
        """校验数据。

        Args:
            data: 待校验数据
            path: 当前路径（用于错误信息）

        Returns:
            校验结果
        """
        errors = []
        self._validate(data, self.schema, path, errors)
        return ValidationResult(valid=len(errors) == 0, errors=errors)

    def _validate(self, data: Any, schema: Dict[str, Any], path: str, errors: List[ValidationError]):
        """递归校验。"""
        schema_type = schema.get("type")

        # 类型校验
        if schema_type:
            if not self._check_type(data, schema_type):
                errors.append(ValidationError(
                    field=path or "root",
                    message=f"期望类型 {schema_type}，实际类型 {type(data).__name__}",
                    error_type="type_mismatch",
                    value=data,
                ))
                return

        # 对象校验
        if schema_type == "object" and isinstance(data, dict):
            self._validate_object(data, schema, path, errors)

        # 数组校验
        elif schema_type == "array" and isinstance(data, list):
            self._validate_array(data, schema, path, errors)

        # 字符串校验
        elif schema_type == "string" and isinstance(data, str):
            self._validate_string(data, schema, path, errors)

        # 数字校验
        elif schema_type in ("number", "integer") and isinstance(data, (int, float)):
            self._validate_number(data, schema, path, errors)

        # 枚举校验
        if "enum" in schema:
            if data not in schema["enum"]:
                errors.append(ValidationError(
                    field=path or "root",
                    message=f"值必须是 {schema['enum']} 之一",
                    error_type="invalid_enum",
                    value=data,
                ))

    def _validate_object(self, data: Dict, schema: Dict, path: str, errors: List[ValidationError]):
        """校验对象。"""
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        additional_properties = schema.get("additionalProperties", True)

        # 检查必填字段
        for field_name in required:
            if field_name not in data:
                field_path = f"{path}.{field_name}" if path else field_name
                errors.append(ValidationError(
                    field=field_path,
                    message="必填字段缺失",
                    error_type="required_missing",
                ))

        # 校验属性
        for key, value in data.items():
            field_path = f"{path}.{key}" if path else key
            if key in properties:
                self._validate(value, properties[key], field_path, errors)
            elif not additional_properties:
                errors.append(ValidationError(
                    field=field_path,
                    message="不允许的额外字段",
                    error_type="additional_property",
                    value=value,
                ))

    def _validate_array(self, data: List, schema: Dict, path: str, errors: List[ValidationError]):
        """校验数组。"""
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        items_schema = schema.get("items")

        if min_items is not None and len(data) < min_items:
            errors.append(ValidationError(
                field=path or "root",
                message=f"数组长度不能小于 {min_items}",
                error_type="min_items",
                value=len(data),
            ))

        if max_items is not None and len(data) > max_items:
            errors.append(ValidationError(
                field=path or "root",
                message=f"数组长度不能大于 {max_items}",
                error_type="max_items",
                value=len(data),
            ))

        if items_schema:
            for i, item in enumerate(data):
                item_path = f"{path}[{i}]" if path else f"[{i}]"
                self._validate(item, items_schema, item_path, errors)

    def _validate_string(self, data: str, schema: Dict, path: str, errors: List[ValidationError]):
        """校验字符串。"""
        min_length = schema.get("minLength")
        max_length = schema.get("maxLength")
        pattern = schema.get("pattern")

        if min_length is not None and len(data) < min_length:
            errors.append(ValidationError(
                field=path or "root",
                message=f"字符串长度不能小于 {min_length}",
                error_type="min_length",
                value=len(data),
            ))

        if max_length is not None and len(data) > max_length:
            errors.append(ValidationError(
                field=path or "root",
                message=f"字符串长度不能大于 {max_length}",
                error_type="max_length",
                value=len(data),
            ))

        if pattern:
            import re
            if not re.match(pattern, data):
                errors.append(ValidationError(
                    field=path or "root",
                    message=f"字符串不匹配模式 {pattern}",
                    error_type="pattern_mismatch",
                    value=data,
                ))

    def _validate_number(self, data: Union[int, float], schema: Dict, path: str, errors: List[ValidationError]):
        """校验数字。"""
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        multiple_of = schema.get("multipleOf")

        if schema.get("type") == "integer" and not isinstance(data, int):
            errors.append(ValidationError(
                field=path or "root",
                message="期望整数类型",
                error_type="type_mismatch",
                value=data,
            ))

        if minimum is not None and data < minimum:
            errors.append(ValidationError(
                field=path or "root",
                message=f"值不能小于 {minimum}",
                error_type="minimum",
                value=data,
            ))

        if maximum is not None and data > maximum:
            errors.append(ValidationError(
                field=path or "root",
                message=f"值不能大于 {maximum}",
                error_type="maximum",
                value=data,
            ))

        if multiple_of is not None and data % multiple_of != 0:
            errors.append(ValidationError(
                field=path or "root",
                message=f"值必须是 {multiple_of} 的倍数",
                error_type="multiple_of",
                value=data,
            ))

    @staticmethod
    def _check_type(data: Any, schema_type: str) -> bool:
        """检查数据类型。"""
        type_map = {
            "string": str,
            "number": (int, float),
            "integer": int,
            "boolean": bool,
            "object": dict,
            "array": list,
            "null": type(None),
        }
        expected = type_map.get(schema_type)
        if expected is None:
            return True
        return isinstance(data, expected)


def validate_json(data: str, schema: Dict[str, Any]) -> ValidationResult:
    """校验 JSON 字符串。"""
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError as exc:
        return ValidationResult(
            valid=False,
            errors=[ValidationError(
                field="root",
                message=f"JSON 解析失败: {exc}",
                error_type="json_parse_error",
            )],
        )
    return SchemaValidator(schema).validate(parsed)
