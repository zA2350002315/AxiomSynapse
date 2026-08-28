# 排障记录：DeepSeek thinking mode 400 错误（reasoning_content 回传）

> 项目：SynapseAgent（小E） ｜ 相关文件：`synapse_agent/llm.py` / `app/session_io.py` / `synapse_agent/checkpoint.py`
> 状态：已定位，修复待实施（设计稿，未动代码）

---

## 1. 错误现象

```
Node 'llm_node' failed (non-retryable): LLMError: LLM HTTP 400:
{"error":{"message":"The `reasoning_content` in the thinking mode must be
passed back to the API.","type":"invalid_request_error",...}}
```

- 由 `_execute_node` 判为 `NonRetryableError`（4xx 不重试），直接落错误路径
- 任务失败、图中断，且不可自愈

---

## 2. 根因（三层防线全部漏掉）

### 2.1 DeepSeek 的协议要求

DeepSeek **thinking mode**（reasoning 模型）要求：
> 历史中**任何一条 assistant 消息**，只要它曾在 thinking mode 下产生，后续所有请求中**必须原样回传该消息的 `reasoning_content`**，否则 API 返回 400。

注意：**不是只有工具调用轮才要求**——纯文本回答轮同样要求回传（只要该轮产出了 reasoning_content）。

### 2.2 三层兜底各自覆盖了什么

| 兜底位置 | 覆盖场景 | 是否覆盖"纯文本轮丢失" |
|---|---|---|
| `llm.py:110` normalize_input 工具轮分支 | `msg.get("tool_calls")` 存在 → 补占位 | ❌ 只看工具轮 |
| `session_io.py:69` repair_tool_pairs 剥离分支 | tool_calls 被剥离的轮 → 补占位 | ❌ 只看被剥离的轮 |
| `llm.py:283` stream_chat 聚合 | `if agg["reasoning"]:` 为空**不写入字段** | ❌ 这正是丢失源头之一 |

**漏洞**：`normalize_input` 的非工具轮分支（llm.py:113-115）：
```python
elif msg.get("reasoning_content"):
    entry["reasoning_content"] = msg["reasoning_content"]
# 字段缺失 → 什么都不加 → 不回传 → 400
```

### 2.3 触发路径（纯文本轮 reasoning_content 丢失的三种来源）

1. **checkpoint 恢复**（checkpoint.py:77 `model_dump_json()`）：序列化时 `reasoning_content` 为空/None 被丢弃 → 恢复后消息缺字段
2. **stream_chat 聚合**（llm.py:283）：`if agg["reasoning"]:` 为空时不写入字段 → 该轮 assistant 消息天生缺 reasoning_content
3. **跨会话/A2A 恢复**：从外部拿来的历史消息本身缺字段

下一轮请求走到 `normalize_input` 非工具轮分支 → 缺失 → 不回传 → DeepSeek 400。

---

## 3. 修复方案

### 3.1 最小修复（推荐）：normalize_input 非工具轮缺失也补占位

`synapse_agent/llm.py` normalize_input 的 assistant 分支（约 106-116 行）改为：

```python
if role == "assistant":
    if msg.get("tool_calls"):
        entry["tool_calls"] = msg["tool_calls"]
        # 工具调用轮：强制保证 reasoning_content 存在（缺失则补占位）。
        entry["reasoning_content"] = (
            msg.get("reasoning_content") or _REASONING_FALLBACK
        )
    elif msg.get("reasoning_content"):
        # 非工具轮：有则原样回传（缺则不加，避免无谓占位）
        entry["reasoning_content"] = msg["reasoning_content"]
    else:
        # 🐛 FIX: 非工具轮缺失也补占位 —— DeepSeek thinking mode 要求
        # 所有 assistant 消息回传 reasoning_content（不只工具轮），否则 400
        # "The reasoning_content in the thinking mode must be passed back"。
        # 非 thinking 模型会忽略该字段，无副作用（见 _REASONING_FALLBACK 注释）。
        entry["reasoning_content"] = _REASONING_FALLBACK
```

**安全性**：
- 非 thinking 模型（普通 chat）忽略 `reasoning_content` 字段 → 无影响
- thinking 模型的纯文本轮也保证有字段 → 不再 400
- 占位文本仅为协议兼容，不会进模型可见内容

### 3.2 可选加固（防存量脏数据）

- checkpoint 序列化时强制补字段（`checkpoint.py`）：`model_dump_json()` 前对 messages 中 assistant 消息 `setdefault("reasoning_content", _REASONING_FALLBACK)`
- 或依赖 3.1 的发送边界兜底（已足够，因为 normalize_input 是唯一发送出口）

### 3.3 验证

1. 复现：构造一条"assistant 纯文本轮 + 无 reasoning_content 字段"的历史 → 发请求 → 修复前 400 / 修复后 200
2. 回归：thinking 模型多轮工具调用任务正常完成；非 thinking 模型回复内容不受影响
3. 长会话：checkpoint 恢复后继续对话不再报错

---

## 4. 同类隐患清单（顺带排查）

| 位置 | 隐患 | 状态 |
|---|---|---|
| `llm.py:283` | stream_chat 聚合空 reasoning 不写字段（丢失源头） | 3.1 修复覆盖 |
| `checkpoint.py:77` | model_dump_json 丢空字段 | 3.1 修复覆盖（发送边界兜底） |
| `session_io.py:69` | 仅剥离轮补占位 | 3.1 修复覆盖 |
| `a2a_server.py` | A2A 消息无 reasoning 概念，不涉及 | 无需处理 |

---

## 5. 教训

- DeepSeek thinking mode 的 reasoning_content 回传要求是**全量 assistant 消息**，不是仅工具轮——实现时不要只按工具轮做特判
- "有则回传，缺则不加"的优化（省 token）在 thinking 模型上不成立：**缺了会被 400 拒绝**，省 token 的前提是协议允许省略
- 修复优先级：发送边界（normalize_input）一处兜底 > 各写入点分别修补

---

*排障记录 v1.0 · 2026-08-26 · 根因定位：llm.py normalize_input 非工具轮分支缺失兜底*
