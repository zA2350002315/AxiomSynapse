# 超级进化记忆（Super-Evolution Memory）需求文档

> ⚠️ **历史文档**：本文档为早期需求评审稿，其中"现状"部分的文件路径/行号/功能状态可能已过时。
> 项目：AxiomSynapse（小 E） ｜ 版本：v1.0 ｜ 状态：待评审（历史）
> 目标：让记忆系统从「经验蒸馏」升级为「原文存档 + 全文检索 + 自动进化」的三层记忆架构
> 注：原文存档（transcript_store）、全文检索（FTS5）等部分功能已在后续版本中实现。



***

## 1. 背景与动机

### 1.1 现状（基于源码实测）



| 层      | 现有实现                                | 位置                                   | 状态     |
| ------ | ----------------------------------- | ------------------------------------ | ------ |
| 经验记忆   | memories 表（score / 衰减 / 纠错 / 图关联）   | `memory_store.py`                    | ✅ 成熟   |
| 用户画像   | profiles 表（facet + confidence）      | `memory_store.py`                    | ✅ 有    |
| 记忆注入   | llm\_node 每轮 `top(3)` + 经验 `top(4)` | `graph_runtime/ 包:276,330`           | ✅ 有    |
| 原文存档   | chat\_history.json（**前端回写**，引擎不落盘）  | `chat_history.py`                    | ⚠️ 半残  |
| 全文检索   | 仅 `LIKE %q%` 模糊匹配                   | `memory_store.py:search`             | ❌ 弱    |
| 技能蒸馏   | distill.py 完整实现，**默认关闭**            | `distill.py` / `agent_engine/ 包:914` | ⚠️ 未启用 |
| A2A 对话 | 不写记忆、不进 sessions                    | `a2a_server.py`                      | ❌ 盲区   |

### 1.2 核心痛点



1. **小 E 不记得 "说过的话"**—— 只存蒸馏后的经验，不存原文。用户问 "上次那个暗号 / 路径 / 决定"，答不上来（实测：记忆库 8 条 lesson，无原文）。

2. **检索能力弱**——`LIKE %关键词%` 无法做中文分词 / 相关性排序，跨会话找东西基本靠猜。

3. **自进化开关是关的**——`enable_distill=False`，复杂任务的成功轨迹不会自动长成技能。

4. **A2A 是记忆盲区**—— 通过 A2A 的对话不落任何记忆，协作信息丢失。

### 1.3 成本约束（用户明确要求）



* **零新增 LLM 调用**：原文存档 / 检索全部用 SQLite 原生能力（FTS5），不调用模型做摘要 / 嵌入。

* **蒸馏开启但必须省钱**：蒸馏仅对「成功 + ≥4 步 + ≥2 工具」的复杂任务触发（现有门槛），且固定用 `deepseek-v4-flash` 便宜模型。

* 不引入新依赖：继续用标准库 `sqlite3`（FTS5 为 SQLite 内置）。



***

## 2. 目标

把记忆系统升级为三层架构：



```
┌─────────────────────────────────────────────────┐

│ 第 1 层：原文存档层（transcripts，FTS5 全文检索）  │

│   引擎自动落盘每一轮 user/assistant/tool 消息     │

│   ——"记得说过的话"，可检索、可回放               │

├─────────────────────────────────────────────────┤

│ 第 2 层：经验记忆层（memories，现有，增强检索）    │

│   score 衰减 / 纠错回路 / 关联图谱 / 用户画像     │

│   ——"记得学到的经验"，自动注入上下文              │

├─────────────────────────────────────────────────┤

│ 第 3 层：技能进化层（SKILL.md 蒸馏，开启）         │

│   复杂任务成功 → 蒸馏为可复用技能，写入 .skills/   │

│   ——"越用越会"，能力自增长                       │

└─────────────────────────────────────────────────┘
```

**验收标准（一句话）**：下次用户问 "我们上次讨论的 XX 是什么 / 怎么做的"，小 E 能检索原文并给出准确回答，且复杂任务成功后自动长出新技能。



***

## 3. 功能需求

### FR-1 原文自动存档（零 LLM 成本）



* **FR-1.1** 引擎每次 run 结束后，将本会话（thread\_id）的 user/assistant/tool 消息**自动落盘**到 SQLite `transcripts` 表。

* **FR-1.2** 落盘**不依赖前端回写**（现 chat\_history.json 依赖前端，浏览器不开就没记录）。

* **FR-1.3** 去重：同一条消息（thread\_id + role + content 哈希）不重复写入。

* **FR-1.4** A2A 对话同样落盘（A2A executor 复用 AGENT.run，自动覆盖）。

* **FR-1.5** 存量兼容：不迁移 chat\_history.json 旧数据（只对新对话生效），避免动前端协议。

### FR-2 全文检索（FTS5）



* **FR-2.1** `transcripts` 建 FTS5 虚拟表（trigram tokenizer，**中文按字符匹配**，无需分词库）。

* **FR-2.2** 新增 `search_transcripts(query, k)`：FTS5 `MATCH` 查询 + 时间降序，返回原文片段 + 会话上下文。

* **FR-2.3** 统一检索入口 `GET /api/search?q=...&k=...`：同时搜 memories（经验）+ transcripts（原文），前端 / 调用方一次拿到两类结果。

### FR-3 记忆检索注入增强（零 LLM 成本）



* **FR-3.1** llm\_node 现有记忆注入不变（top (3) 经验）。

* **FR-3.2** 新增可选：当会话早期内容被 ContextCompressor 裁剪时，用 FTS5 检索裁剪掉的消息，把**最相关的 1-2 条原文**拼入历史摘要注入（替代纯摘要，防关键信息在裁剪中丢失）。

* **注**：默认注入仍以经验记忆为主；原文检索注入仅在裁剪发生时启用，控制 token 成本。

### FR-4 技能蒸馏开启（省钱版）



* **FR-4.1** `enable_distill` 默认改为 `True`（现有门槛兜底：成功 + ≥4 步 + ≥2 工具才触发，失败 / 截断不蒸馏）。

* **FR-4.2** 蒸馏模型固定 `deepseek-v4-flash`（distill\_skill 调用处显式传 model，**不跟主模型**）。

* **FR-4.3** 蒸馏产物打 `source=distill` 标记（现有能力），30 天未使用自动淘汰（现有 prune 机制，无需新写）。

### FR-5 前端可视化（轻量）



* **FR-5.1** `/api/search` 结果前端展示（控制台新增 "记忆检索" 入口，或复用现有记忆面板）。

* **FR-5.2** 记忆面板显示 transcripts 数量与最近对话记录（只读）。



***

## 4. 非功能需求



| 项  | 要求                                                              |
| -- | --------------------------------------------------------------- |
| 成本 | 0 新增 LLM 调用（检索 / 存档纯 SQL）；蒸馏月成本 ≈ 几元（flash 模型）                  |
| 依赖 | 仅标准库 sqlite3（FTS5 内置，SQLite ≥3.34 需 trigram 支持，本机 3.4x ✅）       |
| 性能 | 存档为 INSERT OR IGNORE（每轮 ≤ 数十条）；FTS5 查询毫秒级                       |
| 安全 | transcripts 含 tool 输出，检索结果**不自动注入**（只注入 user/agent 消息）；沿用现有毒化防护 |
| 兼容 | 不破坏现有 /api/memories、/api/chat、A2A 协议                            |
| 存储 | transcripts 表独立于 memory.db，可单独清理                                |



***

## 5. 数据模型设计



```
\-- 原文存档（新建，存于 memory.db 或独立 transcripts.db）

CREATE TABLE IF NOT EXISTS transcripts (

&#x20;   id          INTEGER PRIMARY KEY AUTOINCREMENT,

&#x20;   thread\_id   TEXT NOT NULL,

&#x20;   role        TEXT NOT NULL,          -- user / assistant / tool

&#x20;   content     TEXT NOT NULL,

&#x20;   msg\_hash    TEXT NOT NULL UNIQUE,   -- sha1(thread\_id|role|content) 去重

&#x20;   ts          REAL NOT NULL

);

CREATE INDEX IF NOT EXISTS idx\_tr\_thread ON transcripts(thread\_id, ts);

\-- FTS5 全文索引（trigram：中文无需分词）

CREATE VIRTUAL TABLE IF NOT EXISTS transcripts\_fts USING fts5(

&#x20;   content, thread\_id, role,

&#x20;   tokenize='trigram'

);
```

**消息落盘时机**：`agent_engine.run()` 的 `_finalize` 末尾（state.messages 为最终快照），逐条 INSERT OR IGNORE。

**统一检索返回结构**：



```
{

&#x20; "query": "暗号",

&#x20; "memories": \[{"id": 1, "kind": "fact", "content": "...", "score": 4.2, ...}],

&#x20; "transcripts": \[{"thread\_id": "t1", "role": "user", "content": "...", "ts": 123.4, "snippet": "..."}],

&#x20; "total": {"memories": 3, "transcripts": 5}

}
```



***

## 6. 涉及文件与改动



| 文件                    | 改动                                                                                       |
| --------------------- | ---------------------------------------------------------------------------------------- |
| `app/memory_store.py` | + transcripts 建表（FTS5）；+ `log_message()`；+ `search_transcripts()`；+ `transcript_count()` |
| `app/agent_engine/ 包` | `enable_distill` 默认 True；`_finalize` 末尾调 log\_message 落盘；蒸馏 model 固定 flash               |
| `app/api_system.py`   | + `handle_search()`（统一检索 memories + transcripts）                                         |
| `app/server.py`       | + GET `/api/search` 路由                                                                   |
| 前端（assets）            | 可选：记忆面板加检索框（本期可后置）                                                                       |



***

## 7. 验收测试



1. **存档**：发一条含 "暗号 紫罗兰 - 7 - 柚子" 的消息 → 查 `transcripts` 表有记录，重复发送不产生重复行。

2. **检索**：`GET /api/search?q=紫罗兰` → transcripts 命中原文，memories 命中相关经验。

3. **蒸馏**：执行一个 ≥4 步 + ≥2 工具的复杂任务（如 "查资料→写文件"）→ `.skills/` 出现新 SKILL.md，且 log 显示用 flash 模型。

4. **A2A 存档**：通过 A2A SendMessage 对话后 → transcripts 有该 thread 记录。

5. **回归**：/api/chat 正常、A2A 正常、/api/memories 正常。



***

## 8. 明确不做（本期）



* ❌ 向量嵌入 / 语义检索（要 LLM，超成本约束）

* ❌ chat\_history.json 旧数据迁移

* ❌ transcripts 自动注入全部上下文（只做裁剪兜底检索，控制 token）

* ❌ 前端大改（记忆面板检索框后置）



***

*需求版本 v1.0・2026-08-26・基于源码逐行核对后编写*