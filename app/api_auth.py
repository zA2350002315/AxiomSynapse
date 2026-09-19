"""app/api_auth.py — 认证相关 API 路由。

端点：
  POST /api/auth/register  - 注册
  POST /api/auth/login     - 登录
  POST /api/auth/refresh   - 刷新 Token
  GET  /api/auth/me        - 获取当前用户信息
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.security.auth import (
    AuthManager,
    User,
    get_auth_manager,
    get_current_user,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])


# ===== 请求/响应模型 =====

class RegisterRequest(BaseModel):
    """注册请求。"""
    username: str = Field(..., min_length=3, max_length=50, description="用户名")
    password: str = Field(..., min_length=6, max_length=100, description="密码")
    email: Optional[str] = Field(None, description="邮箱（可选）")


class LoginRequest(BaseModel):
    """登录请求。"""
    username: str = Field(..., description="用户名")
    password: str = Field(..., description="密码")


class TokenResponse(BaseModel):
    """Token 响应。"""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # access token 过期时间（秒）
    user: dict


class RefreshRequest(BaseModel):
    """刷新 Token 请求。"""
    refresh_token: str


class UserInfo(BaseModel):
    """用户信息响应。"""
    user_id: str
    username: str
    email: Optional[str]
    role: str
    created_at: float
    last_login_at: Optional[float]


# ===== 路由 =====

@router.post("/register", response_model=UserInfo, status_code=status.HTTP_201_CREATED)
async def register(
    req: RegisterRequest,
    auth: AuthManager = Depends(get_auth_manager),
):
    """用户注册。"""
    try:
        user = auth.create_user(
            username=req.username,
            password=req.password,
            email=req.email,
            role="user",
        )
        logger.info("新用户注册: %s", req.username)
        return UserInfo(
            user_id=user.user_id,
            username=user.username,
            email=user.email,
            role=user.role,
            created_at=user.created_at,
            last_login_at=user.last_login_at,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@router.post("/login", response_model=TokenResponse)
async def login(
    req: LoginRequest,
    auth: AuthManager = Depends(get_auth_manager),
):
    """用户登录，返回 Access Token 和 Refresh Token。"""
    user = auth.verify_user(req.username, req.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    if user.disabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="用户已被禁用",
        )

    access_token = auth.create_access_token(user)
    refresh_token = auth.create_refresh_token(user)

    logger.info("用户登录: %s", req.username)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=2 * 3600,  # 2 小时
        user={
            "user_id": user.user_id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
        },
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    req: RefreshRequest,
    auth: AuthManager = Depends(get_auth_manager),
):
    """用 Refresh Token 刷新 Access Token。"""
    payload = auth.verify_token(req.refresh_token)

    if not payload or payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的 Refresh Token",
        )

    user_id = payload.get("sub")
    user = auth.get_user_by_id(user_id)

    if not user or user.disabled:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在或已被禁用",
        )

    access_token = auth.create_access_token(user)
    new_refresh_token = auth.create_refresh_token(user)

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh_token,
        expires_in=2 * 3600,
        user={
            "user_id": user.user_id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
        },
    )


@router.get("/me", response_model=UserInfo)
async def get_me(user: User = Depends(get_current_user)):
    """获取当前登录用户信息。"""
    return UserInfo(
        user_id=user.user_id,
        username=user.username,
        email=user.email,
        role=user.role,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )
