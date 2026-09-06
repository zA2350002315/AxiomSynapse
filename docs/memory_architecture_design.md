# SynapseAxiom 多层记忆 + 用户画像 架构设计（P1–P3）

> 状态：设计稿（待评审，未实现）
> 背景：用户明确需要「用户画像」与「多层记忆」（此前「不要画像 / 不要多层」约束已于 2026-08-25 撤销；「不自动转 skill」禁令保留）。
> 目标：在不推翻现有 
>
> `MemoryStore`
>
>  的前提下，补齐结构化画像层 + 显式多层架构 + 决策时自动召回 + 语义检索。



***

## 0. 设计原则



1. **不推翻现有底座**：`MemoryStore` 的评分遗忘（`feedback`/`consolidate` 艾宾浩斯式）、来源门控（`user`/`agent`/`tool`）、`skill`/`lesson` 自动注入通道、`api_system.py` 管理接口 —— 全部保留复用。

2. **画像 ≠ 自动转 skill**：用户画像与 `lesson` 都是「经验沉淀」，但**不进 Skill 系统**（禁令保留）。画像是「对最终用户的认知」，skill 是「可复用操作」。

3. **增量迁移、向后兼容**：现有 `memories` 表结构零改动；`preference` → `profile` 是**蒸馏**（读取后合成），不是搬移 / 删除。

4. **语义检索复用项目已有 ChromaDB/RAG**：不引入新向量依赖。

5. **廉价优先**：画像合成 / 嵌入用低成本模型，不占用主对话 token。



***

## 1. 分层模型



| 层      | 名称              | 内容                                              | 现状                                 |
| ------ | --------------- | ----------------------------------------------- | ---------------------------------- |
| **L0** | Working 工作记忆    | `state.scratchpad` + checkpoint 每步快照            | ✅ 已有（`_step_saver` / SQLite saver） |
| **L1** | Episodic 情景记忆   | 任务轨迹：目标 / 路径 / 结果 / 成本 / 错误类型                   | ❌ 新增 `episodes` 表                  |
| **L2** | Semantic 语义记忆   | `fact` / `preference`（已有）+ **User Profile（新增）** | ⚠️ 加画像层                            |
| **L3** | Procedural 程序记忆 | `skill` / `lesson`（已有，含 `consolidate` 巩固）       | ✅ 已有                               |

**数据流**：



* 任务开始 → `recall_router` 拉「画像 (常驻) + top-k 语义 + 相似情景 + 任务型程序」注入 LLM 上下文。

* LLM 决策 / 反思 → 回写 `episodes` + 触发 `synthesize_profile` / `lesson` 沉淀 → `consolidate` 巩固。



***

## 2. 数据 schema

### 2.1 `profiles` 表（新增）

存储**结构化用户画像**，按 facet 拆分便于部分更新与手动覆盖。



```
CREATE TABLE IF NOT EXISTS profiles (

&#x20;   id          INTEGER PRIMARY KEY AUTOINCREMENT,

&#x20;   facet       TEXT NOT NULL,        -- role | style | decision\_mode | taboo | expertise

&#x20;   value       TEXT NOT NULL,        -- 该 facet 的提炼结论

&#x20;   confidence  REAL NOT NULL DEFAULT 1.0,  -- 0\~1，合成置信度

&#x20;   source      TEXT NOT NULL DEFAULT 'agent', -- user(用户显式) / agent(LLM 蒸馏)

&#x20;   updated\_at  REAL NOT NULL,

&#x20;   UNIQUE(facet)

);
```

> 备选方案：单条 JSON 记录（
>
> `profile_json TEXT`
>
> ），整份覆盖。拆分 facet 方案更利于「手动编辑单个维度」「置信度」「不误删用户显式声明」。本文采用 facet 方案。

**facet 词典**：



* `role`：用户角色 / 身份（如「AI Agent 设计师 / 工程师，SynapseAxiom 主理人」）

* `style`：沟通风格（如「简洁中文、口语化短指令、结论先行、表格交付」）

* `decision_mode`：决策偏好（如「增量重构、一次改一组件、决策点暂停等指令、先治本」）

* `taboo`：禁忌 / 强约束（如「勿 0.0.0.0 全绑、勿擅自 commit、生图测试不真打」）

* `expertise`：专业度 / 领域（如「Python / MCP / FastAPI+React 全栈 / 生图提示词」）

### 2.2 `episodes` 表（新增，P2）



```
CREATE TABLE IF NOT EXISTS episodes (

&#x20;   id            INTEGER PRIMARY KEY AUTOINCREMENT,

&#x20;   thread\_id     TEXT,

&#x20;   goal          TEXT NOT NULL,       -- 任务目标

&#x20;   approach      TEXT,                -- 路径 / 关键决策摘要

&#x20;   outcome       TEXT,                -- success | partial | fail

&#x20;   cost\_tokens   INTEGER,

&#x20;   duration\_s    REAL,

&#x20;   error\_types   TEXT,                -- JSON 数组，如 \["JSONDecodeError"]

&#x20;   embedding\_id  TEXT,                -- 指向 ChromaDB（P3）

&#x20;   created\_at    REAL NOT NULL

);
```

### 2.3 `memories` 表（扩展，向后兼容）



* **现有列完全不动**（`kind/content/importance/score/hit_count/created_at/last_used/source`）。

* P3 可选加 `embedding_id TEXT` 列指向 ChromaDB（迁移脚本 `ALTER TABLE` 补列，缺失则回退 LIKE）。

* 新增 `kind="profile"` **不采用**—— 画像走独立 `profiles` 表，避免与扁平记忆混层。

### 2.4 ChromaDB collection（P3）



* collection 名 `synapse_memories`：存 `memories` + `episodes` 的向量；metadata 带 `kind` / `source` / `importance` / `table`。

* 复用项目已有 ChromaDB 客户端（与 RAG KB 同实例或独立 collection，待定，见 §7）。



***

## 3. 后端接口

### 3.1 `MemoryStore` 扩展



```
\# --- P1: 画像 ---

def upsert\_profile(self, facet: str, value: str, confidence: float = 1.0,

&#x20;                  source: str = "agent") -> None: ...

def get\_profile(self) -> Dict\[str, str]: ...            # {facet: value}

def get\_profile\_prompt(self) -> str: ...                # 合并成系统上下文片段

def synthesize\_profile(self, llm\_fn, force: bool = False) -> Dict: ...

&#x20;   # 读 preference+fact+近期 episode → LLM 蒸馏成 5 facet → upsert\_profile

&#x20;   # 幂等：仅当 source=='agent' 才覆盖；用户显式(source=='user')不被覆盖

\# --- P2: 情景 + 召回路由 ---

def add\_episode(self, goal, approach, outcome, cost\_tokens=None,

&#x20;               duration\_s=None, error\_types=None) -> int: ...

def search\_episodes(self, query: str, k: int = 3) -> List\[Dict]: ...

def recall\_router(self, task\_goal: str, k: int = 5) -> Dict:

&#x20;   # 返回 {profile, semantic: \[...], episodic: \[...], procedural: \[...]}

\# --- P3: 语义检索 ---

def reindex\_embeddings(self, embed\_fn) -> int: ...      # 存量灌 ChromaDB

def search(self, query, k=5, sources=None) -> List\[Dict]:

&#x20;   # 优先 ChromaDB 向量召回；失败/未索引回退原 LIKE
```

### 3.2 `agent_engine/` 包 注入点（P1/P2）



* P1：`_build_graph` / 会话初始化时，把 `get_profile_prompt()` 拼进 system prompt（常驻，每次任务都带）。

* P2：`graph_runtime._build_context` 起点调 `recall_router(task_goal)`，把 `{profile, semantic, episodic, procedural}` 拼进上下文；**保留**现有 `top(3, TRUSTED_SOURCES)` 注入与 `exps` 通道（lesson/skill），叠加画像与情景，不替换。

### 3.3 反思回写（P2/P3）



* `agent_engine._finalize` 阶段（已有 lesson 逻辑）：任务结束写 `episode`（outcome/error\_types/cost）；成功链路触发 `synthesize_profile`（轻量、可节流）；失败触发现有 `lesson` 注入（error\_type 关联）。

* 画像合成节流：仅在 `consolidate()` 周期或 episode 累计阈值时触发，避免每任务都调 LLM。

### 3.4 API（`app/api_system.py`）



```
GET  /api/profile           # 返回画像 facets（前端「画像」tab）

PUT  /api/profile            # 手动编辑/覆盖某 facet（source='user'，不被蒸馏覆盖）

GET  /api/episodes?limit=20  # 情景时间线（P2 前端）

POST /api/memory/synthesize  # 手动触发画像合成（调试用）
```



***

## 4. 前端



* **新增「画像」tab**（右侧栏或设置页）：展示 5 个 facet（角色 / 风格 / 决策模式 / 禁忌 / 专业度），显示置信度；可手动编辑（PUT `/api/profile`，`source='user'` 标记，LLM 不再覆盖）。

* **记忆管理页增强**（现有 `api_system` 前端）：按 kind /source/ 层筛选；P2 加 episode 时间线（目标→结果→成本→错误类型）。

* **任务开始可见性**：输入框上方或运行日志显示「本次带入：画像 ✓ / 相关记忆 N 条 / 相似情景 M 条」，让召回透明（对应你之前「记忆写了但决策时没用上」的痛点）。



***

## 5. 迁移与兼容



* `memories` 表结构零改动；存量 `preference` 保留不删（仍是语义层来源之一）。

* `profiles` / `episodes` 为新表，`__init__` 时 `executescript` 建表，缺失补列，不影响旧库。

* 画像首次合成是**异步 / 低优先 / 节流**，失败不影响主流程（try/except 包住，回退「无画像」）。

* P3 ChromaDB 未就绪时 `search` 自动回退 LIKE，向后兼容。



***

## 6. 分阶段文件级改动

### P1 用户画像层



* `app/memory_store.py`：`profiles` 表 + `upsert_profile` / `get_profile` / `get_profile_prompt` / `synthesize_profile`

* `app/agent_engine/ 包`：任务开始注入 `get_profile_prompt()`；暴露 `profile` 只读工具

* `app/api_system.py`：`GET/PUT /api/profile` + `POST /api/memory/synthesize`

* `frontend`：新增「画像」tab

### P2 情景层 + 召回路由



* `app/memory_store.py`：`episodes` 表 + `add_episode` / `search_episodes` / `recall_router`

* `app/graph_runtime/ 包`：注入点调 `recall_router`（叠加现有 top/exps）

* `frontend`：episode 时间线 + 任务开始召回透明条

### P3 语义检索升级



* `app/memory_store.py`：ChromaDB 客户端 + `reindex_embeddings` + `search` 向量召回（失败回退 LIKE）

* 反思回写闭环接通（`_finalize` → `synthesize_profile` / `episode`）



***

## 7. 风险 / 开放问题



1. **画像合成频率与成本**：用廉价模型（如 deepseek-v4-flash 或更小），节流到 consolidate 周期 /episode 阈值，避免每任务调 LLM。

2. **画像误覆盖用户真实意图**：用户显式 `source='user'` 的 facet 不被 LLM 蒸馏覆盖；展示置信度；手动可改。

3. **ChromaDB 实例归属**：与现有 RAG KB 同实例（独立 collection）还是独立实例？需确认项目 ChromaDB 接入点（Equality-Agent 已用，SynapseAxiom 侧待查）。

4. **episode 体积膨胀**：长任务 episode 摘要需截断；仅存 goal/approach/outcome 摘要，不存全量轨迹（全量在 checkpoint db）。



***

## 8. 验收标准



* **P1**：「画像」tab 可见 5 facet；新任务系统上下文含画像片段；存量 `preference` 不丢失；手动编辑生效且不被蒸馏覆盖。

* **P2**：任务结束写 `episode`；`recall_router` 返回结构化包；相似任务能召回历史情景；现有 top/exps 注入不被破坏。

* **P3**：`search` 返回语义相关结果（非仅关键词命中）；反思回写更新画像 /episode；ChromaDB 不可用时回退 LIKE。



***

## 9. Token 预算与边界化策略（省 token 同时补短板）

> 核心命题：
>
> **画像 / 多层记忆带来的 token 增加可控，且 ROI 为正**
>
> —— 前提是把 OpenOPC 那种「整文件 
>
> `always:true`
>
>  全量注入」换成「
>
> **缓存前缀 + 分层有界注入**
>
> 」。
> 对照：OpenOPC 的 memory 技能 
>
> `always:true`
>
>  把
>
> **全部**
>
>  markdown 无差别塞进每次请求（无 top-k、无重要性门控、无体积上限），是朴素版「乘法陷阱」。我们要比它省。

### 9.1 五种边界化杠杆（默认全开）



| # | 杠杆                    | 做法                                                                                                        | 省 token 效果               |
| - | --------------------- | --------------------------------------------------------------------------------------------------------- | ------------------------ |
| 1 | **入口节点注入（最关键）**       | 画像 / 召回包只在 `planner_node` 拼一次，存 `state.scratchpad["_ctx"]`；后续 ≤59 步从 scratchpad 读，**不每步重拼 system prompt** | 把「×60 重发」砍成 **×1**，是最大杠杆 |
| 2 | **稳定层常驻 + 经验层 top-k** | 画像 / 硬约束（≤800 tok）作**缓存前缀**常驻；语义 / 情景 / 程序记忆**有界 top-k**（各 3–5 条，单条 ≤400 tok）按需拉                          | 常驻量锁死；经验层总量 ≤4K          |
| 3 | **重要性门控**             | 只有 `importance≥阈值` 的记忆进自动召回；流水 / 低分不自动灌                                                                   | 避免噪音挤占上下文                |
| 4 | **上下文去重**             | 已出现在近期对话的记忆不重复注入（与刚聊过的内容撞车则跳过）                                                                            | 避免与对话历史重复计费              |
| 5 | **廉价模型做合成 / 嵌入**      | `synthesize_profile` / `reindex_embeddings` 用 deepseek-v4-flash 或更小模型，不占主对话 token                         | 维护成本与主链路隔离               |

### 9.2 分层注入形态（对齐 OpenOPC 分层，但做精细）



```
\[缓存前缀 · 稳定层 · always + 可缓存]            ← profile(5 facet, ≤800 tok) + taboo 硬约束

&#x20;  ↓ （prompt cache：命中后输入按 \~1/10 计费）

\[入口节点 · 经验层 · top-k 有界]                 ← semantic(3) + episodic(2-3) + procedural(1-2)

&#x20;  ↓ （仅 planner\_node 拼一次，写入 scratchpad）

\[后续节点 · 零新增]                              ← 从 state.scratchpad\["\_ctx"] 读，不重拼
```



* **可缓存前缀**：主流 provider（OpenAI / Anthropic / DeepSeek）支持 prompt caching，画像这段前缀命中缓存后按折扣计费。画像更新频率低（节流到 consolidate 周期），天然适合做缓存锚点。

* **画像体积硬上限**：`synthesize_profile` 合成时截断到 ≤800 tok；只有 `confidence≥0.6` 的 facet 才进常驻前缀，低置信 facet 下沉到经验层按需召回。

### 9.3 借鉴 OpenOPC 的两个真有效机制



1. **2-reflection 晋升阈值**：经验 /lesson 需「复现 2 次」才升级为常驻 playbook 或固化进画像；一次性噪音不固化成永久规则（避免画像 / 记忆被偶发事件污染、越攒越噪）。

2. **稳定层 vs 经验层分层**：`always:true` 只给「稳定硬约束 / 通信默认」类（小、低变率）；经验 /skill/ 情景走 top-k 按需加载（变率高、体量大）。分层思路对的，但把「按需加载」做精细（top-k 而非全量）就是比 OpenOPC 省的点。

### 9.4 预算测算（单次任务增量）



| 层             | 增量 / 任务                     | 备注                                 |
| ------------- | --------------------------- | ---------------------------------- |
| P1 画像（缓存前缀常驻） | ≤800 tok ×1（命中缓存≈80 tok 计费） | `always` 但可缓存，边际成本极低               |
| P2 召回路由（入口一次） | ≤4K tok ×1                  | 不每步重发；相似情景命中一次即回本                  |
| P3 语义检索       | **0 增加**                    | 只改「怎么找」，不改「注入多少」                   |
| 最坏未边界化（反例）    | 60 步 × 4K ≈ 240K            | 即 OpenOPC `always:true` 朴素版，本设计已规避 |

### 9.5 透明化（对应「记忆写了但决策时没用上」痛点）



* 任务开始 / 运行日志显示「本次带入：画像 ✓ / 相关记忆 N 条 / 相似情景 M 条 / 缓存命中 ✅」，让每次注入量可见、可审计；超预算时前端告警（如 top-k 实际 > 阈值）。



***

## 10. 记忆内功五缺口与 M0–M4 路线图（2026-08-25 增补）

> 背景：P1 用户画像层已于本日回滚（MemoryStore 本身已记用户偏好 / 事实，画像层被判定为多余摘要层）。
> 下方五缺口来自 agent 对自身记忆模块的自评，恰好补齐原 P1–P3（画像 / 情景层 / ChromaDB 语义检索）未覆盖的
>
> **存储层内功**
>
> 。
> 这五条与「是否做画像」无关 —— 是底座记忆本身的短板，无论画像层存废都成立。

### 10.1 五缺口现状核对



| #  | 缺口                 | 当前 `memory_store` 现状                                                        | 结论                           |
| -- | ------------------ | --------------------------------------------------------------------------- | ---------------------------- |
| G1 | 工作记忆缓冲（翻页失忆）       | per-session `scratchpad` 存在，但前端重载不恢复历史、且跨会话会泄漏（见 T230 bug，已修）               | 真缺口（泄漏 + 重载丢 两面；泄漏已修，重载恢复待做） |
| G2 | 衰减器（存了永不降权）        | 有 `score`/`hit_count`/`last_used`，但无时间衰减公式，`score` 只被 feedback 改，不随「很久没用」沉底 | 真缺口                          |
| G3 | 关联图谱（条目孤立）         | 记忆为孤立行，无 links 表，召回仅按 kind / 文本相关                                           | 真缺口                          |
| G4 | 纠错回路（错的恒成立）        | `feedback()` 可降到 -1000 强制淘汰，但无「被证伪 / 被取代」语义标记 —— 错的记忆只是分数低，无显式撤回            | 部分具备 → 需升级                   |
| G5 | 情绪 / 社交维度（只记 what） | 无 `mood`/`sentiment` 字段，只存 content                                          | 真缺口                          |

### 10.2 路线图（按风险升序，可独立验证）



* **M0 工作记忆缓冲**：前端 session resume（重载恢复历史）+ 会话隔离（T230 已写好的 scratchpad 产物字段重置已修复跨会话泄漏）。闭环「新窗口带旧产物」+「翻页失忆」。

* **M1 衰减器**：加 `created_at` 列 + `decay_score()`，按 recency 周期性重算，`last_used` 越久 `effective_score` 越低 → 自然沉底。闭合用户此前吐槽的「保鲜期」问题。纯存储层、零前端、不碰对话流，风险最低。

* **M2 纠错回路**：`feedback` 升级为 `status: active|retracted` + `superseded_by` + `correct()`；召回默认过滤 retracted（除非显式查全量）。错的记忆显式撤回而非仅降分。

* **M3 关联图谱**：`memory_links(from_id,to_id,relation,weight)` 表；在 `consolidate()` 或 LLM 抽取步建链；召回时图遍历带出关联记忆（「讨厌香菜 ↔ 在减肥」）。

* **M4 情绪 / 社交维度**：`memories.mood` 字段 + episode 情感标签（谁喜欢什么风格、聊得开不开心）。

### 10.3 与原 P1–P3 的关系



* P1（画像）：**已回滚**，本路线图不再启用。

* P2/P3（情景层 + ChromaDB 语义检索）：保留为远期增强，不与 M0–M4 冲突；M3 关联图谱可视为 P2 的轻量前置。

* 优先级建议：**M1 → M2 → M3 → M4 → M0**（M0 含已写好的 T230 部署，可随时单独上）。

### 10.4 Token 预算影响（对齐 §9）



* M1/M2/M4：纯存储层改动，推理时**零增加**（只在 `top()` 排序 / 过滤逻辑里多算几列）。

* M3：图遍历 top-k 邻接，增量 ≤ 1–2K tok / 次，可控。

* M0：前端改动，无推理 token 变化。

### 10.5 实施状态（2026-08-25 已完成）

M0–M4 全部落地，实例 A（SA\_HOST=10.10.9.233）已重启加载，单元 + 在线验证通过。



| 里程碑       | 落点                                                                                                                                                                                                                                                                                                                           | 验证                                                |
| --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| M0 工作记忆缓冲 | 后端 T230 scratchpad 产物字段重置（跨会话隔离，已于前轮合入）；前端 `console.ts` `hydrate()` 在刷新时从 `/api/sessions` 拉回历史会话（服务端为权威源），实测 5 个 thread、单 thread 20 条消息可恢复                                                                                                                                                                                   | 在线 `/api/sessions` 返回 threads + 消息 ✓              |
| M1 衰减器    | `memory_store.top()` 改用 `effective_score = score × 0.5^(idle_days/30)` 重排；`decay_factor/effective_score` 暴露                                                                                                                                                                                                                  | 单元：60 天闲置记忆 effective 0.75 沉底、新鲜记忆 5.0 居首 ✓       |
| M2 纠错回路   | `memories` 加 `status(active\|retracted)` + `superseded_by`；`retract/reinstate/supersede`；`top/search` 默认过滤 retracted                                                                                                                                                                                                         | 单元 + 在线：`/api/memory/retract` 后列表过滤 ✓             |
| M3 关联图谱   | 新 `memory_links` 表（无向双链）；`link/unlink/links_for/related`；`top(include_related=2)` 在 llm\_node 注入点带出关联记忆（受限可信来源 + 排除 lesson，沿用毒化防护）；**自动建链**：`add()` 写入即增量连 top-k 共现邻居（Dice 系数，零 LLM 成本），`consolidate()` 每 20 任务全量重算 `cooccur` 边（手动 `related` 边不受影响）；新增 `rebuild_links()` + `link_count()` + `POST /api/memory/rebuild-links` | 单元：增量建链 + 全量重建 + 孤立记忆无 cooccur 边 + 手动边隔离 ✓；在线端点 ✓ |
| M4 情绪维度   | `memories` 加 `mood` 列；`add(mood=)` / `remember(mood=)` 工具支持；`all/top/search` 透传                                                                                                                                                                                                                                              | 单元：mood positive/negative 透传 ✓                    |

> 注：
>
> `profiles`
>
>  画像表 + API 仍作为底层能力保留（P1 前端 tab 已回滚），与 M0–M4 互不冲突。
> 自动建链采用 
>
> **Dice 共现启发式**
>
> （停用词过滤 + 至少 2 共享词元 + 阈值 0.2 + 每节点上限 6），零 LLM 成本、确定可复现；非 LLM 抽取，避免每次写入 / 巩固额外 token 开销（对齐成本敏感约束）。

## 11. 突触因果化（Tier2）—— 权重从 "建议" 变 "因果"  ⚠️【已移除 / 废弃】

> ⚠️ 
>
> **本节 Tier2 因果化设计已于 2026-08-25 经用户拍板彻底移除，相关代码已从源码删除，无残留。**
> 移除原因：实测判定为 "无用功、反而更差"—— 因果硬阻断干预未提升任务成功率，反而引入重生成开销与误阻断风险。
> 对应删除：
>
> `app/synapses.py`
>
>  的 
>
> `action_prior`
>
> /
>
> `best_alternative`
>
> /
>
> `propose_ban`
>
>  与阈值常量（MIN_SAMPLES/BAD_RATE/GOOD_RATE）；
> `app/graph_runtime/ 包`
>
>  的 
>
> `_SYNAPSE_META_TOOLS`
>
> 、
>
> `_synapse_ban`
>
>  干预段、
>
> `pop("_synapse_ban")`
>
> ；
> `app/agent_engine/ 包`
>
>  的 
>
> `_build_tools(ban=)`
>
> /
>
> `_catalog_action_names(ban=)`
>
> ；
>
> `eval/run_eval.py`
>
> /
>
> `eval/eval_run.py`
>
>  的 
>
> `aggregate_overrides`
>
>  指标。
> 保留（与 Tier2 无关）：
>
> `record`
>
> /
>
> `edge_health`
>
> /
>
> `health_summary`
>
> /
>
> `decay_stale`
>
> 、
>
> `action:*`
>
>  中性选择边（Tier1 权重统计）、
>
> `FORCE_APPROVE`
>
>  HITL、
>
> `SLOW_TOOL_HINT`
>
> 。

核心问题：原 `synapses.py` 已记录每条 node→node 边的成败统计（`record`/`edge_health`/`health_summary`），

但只把 "成功率" 当**文本提示**塞进 prompt（planner/route\_tool 注入），弱模型（deepseek）常无视提示 → 仍是 "建议型"。

Tier2 把权重做成**因果干预**：LLM 选定 action 后、执行前，用历史成败先验**硬阻断确认差的 action**（从 Schema 移除后强制重生成），而非只劝。

### 11.1 数据模型（复用现有 schema，仅补 action 级伪边）



* 既有 `record(from, to, ok, dur)` 加 `neutral=True`：记 "选择" 边 `llm_node>action:<tool>`（仅计 count，不污染 ok\_rate）。

* 工具执行后 `record("action:<tool>", "llm_node", ok=result.ok, dur)`：action 级成败边（因果化核心信号）。

* 复用 `decay_stale()`：陈旧失败边 30 天无成功自动回弹，防差工具被永久锁定。

### 11.2 因果决策函数（app/synapses.py）



* `action_prior(action)` → `{count, ok_rate}`（读 `action:<tool>>llm_node` 边）。

* `best_alternative(catalog, exclude, good_rate=0.7)` → 候选中 ok\_rate≥0.7 且样本够的最优替代。

* `propose_ban(chosen, catalog, is_forced, min_samples=5, bad_rate=0.25, good_rate=0.70)` → 应阻断的 action 列表。

  规则：chosen 中某 action `ok_rate<0.25` 且样本≥5，且 catalog 存在 `ok_rate≥0.70` 确信优替 → 阻断。

### 11.3 干预落点（app/graph\_runtime.py・llm\_node）



* LLM 产出 `tool_calls` 后、写入 `scratchpad` 前插因果检查：

  `propose_ban(chosen, catalog, is_forced=λ(a: a∈FORCE_APPROVE|a∈agent.sensitive|a∈元工具))`。

* 命中 → 设 `scratchpad["_synapse_ban"]`、追加 "⚠ 引擎约束：禁止调用 X（历史成功率过低）"、移除该 action 的 Schema 后 `continue` 重生成（复用拒绝 / 幻觉纠正循环预算，`range(2)→range(3)`）。

* 每步 `llm_node` 入口 `pop("_synapse_ban")` —— 跨步重新评估，不残留。

* `tool_node._exec_one` 工具跑完记 `action:<tool>→llm_node` 成败边（模块级全局 dict + 锁，并行子图安全）。

* `_build_tools(thread_id, ban=...)` / `_catalog_action_names(thread_id, ban=...)`：传 ban 过滤 Schema 与候选集。

### 11.4 安全闸门（防弱模型被错权重带偏）



| 参数             | 值    | 作用                                                         |
| -------------- | ---- | ---------------------------------------------------------- |
| MIN\_SAMPLES   | 5    | 冷启动：样本不足权重是噪声，不干预                                          |
| BAD\_RATE      | 0.25 | 确信差边才硬改                                                    |
| GOOD\_RATE     | 0.70 | 必须有确信优替才改，不盲目换                                             |
| 元工具 / 写 / 审批动作 | 永不阻断 | `is_forced` 排除 enable\_tool\_group/load\_skill/ 写承诺 / 强制审批 |
| decay\_stale   | 30 天 | 陈旧失败自动回弹，差工具可自愈                                            |

因果改写只在 "确信差→确信优替" 同时存在时触发；否则退回既有文本提示。权重错了最多让模型多试一次，不会锁死正确路径。

### 11.5 验证



* 单元（临时库 9 例全过）：action 成败边 /neutral 选择边 /propose\_ban 阻断 / 样本不足不干预 / 差无优替不阻断 /forced 不阻断 /best\_alternative/decay 回弹。

* 在线：实例 A（10.10.9.233）重启加载，home/memories=200，`from app import synapses` 顶层 import 经 build\_graph 验证无循环依赖。

* 待真实轨迹累积后观察 `synapses.json` 的 `action:*→llm_node` 边增长，并用 `eval/eval_run.py` 对比 `synapse_override_rate` + 任务成功率（若 override 反而降成功率→回退 MIN\_SAMPLES）。