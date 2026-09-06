"""app/schema — 类型安全与 Schema 演化。

提供运行时 Schema 校验、Schema 版本化与迁移、TypeScript 类型生成。
"""
from app.schema.validator import (
    SchemaValidator,
    ValidationResult,
    ValidationError,
    validate_json,
)
from app.schema.versioning import (
    SchemaVersionManager,
    SchemaVersion,
    Migration,
    get_schema_version_manager,
)
from app.schema.type_generator import (
    TypeScriptGenerator,
    generate_types_from_schemas,
)

__all__ = [
    # Schema 校验
    "SchemaValidator",
    "ValidationResult",
    "ValidationError",
    "validate_json",
    # Schema 版本化
    "SchemaVersionManager",
    "SchemaVersion",
    "Migration",
    "get_schema_version_manager",
    # 类型生成
    "TypeScriptGenerator",
    "generate_types_from_schemas",
]
