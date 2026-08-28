# 模型配置 UX 改造设计

> 范围：仅交付设计文档，不动代码。落地由用户决定。
> 日期：2026-08-27
> 状态：**草案 v1**，待评审

## 1. 现状（基线）

### 1.1 后端（已对齐 Codex/Open WebUI/Cursor 范式）

- **单一真相源**：`models.json`（providers + models + default_model），后端只走 `register_custom_models` 一条注册路径（`app/llm_registry.py:91-117`）。
- **「连接」范式**：`upsert_connection()`（`app/models_config.py:144-204`）把 provider + 自动发现 + 批量模型条目打包成一次操作。
- **api_key 直存** + env_key 回退（`app/models_config.py:115-122`），单操作员部署语义。
- **生图与对话通道统一**：`purpose:"image"` 与 `purpose:"chat"` 共存于 `models.json`（`image_config.py` 仅作兼容层），`register_custom_models` 过滤掉 image 避免污染聊天路由（`app/llm_registry.py:106-108`）。
- **自适应发现**：`discover_models()`（`app/models_config.py:107-139`）调 `/v1/models` 拉模型列表，失败不抛错。
- **删除语义**：`delete_provider`（级联全部）vs `delete_connection`（保留生图条目）已分开（`app/models_config.py:207-220`）。

**结论：后端是干净的，问题集中在前端。**

### 1.2 前端（痛点所在）

入口 `frontend/src/components/settings/ModelPane.tsx`（129 行）+ `frontend/src/components/ConnectionModal.tsx`（237 行）。

当前操作链路：

```
打开设置 → 「模型连接」标签 → 点「➕ 添加连接」→ 弹窗填:
  1. 连接名称（必填，手输）
  2. Base URL（手输，含 /v1 后缀）
  3. API Key（手输，可选）
  4. 点「🔄 拉取模型列表」→ 弹出一长串 checkbox
  5. 全选/清空/搜索（模型一多就累）
  6. 「手动添加模型」备用输入（兜底）
  7. 保存
```

## 2. 痛点分级

| # | 痛点 | 严重度 | 真实场景 | 改造重点 |
|---|---|---|---|---|
| P1 | **无厂商预设** | 🔴 高 | 用户每次加厂商要从零填 5 字段，重复劳动 100% | 加「厂商预设」一键添加 |
| P2 | **模型批量选择** | 🟠 中 | OpenRouter 一次性返回 200+ 模型，逐一勾选要 30s+ | 智能默认 + 分类筛选 + 一键策略 |
| P3 | **env vs 直存心智** | 🟠 中 | `.env` 有 key 但 models.json `api_key=""`，用户搞不清谁生效 | 状态可视化 + 优先级展示 |
| P4 | **配置不可观测** | 🟡 低 | 编辑时 Key 永远留空，编辑后不知道改了啥；保存后没 diff 反馈 | Key 状态徽章 + 保存摘要 |
| P5 | **删除误伤** | 🟡 低 | 「删除连接」与「删除厂商」用户分不清，会误删生图通道 | 改名 + 二次确认显示影响范围 |

## 3. 设计目标

1. **3 步添加一个厂商**：选预设 → 填 Key → 保存
2. **0 字段添加 OpenAI/Anthropic/DeepSeek 等主流厂商**：模板预填 base_url、env_key、wire_api
3. **模型选择从「勾选 200 个」降到「点 1 下」**：智能默认（推荐 + 收藏）+ 分类筛选
4. **配置状态一眼可读**：Key 来源、是否默认、生图通道独立区
5. **破坏性操作影响可视化**：删除时显示「将删除 N 个 chat 模型、M 个 image 通道」

## 4. UX 改造方案

### 4.1 模型连接页 (`ModelPane.tsx`) 重构

**旧版**（单层扁平连接列表，每个连接嵌套模型 radio）：

```
┌─ 模型连接 ────────────  [➕ 添加连接] ─┐
│ 填 Base URL + API Key 即完成连接…      │
│                                         │
│ ┌─ 🔌 OpenRouter ──────────────────┐  │
│ │  https://openrouter.ai/api/v1     │  │
│ │  · 🔑 已配置       [编辑] [删除]  │  │
│ │  ┌─ ● nanobanana-pro      默认 ┐  │  │
│ │  ┌─ ○ deepseek-v3         ────┐  │  │
│ │  ┌─ ○ claude-3-5-sonnet   ────┐  │  │
│ └─────────────────────────────────┘  │
│ ┌─ 🔌 DeepSeek ────────────────────┐  │
│ │ ...                               │  │
└─────────────────────────────────────────┘
```

**新版**（三层结构：**预设库 / 已建连接 / 通道视图**）：

```
┌─ 模型连接 ────────────────────────────────────────  [➕ 添加连接] ─┐
│                                                              [⛯ 管理]│
│  ┌── ⚡ 快速添加（厂商预设） ────────────────────────────────┐      │
│  │  [OpenAI]  [Anthropic]  [DeepSeek]  [OpenRouter]         │      │
│  │  [GLM]     [Qwen]        [Gemini]    [Ollama 本地]       │      │
│  │  [自定义连接]                                              │      │
│  └────────────────────────────────────────────────────────┘      │
│                                                                  │
│  ┌── 💬 对话连接（已建 2 个） ─────────────────────────────┐      │
│  │  🔌 OpenRouter     🔑 已配置 · 3 个模型    [编辑] [删除] │      │
│  │      · deepseek-v3 ★默认                              │      │
│  │      · claude-3-5-sonnet                             │      │
│  │      · gpt-4o                                        │      │
│  │  🔌 DeepSeek       🔑 env(.env DEEPSEEK_API_KEY)      │      │
│  │      · deepseek-v4-flash                             │      │
│  └────────────────────────────────────────────────────┘      │
│                                                                  │
│  ┌── 🎨 生图通道 ───────────────────────────────────────────┐      │
│  │  🖼 nanobanana-pro  (OpenRouter)         [编辑] [删除]    │      │
│  │  🖼 dreamshaper-8    (ComfyUI 本地)       [编辑] [删除]   │      │
│  │  [➕ 添加生图后端]                                          │      │
│  └────────────────────────────────────────────────────┘      │
│                                                                  │
│  💡 模型池来自各连接的自动发现；点击模型名可设为默认              │
└──────────────────────────────────────────────────────────────────┘
```

#### 4.1.1 关键变化

| 旧 | 新 | 收益 |
|---|---|---|
| 一个连接卡内嵌模型 radio | 连接只展示摘要，模型收纳到折叠/详情 | 长模型列表不撑爆页面 |
| 单一 chat 视图 | chat 与 image 通道分两块 | 生图配置不再"藏"在对话连接里 |
| Key 来源不可见 | 徽章显示「直存 / env / 未配置」 | 解决 P3 |
| 无全局默认入口 | 顶部固定「当前默认：DeepSeek V4 Flash」+ 一键改 | 默认切换 1 步完成 |

### 4.2 添加连接弹窗 (`ConnectionModal.tsx`) 重构

**旧版**（必填 5 字段，3 个步骤全手输）：

```
┌─ 添加模型连接 ──────────────────────┐
│ 连接名称（OpenRouter）    [必填]    │
│ Base URL                 [必填]    │
│ API Key                  [可选]    │
│ [🔄 拉取模型列表]                    │
│ ▼ 已发现 200 个模型                  │
│   [☐] claude-3-5-sonnet             │
│   [☐] claude-3-opus                 │
│   ... (滚动 200 行)                 │
│ 手动添加模型（逗号分隔）            │
│                          [保存连接] │
└────────────────────────────────────┘
```

**新版**（两条路径：「预设」 / 「自定义」）：

```
┌─ 添加模型连接 ────────────────────────┐
│ ◉ 厂商预设   ○ 自定义连接             │
│                                       │
│ 厂商     [OpenRouter          ▼]      │
│           兼容 OpenAI API / 含 /v1     │
│ Base URL  [https://openrouter.ai/api/v1]   ← 预填
│           ✓ 自动检测到 OpenAI 兼容端点 │
│ API Key  [sk-or-...                ]   ← 焦点自动定位
│          🔑 留空则从 .env 读取        │
│                                       │
│ ┌── 模型选择（拉取后） ─────────────┐ │
│ │  🔍 搜索…                         │ │
│ │  [☑ 全选 200]  [☐ 仅推荐]  [筛选↓]│ │
│ │                                   │ │
│ │  📌 推荐（多模态/性价比）           │ │
│ │    ☑ claude-3-5-sonnet  ⭐推荐     │ │
│ │    ☑ deepseek-v3        ⭐推荐     │ │
│ │    ☑ gpt-4o-mini       💰便宜     │ │
│ │  📂 按厂商                         │ │
│ │    ▾ Anthropic (12)               │ │
│ │    ▾ OpenAI (45)                  │ │
│ │    ▾ Google (28)                  │ │
│ │  [展开全部 115]                    │ │
│ └───────────────────────────────────┘ │
│                          [保存连接]   │
└───────────────────────────────────────┘
```

#### 4.2.1 关键变化

| 旧 | 新 | 收益 |
|---|---|---|
| 5 字段全手填 | 选预设 → 仅填 Key（3 步变 1 步） | 解决 P1 |
| 模型 200 个 checkbox 平铺 | 折叠分组（推荐/厂商/全部）+ 筛选 | 解决 P2 |
| 模型全勾/全不勾 | 默认勾「推荐」+ 「按成本/能力筛选」 | 解决 P2 |
| Base URL 后缀错就废 | 实时检测 "✓ OpenAI 兼容 / ⚠ 非标准端点" | 防呆 |

### 4.3 厂商预设数据（前端常量，无需后端）

```typescript
// frontend/src/lib/presets.ts
export const PROVIDER_PRESETS = [
  {
    id: "openai",
    name: "OpenAI",
    base_url: "https://api.openai.com/v1",
    env_key: "OPENAI_API_KEY",
    wire_api: "chat",
    recommended: ["gpt-4o", "gpt-4o-mini", "o1-mini"],
    docs: "https://platform.openai.com/docs",
  },
  {
    id: "anthropic",
    name: "Anthropic",
    base_url: "https://api.anthropic.com",
    env_key: "ANTHROPIC_API_KEY",
    wire_api: "anthropic",  // 后端会自动选 ClaudeAdapter
    recommended: ["claude-sonnet-4-20250514", "claude-3-5-sonnet-20241022"],
    docs: "https://docs.anthropic.com",
  },
  {
    id: "deepseek",
    name: "DeepSeek",
    base_url: "https://api.deepseek.com/v1",
    env_key: "DEEPSEEK_API_KEY",
    wire_api: "chat",
    recommended: ["deepseek-v4-flash", "deepseek-chat", "deepseek-reasoner"],
    docs: "https://api-docs.deepseek.com",
  },
  {
    id: "openrouter",
    name: "OpenRouter",
    base_url: "https://openrouter.ai/api/v1",
    env_key: "OPENROUTER_API_KEY",
    wire_api: "chat",
    recommended: ["anthropic/claude-3.5-sonnet", "deepseek/deepseek-chat"],
    docs: "https://openrouter.ai/docs",
  },
  {
    id: "glm",
    name: "智谱 GLM",
    base_url: "https://open.bigmodel.cn/api/paas/v4",
    env_key: "GLM_API_KEY",
    wire_api: "chat",
    recommended: ["glm-4-plus", "glm-4-flash"],
  },
  {
    id: "qwen",
    name: "阿里 Qwen",
    base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    env_key: "QWEN_API_KEY",
    wire_api: "chat",
    recommended: ["qwen-max", "qwen-plus"],
  },
  {
    id: "ollama",
    name: "Ollama 本地",
    base_url: "http://127.0.0.1:11434/v1",
    env_key: "",
    wire_api: "chat",
    recommended: [],  // 本地模型需手动拉取
  },
  {
    id: "gemini",
    name: "Google Gemini",
    base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
    env_key: "GEMINI_API_KEY",
    wire_api: "chat",
    recommended: ["gemini-2.5-pro", "gemini-2.5-flash"],
  },
];
```

注意：`presets.ts` 是不写盘的前端常量，跟后端 `seed_defaults()`（`app/models_config.py:237-405`）解耦——前者给"主动添加"用，后者只服务于"首次启动凭据可见性自动注入"，两条路径不冲突。

### 4.4 模型批量选择 UX（核心交互）

针对 P2 模型一多就累，引入 **「选择策略」** 替代逐一勾选：

```
[☑ 全选 200]  [⭐ 仅推荐 (8)]  [💰 便宜优先 (12)]  [🧠 强能力 (15)]
                                                       ▼ 高级筛选
```

逻辑：

- **全选**：保留当前行为
- **仅推荐**：勾 presets.recommended 列表（命中已发现的）
- **便宜优先**：按 ID 启发式（包含 `mini`/`flash`/`haiku`/`nano` 的优先）
- **强能力**：包含 `opus`/`pro`/`max`/`sonnet-4`/`reasoner` 的优先

外加：

- **搜索框**（已有）+ **按厂商折叠**（新增，按 `/` 切分 ID 第一段）
- **保存为收藏**：用户在已发现列表右键「⭐ 收藏此模型」，下次自动勾

### 4.5 配置状态可视化（解决 P3 / P4）

**Key 来源徽章**（后端 `api_models._sanitize_providers` 已能提供 hasKey 字段）：

| 状态 | 徽章 | 含义 |
|---|---|---|
| 直存 Key | 🔑 已配置（直存） | 来自 models.json api_key |
| env Key | 🔑 已配置（env） | 来自 .env 环境变量 |
| 无 Key | ⚠ 未配置 Key | 显式提示"调用将 401" |
| 仅生图 Key | 🎨 需生图 key | image purpose 通道专用 |

**保存后反馈**（解决 P4）：

```typescript
// 保存后弹个 toast summary
"已保存 OpenRouter 连接：3 个 chat 模型、0 个 image 模型。
 Key 来源：.env 注入（OPENROUTER_API_KEY）。"
```

### 4.6 删除确认（解决 P5）

**旧版**：点「删除」立即生效，无确认。

**新版**：二次确认显示影响范围：

```
┌─ 删除连接「OpenRouter」？────────────┐
│ 此操作将：                           │
│   · 移除 3 个对话模型               │
│     - openrouter/deepseek-v3         │
│     - openrouter/claude-3-5-sonnet   │
│     - openrouter/gpt-4o              │
│   · 保留 1 个生图通道                 │
│     - openrouter/nanobanana-pro      │
│                                       │
│  [取消]              [确认删除]       │
└───────────────────────────────────────┘
```

如果当前默认模型在删除列表里，多一行警告：

```
⚠ 默认模型 openrouter/deepseek-v3 将被一并删除。
   下一个对话将失败。建议先切换默认。
```

## 5. 架构与代码改造建议

> 仅供参考，落地时再细化

### 5.1 前端组件拆分

```
frontend/src/components/settings/
├── ModelPane.tsx              # 主入口（瘦下来）
├── PresetBar.tsx              # 厂商预设条（4.1 顶部那条）
├── ProviderCard.tsx           # 已建连接卡
├── ImageChannelCard.tsx       # 生图通道卡（独立于 chat）
├── DefaultModelBar.tsx        # 顶部默认模型显示
└── model/                     # 新建子目录
    ├── ConnectionModal.tsx    # 弹窗主框架
    ├── PresetForm.tsx         # 「预设」表单
    ├── CustomForm.tsx         # 「自定义」表单
    ├── ModelPicker.tsx        # 模型批量选择（4.4 核心）
    ├── ModelGroup.tsx         # 折叠分组项
    └── presets.ts             # 厂商预设数据
```

### 5.2 后端可选微调（小）

后端已干净，**几乎不用改**。仅 1 处可考虑：

`app/models_config.py:165-176` `upsert_connection` 的 `wire_api` 自动识别——目前只判 `anthropic.com` 子串，建议扩到：

```python
def _infer_wire_api(base_url: str, hint: Optional[str] = None) -> str:
    if hint: return hint
    base = base_url.lower()
    if "anthropic.com" in base: return "anthropic"
    if "generativelanguage.googleapis.com" in base: return "chat"  # Gemini 走 OpenAI 兼容
    return "chat"
```

避免 Gemini 用 OpenAI 兼容端点时被错判。但当前判定对主流厂商已够用，**可后置**。

### 5.3 seed_defaults 优先级问题

当前 `app/models_config.py:255-264` 逻辑：models.json 已有任何条目就跳过 seed。意味着：用户**手动删掉**了所有条目想重置时，**不会自动回填**。

改进：加一个「重置为推荐配置」按钮（前端 `DefaultModelBar` 旁的 `…` 菜单），后端 `POST /api/models-config/reset`，清空 + 重跑 seed_defaults。

这条不在 P1-P5 里，但解决一个隐性卡点。

## 6. 落地优先级建议

| Phase | 内容 | 估时（人天） | 收益 |
|---|---|---|---|
| **P0** | 厂商预设数据（`presets.ts`）+ ConnectionModal「预设/自定义」双模 | 1 | 解决 60% 添加摩擦 |
| **P1** | ModelPicker 折叠/筛选/推荐策略 | 1 | 解决模型选择疲劳 |
| **P2** | ModelPane 三层重构（预设/对话/生图分离） | 1 | 信息架构清晰化 |
| **P3** | 状态徽章 + 删除影响范围 | 0.5 | 防误操作 |
| **P4** | （可选）seed 重置入口 | 0.5 | 边缘场景 |

**MVP（建议先做）**：P0 + P1，约 2 人天，立刻让"添加 OpenRouter"从 5 步变 1 步。

## 7. 不做（Out of Scope）

- 多租户 / 角色权限（单操作员部署范式，明确不做）
- Key 加密落盘（api_key 直存是当前设计选择，文档已说明，UX 改造不动这块）
- 模型自动测试连通性（每次保存跑一次 ping 浪费；现状是出错再排查）
- 模型路由策略（按任务/成本自动选模型）—— 这属于 Learnable Synapse Graph 范畴，与本次配置 UX 无关

## 8. 验收标准（建议）

- [ ] 添加 OpenRouter：≤ 2 次点击 + 1 个 Key 粘贴 = 完成
- [ ] 添加 200 模型厂商：默认勾 5-8 个推荐，无需手动筛
- [ ] 编辑/删除连接：影响范围（模型数 + 默认状态）显式可见
- [ ] Key 来源一眼区分（直存 vs env vs 未配置）
- [ ] 生图通道与对话连接**视觉分离**，不再"藏在连接里"
