"""app/tools_extra/database_tools.py — 数据库工具集。

提供 SQL 查询、数据库连接管理等工具。
支持 SQLite、PostgreSQL、MySQL。
按需启用，不增加默认依赖。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


# ============================================================================
# 数据库连接管理
# ============================================================================

class DatabaseConnection:
    """数据库连接管理器。"""

    def __init__(self, db_type: str = "sqlite", **kwargs):
        """初始化数据库连接。

        Args:
            db_type: 数据库类型（sqlite/postgresql/mysql）
            **kwargs: 连接参数
        """
        self.db_type = db_type
        self._connection = None
        self._kwargs = kwargs

    def connect(self):
        """建立数据库连接。"""
        if self.db_type == "sqlite":
            import sqlite3
            db_path = self._kwargs.get("database", ":memory:")
            self._connection = sqlite3.connect(db_path)
            self._connection.row_factory = sqlite3.Row
        elif self.db_type == "postgresql":
            import psycopg2
            self._connection = psycopg2.connect(**self._kwargs)
        elif self.db_type == "mysql":
            import pymysql
            self._connection = pymysql.connect(**self._kwargs)
        else:
            raise ValueError(f"不支持的数据库类型: {self.db_type}")

        return self._connection

    def execute(self, query: str, params: Optional[tuple] = None) -> List[Dict[str, Any]]:
        """执行 SQL 查询。

        Args:
            query: SQL 查询语句
            params: 查询参数

        Returns:
            查询结果列表（字典格式）
        """
        if self._connection is None:
            self.connect()

        cursor = self._connection.cursor()
        try:
            if params:
                cursor.execute(query, params)
            else:
                cursor.execute(query)

            # 对于 SELECT 查询，返回结果
            if query.strip().upper().startswith("SELECT") or query.strip().upper().startswith("WITH"):
                columns = [desc[0] for desc in cursor.description]
                rows = cursor.fetchall()
                return [dict(zip(columns, row)) for row in rows]
            else:
                # 对于 INSERT/UPDATE/DELETE，提交事务
                self._connection.commit()
                return [{"affected_rows": cursor.rowcount}]
        except Exception as exc:
            self._connection.rollback()
            raise exc
        finally:
            cursor.close()

    def close(self):
        """关闭数据库连接。"""
        if self._connection:
            self._connection.close()
            self._connection = None


# ============================================================================
# SQL 查询工具
# ============================================================================

def execute_sql(
    query: str,
    db_type: str = "sqlite",
    database: str = ":memory:",
    host: Optional[str] = None,
    port: Optional[int] = None,
    user: Optional[str] = None,
    password: Optional[str] = None,
    params: Optional[tuple] = None,
) -> Dict[str, Any]:
    """执行 SQL 查询。

    Args:
        query: SQL 查询语句
        db_type: 数据库类型（sqlite/postgresql/mysql）
        database: 数据库名称或 SQLite 文件路径
        host: 数据库主机
        port: 数据库端口
        user: 用户名
        password: 密码
        params: 查询参数

    Returns:
        查询结果字典
    """
    try:
        # 构建连接参数
        conn_kwargs = {"database": database}
        if host:
            conn_kwargs["host"] = host
        if port:
            conn_kwargs["port"] = port
        if user:
            conn_kwargs["user"] = user
        if password:
            conn_kwargs["password"] = password

        # 执行查询
        db = DatabaseConnection(db_type=db_type, **conn_kwargs)
        results = db.execute(query, params)
        db.close()

        return {
            "success": True,
            "query": query,
            "row_count": len(results),
            "results": results[:100],  # 最多返回 100 行
            "truncated": len(results) > 100,
        }

    except ImportError as exc:
        return {
            "success": False,
            "error": f"缺少依赖: {exc}",
            "hint": f"请安装相应的数据库驱动: pip install {'psycopg2-binary' if db_type == 'postgresql' else 'pymysql' if db_type == 'mysql' else ''}",
        }
    except Exception as exc:
        return {
            "success": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


def list_tables(
    db_type: str = "sqlite",
    database: str = ":memory:",
    **kwargs,
) -> Dict[str, Any]:
    """列出数据库中的所有表。

    Args:
        db_type: 数据库类型
        database: 数据库名称或路径
        **kwargs: 其他连接参数

    Returns:
        表列表
    """
    try:
        if db_type == "sqlite":
            query = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        elif db_type in ("postgresql", "mysql"):
            query = "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY table_name"
        else:
            return {"success": False, "error": f"不支持的数据库类型: {db_type}"}

        result = execute_sql(query, db_type=db_type, database=database, **kwargs)
        if result["success"]:
            tables = [row.get("name") or row.get("table_name") for row in result["results"]]
            return {"success": True, "tables": tables, "count": len(tables)}
        return result

    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


def describe_table(
    table_name: str,
    db_type: str = "sqlite",
    database: str = ":memory:",
    **kwargs,
) -> Dict[str, Any]:
    """查看表结构。

    Args:
        table_name: 表名
        db_type: 数据库类型
        database: 数据库名称或路径
        **kwargs: 其他连接参数

    Returns:
        表结构信息
    """
    try:
        if db_type == "sqlite":
            query = f"PRAGMA table_info({table_name})"
        elif db_type == "postgresql":
            query = f"""
                SELECT column_name, data_type, is_nullable, column_default
                FROM information_schema.columns
                WHERE table_name = '{table_name}'
                ORDER BY ordinal_position
            """
        elif db_type == "mysql":
            query = f"DESCRIBE {table_name}"
        else:
            return {"success": False, "error": f"不支持的数据库类型: {db_type}"}

        result = execute_sql(query, db_type=db_type, database=database, **kwargs)
        if result["success"]:
            return {
                "success": True,
                "table": table_name,
                "columns": result["results"],
                "column_count": len(result["results"]),
            }
        return result

    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


# ============================================================================
# 工具注册
# ============================================================================

def register_database_tools(registry: Any) -> List[str]:
    """注册数据库工具到工具注册表。

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    tools = []

    # SQL 查询
    registry.register(
        execute_sql,
        name="execute_sql",
        description="执行 SQL 查询语句，支持 SQLite、PostgreSQL、MySQL。适用于需要查询或操作数据库的场景。注意：请谨慎执行 INSERT/UPDATE/DELETE 操作。",
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "SQL 查询语句"},
                "db_type": {"type": "string", "description": "数据库类型：sqlite/postgresql/mysql", "default": "sqlite"},
                "database": {"type": "string", "description": "数据库名称或 SQLite 文件路径", "default": ":memory:"},
                "host": {"type": "string", "description": "数据库主机（PostgreSQL/MySQL）"},
                "port": {"type": "integer", "description": "数据库端口"},
                "user": {"type": "string", "description": "用户名"},
                "password": {"type": "string", "description": "密码"},
            },
            "required": ["query"],
        },  # 标记为敏感工具，需要审批
    )
    tools.append("execute_sql")

    # 列出表
    registry.register(
        list_tables,
        name="list_tables",
        description="列出数据库中的所有表。",
        schema={
            "type": "object",
            "properties": {
                "db_type": {"type": "string", "description": "数据库类型", "default": "sqlite"},
                "database": {"type": "string", "description": "数据库名称或路径", "default": ":memory:"},
            },
        },
    )
    tools.append("list_tables")

    # 查看表结构
    registry.register(
        describe_table,
        name="describe_table",
        description="查看指定表的结构（列名、数据类型、约束等）。",
        schema={
            "type": "object",
            "properties": {
                "table_name": {"type": "string", "description": "表名"},
                "db_type": {"type": "string", "description": "数据库类型", "default": "sqlite"},
                "database": {"type": "string", "description": "数据库名称或路径", "default": ":memory:"},
            },
            "required": ["table_name"],
        },
    )
    tools.append("describe_table")

    return tools
