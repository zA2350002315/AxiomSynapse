# AxiomSynapse 代码 Bug 报告

## 已确认的 Bug

### 🟡 中等：删除会话时未清理同步重试定时器

**位置：** `frontend/src/store/console.ts` `delSession` 函数

**问题：**
删除会话时，清理了 `abortControllers`、`busyThreads`、`trace`，但**没有清理 `_syncRetry` 里的重试定时器**。

**影响：**
- 定时器还在后台白跑，属于轻微资源泄漏
- 好在有 `if (s)` 判断兜底，会话删了就不会真的同步，不会造成错误

**修复建议：**
```typescript
// 在 delSession 里加一行
const retry = _syncRetry.get(id);
if (retry) {
  clearTimeout(retry.timer);
  _syncRetry.delete(id);
}
```

---

## 潜在风险（可能出问题，但目前还没触发）

### 🟡 中等：localStorage 容量超限静默失败

**位置：** `frontend/src/store/console.ts` persist 写盘逻辑

**问题：**
- localStorage 有 5MB 容量限制
- 会话消息越来越多，可能会超限
- 代码里有 try-catch，但**超限后静默失败，用户不知道**

**影响：**
- 用户以为消息保存了，实际上没保存到 localStorage
- 好在服务端是权威源，刷新后还能从服务端拉回来

**修复建议：**
- 加一个 localStorage 容量监控，快满时提示用户清理旧会话
- 或者自动清理最旧的会话

---

### 🟡 中等：sendBeacon 数据大小限制

**位置：** `frontend/src/store/console.ts` `flushOnUnload` 函数

**问题：**
- `navigator.sendBeacon()` 有数据大小限制（通常是 64KB）
- 如果会话消息太多（比如长对话），可能超过限制，发送失败

**影响：**
- 页面刷新时，正在生成的会话可能保存失败
- 但流式输出时每 2 秒已经保存过一次了，最多丢 2 秒的数据

**修复建议：**
- 只发送最后一条消息的更新，而不是整个会话
- 或者用 fetch keepalive 代替 sendBeacon

---

### 🔴 重要：会话没有按用户隔离

**位置：** `app/chat_history.py` `list_threads()` `save_thread()`

**问题：**
- 所有用户共享同一份会话数据
- 不管谁登录，看到的都是同一个会话列表

**影响：**
- 如果是多用户系统，这是严重的安全问题
- 如果是单人使用，就没问题

**修复建议：**
- 按用户 ID 分目录存储：`chat_history.d/<user_id>/threads/<tid>.json`
- `list_threads()` 和 `save_thread()` 都加 user_id 参数

---

### 🟢 轻微：流式输出时的竞态条件

**位置：** `frontend/src/store/console.ts` `doTurn` 函数

**问题：**
- 如果用户在生成过程中快速切换会话，可能会有状态不一致
- 但代码里已经做了 `turnEvents` 缓冲，和 `threadId` 绑定，应该是安全的

**影响：**
- 极低概率出现消息错乱

**修复建议：**
- 目前已经比较完善，可以先观察

---

## 总结

| 严重程度 | 数量 | 说明 |
|---------|------|------|
| 🔴 重要 | 1 | 会话没有按用户隔离（多用户才是问题） |
| 🟡 中等 | 3 | 定时器泄漏、localStorage 超限、sendBeacon 限制 |
| 🟢 轻微 | 1 | 流式输出竞态（概率极低） |

**整体评价：**
代码质量还是不错的，大部分边界条件都考虑到了，异常处理也比较完善。主要问题都是小问题，不影响正常使用。
