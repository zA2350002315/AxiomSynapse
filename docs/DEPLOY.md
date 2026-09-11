# 生产部署（AxiomSynapse Portable）

基于 FastAPI 的 Web 服务（`python launcher.py start` 或 `python start_with_integrations.py`），支持自动文档 / 中间件 / WebSocket / SSE 流式。

## 前置


* 复制 `.env.example` 为 `.env`，填入 `DEEPSEEK_API_KEY`（必需）及其它可选 key。

* 端口由 `SA_HOST` / `SA_PORT` 控制，默认 `127.0.0.1:8765`。
* 进程管理：`python launcher.py start/stop/restart/status`（Windows 下推荐）。

## 方式一：Docker（推荐，一键部署）


```
docker compose up -d --build      # 构建并后台启动，restart: unless-stopped 进程守护

curl http://localhost:8765/api/models   # 健康检查

docker compose down               # 停止
```


* 容器内固定 `SA_HOST=0.0.0.0`，对外暴露 8765。

* 真实密钥经 `env_file: .env` 注入（`.env` 已被 `.dockerignore` 排除，切勿提交）。

* 存活探针：`curl -f /api/models`，异常自动重启。

## 方式二：裸机 / 虚拟机（supervisor）


```
pip install supervisor

supervisord -c deploy/supervisord.conf     # autostart + autorestart 守护

supervisorctl status axiom-synapse
```


* 等价 systemd 单元只需把 `command` 包进 `ExecStart=`，`Restart=always` 即可。

## 多模型


* 聊天后端默认 `ark/glm-5.3-flash`（火山方舟，需 `ARK_API_KEY`）。

* 原生适配器（OpenAI / Claude / GLM / Qwen）在对应 `OPENAI_API_KEY` 等存在时自动注册。

* OpenRouter 中转站：本 key 对应 nanobanana pro（图像模型，不作聊天后端）；

  设 `OPENROUTER_CHAT_MODEL=<聊天模型>` 可把中转站当聊天中继接入。

## CI


* `.github/workflows/ci.yml`：推送 / PR 自动跑 `pytest`（离线 mock，无需 key）。