# ============================================================================
# SynapseAgent 生产部署 Dockerfile
# 多阶段构建：builder（安装依赖）→ runner（运行时）
# ============================================================================

# ---------- 阶段 1：builder ----------
FROM python:3.11-slim AS builder

WORKDIR /build

# 安装构建依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# 复制依赖文件
COPY requirements-lock.txt .
COPY pyproject.toml .

# 安装 Python 依赖到 /build/deps
RUN pip install --no-cache-dir --require-hashes --prefix=/build/deps -r requirements-lock.txt

# ---------- 阶段 2：runner ----------
FROM python:3.11-slim AS runner

# 元数据
LABEL maintainer="SynapseAgent Team"
LABEL description="SynapseAgent - 多智能体编排框架"
LABEL version="1.0.0"

# 设置环境变量
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8765 \
    SA_HOST=0.0.0.0 \
    SA_PORT=8765 \
    LOG_LEVEL=info

# 创建非 root 用户
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid appuser --shell /bin/bash --create-home appuser

# 安装运行时依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 从 builder 阶段复制依赖
COPY --from=builder /build/deps /usr/local

# 复制应用代码
COPY . .

# 创建必要目录并设置权限
RUN mkdir -p /app/data /app/logs /app/cache \
    && chown -R appuser:appuser /app

# 切换到非 root 用户
USER appuser

# 健康检查（后端健康检查接口为 /api/health）
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD curl -f http://localhost:${SA_PORT}/api/health || exit 1

# 暴露端口
EXPOSE ${SA_PORT}

# 启动命令（fastapi_server 通过 SA_HOST/SA_PORT 环境变量配置监听地址）
CMD ["python", "-m", "app.fastapi_server"]
