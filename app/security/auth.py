"""app/security/auth.py — JWT 认证与用户管理。

提供：
  - 用户注册/登录
  - JWT Token 生成与验证
  - FastAPI 依赖注入（当前用户）
  - 密码哈希（bcrypt）
"""
from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import bcrypt
import jwt
from fastapi import Request

from app.config import get_config

logger = logging.getLogger(__name__)

# Token 过期时间（秒）
ACCESS_TOKEN_EXPIRE = 2 * 3600       # 2 小时
REFRESH_TOKEN_EXPIRE = 7 * 24 * 3600  # 7 天


@dataclass
class User:
    """用户模型。"""
    user_id: str
    username: str
    email: Optional[str] = None
    role: str = "user"
    created_at: float = field(default_factory=time.time)
    last_login_at: Optional[float] = None
    disabled: bool = False


def enforce_jwt_production_policy() -> None:
    """生产环境安全闸：启用认证且绑定非回环地址且使用默认 JWT 密钥时拒绝启动。

    未启用认证，或本机开发（127.0.0.1 / localhost / ::1）仅 warning。
    """
    cfg = get_config()
    if cfg.security.jwt_secret_key:
        return
    if not cfg.security.enable_auth:
        logger.warning("[auth] 未启用认证且未设置 JWT_SECRET_KEY，本地开发模式；对外暴露前请设置")
        return
    host = os.environ.get("SA_HOST", getattr(cfg.server, "host", "127.0.0.1"))
    loopback = {"127.0.0.1", "localhost", "::1"}
    if host not in loopback:
        raise RuntimeError(
            "生产环境必须设置 JWT_SECRET_KEY 环境变量，禁止使用默认密钥"
        )
    logger.warning("[auth] 绑定 %s 但未设置 JWT_SECRET_KEY，使用默认开发密钥", host)


class AuthManager:
    """认证管理器。"""

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            from app.storage import db_path as resolve_db_path
            db_path = str(resolve_db_path("auth"))
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        """初始化用户表。"""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        # timeout=5：连接级忙等待；WAL 降读写互斥；busy_timeout 双保险防 database is locked
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                email TEXT UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT DEFAULT 'user',
                created_at REAL NOT NULL,
                last_login_at REAL,
                disabled INTEGER DEFAULT 0
            )
        """)
        conn.commit()
        conn.close()
        logger.info("认证数据库初始化完成: %s", self.db_path)

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5)
        # WAL 持久存在于 db 文件头，此处再设为幂等兜底，确保所有连接路径一致
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        return conn

    # ===== 密码 =====

    def hash_password(self, password: str) -> str:
        """密码哈希。"""
        salt = bcrypt.gensalt()
        return bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')

    def verify_password(self, plain: str, hashed: str) -> bool:
        """验证密码。"""
        try:
            return bcrypt.checkpw(plain.encode('utf-8'), hashed.encode('utf-8'))
        except Exception:
            return False

    # ===== 用户管理 =====

    def create_user(self, username: str, password: str, email: Optional[str] = None,
                    role: str = "user") -> User:
        """创建用户；管理员初始化由本机 CLI 调用。"""
        user_id = f"u_{secrets.token_hex(8)}"
        password_hash = self.hash_password(password)
        now = time.time()

        conn = self._get_conn()
        try:
            conn.execute("""
                INSERT INTO users (user_id, username, email, password_hash, role, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (user_id, username, email, password_hash, role, now))
            conn.commit()
        except sqlite3.IntegrityError as e:
            raise ValueError(f"用户名或邮箱已存在: {e}")
        finally:
            conn.close()

        logger.info("用户创建: %s (%s)", username, user_id)
        return User(user_id=user_id, username=username, email=email, role=role, created_at=now)

    def get_user_by_username(self, username: str) -> Optional[User]:
        """按用户名查询用户。"""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
            if not row:
                return None
            return User(
                user_id=row["user_id"],
                username=row["username"],
                email=row["email"],
                role=row["role"],
                created_at=row["created_at"],
                last_login_at=row["last_login_at"],
                disabled=bool(row["disabled"]),
            )
        finally:
            conn.close()

    def get_user_by_id(self, user_id: str) -> Optional[User]:
        """按 ID 查询用户。"""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if not row:
                return None
            return User(
                user_id=row["user_id"],
                username=row["username"],
                email=row["email"],
                role=row["role"],
                created_at=row["created_at"],
                last_login_at=row["last_login_at"],
                disabled=bool(row["disabled"]),
            )
        finally:
            conn.close()

    def verify_user(self, username: str, password: str) -> Optional[User]:
        """验证用户名密码，返回用户。"""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
            if not row:
                return None
            if not self.verify_password(password, row["password_hash"]):
                return None
            # 更新最后登录时间
            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE user_id = ?",
                (time.time(), row["user_id"])
            )
            conn.commit()
            return User(
                user_id=row["user_id"],
                username=row["username"],
                email=row["email"],
                role=row["role"],
                created_at=row["created_at"],
                last_login_at=time.time(),
                disabled=bool(row["disabled"]),
            )
        finally:
            conn.close()

    # ===== JWT Token =====

    # 开发环境默认密钥（生产环境必须通过环境变量设置）
    _DEFAULT_JWT_SECRET = "dev-only-secret-key-change-in-production-123456"

    def _get_secret_key(self) -> str:
        """获取 JWT 密钥。非回环绑定 + 默认密钥 → 拒绝启动。"""
        cfg = get_config().security
        if cfg.jwt_secret_key:
            return cfg.jwt_secret_key
        enforce_jwt_production_policy()
        logger.warning("JWT 密钥未配置，使用默认开发密钥！生产环境务必设置 SA_SECURITY__JWT_SECRET_KEY")
        return self._DEFAULT_JWT_SECRET

    def create_access_token(self, user: User) -> str:
        """生成 Access Token。"""
        now = int(time.time())
        payload = {
            "sub": user.user_id,
            "username": user.username,
            "role": user.role,
            "type": "access",
            "iat": now,
            "exp": now + ACCESS_TOKEN_EXPIRE,
        }
        return jwt.encode(payload, self._get_secret_key(), algorithm="HS256")

    def create_refresh_token(self, user: User) -> str:
        """生成 Refresh Token。"""
        now = int(time.time())
        payload = {
            "sub": user.user_id,
            "type": "refresh",
            "iat": now,
            "exp": now + REFRESH_TOKEN_EXPIRE,
        }
        return jwt.encode(payload, self._get_secret_key(), algorithm="HS256")

    def verify_token(self, token: str) -> Optional[Dict]:
        """验证 Token，返回 payload。"""
        try:
            payload = jwt.decode(token, self._get_secret_key(), algorithms=["HS256"])
            return payload
        except jwt.ExpiredSignatureError:
            logger.debug("Token 已过期")
            return None
        except jwt.InvalidTokenError as e:
            logger.debug("Token 无效: %s", e)
            return None


# ===== 全局单例 =====

_auth_manager: Optional[AuthManager] = None


def get_auth_manager() -> AuthManager:
    """获取认证管理器单例。"""
    global _auth_manager
    if _auth_manager is None:
        _auth_manager = AuthManager()
    return _auth_manager


# ===== FastAPI 依赖注入 =====

async def get_current_user(request: Request) -> User:
    """FastAPI 依赖：获取当前登录用户。"""
    from fastapi import HTTPException, status

    auth = get_auth_manager()
    token = request.headers.get("Authorization", "")

    # 从 Authorization 头提取 Bearer token
    if not token.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的认证头格式",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_str = token[7:]
    payload = auth.verify_token(token_str)

    if not payload or payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效或过期的 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = payload.get("sub")
    user = auth.get_user_by_id(user_id)

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.disabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="用户已被禁用",
        )

    return user
