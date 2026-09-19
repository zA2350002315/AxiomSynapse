# AxiomSynapse 生产化 Checklist

> 基于项目现状（v0.9.0-beta）评估，分 P0（必须做）/ P1（应该做）/ P2（可以后续迭代）三级。
> 每项包含：检查点、当前状态、操作说明、验收标准。

---

## 一、安全配置

### P0 - 必须做

- [ ] **关闭 CORS 通配符**
  - 当前：`CORSMiddleware allow_origins=["*"]`
  - 操作：改为具体域名列表，如 `["https://your-domain.com", "https://admin.your-domain.com"]`
  - 位置：`app/fastapi_server.py` 第 72-78 行
  - 验收：`curl -H "Origin: https://evil.com" -I http://localhost:8765/api/models` 不返回 `Access-Control-Allow-Origin: *`

- [ ] **限制 TrustedHost**
  - 当前：`TrustedHostMiddleware allowed_hosts=["*"]`
  - 操作：改为具体域名，如 `["your-domain.com", "*.your-domain.com", "127.0.0.1"]`
  - 位置：`app/fastapi_server.py` 第 70 行
  - 验收：用 Host 头伪造请求返回 400

- [ ] **关闭 API 文档暴露**
  - 当前：`docs_url="/api/docs"` 公开可访问
  - 操作：生产环境关闭 docs，或加 IP 白名单 / Basic Auth
  - 方案 A：`docs_url=None, redoc_url=None`
  - 方案 B：通过 Nginx 限制 `/api/docs` 路径的访问来源
  - 验收：外网访问 `/api/docs` 返回 403 或 404

- [ ] **密钥全部走环境变量**
  - 当前：`.env` 里有 API Key 占位，但代码里可能有硬编码
  - 操作：
    1. 全局搜索 `sk-`、`api_key`、`secret`、`password` 硬编码
    2. 全部改成从环境变量读取
    3. `.env` 加入 `.gitignore`（已做）
    4. 生产环境用 docker secrets / K8s secret 注入
  - 验收：`grep -r "sk-" app/ --include="*.py"` 无硬编码密钥

- [ ] **API Key 限流生效**
  - 当前：`check_rate_limit()` 直接 `return True`，限流未实现
  - 操作：
    1. 用 Redis 实现真正的限流（每分钟/每日配额）
    2. 集成到 FastAPI 依赖注入
    3. 超限返回 429
  - 位置：`app/security/api_keys.py` 第 39-50 行
  - 验收：同一 API Key 连续调用超过阈值返回 429

### P1 - 应该做

- [ ] **配置 HTTPS / TLS**
  - 当前：HTTP 明文
  - 操作：
    1. 申请 SSL 证书（Let's Encrypt / 云厂商免费证书）
    2. Nginx 配置 443 端口 + 证书
    3. 80 端口强制跳转 443
  - 验收：浏览器访问显示 HTTPS 安全锁

- [ ] **安全响应头**
  - 操作：添加 Nginx 安全头
    ```
    add_header X-Frame-Options DENY;
    add_header X-Content-Type-Options nosniff;
    add_header X-XSS-Protection "1; mode=block";
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains";
    ```
  - 验收：`curl -I` 能看到所有安全头

- [ ] **速率限制中间件**
  - 操作：添加全局 IP 级别的速率限制（如 slowapi）
  - 防止暴力破解 API Key
  - 验收：同一 IP 短时间大量请求返回 429

- [ ] **请求体大小限制**
  - 操作：Nginx 配置 `client_max_body_size 50m;`
  - 防止上传超大文件耗尽内存
  - 验收：上传 >50MB 文件返回 413

---

## 二、认证授权

### P0 - 必须做

- [ ] **用户登录/注册系统**
  - 当前：只有 API Key，没有用户体系
  - 操作：
    1. 用户表：id、username、password_hash（bcrypt）、email、created_at
    2. 登录接口：`POST /api/auth/login` 返回 JWT Token
    3. 注册接口：`POST /api/auth/register`
    4. 登出接口：`POST /api/auth/logout`
    5. Token 刷新：`POST /api/auth/refresh`
  - 验收：未登录访问业务接口返回 401

- [ ] **JWT Token 中间件**
  - 操作：
    1. 所有业务接口加 JWT 认证依赖
    2. 白名单：登录、注册、健康检查
    3. Token 过期时间：access token 2h，refresh token 7d
  - 位置：新增 `app/security/auth.py`
  - 验收：带有效 Token 访问 200，无效 Token 访问 401

- [ ] **密码安全**
  - 操作：
    1. 密码用 bcrypt / argon2 哈希存储，绝不存明文
    2. 密码强度校验（至少 8 位，含大小写+数字）
    3. 登录失败次数限制（5 次锁定 15 分钟）
  - 验收：数据库里密码是哈希，不是明文

### P1 - 应该做

- [ ] **RBAC 角色分配**
  - 当前：RBAC 框架有，但没和用户绑定
  - 操作：
    1. 默认角色：admin / user / viewer
    2. 新用户注册默认分配 user 角色
    3. 管理接口只有 admin 可访问
  - 验收：普通用户访问 `/api/security/*` 返回 403

- [ ] **操作审计日志**
  - 当前：有 `audit_log.py` 框架，需确认是否集成到所有写操作
  - 操作：
    1. 所有写操作（创建/删除/修改）记录审计日志
    2. 包含：用户 ID、操作类型、资源、时间、IP
    3. 日志保留至少 90 天
  - 验收：操作后数据库审计表有记录

- [ ] **API Key 管理界面**
  - 操作：用户可以在前端创建/查看/撤销自己的 API Key
  - 不需要管理员手动操作数据库

---

## 三、数据持久化

### P0 - 必须做

- [ ] **数据库备份策略**
  - 当前：SQLite 单库，无备份
  - 操作：
    1. 每日凌晨自动备份所有 SQLite 库
    2. 备份文件存到独立目录 / 对象存储
    3. 保留最近 7 天的备份
    4. 写一个恢复测试脚本
  - 位置：`scripts/backup.sh` 或 `app/db_maintenance.py`
  - 验收：手动触发备份，验证备份文件可恢复

- [ ] **敏感数据加密**
  - 操作：
    1. 用户密码：bcrypt 哈希（已做）
    2. API Key：哈希存储（已做）
    3. 其他敏感字段（如模型 API Key）：数据库层面加密存储
  - 验收：直接读数据库文件看不到明文密钥

### P1 - 应该做

- [ ] **数据库升级到 PostgreSQL**
  - 当前：SQLite（7 个库），并发写入会锁库
  - 操作：
    1. 迁移到 PostgreSQL（至少主库用 PG）
    2. 用 SQLAlchemy / asyncpg 连接
    3. 加连接池配置
  - 原因：SQLite 不适合多并发写入，生产环境迟早要换
  - 验收：并发压测 100 请求无锁库错误

- [ ] **Redis 会话缓存**
  - 当前：会话状态在内存
  - 操作：
    1. 用户会话存 Redis（过期自动清理）
    2. 工具调用结果缓存放 Redis
    3. 限流计数器放 Redis
  - 验收：重启服务后用户不需要重新登录

- [ ] **文件清理策略**
  - 当前：上传文件可能堆积
  - 操作：
    1. 上传文件保留 7 天
    2. 临时文件每次启动清理
    3. 定时任务每日凌晨清理
  - 验收：一周后磁盘空间稳定不增长

---

## 四、性能优化

### P0 - 必须做

- [ ] **Gzip 压缩**
  - 当前：已有 `GZipMiddleware minimum_size=1024`
  - 验收：`curl -H "Accept-Encoding: gzip" -I` 响应头有 `Content-Encoding: gzip`

- [ ] **静态资源缓存**
  - 操作：Nginx 配置静态资源缓存
    ```
    location ~* \.(js|css|png|jpg|svg)$ {
        expires 7d;
        add_header Cache-Control "public, immutable";
    }
    ```
  - 验收：静态资源响应头有 `Cache-Control`

### P1 - 应该做

- [ ] **数据库连接池**
  - 操作：如果换 PostgreSQL，配置连接池（pool_size=10, max_overflow=20）
  - 验收：压测时数据库连接数稳定

- [ ] **异步任务队列**
  - 当前：长任务可能阻塞请求
  - 操作：
    1. 重任务（如长链 LLM 调用）放到后台任务
    2. 前端轮询 / SSE 推送结果
    3. 防止请求超时
  - 验收：提交一个长任务立即返回 task_id，不阻塞

- [ ] **启动性能优化**
  - 操作：
    1. 检查启动日志，找出慢的初始化步骤
    2. 非必要组件延后初始化（lazy load）
    3. 目标：冷启动 < 10 秒
  - 验收：从容器启动到健康检查通过 < 10 秒

---

## 五、可观测性

### P0 - 必须做

- [ ] **结构化日志**
  - 当前：有结构化日志框架，需确认生产环境配置
  - 操作：
    1. 生产环境日志级别设为 `INFO` 或 `WARNING`
    2. 日志输出到 stdout（容器标准输出）
    3. 不要输出到文件（容器由 docker 驱动日志收集）
  - 位置：通过 `LOG_LEVEL` 环境变量配置
  - 验收：`docker logs` 能看到结构化 JSON 日志

- [ ] **健康检查接口**
  - 当前：已有 `/api/health`
  - 操作：
    1. 增加数据库连通性检查
    2. 增加 Redis 连通性检查
    3. 增加外部依赖检查（LLM API 可达性）
  - 验收：`curl /api/health` 返回所有依赖的健康状态

- [ ] **Prometheus 指标**
  - 当前：已有 metrics 模块
  - 操作：
    1. 确认 `/metrics` 端点暴露
    2. 确认关键指标：请求量、延迟、错误率、队列长度
    3. Nginx 不要拦截 `/metrics`
  - 验收：Prometheus 能抓取到指标

### P1 - 应该做

- [ ] **Grafana 面板**
  - 当前：已有 Grafana 配置
  - 操作：
    1. 导入 `deploy/grafana-dashboards/` 下的面板
    2. 配置告警规则（错误率 > 5% 告警）
  - 验收：打开 Grafana 能看到实时监控面板

- [ ] **OTel 链路追踪**
  - 当前：已有 OTel 配置
  - 操作：
    1. 确认 OTel Collector 正常运行
    2. 关键接口都有 trace
    3. 能看到请求的完整调用链
  - 验收：在 Jaeger / Grafana Tempo 能看到 trace

- [ ] **错误监控告警**
  - 操作：
    1. 异常错误率 > 5% 告警
    2. 响应时间 P99 > 5s 告警
    3. 磁盘使用率 > 80% 告警
    4. 内存使用率 > 90% 告警
  - 通知方式：邮件 / 企业微信 / 钉钉

---

## 六、部署运维

### P0 - 必须做

- [ ] **Docker 生产镜像**
  - 当前：已有 `deploy/Dockerfile`（多阶段构建，非 root 用户）
  - 操作：
    1. 用 `deploy/Dockerfile` 而不是根目录的简单版
    2. 镜像打标签：`axiom-synapse:v1.0.0`
    3. 推送到镜像仓库（阿里云 ACR / Docker Hub）
  - 验收：镜像 < 1GB，启动后非 root 用户运行

- [ ] **docker-compose 生产配置**
  - 当前：已有 `deploy/docker-compose.yml`（app + Redis + Chroma + OTel + Prometheus + Grafana）
  - 操作：
    1. 确认所有服务都有 `restart: unless-stopped`
    2. 数据卷都挂载了持久化目录
    3. 健康检查配置正确
  - 验收：`docker compose up -d` 一键启动所有服务

- [ ] **Nginx 反向代理**
  - 操作：
    1. Nginx 做前端 + API 反向代理
    2. 静态文件直接由 Nginx 服务
    3. `/api/*` 转发到后端
    4. WebSocket 支持（Upgrade 头）
  - 验收：外网 80/443 端口能访问，后端 8765 不直接暴露

- [ ] **进程守护**
  - 当前：容器用 `restart: unless-stopped`
  - 操作：
    1. 容器异常退出自动重启
    2. 健康检查失败自动重启
    3. 开机自启
  - 验收：手动 kill 容器进程，自动拉起

### P1 - 应该做

- [ ] **K8s 部署**
  - 当前：已有 `deploy/k8s/` Helm Chart
  - 操作：
    1. 配置 HPA（根据 CPU/内存自动扩缩）
    2. 配置 PDB（保证最小可用副本数）
    3. 配置 ConfigMap / Secret
  - 适用：多副本高可用场景

- [ ] **蓝绿部署 / 滚动更新**
  - 操作：
    1. K8s Deployment 配置 `maxSurge=1, maxUnavailable=0`
    2. 新版本部署不中断服务
    3. 出问题能快速回滚
  - 验收：部署新版本时用户无感知

- [ ] **配置管理**
  - 操作：
    1. 所有配置走环境变量
    2. 不同环境（dev/staging/prod）不同配置
    3. 配置变更不需要改代码
  - 验收：改配置不需要重新构建镜像

---

## 七、测试与质量

### P0 - 必须做

- [ ] **离线测试全绿**
  - 当前：816 过 / 2 跳过
  - 操作：
    1. 提交前必须跑 `pytest -m "not e2e"` 全绿
    2. 修复所有 flaky 测试
  - 验收：连续跑 3 次全绿

- [ ] **生产环境冒烟测试**
  - 操作：
    1. 部署完成后自动跑冒烟测试
    2. 覆盖：健康检查、登录、对话、上传、下载
    3. 冒烟失败自动回滚
  - 验收：每次部署自动跑冒烟，全绿才算成功

### P1 - 应该做

- [ ] **CI/CD 流水线**
  - 操作：
    1. 代码提交触发 CI：跑测试 + 构建镜像
    2. 合并到 main 触发 CD：自动部署到 staging
    3. 手动审批后部署到 prod
  - 工具：GitHub Actions / GitLab CI / Jenkins
  - 验收：push 代码后自动跑测试，不用本地手动跑

- [ ] **压力测试**
  - 操作：
    1. 测单接口 QPS 上限
    2. 测并发对话场景
    3. 测长任务场景
    4. 记录性能基线
  - 工具：locust / k6
  - 验收：知道系统的性能瓶颈和容量上限

- [ ] **故障演练**
  - 操作：
    1. 模拟后端挂掉 → 自动重启
    2. 模拟数据库挂掉 → 优雅降级
    3. 模拟 LLM API 超时 → 有重试和超时提示
  - 验收：常见故障都有应对方案，不会导致全站不可用

---

## 八、文档与流程

### P0 - 必须做

- [ ] **部署文档**
  - 内容：
    1. 环境要求（CPU/内存/磁盘）
    2. 一键部署步骤
    3. 配置说明（所有环境变量）
    4. 常见问题排查
  - 位置：`docs/DEPLOY.md`

- [ ] **运维手册**
  - 内容：
    1. 日常巡检项
    2. 日志查看方法
    3. 常见故障处理（服务挂了、数据库锁了、磁盘满了）
    4. 备份恢复流程
    5. 扩容缩容流程
  - 位置：`docs/OPERATIONS.md`

### P1 - 应该做

- [ ] **API 文档**
  - 操作：
    1. 确认 `/api/docs` 有完整的接口文档
    2. 每个接口都有参数说明和示例
    3. 错误码都有说明
  - 注意：生产环境可能关闭 docs，但开发环境需要

- [ ] **版本发布流程**
  - 操作：
    1. 版本号规范（Semantic Versioning）
    2. 每次发布写 changelog
    3. 发布记录归档
  - 验收：能从 changelog 知道每个版本改了什么

---

## 九、上线前最终检查清单

上线前逐项确认：

### 配置项
- [ ] 所有密钥都通过环境变量注入，无硬编码
- [ ] CORS 配置为具体域名，不是 `*`
- [ ] TrustedHost 配置为具体域名，不是 `*`
- [ ] 生产环境关闭 debug 模式
- [ ] 日志级别设为 INFO / WARNING
- [ ] 默认管理员密码已修改（不是默认密码）

### 安全项
- [ ] 用户密码 bcrypt 哈希存储
- [ ] API Key 哈希存储，不明文暴露
- [ ] HTTPS 证书已配置
- [ ] 安全响应头都加上了
- [ ] 速率限制生效
- [ ] 上传文件大小限制配置了

### 数据项
- [ ] 数据库备份策略已配置
- [ ] 数据卷都持久化了，不是容器内存储
- [ ] 敏感数据已加密
- [ ] 文件清理策略已配置

### 运维项
- [ ] 健康检查接口正常
- [ ] 监控告警已配置
- [ ] 日志能正常收集
- [ ] 容器异常自动重启
- [ ] 部署文档和运维手册已就绪
- [ ] 回滚方案已验证

### 测试项
- [ ] 离线测试全绿
- [ ] 生产环境冒烟测试通过
- [ ] 压力测试完成，知道容量上限
- [ ] 故障演练完成

---

## 十、优先级建议

### 第一阶段：单机上线（1-2 周）
目标：自己用 / 小团队内网用，85% → 95%

1. 安全配置（P0）：关 CORS、关 docs、密钥走环境变量
2. 认证授权（P0）：加 JWT 登录
3. 部署（P0）：Docker + Nginx + 健康检查
4. 监控（P0）：日志 + Prometheus + Grafana
5. 文档（P0）：部署文档 + 运维手册

### 第二阶段：对外服务（2-4 周）
目标：对外给用户用，95% → 99%

1. 多租户数据隔离
2. 数据库升级到 PostgreSQL
3. Redis 会话缓存
4. 速率限制完善
5. CI/CD 流水线
6. 压力测试 + 故障演练

### 第三阶段：高可用（后续迭代）
目标：生产级高可用，99% → 99.9%

1. K8s 部署 + HPA 自动扩缩
2. 多副本部署
3. 蓝绿部署 / 灰度发布
4. 异地备份
5. SLO / SLA 监控

---

> **当前状态**：v0.9.0-beta，单机自用约 85%，对外 SaaS 约 40-50%
> **建议路线**：先做第一阶段，达到 95% 可用，再根据用户量决定是否做第二、第三阶段
