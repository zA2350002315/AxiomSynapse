#!/usr/bin/env bash
# SynapseAgent 启动脚本
# 在 Git Bash 中运行:
#   ./start.sh            # 默认: 本地回环 127.0.0.1 (安全, 本机免 token)
#   ./start.sh local      # 同上
#   ./start.sh public     # 对外 0.0.0.0 (局域网可达, 非回环访问需 Bearer token)
#   ./start.sh ip         # 绑定本机真实 LAN IPv4 (更收敛, 仅该网卡可达)
set -e

PORT="${PORT:-8765}"
cd "$(dirname "$0")"

# --- 杀掉占用该端口的旧实例 ---
OLD_PID=$(netstat -ano 2>/dev/null | grep ":$PORT " | grep LISTEN | awk '{print $5}' | head -1)
if [ -n "$OLD_PID" ]; then
  echo ">> 杀掉旧实例 PID $OLD_PID"
  taskkill /F /PID "$OLD_PID" >/dev/null 2>&1 || true
  sleep 1
fi

detect_ip() {
  MY_IP=$(ipconfig 2>/dev/null | grep -A1 "IPv4" \
    | grep -oE "(10\.[0-9]+\.[0-9]+\.[0-9]+|192\.168\.[0-9]+\.[0-9]+|172\.(1[6-9]|2[0-9]|3[01])\.[0-9]+\.[0-9]+)" \
    | head -1)
  if [ -z "$MY_IP" ]; then
    echo "!! 未探测到 LAN IPv4, 回退 0.0.0.0"
    MY_IP="0.0.0.0"
  fi
}

MODE="${1:-local}"
case "$MODE" in
  local)
    echo ">> [local]  127.0.0.1:$PORT  (本机免 token)"
    SA_PORT=$PORT .venv/Scripts/python.exe -m app.server
    ;;
  public)
    echo ">> [public] 0.0.0.0:$PORT    (局域网可连, 非回环访问需 Bearer token)"
    SA_HOST=0.0.0.0 SA_PORT=$PORT .venv/Scripts/python.exe -m app.server
    ;;
  ip)
    detect_ip
    echo ">> [ip]     $MY_IP:$PORT  (仅该网卡可达, 非回环访问需 Bearer token)"
    SA_HOST="$MY_IP" SA_PORT=$PORT .venv/Scripts/python.exe -m app.server
    ;;
  *)
    echo "用法: $0 [local|public|ip]   (默认 local)"
    exit 1
    ;;
esac
