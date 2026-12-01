FROM python:3.13-slim

# 关键环境变量：关闭字节码写入 + 实时日志；SA_HOST 改 0.0.0.0 使容器外可访问
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    SA_HOST=0.0.0.0 \
    SA_PORT=8765

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates && rm -rf /var/lib/apt/lists/*

COPY requirements-lock.txt .
RUN pip install --upgrade pip && pip install --require-hashes -r requirements-lock.txt

COPY . .

# Linux 容器无 Windows 沙箱 safe-delete 问题，直接可编辑安装，
# 保证子 Agent worker 子进程能 import synapse_agent
RUN pip install --no-deps -e .

EXPOSE 8765

# 进程守护交给 Docker restart policy / compose restart: unless-stopped
CMD ["python", "-m", "app.fastapi_server"]
