# 生产部署指南

## 1. 概述

AxiomSynapse 支持多种生产部署方式：
- **Docker Compose**：适合中小规模部署
- **Kubernetes (Helm)**：适合大规模、高可用部署
- **裸机/虚拟机**：适合定制化部署

## 2. Docker Compose 部署

### 2.1 快速启动

```bash
# 进入部署目录
cd deploy

# 复制环境变量文件
cp .env.example .env

# 编辑 .env 文件，配置 API 密钥
vim .env

# 启动所有服务
docker-compose up -d

# 查看服务状态
docker-compose ps

# 查看日志
docker-compose logs -f app
```

### 2.2 服务说明

Docker Compose 启动以下服务：

| 服务 | 端口 | 说明 |
|------|------|------|
| app | 8765 | AxiomSynapse 主应用 |
| redis | 6379 | 缓存和会话存储 |
| chroma | 8001 | 向量数据库 |
| otel-collector | 4317/4318 | OpenTelemetry 收集器 |
| prometheus | 9090 | 指标监控 |
| grafana | 3000 | 可视化面板 |

### 2.3 健康检查

```bash
# 存活检查
curl http://localhost:8765/healthz

# 就绪检查
curl http://localhost:8765/readyz

# 指标端点
curl http://localhost:8765/metrics
```

### 2.4 数据持久化

Docker Compose 使用命名卷持久化数据：
- `app_data`：应用数据
- `app_logs`：应用日志
- `redis_data`：Redis 数据
- `chroma_data`：Chroma 向量数据
- `prometheus_data`：Prometheus 指标数据
- `grafana_data`：Grafana 配置数据

```bash
# 查看数据卷
docker volume ls | grep synapse

# 备份数据
docker run --rm -v axiom-synapse_app_data:/data -v $(pwd):/backup alpine tar czf /backup/app_data.tar.gz -C /data .
```

### 2.5 停止和清理

```bash
# 停止服务
docker-compose down

# 停止服务并删除数据卷（谨慎！）
docker-compose down -v

# 重新构建镜像
docker-compose build --no-cache app
```

## 3. Kubernetes 部署（Helm）

### 3.1 前置要求

- Kubernetes 集群（1.20+）
- Helm 3.x
- kubectl 配置完成

### 3.2 部署

```bash
# 进入 Helm Chart 目录
cd deploy/k8s

# 复制 values 文件
cp values.yaml values-prod.yaml

# 编辑 values-prod.yaml，配置生产环境参数
vim values-prod.yaml

# 部署
helm install axiom-synapse . -f values-prod.yaml --namespace synapse --create-namespace

# 查看部署状态
helm status axiom-synapse -n synapse

# 查看 Pod 状态
kubectl get pods -n synapse

# 查看服务
kubectl get svc -n synapse
```

### 3.3 配置说明

`values.yaml` 主要配置项：

```yaml
# 副本数
replicaCount: 2

# 资源限制
resources:
  requests:
    cpu: 500m
    memory: 512Mi
  limits:
    cpu: 2000m
    memory: 2Gi

# 水平自动扩缩容
autoscaling:
  enabled: true
  minReplicas: 2
  maxReplicas: 10
  targetCPUUtilizationPercentage: 70

# Pod 干扰预算
podDisruptionBudget:
  enabled: true
  minAvailable: 1

# 环境变量
env:
  SA_LOG_LEVEL: info
  SA_HOST: 0.0.0.0
  SA_PORT: "8765"

# Secret（敏感配置）
secret:
  enabled: true
  data:
    OPENAI_API_KEY: ""
    DEEPSEEK_API_KEY: ""

# 持久化存储
persistence:
  enabled: true
  storageClass: ""
  accessMode: ReadWriteOnce
  size: 10Gi
```

### 3.4 升级和回滚

```bash
# 升级
helm upgrade axiom-synapse . -f values-prod.yaml -n synapse

# 查看历史版本
helm history axiom-synapse -n synapse

# 回滚到上一个版本
helm rollback axiom-synapse -n synapse

# 回滚到指定版本
helm rollback axiom-synapse 1 -n synapse
```

### 3.5 卸载

```bash
helm uninstall axiom-synapse -n synapse
```

## 4. 裸机/虚拟机部署

### 4.1 系统要求

- Python 3.11+
- 4GB+ 内存
- 20GB+ 磁盘空间
- Linux/macOS/Windows

### 4.2 安装步骤

```bash
# 1. 克隆项目
git clone https://github.com/your-org/axiom-synapse.git
cd axiom-synapse

# 2. 创建虚拟环境
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# 3. 安装依赖
pip install --require-hashes -r requirements-lock.txt
pip install --no-deps -e .

# 4. 配置环境变量
cp .env.example .env
vim .env

# 5. 启动服务
python start_with_integrations.py
```

### 4.3 Systemd 服务（Linux）

创建 `/etc/systemd/system/axiom-synapse.service`：

```ini
[Unit]
Description=AxiomSynapse Service
After=network.target

[Service]
Type=simple
User=synapse
Group=synapse
WorkingDirectory=/opt/axiom-synapse
Environment="PATH=/opt/axiom-synapse/.venv/bin"
ExecStart=/opt/axiom-synapse/.venv/bin/python start_with_integrations.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

启动服务：

```bash
# 创建用户
useradd -r -s /bin/false synapse

# 设置权限
chown -R synapse:synapse /opt/axiom-synapse

# 启动服务
systemctl daemon-reload
systemctl enable axiom-synapse
systemctl start axiom-synapse

# 查看状态
systemctl status axiom-synapse

# 查看日志
journalctl -u axiom-synapse -f
```

### 4.4 Nginx 反向代理

```nginx
server {
    listen 80;
    server_name your-domain.com;

    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # WebSocket 支持
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";

        # 超时设置
        proxy_connect_timeout 60s;
        proxy_send_timeout 300s;
        proxy_read_timeout 300s;
    }
}
```

## 5. 配置优化

### 5.1 性能优化

```env
# 工作进程数
SA_WORKERS=4

# 后台任务限制
SA_MAX_BG_TASKS=32
SA_BG_TIMEOUT=120

# 工具缓存
SA_TOOL_CACHE_TTL=60

# 节点超时
SA_NODE_TIMEOUT=120

# Token 预算
SA_MAX_TASK_TOKENS=8000
SA_PLANNER_MAX_TOKENS=1600
```

### 5.2 安全配置

```env
# 启用 HITL 审批
SA_HITL_MODE=default

# 禁用敏感工具
SA_DISABLE_TOOLS=run_shell,delete_file

# 命令执行熔断
SA_CMD_CIRCUIT_FAILS=4
SA_CMD_CIRCUIT_WINDOW=60

# CORS 配置
SA_CORS_ORIGINS=https://your-domain.com
```

### 5.3 日志配置

```env
# 日志级别
SA_LOG_LEVEL=info

# 日志格式（json/text）
SA_LOG_FORMAT=json

# 日志文件路径
SA_LOG_FILE=./logs/axiom-synapse.log

# 日志轮转
SA_LOG_MAX_SIZE=100MB
SA_LOG_BACKUP_COUNT=10
```

## 6. 监控和告警

### 6.1 关键指标

| 指标 | 说明 | 告警阈值 |
|------|------|----------|
| `synapse_agent_requests_total` | 请求总量 | - |
| `synapse_agent_request_duration_seconds` | 请求延迟 | P99 > 30s |
| `synapse_agent_errors_total` | 错误数 | 错误率 > 5% |
| `synapse_agent_llm_calls_total` | LLM 调用数 | - |
| `synapse_agent_tokens_total` | Token 消耗 | - |
| `synapse_agent_cost_estimate_total` | 成本估算 | 日成本 > 预算 |
| `synapse_agent_active_sessions` | 活跃会话数 | - |

### 6.2 Prometheus 告警规则

```yaml
groups:
  - name: axiom-synapse
    rules:
      - alert: HighErrorRate
        expr: rate(synapse_agent_errors_total[5m]) / rate(synapse_agent_requests_total[5m]) > 0.05
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "高错误率"
          description: "错误率超过 5%，持续 2 分钟"

      - alert: HighLatency
        expr: histogram_quantile(0.99, rate(synapse_agent_request_duration_seconds_bucket[5m])) > 30
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "高延迟"
          description: "P99 延迟超过 30 秒"

      - alert: HighCost
        expr: increase(synapse_agent_cost_estimate_total[1d]) > 100
        labels:
          severity: warning
        annotations:
          summary: "高成本"
          description: "日成本超过 100 美元"
```

## 7. 备份和恢复

### 7.1 数据备份

```bash
# 备份应用数据
tar czf backup-$(date +%Y%m%d).tar.gz ./data ./logs

# 备份 Redis
docker exec synapse-redis redis-cli BGSAVE
docker cp synapse-redis:/data/dump.rdb ./redis-backup.rdb

# 备份 Chroma
tar czf chroma-backup.tar.gz ./data/chroma
```

### 7.2 数据恢复

```bash
# 恢复应用数据
tar xzf backup-20240101.tar.gz -C /

# 恢复 Redis
docker cp ./redis-backup.rdb synapse-redis:/data/dump.rdb
docker restart synapse-redis

# 恢复 Chroma
tar xzf chroma-backup.tar.gz -C ./data
```

## 8. 故障排查

### 8.1 常见问题

**Q: 服务启动失败？**
A: 检查日志 `docker-compose logs app`，确认环境变量配置正确，API 密钥有效。

**Q: LLM 调用超时？**
A: 增加 `SA_NODE_TIMEOUT`，检查网络连接，确认 API 密钥有足够配额。

**Q: 内存占用过高？**
A: 减少 `SA_MAX_BG_TASKS`，启用记忆蒸馏，限制会话历史长度。

**Q: 向量检索慢？**
A: 使用 Qdrant 替代 Chroma，增加向量索引，减少 `top_k`。

### 8.2 调试模式

```env
# 启用调试模式
SA_LOG_LEVEL=debug

# 启用详细日志
SA_DEBUG=true

# 性能分析
SA_PROFILE=true
```

## 9. 相关文档

- [快速上手](../quickstart.md) - 快速开始使用
- [架构详解](../architecture.md) - 系统架构说明
- [自定义工具](./custom-tools.md) - 自定义工具开发
- [多智能体编排](./multi-agent.md) - 多智能体使用
- [RAG 集成](./rag-integration.md) - RAG 系统集成
- [故障排查](./troubleshooting.md) - 详细故障排查指南
