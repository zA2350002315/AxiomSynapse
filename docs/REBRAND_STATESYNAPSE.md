# StateSynapse 改名决策与迁移设计

> 项目：SynapseAgent（小E）｜ 决策：主品牌名从 `SynapseAgent` → `StateSynapse`
> 状态：**决策文档（只读）**，不动代码
> 范围：品牌名 / 目录名 / 类名 / 文档 / A2A Agent Card 的全套迁移方案
> 写作时间：2026-08-28

---

## 0. TL;DR（一页纸决策）

| 项 | 旧 | 新 | 改动等级 |
|---|---|---|---|
| 项目主品牌名 | `SynapseAgent` | **`StateSynapse`** | 🔴 必改 |
| 项目根目录 | `synapse-agent-portable/` | `statesynapse/` | 🟡 建议改 |
| 核心包（目录） | `synapse_agent/` | `statesynapse/core/` | 🟡 建议改 |
| 应用层（目录） | `app/` | `statesynapse/runtime/` | 🟡 建议改 |
| 内部类名 | `SynapseState` / `SynapseGraph` / `ToolAgent` | **保留不变** | 🟢 不改 |
| 范式名 | `Learnable Synapse Graph` | **保留不变** | 🟢 不改 |
| 内置人设 | `小E` | **保留不变** | 🟢 不改 |
| A2A Agent Card `name` | `SynapseAgent` | `StateSynapse` | 🔴 必改 |
| 持久化数据文件 | `synapses.json` | `statesynapse.json` | 🟡 建议改（但需考虑兼容性）|
| 文档标题 | 8 份散落提"SynapseAgent" | 统一改为 `StateSynapse` | 🟡 建议改 |

**核心原则**：技术名（StateSynapse）和范式名（Learnable Synapse Graph）解耦；技术名和 IP 名（小E / 猫耳）解耦。

---

## 1. 为什么改名

### 1.1 撞名风险（已实测）

公网存在同名项目 `github.com/alex8224/synapse-agent`：
- 实现：基于 LangChain Deep Agents 的终端 coding agent
- 定位：和本项目**完全不同**
- 影响：本项目未来发博客 / 贴 GitHub / 写简历时，搜 `synapse-agent` 第一个出来的是 alex8224 的项目，**核心叙事被淹没**

### 1.2 命名价值评估

| 候选 | 撞名 | 学术背书 | HR 可读 | 范式表达 | 综合 |
|---|---|---|---|---|---|
| `SynapseAgent`（旧） | ❌ 高 | 中 | 中 | 弱（"Agent"太泛） | ⭐⭐ |
| `StateSynapse`（新） | ✅ 低 | 中（State + Synapse 神经科学概念） | 强 | **强**（项目本身范式） | ⭐⭐⭐⭐ |
| `HebbAgent` | ✅ 低 | **强**（Hebbian 1949 经典） | 强 | 中 | ⭐⭐⭐⭐ |
| `SynapseGraph` | ❌ 中（学术同名） | 中 | 强 | 强 | ⭐⭐⭐ |
| `MiaoAgent` | ✅ 极低 | ❌ 无 | 弱（风格化） | 弱 | ⭐⭐ |

**选 `StateSynapse` 的理由**：
- 不像 `SynapseAgent` 那样撞 alex8224 的项目
- 不像 `SynapseGraph` 那样撞学术库同名
- 不像 `HebbAgent` 那样虽然有学术背书但**牺牲了项目本身的范式表达**
- 名字本身就是你 README 第一句话："**状态-突触（State-Synapse）图**驱动的多智能体"——**核心范式写在名字里**

### 1.3 三类名称的解耦策略

| 层 | 名 | 是否改 | 理由 |
|---|---|---|---|
| **技术名** | `StateSynapse` | ✅ 改 | 公开发行/技术文档用 |
| **范式名** | `Learnable Synapse Graph` | ❌ 保留 | 这是"理论范式"名，跟项目名解耦，类似 PyTorch / TensorFlow 是项目但"自动微分"是范式 |
| **人设名** | `小E` / `E.E.` | ❌ 保留 | 这是"人格化产品"名，对话/社区/前端 UI 用 |
| **内部类名** | `SynapseState` / `SynapseGraph` / `ToolAgent` | ❌ 保留 | 类名是 API 表面，改了会破坏外部 import 兼容性，且"State-Synapse"中的 State 本身就在类名里 |

**对外宣传话术示例**：
> "StateSynapse（小E）是一个状态-突触图驱动的 LLM Agent 框架，核心范式叫 Learnable Synapse Graph。"

---

## 2. 迁移范围清单（预估）

### 2.1 项目根文件（必改）

```
synapse-agent-portable/
├── pyproject.toml          # name: synapse-agent → statesynapse
├── README.md               # 标题 / 全文 SynapseAgent 替换
├── setup_dev.py            # 内部包名引用
├── start.sh                # 注释 banner
├── synapse.spec            # PyInstaller 打包名（产物名）
├── Dockerfile              # 包名引用
├── docker-compose.yml      # 镜像名
├── DEPLOY.md               # 文档
├── A2A-互联指南.md          # 文档标题
├── models.json             # 不动（配置数据）
├── workers.json            # 不动
├── rules.json / *.json     # 不动（配置）
└── 主流Agent*对比*.md      # 文档标题
```

### 2.2 核心包（建议改）

```
synapse_agent/             # → statesynapse/core/
├── __init__.py             # 导出面改
├── core.py                 # docstring 提到 "SynapseAgent"
├── llm.py                  # 同上
├── tools.py                # 同上
├── nodes.py                # 同上
├── checkpoint.py           # 同上
└── tracer.py               # 同上
```

**类名保留**（API 兼容性）：
- `SynapseState` (Pydantic 模型) — **保留**
- `SynapseGraph` (主图引擎) — **保留**
- `SynapseError` (异常基类) — **保留**
- `MaxStepsExceededError` / `NodeNotFoundError` / 等 — **保留**
- `BaseLLMAdapter` / `LLMRouter` — **保留**

### 2.3 应用层（建议改）

```
app/                       # → statesynapse/runtime/
├── server.py               # 启动 banner
├── agent_engine.py         # ToolAgent 类名（保留或改 RuntimeEngine？决策点）
├── a2a_server.py           # Agent Card name 字段
├── a2a_client.py
├── api_*.py                # 路径常量
├── memory_store.py         # docstring
├── credit.py               # docstring
├── rules.py                # docstring
├── synapses.py             # 类名（保留） + docstring
├── graph_runtime.py        # docstring
└── ...                     # 约 50 个文件
```

**类名决策点**：
- `ToolAgent` — 当前名字。建议改 `RuntimeEngine`（"运行引擎"）以呼应 `runtime/` 目录
- `WorkerManager` — 保留（已是语义化）
- `A2ARegistry` — 保留
- `GraphTracer` — 保留

### 2.4 文档（建议改）

```
docs/
├── README.md / 序言        # 项目名引用
├── LEARNABLE_SYNAPSE_GRAPH.md    # 范式名，**保留标题**
├── SYNAPSE_M1_DESIGN.md          # 范式名，**保留标题**
├── SUPER_MEMORY_REQ.md
├── MODELS_CONFIG_UX_REDESIGN.md
├── ROADMAP_CODEX_PARITY.md
├── BATCH_FIX_REQ.md
├── TROUBLESHOOT_REASONING_CONTENT_400.md
├── SYSTEM_PROMPT_V2.md
├── memory_architecture_design.md
├── 架构问题与实现总结-2026-08-23.md
├── core-tech.html                # 网页标题
└── REBRAND_STATESYNAPSE.md       # 本文档
```

**改法**：每份文档开头加一句 "本项目名为 StateSynapse（原 SynapseAgent）"，正文里的 `SynapseAgent` 字样根据上下文决定是否替换。

### 2.5 前端 / 桌面端（建议改）

```
frontend/                  # React 源码
├── package.json            # name 字段
├── src/                    # 应用标题、About 页
└── public/                 # 标题、icon
web/                        # 构建产物（自动）
electron/                   # 桌面端
└── package.json / 资源文件
小E核心技术白皮书.docx       # 改名 StateSynapse 技术白皮书.docx
```

### 2.6 持久化数据文件（决策点）

| 文件 | 现状 | 改名后 | 兼容性 |
|---|---|---|---|
| `synapses.json` | 边统计 + 决策信用 + 路径统计 | `statesynapse.json` | 需做迁移脚本（简单读旧写新） |
| `memory.db` | 记忆库 | **保留** | 通用名 |
| `transcripts.db` | 原文存档 | **保留** | 通用名 |
| `synapse_checkpoints.db` | 图执行快照 | `statesynapse_checkpoints.db` | 同上 |
| `synapse_artifacts.db` | 工件 | `statesynapse_artifacts.db` | 同上 |
| `tasks.db` | A2A 任务 | **保留** | 通用名 |
| `chat_history.json` | 前端会话 | **保留** | 通用名 |
| `a2a_tasks.json` | A2A 任务 | **保留** | 通用名 |
| `a2a_registry.json` | A2A 注册 | **保留** | 通用名 |

**建议**：`synapse_*` 命名的数据文件全部改为 `statesynapse_*`，并写一个**一次性迁移脚本** `scripts/migrate_to_statesynapse.py`。

### 2.7 A2A 协议层（必改）

**Agent Card `name` 字段**（`a2a_server.py:build_agent_card`）：
```json
{
  "name": "SynapseAgent",      // 旧
  "name": "StateSynapse",      // 新
  ...
}
```

**影响**：
- 如果 A2A 生态里有其他节点按 `name=SynapseAgent` 找本机——**会找不到**
- 本项目**当前未对外发布 A2A**，A2A 生态内目前只有本机 + 一台别的 agent（按我方记忆）
- 风险可控

---

## 3. 迁移步骤（分阶段，每步可验证）

### Step 1：品牌层（零代码改动，~30 min）

只改"对外可见的名字"：

```
✅  pyproject.toml        # name: statesynapse
✅  README.md             # 标题 + 序言
✅  start.sh              # 启动 banner
✅  Dockerfile / docker-compose.yml
✅  A2A-互联指南.md 标题
✅  主流Agent*对比*.md 标题
✅  小E核心技术白皮书.docx → StateSynapse 技术白皮书.docx
✅  docs/REBRAND_STATESYNAPSE.md   # 本文档
```

**验证**：
```bash
grep -rn "SynapseAgent" . --include="*.md" --include="*.txt" --include="*.toml" --include="*.sh" | wc -l
# 期望：明显减少（剩 docs/ 里"范式名"引用）
```

### Step 2：目录层（结构性，~2-3 h）

**先不改代码，只改目录名 + import 路径**：

```bash
# 项目根
mv synapse-agent-portable/ statesynapse/

# 核心包
mv synapse_agent/ statesynapse/core/

# 应用层
mv app/ statesynapse/runtime/
```

然后在所有 `.py` 文件里改 import：
```python
# 旧
from synapse_agent import SynapseState, SynapseGraph

# 新
from statesynapse.core import SynapseState, SynapseGraph
```

**风险点**：
- `app/server.py` 用 `from app.xxx import ...`（同包相对导入）—— 改成 `statesynapse.runtime.xxx` 后所有同包 import 也要改
- `python -m app.server` 启动命令 → `python -m statesynapse.runtime.server`
- `start.sh` 的启动命令同步改

**验证**：
```bash
pytest tests/ -v
# 期望：全过

python -m statesynapse.runtime.server
# 期望：起服务正常

curl http://127.0.0.1:8765/.well-known/agent-card.json | jq .name
# 期望："StateSynapse"
```

### Step 3：数据文件迁移（~30 min）

写 `scripts/migrate_to_statesynapse.py`：
```python
"""一次性迁移脚本：synapse_* 数据文件 → statesynapse_*"""
import json, shutil, sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 1) synapses.json → statesynapse.json
src = ROOT / "synapses.json"
dst = ROOT / "statesynapse.json"
if src.exists() and not dst.exists():
    shutil.move(src, dst)
    print(f"✅ {src.name} → {dst.name}")

# 2) SQLite 数据库（直接改名，SQLite 文件级 rename 安全）
for old, new in [
    ("synapse_checkpoints.db", "statesynapse_checkpoints.db"),
    ("synapse_artifacts.db", "statesynapse_artifacts.db"),
]:
    s, d = ROOT / old, ROOT / new
    if s.exists() and not d.exists():
        shutil.move(s, d)
        print(f"✅ {old} → {new}")

# 3) 改写 statesynapse.json 里的 key 路径（如有）
# （注：synapses.json 的内容是边名 "from>to"，跟项目名无关，零修改）

print("✅ 迁移完成。旧文件如有需要可手动删除。")
```

**验证**：
```bash
python scripts/migrate_to_statesynapse.py
ls -la statesynapse*.json statesynapse*.db
# 期望：新文件存在

python -m statesynapse.runtime.server
# 期望：服务起得来，能查记忆/查信用
```

### Step 4：文档 / 前端 / 桌面端（~2-3 h）

- 8 份 `docs/*.md` 的标题 / 序言 / 关于区
- `frontend/package.json` 的 `name` 字段
- `frontend/src/` 的 About 页 / 标题
- `electron/package.json` 资源文件
- `web/index.html` `<title>` 标签
- `frontend/src` 里的 brand 字符串

### Step 5：A2A 协议层 + 跨实例通知（~1 h）

- 改 `a2a_server.py:build_agent_card` 输出的 `name` 字段
- 如果 A2A 生态里有其他节点按 `name=SynapseAgent` 找本机，**主动通知对端改名**
- 改 `models.json` 里的 `default_model` 显示名（如果有提到旧名）

### Step 6：Git / 发布（如果已发 / 准备发）

- 如果有 GitHub 仓库：仓库 rename + git tag 改名
- PyPI 包名（如果发布过）：新名字 + 旧名字作 alias
- 域名（如有）：statesynapse.dev / .ai / .io

---

## 4. 风险与回滚

### 4.1 主要风险

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| 测试发现遗漏的 import | 🟡 中 | 中 | Step 2 跑全套测试 |
| A2A 生态对端找不到本机 | 🟢 低 | 低 | 当前未对外，提前通知即可 |
| 数据文件迁移丢失信用统计 | 🟢 低 | 中 | 保留旧文件 7 天再删 |
| 文档/前端 brand 漏改 | 🟡 中 | 低 | grep 兜底 |
| 用户（你）习惯旧名 | 🟡 中 | 低 | 本文档 + 内部 alias 兼容 |

### 4.2 回滚方案

**Step 1 之后**：直接改回去（git 改）即可
**Step 2 之后**：git revert + 重命名目录回去
**Step 3 之后**：跑 `migrate_to_statesynapse.py` 的反向版本（简单 rename 回去）
**Step 4 之后**：文档回滚容易；前端需要重新构建
**Step 5 之后**：A2A 对端需要更新（不可逆，但影响小）
**Step 6 之后**：仓库改名有缓存期

### 4.3 兼容性保留建议

| 项 | 建议 |
|---|---|
| `pyproject.toml` | 旧 `name=synapse-agent` 保留作 `[project.optional-dependencies]` 的 alias 字段（如果发包） |
| `app/` 旧 import 路径 | 在 `statesynapse/runtime/__init__.py` 顶部加 3 行兼容 shim：<br>`from synapse_agent.core import *`<br>（让旧脚本短期不挂） |
| A2A `name` 字段 | 短期内双名兼容：`{"name": "StateSynapse", "aliases": ["SynapseAgent"]}` |
| 数据文件 | 旧 `synapses.json` 保留 30 天后删除（Git tag 一个 `pre-rebrand-2026-08-28`） |

---

## 5. 决策记录（ADR 风格）

### ADR-001：项目主品牌名 = `StateSynapse`

**决策**：项目对外品牌名从 `SynapseAgent` 改为 `StateSynapse`。

**理由**：
1. 撞名风险：公网有 `alex8224/synapse-agent`（LangChain Deep Agents 终端 agent），未来公开发布时辨识度受损
2. 范式表达：`StateSynapse` 直接传达项目核心范式"状态-突触图"，比 `SynapseAgent` 多了"State"这层架构感
3. 学术中立：不像 `HebbAgent` 那样过度学术化，也不像 `MiaoAgent` 那样过度风格化
4. HR 可读：`State` + `Synapse` 都是 AI/CS 高频词，面试官能 5 秒内 get 项目核心
5. 可注册性：`statesynapse.dev` / GitHub 仓库名预期干净

**反对意见**（考虑过但否决）：
- `SynapseAgent`（旧）→ 撞名严重
- `HebbAgent` → 学术味太重，HR 可能反而觉得"装"（项目实际不是纯 Hebbian）
- `SynapseGraph` → 学术库同名，搜出来一堆论文不是你的项目
- `MiaoAgent` → 风格化，技术性弱，求职时反而扣分
- `StateSynapseGraph` → 太长，拗口

**决定日期**：2026-08-28
**决策者**：项目主理人
**待办**：本文档作为决策记录归档；具体落地按 Step 1-6 顺序执行（每步独立可验证、可回滚）。

---

## 6. 落地检查清单（决策通过后用）

```
[ ] Step 1: 品牌层
    [ ] pyproject.toml name 改 statesynapse
    [ ] README.md 标题/序言改
    [ ] start.sh banner 改
    [ ] Dockerfile / docker-compose 改
    [ ] A2A-互联指南.md 改
    [ ] 主流Agent对比*.md 改
    [ ] 小E核心技术白皮书.docx 改名
    [ ] grep "SynapseAgent" 兜底
[ ] Step 2: 目录层
    [ ] mv 项目根 synapse-agent-portable → statesynapse
    [ ] mv synapse_agent → statesynapse/core
    [ ] mv app → statesynapse/runtime
    [ ] 全局改 import 路径
    [ ] 跑 pytest tests/ -v 全过
    [ ] 跑 python -m statesynapse.runtime.server 起服务
    [ ] A2A Agent Card .name = "StateSynapse"
[ ] Step 3: 数据迁移
    [ ] 写 scripts/migrate_to_statesynapse.py
    [ ] 跑迁移
    [ ] 起服务，验证信用/记忆/检查点正常
    [ ] 旧文件保留 7 天观察
[ ] Step 4: 文档/前端
    [ ] docs/*.md 标题/序言改
    [ ] frontend/package.json 改
    [ ] frontend/src/brand 改
    [ ] web/index.html <title> 改
    [ ] electron/ 资源改
[ ] Step 5: A2A
    [ ] a2a_server.py:build_agent_card 改 name
    [ ] 测试 Agent Card 返回
    [ ] 通知 A2A 生态对端
[ ] Step 6: Git / 发布
    [ ] git tag pre-rebrand-2026-08-28
    [ ] commit "rebrand: SynapseAgent → StateSynapse"
    [ ] （可选）GitHub 仓库 rename
    [ ] （可选）域名注册
```

---

## 7. 明确不做

- ❌ 改类名（`SynapseState` / `SynapseGraph` / `ToolAgent` / 等）—— 改这些破坏 API 兼容性，价值不抵成本
- ❌ 改范式名（"Learnable Synapse Graph"）—— 这是"范式"不是"项目名"，独立存在
- ❌ 改人设名（"小E"）—— 这是"IP"不是"项目名"，独立存在
- ❌ 改通用数据文件名（`memory.db` / `transcripts.db` / `tasks.db`）—— 通用名，跟项目无关
- ❌ 一次性全量改——分 6 步，每步独立可验证、可回滚

---

*决策文档 v1.0 · 2026-08-28 · 基于本机实测 + 公网搜索 + 源码逐行核对编写*
*本文件不动代码，仅做决策记录与迁移设计。落地需用户逐项确认。*
