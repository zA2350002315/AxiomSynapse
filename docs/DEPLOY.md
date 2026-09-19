# AxiomSynapse 生产部署指南

本文档介绍如何将 AxiomSynapse 部署到生产环境。

---

## 环境要求

| 组件 | 最低要求 | 推荐配置 |
|---|---|---|
| CPU | 2 核 | 4 核 |
| 内存 | 4 GB | 8 GB |
| 磁盘 | 20 GB | 50 GB SSD |
| 操作系统 | Ubuntu 20.04 | Ubuntu 22.04 LTS |
| Python | 3.11+ | 3.11 |

---

## 部署方式

### 方式一：Docker Compose（推荐）

1. 安装 Docker
2. 拉取代码
3. 配置环境变量：
   `ash
   cp .env.prod.example .env.prod
   vi .env.prod
   `
4. 启动服务：
   `ash
   docker compose -f deploy/docker-compose.yml up -d
   `

### 方式二：直接部署（裸机）

1. 安装 Python 3.11 和 Nginx
2. 创建虚拟环境，安装依赖
3. 配置 systemd 服务：
   `ini
   [Unit]
   Description=AxiomSynapse
   After=network.target
   [Service]
   User=axiom
   WorkingDirectory=/home/axiom/axiomsynapse
   Environment="ENV=prod"
   ExecStart=.venv/bin/python -m app.fastapi_server
   Restart=always
   [Install]
   WantedBy=multi-user.target
   `

---

## Nginx 反向代理

配置文件：
- HTTP 版本：deploy/nginx/nginx-http.conf
- HTTPS 版本：deploy/nginx/nginx.conf

启用步骤：
`ash
sudo cp deploy/nginx/nginx-http.conf /etc/nginx/sites-available/axiomsynapse
sudo ln -s /etc/nginx/sites-available/axiomsynapse /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx
`

---

## 数据库备份

`ash
# 手动备份
python scripts/db_backup.py backup

# 查看备份列表
python scripts/db_backup.py list

# 恢复备份
python scripts/db_backup.py restore 20240101_120000
`

定时备份（crontab）：
`
0 2 * * * cd /path/to/axiomsynapse && .venv/bin/python scripts/db_backup.py backup --auto-cleanup --keep-days 7
`

---

## 健康检查端点

| 端点 | 说明 |
|---|---|
| /api/health/live | 存活探针 |
| /api/health/ready | 就绪探针 |
| /api/health/detailed | 详细健康检查 |

---

## 上线前检查清单

- [ ] 修改所有默认密钥（JWT、API Key）
- [ ] 关闭 API 文档（SA_SECURITY__ENABLE_DOCS=false）
- [ ] 关闭 debug 模式（SA_SECURITY__DEBUG=false）
- [ ] 配置 CORS 为具体域名
- [ ] 配置允许的 Host
- [ ] 配置 HTTPS 和 SSL 证书
- [ ] 设置数据库自动备份
- [ ] 验证健康检查端点
