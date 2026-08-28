# Learnable Synapse Graph —— 完整范式设计（M1+M2+M3）

> 项目：SynapseAgent（小E） ｜ 状态：设计稿 v2.0（一次性全量，未动代码）
> 范式主张：**agent 的执行图不是设计出来的，是长出来的——边的信用由成败归因驱动，
> 高频成功的路径被自动压缩，记忆库本身就是图的拓扑。**

---

## 0. 范式宣言（对外的一句话）

> **静态图是别人画好的地图；突触图是自己跑出来的地图——而且地图在每次任务后都会更新。**

三句话拆解：
1. **边会挑路**（M1）：路由决策参考历史成败，不再瞎走
2. **路会缩短**（M2）：高频成功的路径被自动压缩成捷径，不再每次重新探索
3. **图有记忆**（M3）：记忆库的关联图谱直接参与路由，图的拓扑随记忆生长

---

## 1. 架构总览

```
┌──────────────────────────────────────────────────────────┐
│ 执行层（不变）                                             │
│   SynapseGraph: llm_node → tool_node → reflect → final   │
│   图结构静态，安全规则（审批/写承诺门）永不参与学习          │
├──────────────────────────────────────────────────────────┤
│ 学习层（新增）                                             │
│   ┌──────────┐   ┌──────────┐   ┌──────────┐             │
│   │ M1 边信用 │   │ M2 路径压缩│  │ M3 记忆图 │             │
│   │ 决策点查表│   │ 捷径统计+  │   │ 记忆关联→ │             │
│   │ 滞回切换  │   │ 注入/回退  │   │ 路由输入  │             │
│   └──────────┘   └──────────┘   └──────────┘             │
│   数据：synapses.json（边统计+决策信用+路径指纹）            │
│         memory.db（记忆关联图谱，M3 复用现有 memory_links）  │
├──────────────────────────────────────────────────────────┤
│ 归因层（已有，扩展）                                       │
│   credit.py: 失败归因（5类error_type）→ 惩罚边/决策点       │
│               + 成功强化（Hebbian 补半边）                  │
└──────────────────────────────────────────────────────────┘
```

**核心不变量：图结构永远静态，学习产物永远是"数据"（权重/捷径/记忆），不进图代码。** 这是可回退、可解释、可 A/B 的根基。

---

## 2. M1 —— 边会挑路（边权重参与路由）

### 2.1 数据模型（synapses.json 扩展）

```json
{
  "edges": { "llm_node>reflect_node": {"count":12,"ok":9,"fail":3,"dur_sum":4200.0,"last_ok_ts":1750000000.0} },
  "decisions": {
    "D1": { "reflect": {"ok":4,"fail":1,"last_ts":1750000000.0},
            "end":    {"ok":5,"fail":2,"last_ts":1750000000.0} },
    "D2": { "revise": {"ok":2,"fail":2,"last_ts":1750000000.0},
            "pass":   {"ok":4,"fail":0,"last_ts":1750000000.0} },
    "D3": { "retry":   {"ok":1,"fail":2,"last_ts":1750000000.0},
            "give_up": {"ok":3,"fail":0,"last_ts":1750000000.0} }
  },
  "last_switch": { "D1": 1750000000.0 }
}
```

### 2.2 三个软决策点

| ID | 位置 | 决策 | 默认 | 安全红线 |
|---|---|---|---|---|
| D1 | route_llm 末尾 | done 后：reflect or end | reflect | 无 |
| D2 | route_reflect | 修订 or 放行（上限内） | revise | max_reflections 硬上限保留 |
| D3 | 写承诺门超限 | retry or give_up | give_up | 审批分支不动 |

### 2.3 接口（对齐现有代码风格）

```python
# synapses.py 新增
def decision_record(dp: str, choice: str, ok: bool) -> None: ...
def decision_stat(dp: str, choice: str) -> Dict: ...          # {count, ok_rate}
def best_choice(dp: str, choices: List[str], min_samples=3,
                margin=0.15) -> Optional[str]:
    """滞回选择：样本>=min_samples 且优势>margin 才推荐；否则 None（走默认）。
       冷却：10 分钟内同一决策点最多切换 1 次（last_switch 检查）。"""
def decision_summary(dp: str) -> str: ...                     # 日志/前端文本

# credit.py 改造
def reinforce_success(messages, reward) -> int:
    """成功强化：成功任务按走过的决策点选项 record(ok=True)。
       credit.py:131 的 `if ok: return report` 改为调用本函数后再返回。"""
def penalize_edges(edge_keys, note="credit_assign", error_type=None) -> int:
    """惩罚力度按 error_type 映射（替代固定 5 次）：
       unknown_tool=8 / tool_strategy_error=8 / confirm_no_execute=5 /
       premature_stop=3 / unfinished=3；unfinished 同时惩罚 D1.end、D3.give_up。"""
```

### 2.4 路由接入（graph_runtime.py 三处，各 3-5 行）

```python
# D1 —— route_llm 末尾（原：return "reflect_node" if done else "__END__"）
if state.scratchpad.get("done"):
    rec = synapses.best_choice("D1", ["reflect", "end"])
    if rec == "end":
        return "__END__"
    return "reflect_node"        # 默认/无数据/推荐 reflect 都走反思

# D2 —— route_reflect 内（修订次数 < max_reflections 时查表）
rec = synapses.best_choice("D2", ["revise", "pass"])
if rec == "pass":
    return "final_node"          # 历史证明放行更好

# D3 —— 写承诺门超限处（原：直接放行）
rec = synapses.best_choice("D3", ["retry", "give_up"])
if rec == "retry" and attempts < hard_cap:   # hard_cap = max_write_commits + 2
    state.scratchpad["_write_commit_pending"] = True
    return "llm_node"
```

**开关**：`enable_synapse_routing`（默认 False 灰度，验证后翻转）。所有学习决策打 `[synapse:D1] ...` 日志。

---

## 3. M2 —— 路会缩短（高频路径自动压缩）

### 3.1 核心洞察

LLM 每次执行同类任务都会"重新探索"（查什么→怎么查→怎么写）。**把高频成功的探索路径压缩成一条"捷径提示"注入，模型直接走捷径**——图结构不变，但模型行为收敛。这就是"图在缩短自己的路"。

### 3.2 数据模型（synapses.json 扩展）

```json
{
  "path_stats": {
    "http_get|db_query|write_file": {
      "count": 12, "ok": 10, "last_ok_ts": 1750000000.0,
      "active": true, "suppressed_ts": null,
      "example": "查A股行情→入库→导出报表"       // 首条成功任务的语义摘要
    }
  }
}
```

### 3.3 轨迹指纹

```python
def path_fingerprint(messages) -> Optional[str]:
    """成功任务的工具调用序列（去参数、去重复、截断前 5 个）：
       [http_get, db_query, write_file] -> "http_get|db_query|write_file"
       少于 2 个工具或包含写审批返回 None（不值得压缩）。"""
```

### 3.4 生命周期

```
写入：成功任务 → fingerprint → path_stats[fp].count+=1, ok+=1
      （credit.reinforce_success 内顺带完成，零额外开销）

固化：count >= 5 且 ok_rate >= 0.8 → active=True
      注入（llm_node 的"过往经验"段，graph_runtime.py:330 附近）：
      "[捷径] 此类任务历史高效路径：http_get → db_query → write_file
       （12次成功率83%）。如适用请直接走此路径，减少无效探索。"

回退（软）：走捷径的任务失败 → ok_rate 下降至 <0.6 → active=False
回退（硬）：active=False 后仍被命中失败 3 次 → 从 path_stats 删除
遗忘：与 decay_stale 共用 30 天窗口（长期未用自动回弹/清除）
```

### 3.5 为什么这是"压缩"而不是"硬编码"

| 对比 | 硬编码子图（错误做法） | 捷径注入（本设计） |
|---|---|---|
| 图结构 | 改变（新增宏节点） | **不变** |
| 回退 | 难（要改图） | 易（active=False 即停） |
| 可解释 | 黑盒 | stats 表全透明 |
| 与 distill 关系 | 重复 | 互补（distill=完整技能；捷径=轻量路径提示） |
| 风险 | 固化错误路径难撤销 | 天然可回退 |

---

## 4. M3 —— 图有记忆（记忆库即图拓扑）

### 4.1 现有资产（不用重写）

- `memory_links` 表：记忆间关联图谱（cooccur 自动建链 + related 手动边）——memory_store.py:83
- `include_related` 图召回：top 记忆带出邻接记忆——memory_store.py:214
- `related()` 邻接遍历：memory_store.py:451

### 4.2 升级路径（三步，逐级增强）

```
Step A（近）：记忆命中时，按图谱结构注入（不只平铺）
  命中记忆 m → 带出 m 的 2 跳邻接 → 按 link_weight 排序注入
  → 已有 include_related 的强化版（现有是 1 跳平铺）

Step B（中）：任务级路径记忆
  成功任务 → 把「任务描述 → 路径指纹」作为 fact 记忆写入
  新任务 → 检索相似任务 → 注入其历史路径指纹
  → M2 捷径的"跨会话"版本（M2 是会话内统计，B 是跨会话记忆）

Step C（远）：记忆图参与路由
  决策点查表顺序：决策信用表 → 记忆图（检索"该决策点历史偏好"）
  → 记忆真正变成图的动态拓扑
```

### 4.3 与 M2 的融合

M2 捷径固化后写入记忆库（`kind=skill, source=synapse`）——捷径从此跨会话存活，且自动进入现有记忆的 score 衰减/淘汰生命周期。**M2 提供"当下"，M3 提供"跨会话"，两者合起来才是完整的"图会成长"。**

---

## 5. 统一防振荡与安全

| 机制 | 实现 | 作用 |
|---|---|---|
| 最小样本 | best_choice min_samples=3 | 样本不足不学习 |
| 优势阈值 | margin=0.15（滞回） | 不频繁横跳 |
| 冷却 | last_switch 10 分钟 | 决策点限频切换 |
| 遗忘 | decay_stale 30 天 | 慢忘，防偏见累积 |
| 安全红线 | approval/写承诺门/第三方技能 永不参与学习 | 硬隔离 |
| 灰度开关 | enable_synapse_routing=False 起步 | A/B 可对比 |
| 全量日志 | 每个学习决策打 [synapse:Dn] 日志 | 可复盘可审计 |

---

## 6. 验证方案（文章的硬数字）

### 6.1 实验设计

```
任务集：5 类复杂任务（查资料→写文件 / 多步查询 / 故障排查 / 数据整理 / 报告生成）
对照组：enable_synapse_routing=False（静态路由）
实验组：M1+M2（学习路由）
每组：同类任务跑 30 次，记录：
  平均步数 / 平均 token / 成功率 / 反思轮次 / 平均延迟
```

### 6.2 预期结果（写文章用）

```
第 1-5 次：实验组 ≈ 对照组（学习冷启动）
第 10-30 次：实验组收敛
  → 步数 -40% ｜ token -30% ｜ 反思轮次 -50% ｜ 成功率持平或略升
  → 收敛曲线图 = 范式宣言的核心证据
```

### 6.3 Demo 脚本（录屏用）

```
同一任务连续跑 10 次，叠加显示每次的图轨迹：
第 1 次：llm→tool→llm→tool→llm→tool→llm→final（8 节点，绕路）
第 10 次：llm→tool→tool→llm→final（5 节点，直通）
动画对比 + 成功率徽章 → 3 秒让人看懂"图在变短"
```

---

## 7. 实施路线图（每步独立可验证）

| 阶段 | 内容 | 周期 | 风险 |
|---|---|---|---|
| S1 | synapses.py 加 decision_* / path_* 纯新增 | 1-2 天 | 零 |
| S2 | credit.py 成功强化 + error_type 惩罚映射 | 1 天 | 低（向后兼容） |
| S3 | graph_runtime 三处决策点接入（开关关） | 1-2 天 | 低 |
| S4 | M2 捷径注入 + 回退 | 3-5 天 | 中（注入质量依赖措辞） |
| S5 | A/B 验证 + 收敛曲线 | 2 天 | 中（需任务集设计） |
| S6 | M3 Step A/B + 跨会话捷径 | 1-2 周 | 中 |
| S7 | Demo 录屏 + 博客 + 命名发布 | 2-3 天 | — |

**总工期：3-5 周（业余时间）**。S1-S4 完成后即可跑出"图会挑路+会缩短"的 demo，先于 M3 发布。

---

## 8. 风险与诚实声明

1. **范式是被认可的，不是被宣称的**：以上全部完成，社区仍可能说"这是自适应路由"。接受这个可能。
2. **LLM 行为有随机性**："同一子路径"是近似概念，捷径注入是软引导（模型可能不走），所以只做统计不做承诺。
3. **M2 注入措辞敏感**：捷径提示要写得像"建议"而非"指令"，避免模型盲从错误捷径——靠回退机制兜底。
4. **M3 Step C 最不确定**：记忆图直接参与路由可能引入不可预测行为，建议长期观察后再开。
5. **求职优先级**：S1-S4 足够面试讲故事；S5 的数字足够写博客；S6-S7 才是范式冲刺。

---

## 9. 一句话总结

> **图不变，变的是图知道的东西。** M1 让图挑路，M2 让路变短，M3 让图记得路——三层都是"数据层学习"，图代码永远静态、永远可回退、永远可解释。这就是 Learnable Synapse Graph 的完整形态。

---

*完整设计 v2.0 · 2026-08-26 · 与 SUPER_MEMORY_REQ.md（记忆三层）互为补充：该文档管"记忆"，本文档管"路由学习"*
