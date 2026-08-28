# M1 设计文档：Learnable Synapse Graph —— 从「记账」到「决策」

> 项目：SynapseAgent（小E） ｜ 模块：credit.py / synapses.py / graph_runtime.py
> 版本：v1.0 ｜ 状态：设计稿（未实现，不动代码）
> 目标：把突触从「只记不读的统计表」升级为「参与路由决策的方向盘」，补上学习闭环

---

## 1. 现状诊断（全部基于源码逐行核对）

### 1.1 闭环断点①：成功路径不被强化

```python
# credit.py:131-132
if ok:
    return report  # 成功：无归因（经验提炼留给 distill）
```

Hebbian 学习 = 一起放电的神经元连得更紧。当前系统**只有惩罚（失败降权），没有奖励（成功强化）**。突触只有半边。

### 1.2 闭环断点②：路由从不读账本

```python
# graph_runtime.py:497 route_llm —— 纯硬编码 if-else
if calls: return "tool_node"
if call: return "approval_node" / "tool_node"
if write_commit: return "llm_node"
return "reflect_node" if done else "__END__"
```

`synapses.py` 的读接口早就存在且完整：
- `edge_stat(key)` → `{count, ok_rate}`（synapses.py:170）
- `health_summary()` → 全部边健康度文本（synapses.py:156）
- `edge_health(from, to)` → 单边摘要（synapses.py:135）

**但 route_llm 从未调用它们**。账本在记、读接口在等、路由不看——学习闭环在「记账→决策」之间断裂。

### 1.3 闭环断点③：失败降权是魔法数字

```python
# credit.py:210
for _ in range(5): synapses.record(from, to, ok=False, duration_ms=0)
```

- 一次失败固定记 5 次 fail（写死）
- `duration_ms=0`：耗时信息被丢弃（record 接口支持，调用方不传）
- 不区分错误类型对边的惩罚力度（unknown_tool 比 premature_stop 严重得多）

### 1.4 已有资产（不用重写）

| 资产 | 位置 | 状态 |
|---|---|---|
| 边统计表 `_WEIGHTS`（count/ok/fail/dur_sum） | synapses.py:34 | ✅ |
| `record()` / `ingest_events()` 写路径 | synapses.py:55/76 | ✅ |
| `edge_stat()` / `health_summary()` 读路径 | synapses.py:170/156 | ✅ 但没人用 |
| `decay_stale()` 遗忘窗口（30 天回弹） | synapses.py:191 | ✅ |
| 失败归因（5 类 error_type） | credit.py:134-195 | ✅ |

---

## 2. 设计原则

1. **只学软决策，不碰硬规则**：审批（approval_node）、写承诺门、第三方技能加载是安全机制，**绝不参与学习**。
2. **最小侵入**：不改图结构（add_edge 静态边不动），只在路由函数的决策点加"查表"。
3. **可解释**：每次学习决策打日志（`[synapse:D1] 选择 reflect（成功率 80% vs end 50%）`），前端可复盘。
4. **防振荡**：切换路径需要滞回（hysteresis），不允许频繁横跳。

---

## 3. 数据模型

### 3.1 决策信用表（新，存于 synapses.json 扩展）

```json
{
  "decisions": {
    "D1": {
      "reflect": {"ok": 3, "fail": 1, "last_ts": 1750000000.0},
      "end":    {"ok": 5, "fail": 2, "last_ts": 1750000100.0}
    },
    "D2": {
      "revise": {"ok": 2, "fail": 2, "last_ts": 1750000200.0},
      "pass":   {"ok": 4, "fail": 0, "last_ts": 1750000300.0}
    }
  }
}
```

- 沿用 `_WEIGHTS` 的内存 dict + JSON 落盘模式（原子写 + 每 20 条落盘）
- `decisions` 与现有边统计平级，互不干扰

### 3.2 三个软决策点（唯一的可学习位置）

| ID | 位置 | 决策内容 | 选项 | 惩罚映射（error_type） |
|---|---|---|---|---|
| D1 | route_llm 末尾 | done 后走反思还是收尾 | reflect / end | unfinished→惩罚 end；成功→强化 reflect |
| D2 | route_reflect | 发现问题后修订还是放行 | revise / pass | 修订后仍失败→惩罚 revise；成功→强化 revise |
| D3 | route_llm 写承诺门 | 超限后放行还是再试 | give_up / retry | unfinished→惩罚 give_up |

---

## 4. 接口设计（签名对齐现有风格）

### 4.1 credit.py 新增

```python
def reinforce_success(messages, reward) -> int:
    """成功强化（Hebbian 补半边）：成功任务按 error_type=None 走过路径的
    决策点选项 record(ok=True)。返回强化决策数。credit.py 的 ok 分支调用。"""

def penalize_edges(edge_keys, note="credit_assign", error_type=None) -> int:
    """改造：惩罚力度按 error_type 映射，不再固定 5 次：
       unknown_tool=8 / tool_strategy_error=8 / confirm_no_execute=5 /
       premature_stop=3 / unfinished=3（unfinished 同时惩罚 D1/D3 的错误选项）"""
```

### 4.2 synapses.py 新增

```python
def decision_record(dp: str, choice: str, ok: bool) -> None:
    """记一条决策点信用：D1/reflect 成功或失败。同 record() 的落盘节流。"""

def decision_stat(dp: str, choice: str) -> Dict:
    """读决策信用：{count, ok_rate}。无数据返回 {count:0, ok_rate:None}。"""

def best_choice(dp: str, choices, min_samples=3, margin=0.15) -> Optional[str]:
    """滞回选择：样本数 >= min_samples 且优势 > margin 才返回推荐选项；
       否则返回 None（路由走默认/硬编码路径）。防振荡核心。"""

def decision_summary(dp: str) -> str:
    """决策点健康度文本（注入日志/前端），如
       '[突触:D1] reflect 成功率 75%（4次）vs end 71%（7次）'"""
```

### 4.3 graph_runtime.py 改造点（最小侵入，3 处）

```python
# route_llm 末尾 —— 原来（graph_runtime.py:557）
return "reflect_node" if state.scratchpad.get("done") else "__END__"

# 改为（D1：done 后按历史信用决定是否反思）
if state.scratchpad.get("done"):
    rec = synapses.best_choice("D1", ["reflect", "end"])
    if rec == "end":            # 历史证明直接收尾成功率更高
        return "__END__"
    if rec == "reflect":
        return "reflect_node"
    return "reflect_node"       # 无数据：保持默认（先反思）
```

```python
# route_reflect —— D2：修订多次仍失败 → 放行，避免死循环
# 现有 max_reflections 上限保留为硬保险，D2 只在上限内调整
```

```python
# route_llm 写承诺门 —— D3：超限时查信用，give_up 历史成功率高则放行
```

**安全红线**：approval_node / FORCE_APPROVE / 第三方技能加载 分支**一字不改**。

---

## 5. 防振荡设计（核心）

`best_choice()` 三重保护：

1. **最小样本**：`min_samples=3`——样本不足不学习，走默认
2. **优势阈值**：`margin=0.15`——ok_rate 差 < 15% 不切换（滞回）
3. **冷却时间**：同一决策点 10 分钟内最多切换 1 次（`last_switch_ts` 检查）

配合现有 `decay_stale()`（30 天遗忘）形成完整闭环：**快学（滞回防抖）+ 慢忘（30 天回弹）**。

---

## 6. 验证方案（写文章的硬数字）

```
实验：同一复杂任务（查资料→写文件，≥4 步 2 工具）跑 30 次
对照组：当前静态路由（enable_synapse_routing=False）
实验组：M1 路由（enable_synapse_routing=True）

指标：平均步数 / 平均 token 消耗 / 成功率 / 反思轮次
预期：前 5 次 ≈ 对照组；后 25 次逐步收敛
      → 步数 -40%、token -30%、反思轮次 -50%（learned "少反思直接收尾"）
```

**开关**：新增 `enable_synapse_routing` 配置（默认 False 灰度，验证后翻转 True）——可 A/B 对比，风险可控。

---

## 7. 明确不做（M2+ 再说）

- ❌ 子路径固化/宏节点（M2 里程碑）
- ❌ 记忆以节点身份挂载图（M3 里程碑）
- ❌ 改图结构 / 动态增删边
- ❌ 让学习影响安全节点（永远不）

---

## 8. 实施顺序（每步独立可验证）

1. **Step 1**：synapses.py 加 `decision_record/decision_stat/best_choice/decision_summary`（纯新增，零风险）
2. **Step 2**：credit.py 加 `reinforce_success` + `penalize_edges` 加 error_type 映射（改现有函数，向后兼容）
3. **Step 3**：graph_runtime.py 三处决策点接入（开关默认 False）
4. **Step 4**：A/B 验证 → 翻开关 → 写文章

---

*M1 设计 v1.0 · 2026-08-26 · 基于 credit.py(233行)/synapses.py(214行)/graph_runtime.py 逐行核对*
