# AxiomSynapse 前端产品化缺陷全面排查报告

**审查范围**：`D:\AxiomSynapse\frontend`（React 18 + TypeScript + Vite + zustand）
**审查日期**：2026-09-23
**审查方式**：6 维度并行静态代码审查，未修改任何文件
**缺陷总数**：98 个（P0 × 4，P1 × 36，P2 × 58）

---

## 执行摘要：必须立即修复的 P0 缺陷

| # | 缺陷 | 维度 | 位置 |
|---|------|------|------|
| 1 | 插件管理三函数完全无错误处理，网络错误直接崩溃且失败时 UI 误判为成功 | 错误处理 | `src/lib/api.ts:650-677` |
| 2 | 会话列表项用 `<div onClick>` 实现，键盘用户无法切换/选择会话 | 可访问性 | `src/components/sidebar/SessionItem.tsx:83-88` |
| 3 | 暗色主题下会话行操作按钮 `opacity:0` 直到 hover，键盘聚焦时完全不可见 | 可访问性 | `src/styles/codex-variables.css:142-156` |
| 4 | 模型选择器/目录选择器/附件取消/图片放大等大量交互用 `<div>/<span onClick>`，键盘与读屏完全不可用 | 可访问性 | 多处（见维度4 P0） |

---

## 维度 1：UI/UX 与视觉一致性（18 个：P0×0，P1×9，P2×9）

### P1

#### [P1] 两套互不相通的设计 token 体系并存
- **位置**：`src/styles/theme.css`（Tailwind v4 `@theme`）vs `src/styles/codex-variables.css` + `style.css:2-88`
- **问题**：`theme.css` 用 HSL 定义 token 且只写了暗色值、没有浅色分支；运行时真正生效的是 codex-variables/style.css 的 hex/rgba 变量。两套变量互不引用，Tailwind `@theme` 的 token 与业务组件实际用的 `var(--txt)/var(--surface)` 完全脱钩。
- **影响**：改一处颜色无法全局生效；`ui/` 组件里的 `bg-background/text-foreground` 与真实配色对不上。
- **建议**：确立单一 token 源，让 Tailwind `@theme` 映射到 `:root` 语义变量，删除重复定义。

#### [P1] 颜色/间距大量散落硬编码，未走 token
- **位置**：`extra.css` 含 593 个 hex、`#fff` 46 处、`rgba(255,255,255,…)` 60 处、`!important` 148 处；`style.css` hex=153；codex 系列 4 个小文件有 139 处 `!important`
- **问题**：TSX 内联也有硬编码：`ui.tsx:340` UsageBar 写 `#ef4444/#eab308/#22c55e`；`Sidebar.tsx:320`、`SessionItem.tsx:92/141` 内联 `style={{background:…}}`。
- **影响**：换肤/深浅主题覆盖成本极高，`!important` 叠 `!important` 导致后续只能再加权重，失控。
- **建议**：状态色收敛到 `--success/--warning/--danger`，删除 TSX 内联色值。

#### [P1] 按钮存在三套并行实现，且一套是死代码
- **位置**：`src/components/ui/button.tsx`（shadcn）、`src/components/ui.tsx:208`（codex `Button`）、`codex-theme.css:23-54`（`.btn/.btn-sm/.btn.primary`）
- **问题**：全仓 Grep `from "…/ui/button"` 0 处命中——`ui/` 整个目录（button/card/dialog/input/tabs/badge）没有任何文件引用，是死代码。真实组件全部 `import { Button } from "./ui"`（解析到 `ui.tsx`）。同时 `InputArea.tsx:502-503` 又直接写 `<button className="btn">`，走第三套。
- **影响**：维护者不知道该用哪套；`ui/button.tsx` 里那套硬编码暗色 Tailwind 类长期腐烂。
- **建议**：删除 `src/components/ui/` 死代码目录；把 `InputArea` 内的 `.btn` 改用 `ui.tsx` 的 `Button`。

#### [P1] `.ui-btn-primary` 被定义三次且互相冲突，最终被未做明暗隔离的硬编码版本全局覆盖
- **位置**：`style.css:945`（走 token）vs `codex-buttons.css:4`（`background:#10a37f!important;color:white!important`，未包在 `[data-theme="dark"]` 下）vs `extra.css:4229`
- **问题**：`codex-buttons.css` 的 `.ui-btn-primary` 带 `!important` 且不分主题，无论明暗都强制绿色实底+白字，把 token 版彻底顶掉；侧边栏新会话按钮圆角又被各覆盖一次（6px vs 10px）。
- **影响**：主按钮在浅色模式下也是突兀的绿色实底；圆角出现 6px/10px 两套。
- **建议**：删除 codex-buttons.css 里未做主题隔离的 `!important` 覆盖，统一回到 token 版本。

#### [P1] 品牌强调色有三套并存
- **位置**：绿 `#10a37f`（codex 主色）、粉 `rgba(214,140,173)`/`rgba(154,73,110)`（残留：滚动条渐变、骨架屏 shimmer、`.ui-switch-knob`）、靛 `--wf,#6366f1`（`.btn-sm.primary`、`.lf-control-btn`）
- **问题**：同一 App 主按钮绿、加载骨架粉、次要主按钮靛，视觉品牌不统一。
- **影响**：产品观感"拼凑感"，用户无法形成稳定品牌色认知。
- **建议**：确定唯一主色，把粉色 shimmer/滚动条、靛色 `.btn-sm.primary` 全部替换为主色变量。

#### [P1] codex-buttons.css 的暗色硬编码未做主题隔离，浅色模式下 ghost 按钮几乎不可见
- **位置**：`codex-buttons.css:18-28`（`.ui-btn-ghost{border:1px solid rgba(255,255,255,.1)!important;color:#c0c0c0!important}`）、`:70-77`
- **问题**：浅色模式真实可达（`ChatTop.tsx:183` 有主题切换按钮）。这些规则没有 `[data-theme="dark"]` 前缀，浅色下 ghost 按钮边框近透明白、文字 `#c0c0c0` 浅灰，落在白底上对比度极低。
- **影响**：用户切到浅色模式后，大量 ghost/图标按钮看不清、点不准。
- **建议**：把这些规则全部收进 `:root[data-theme="dark"]`，浅色态改用 `var(--line)/var(--txt2)`。

#### [P1] 确认弹窗遮罩在暗色下是亮粉色
- **位置**：`style.css:765` `.confirm-mask{background:rgba(255,240,246,.5);…}`
- **问题**：该 scrim 未做暗色覆盖，暗色模式下整屏罩一层半透明亮粉，刺眼且与暗色氛围冲突。
- **影响**：`askConfirm` 触发的删除确认弹窗在暗色下观感突兀。
- **建议**：增加 `[data-theme="dark"] .confirm-mask{background:rgba(0,0,0,.6)}`。

#### [P1] Firefox 下暗色滚动条不可见
- **位置**：`style.css:250/318/568`、`extra.css:4302`：`.session-list/#msgArea/#traceBody/.logs-box{scrollbar-color:rgba(0,0,0,.15/.18) transparent}`
- **问题**：Firefox 的 `scrollbar-color` 是黑色滑块，且没有暗色覆盖。Webkit 侧有 `[data-theme=dark]::-webkit-scrollbar-thumb`，但 Firefox 侧没有对应分支。
- **影响**：暗色模式 Firefox 用户在会话列表/聊天区/日志区看不到滚动条位置。
- **建议**：补 `[data-theme="dark"] …{scrollbar-color:rgba(255,255,255,.18) transparent}`。

#### [P1] 全局 `::-webkit-scrollbar` 规则重复定义且宽度/颜色冲突
- **位置**：`style.css:757-760`（宽 7px，粉紫渐变 thumb）vs `extra.css:2711-2716`（宽 6px，`rgba(154,73,110)` thumb）
- **问题**：两条全局滚动条规则同时存在，宽度 6/7px、配色不一致，取决于加载顺序生效；区域级又各自再写一套。
- **影响**：不同滚动区滚动条粗细/颜色不同，Webkit 下观感割裂。
- **建议**：合并为一条全局滚动条变量，删除重复与区域级覆盖。

#### [P1] 存在四套弹窗壳，遮罩色/圆角/z-index 各不相同
- **位置**：①`.settings-mask/.settings-modal`（extra.css:625-627，玫瑰 scrim，圆角 12px）②`.modal-mask/.modal-lg`（style.css:629/635，`var(--overlay)`，圆角 20px）③`.confirm-mask`（style.css:765，亮粉 scrim，z-80）④`ui/dialog.tsx` Radix（死代码）
- **问题**：三套活弹窗遮罩色、圆角、z-index 都不一致；同一 App 点开设置和点开连接，观感像两个产品。
- **影响**：模态体验不统一，遮罩层层级关系靠手动分配 z-index 维持。
- **建议**：抽象一个统一 Modal 壳，SettingsModal/ConnectionModal/Confirm 复用。

### P2

#### [P2] `ui-btn-md` 类被组件输出但无对应 CSS 规则
- **位置**：`ui.tsx:234`（`ui-btn-${size}`，size∈sm/md/icon）；CSS 只定义了 `.ui-btn`、`.ui-btn-sm`、`.ui-btn-icon`
- **问题**：`size="md"` 拼出 `ui-btn-md`，但全仓无此选择器，仅靠 `.ui-btn` 基础样式兜底。
- **建议**：显式定义 `.ui-btn-md` 或在组件里 md 不拼类名。

#### [P2] 暗色对比度"一刀切"强制改色，误伤有意彩色文字
- **位置**：`codex-variables.css:105-117`
- **问题**：`:root[data-theme="dark"] body,div,span,p,label{color:var(--txt)!important}`，并用属性选择器 `[class*="desc/hint/sub"]` 强行套 `--txt2`。
- **影响**：消息气泡内有意设置的彩色状态字、链接、错误提示会被这条 `!important` 覆盖。
- **建议**：移除该全局覆盖，改为在具体组件上补暗色 token。

#### [P2] CSS 默认主题与 JS 默认主题不一致
- **位置**：`style.css:2`（`:root` 无属性时=暗色）vs `ChatArea.tsx:238`（无属性时按 light 处理）
- **问题**：未设置 `data-theme` 时，CSS 渲染暗色、JS 判定为浅色，存在首帧闪烁/逻辑判断错配风险。
- **建议**：在 `main.tsx` 启动时统一写入 `data-theme`。

#### [P2] 图标尺寸常量已定义但组件普遍手写，且混用文字符号/emoji
- **位置**：`lib/icons.ts:111-113` 定义 `ICON_SIZE=14/12/16`，但组件手写 `size={10/12/14/18}`，部分用 lucide 默认 24px
- **问题**：同一界面里图标 10/12/14/18/24/34px 混排；并夹杂文字符号 `✓ ● ▾ ▸ ▴ ✕ + ⏹` 与 emoji `🤝📎🧑🌸⚠️↻`。
- **影响**：图标基线/尺寸不齐，emoji 跨平台渲染不一致。
- **建议**：统一用 `ICON_SIZE_*` 常量；文字符号换成 lucide 对应图标。

#### [P2] 空状态有 4 套实现，共享组件未被采用
- **位置**：`chat/EmptyState.tsx`、`Sidebar.tsx:205` 纯文字、`ui.tsx:98/278` 的 `Empty/EmptyGuide`、`ModelSelector.tsx:28`
- **问题**：`ui.tsx` 已封装带引导的 `Empty/EmptyGuide`，但侧边栏空列表、模型下拉空态仍用裸 div+纯文字。
- **建议**：把 Sidebar 空态、ModelSelector 空态迁到共享 `Empty/EmptyGuide`。

#### [P2] 加载反馈三种并存，未收敛
- **位置**：`.ui-spinner`（extra.css:634）vs `AttachmentBar.tsx:22` `<Loader2 className="spin">` vs `ModelSelector.tsx:29` 纯文字"加载中…"
- **问题**：同一"加载中"语义，有的转圈、有的只出文字、有的用骨架屏。
- **建议**：统一用 `ui.tsx` 的 `Loading`/`Skeleton`。

#### [P2] z-index 无层级约定，且设置弹窗低于移动端侧栏
- **位置**：全仓 z-index 值散落在 0 到 10000；`.settings-mask` z-50 < 移动端 `#sidebar` z-70 < `.model-menu` z-60
- **问题**：没有 z-index token 分层。窄屏侧栏抽屉打开时再开设置，遮罩层可能被侧栏压住。
- **建议**：定义 `--z-dropdown/--z-modal/--z-overlay/--z-toast` 刻度。

#### [P2] 暗色 body 字体两条规则互相打架
- **位置**：`style.css:89-92`（暗色 body 强制等宽）vs `codex-layout.css:4-7`（暗色 body 系统无衬线 `!important`）
- **问题**：同一选择器两条规则，谁生效取决于文件加载顺序。
- **建议**：删除其一，统一正文无衬线，等宽仅用于代码块。

#### [P2] 杂项样式冗余/不一致
- **位置**：`extra.css:627` `.settings-modal` 同一声明里 `background:var(--surface)` 写了两遍；`extra.css:640` 错误边界标题用装饰字体 `"ZCOOL KuaiLe"`
- **建议**：删重复属性；错误页标题改用正文族字体。

---

## 维度 2：交互与状态管理（16 个：P0×0，P1×4，P2×12）

### P1

#### [P1] useThrottledValue 实际是"防抖"：流式文字不逐字增长
- **位置**：`src/hooks/useThrottledValue.ts:11-27`
- **问题**：effect 把 `value` 放进依赖数组。React 每次 `value` 变化都会先跑 cleanup（清掉 timer），再跑 effect 体（重新设 timer）。流式期间 `msg.content` 每帧变化，timer 在 150ms 内被反复重置，`setThrottled` 永远不触发——直到流停 150ms 后才更新一次。注释声称"150ms≈7fps 逐帧增长"，实际行为是流停后一次性跳变。
- **影响**：`StreamingMarkdown` 在生成期间 `mdText` 一直是初始空值，用户只看到三点跳动光标，看不到打字机效果，结束瞬间才出现完整文本。
- **建议**：不要把 `value` 放进 effect 依赖；用单独 effect 只更新 `latest.current`，timer 只挂在 `active/delay` 上。

#### [P1] 编辑历史消息后重新发送：busy 时上下文被截断却未发出
- **位置**：`src/store/console.ts:614-624`（editAndResend）、`console.ts:703`（send 内 busy 拦截）
- **问题**：`editAndResend` 先把消息截断到 index（丢弃原用户消息及之后所有回复），再 `setTimeout` 调 `send(text)`。但 `send` 内部检查 `if (get().busy) { toast(...); return; }`。若此时正在生成，历史上下文已被截断，新消息却因 busy 被丢弃——用户丢失了整段对话历史。
- **影响**：数据错乱/上下文丢失。编辑历史用户消息时若恰好有任务在跑，整段对话被清空。
- **建议**：`editAndResend` 开头加 busy 检查，先校验可发送再截断。

#### [P1] App.tsx 使用 `window.confirm`，与沙箱环境约束冲突
- **位置**：`src/App.tsx:67`
- **问题**：`ui.ts:1-2` 注释明确"控制台常跑在沙箱 iframe 里，浏览器原生 confirm/alert 被禁，必须自实现确认框"。崩溃恢复流程依赖原生 confirm 决定恢复/放弃——在沙箱环境该对话框不弹出，分支逻辑无法执行。
- **影响**：沙箱环境下崩溃恢复流程无法交互，用户无法选择恢复或放弃中断会话。
- **建议**：改用 `askConfirm` 自实现确认框。

#### [P1] 单 busy 锁：跨会话无法并行发送，与"切会话不拦 busy"设计矛盾
- **位置**：`src/store/console.ts:506-512`（switchSession 注释）、`console.ts:703`（send 仍 `if (get().busy) return`）
- **问题**：switchSession 注释明确说"生成中点旧会话不会被永久拦下"，允许后台继续生成。但 `send` 仍用全局 `busy` 拦截——用户切到 B 会话想发新消息时，因 A 还在生成，`send` 直接 return。
- **影响**：用户在 A 会话生成期间想在 B 会话另开一问，必须干等 A 结束。
- **建议**：busy 按 threadId 维度记录，send 时只检查"目标会话是否 busy"。

### P2

#### [P2] modelLabel 启动竞态：store 未就绪时显示原始模型 id
- **位置**：`console.ts:626-630`、`InputArea.tsx:127`
- **问题**：`modelLabel` 初始为 `""`，只有等 `syncDefaultModel()` 异步返回后才有值。首屏异步返回前，UI fallback 到 `model`（可能是裸 id）。
- **建议**：`modelLabel` 初始化时从 `settings.model` 推导一次，或统一显示"默认模型"。

#### [P2] trace.events 切会话时用量统计索引错位
- **位置**：`console.ts:311`、`console.ts:422-423`、`trace.ts:153`
- **问题**：`doTurn` 开始时记录 `traceStartIdx = trace.events.length`，若用户在生成中途切到其他会话，`trace.events` 被清空，`slice(traceStartIdx)` 对空数组返回 `[]`，本轮用量静默丢失。
- **建议**：按 `threadId` 而非"当前 events 长度"切分本轮事件。

#### [P2] busy 状态下按 Enter 发送静默无反馈
- **位置**：`InputArea.tsx:234`
- **问题**：`doSend` 在 `busy` 为 true 时直接 `return`，不 toast。
- **建议**：busy 分支补一个轻量 toast 或按钮抖动反馈。

#### [P2] 数值输入（过期天数/速率/日限额）不校验负数与非法值
- **位置**：`src/components/settings/ApiKeysPane.tsx:232-238, 310-318`
- **问题**：`parseInt(rateLimit) || 100`。输入 `-5` 时 `parseInt("-5")=-5`（非 NaN），负数被直接提交；输入 `abc` 则静默 fallback 到默认值。
- **建议**：提交前校验 `n >= 1`，非法时 toast 提示。

#### [P2] 删除会话无 undo（仅有确认弹窗）
- **位置**：`console.ts:514-530`、`Sidebar.tsx:156-158`
- **问题**：删除会话有二次确认，但确认后无撤销 toast（对比：删除消息有"撤销"按钮）。
- **建议**：删除会话后 toast 带"撤销"动作。

#### [P2] 删除正在生成的会话不会中断后台请求
- **位置**：`console.ts:514-530`（delSession）
- **问题**：删除 busyThread 时未 abort `abortController`，`doTurn` 继续跑，流式写入被静默丢弃，请求白跑。
- **建议**：delSession 命中 busyThread 时同步调 `stop()`。

#### [P2] 全局 Esc 只关闭 settings/commandPalette，其余浮层未覆盖
- **位置**：`App.tsx:200-205`
- **问题**：全局 Esc 仅处理 `settingsOpen`/`commandPaletteOpen`。`shortcutsHelpOpen`、`dirPickerOpen`、`lightboxSrc`、各面板开关不在此分支。
- **建议**：在 ui store 统一 Esc 路由，按浮层 z-index/优先级关闭最上层。

#### [P2] Ctrl+N 与 Ctrl+L 绑定同一动作
- **位置**：`App.tsx:187-198`
- **问题**：两个快捷键都调 `newSession()`，仅 L 多一个 toast。
- **建议**：合并或给 L 不同语义。

#### [P2] 通过"建议后续问题"发送后输入框不清空
- **位置**：`MessageBubble.tsx:266`
- **问题**：直接 `void send(q)`，绕过了 `doSend` 的清空逻辑。若输入框里有草稿残留，点建议问题发送后草稿仍留在框中。
- **建议**：发送前清空输入框或走统一发送入口。

#### [P2] 输入草稿 500ms 防抖未 flush，快速切会话丢失最后输入
- **位置**：`InputArea.tsx:174-183`、`206-209`
- **问题**：`saveDraft` 用 500ms 防抖写 localStorage。切会话时直接调 `restoreDraft()`，此时若用户在切换前 500ms 内还在打字，这段文字从未写入旧会话的 localStorage，切走即丢失。
- **建议**：切会话前先 `clearTimeout` + 立即 flush 当前 textarea 值。

#### [P2] useCollabV2：sessionId 变 null 时 WS/心跳不清理
- **位置**：`src/hooks/useCollabV2.ts:112-135`
- **问题**：重建 WS 的 effect 依赖 `[sessionId]`，`if (!sessionId) return` 直接返回，没有 teardown 旧连接。CollabRoom 常驻挂载，旧 WS 连接与 30s 心跳继续在后台跑。
- **建议**：在 `if (!sessionId) { teardownWs(); return; }`。

#### [P2] trace 去重指纹 Map 只增不减
- **位置**：`src/store/trace.ts:45-127`
- **问题**：`seenByThread` Map 只增不减，退出协作/删会话后桶不回收，长会话多会话下内存缓增。
- **建议**：删会话时同步 `seenByThread.delete(id)`。

---

## 维度 3：错误处理与加载状态（14 个：P0×1，P1×6，P2×7）

### P0

#### [P0] 插件管理三个函数完全无错误处理，网络错误直接崩溃或返回无效数据
- **位置**：`src/lib/api.ts:650-677`（`enableManagerPlugin` / `disableManagerPlugin` / `uninstallManagerPlugin`）
- **问题**：三个函数直接调用 `fetch` 后 `return r.json()`，没有任何 try/catch、没有检查 `r.ok`、没有走 `friendlyError`。网络断开时 `fetch` 抛原始 `TypeError`；后端返回 500 时 `r.json()` 可能抛 `SyntaxError`；后端返回 `{ok:false, error:"..."}` 时直接当作成功数据返回。
- **影响**：用户在设置页启用/禁用/卸载插件时，若后端不可用，错误直接冒泡为未处理 rejection，且失败时函数"返回"了一个看似正常的对象，UI 可能误判为操作成功。
- **建议**：改为走 `postJson` 封装，或至少加 try/catch + `r.ok` 检查 + `friendlyError` 转换。

### P1

#### [P1] SSE 流中断后无自动重连、无手动重试入口
- **位置**：`src/lib/sse.ts:62-234`、`console.ts:450-468`
- **问题**：SSE 有 90s 心跳超时检测和 error 帧处理，但流中途断开后：catch 块仅在消息末尾追加警告文字，没有自动重试，没有"重试"按钮，错误消息直接拼接 `err.message` 未经 `friendlyError` 转换。
- **影响**：网络不稳定时用户体验极差——生成到一半断了，只能手动重发，且错误提示不友好。
- **建议**：错误消息加 `friendlyError(msg)`；提供"重试"按钮；对网络错误考虑自动重试 1 次。

#### [P1] 常规 REST 请求无超时设置
- **位置**：`src/lib/api.ts:107-166`
- **问题**：`getJson`、`postJson`、`delJson` 调用 `fetch(url, ...)` 时未传 `signal` 或 `AbortSignal.timeout()`。浏览器默认 fetch 无超时。对比：`useConnectionStatus.ts:29` 的健康检查用了 `AbortSignal.timeout(8000)`。
- **影响**：后端假死时，前端请求永久挂起，UI 转圈但不报错，用户只能刷新页面。
- **建议**：统一加 `AbortSignal.timeout(30000)`，超时后走 `friendlyError` 的"请求超时"分支。

#### [P1] 设置/产物/画布/程序工作台等懒加载组件无独立 ErrorBoundary
- **位置**：`src/App.tsx:244-255`
- **问题**：`SettingsModal`、`ArtifactsView`、`CanvasView`、`ProgramStudio` 四个懒加载组件被 `<Suspense fallback={null}>` 包裹，但没有独立 `<ErrorBoundary>`。根级 ErrorBoundary 会捕获这些组件的渲染错误，但 fallback 是整页崩溃 UI——一个设置面板内部的渲染 bug 会导致整个应用白屏。
- **影响**：设置页或画布的组件级 bug 导致整页白屏，用户无法继续聊天。
- **建议**：为每个懒加载浮层组件包裹独立的 `<ErrorBoundary>`。

#### [P1] 文件上传失败错误信息未经 friendlyError 翻译，且无重试入口
- **位置**：`api.ts:493-501`（`uploadFile`）、`console.ts:675-682`
- **问题**：`uploadFile` 中 `fetch` 未包 try/catch，`r.json()` 未包 try/catch，错误消息直接拼接。`addFiles` 的 catch 块 toast 显示原始 `e.message`。失败后仅移除 pendingUpload 占位，不保留失败状态，用户无法一键重试。
- **影响**：上传失败时用户看到英文技术错误，且必须手动重新上传。
- **建议**：`uploadFile` 加 try/catch + `friendlyError`；失败的附件保留在列表中并显示错误状态，提供"重试"按钮。

#### [P1] RAG 文件上传函数无任何错误处理
- **位置**：`api.ts:603-613`（`uploadRagDocument`）
- **问题**：没有 try/catch，没有 `r.ok` 检查，没有错误转换。网络断开或服务器返回 500 时，原始错误直接冒泡。失败时返回 `d`（可能是 `{ok:false, error:"..."}`）作为成功数据。
- **影响**：知识库上传文件失败时用户看到技术错误，且 UI 可能误判为成功。
- **建议**：与 `uploadFile` 一样加 try/catch + r.ok 检查 + 错误转换。

#### [P1] stop() 函数的错误提示可能误导
- **位置**：`console.ts:739-750`
- **问题**：`stop()` 在 `ctrl.abort()` 后立即 `await stopGeneration()`，此时 SSE 流刚被 abort，`stopGeneration` 的 POST 请求可能与正在 abort 的 SSE 流竞争。如果后端因流已断开而返回错误，用户看到"停止失败"但实际上停止已经生效了。
- **影响**：用户点停止后可能看到误导性的"停止失败"提示。
- **建议**：abort 后不依赖 `stopGeneration` 的返回值，将 toast 改为"已发送停止信号"。

### P2

#### [P2] safeGet / memoGet 吞掉所有错误，用户完全感知不到数据加载失败
- **位置**：`api.ts:169-210`
- **问题**：大量配置拉取都走 `safeGet`，失败时静默返回空对象/空数组。用户看到的是空面板/空列表，无法区分"本来就没有数据"和"加载失败了"。
- **建议**：在 `safeGet` 中加 `console.warn`；对关键配置考虑在 UI 上显示"加载失败，点击重试"。

#### [P2] SSE 解析器不支持多行 data 字段拼接
- **位置**：`sse.ts:155-192`
- **问题**：SSE 规范规定一个事件可以有多行 `data:`，应用换行符拼接。当前实现将每行 `data:` 当作独立 JSON 解析。当前后端每个帧只发一行，所以没有实际问题，但健壮性不足。
- **建议**：按 SSE 规范先收集同帧内所有 `data:` 行拼接，再 JSON.parse。

#### [P2] 懒加载组件 Suspense fallback 为 null，无加载指示
- **位置**：`App.tsx:244-255`
- **问题**：四个懒加载组件的 `fallback={null}`——首次打开设置页/产物面板时，网络慢的用户看到的是空白。
- **建议**：改为简单的 spinner 或"加载中…"文字。

#### [P2] WebSocket 无最大重连次数上限
- **位置**：`ws.ts:172-179`
- **问题**：`scheduleReconnect` 使用指数退避但永不停止。后端永久不可用时，前端每 30s 重连一次直到浏览器关闭。
- **建议**：加重连计数，超过 10 次后停止自动重连，仅保留"立即重连"按钮。

#### [P2] 401/403 仅显示友好文案，无登录跳转或持久化处理
- **位置**：`api.ts:65-70`
- **问题**：`friendlyError` 将 401 翻译为"登录已过期"，但仅在错误消息中显示，不做任何跳转或 token 刷新。当前是本地应用无认证，影响为零。
- **建议**：未来加认证时在拦截器层统一处理 401。

#### [P2] pickModel 静默吞掉模型保存失败
- **位置**：`InputArea.tsx:116-123`、`chat/EmptyState.tsx:53-56`
- **问题**：模型切换在本地立即生效，但保存到服务器失败时用户无感知——下次刷新后模型又变回旧值。EmptyState 的 `pickModel` 更严重：直接 `await saveDefaultModel(m.id)` 没有 try/catch。
- **建议**：catch 后 toast 提示"已切换本会话模型，但保存默认配置失败"。

#### [P2] 多处 .catch(() => {}) 静默吞掉 DELETE/POST 失败
- **位置**：`console.ts:529,562,780,831`、`api.ts:514`、`Sidebar.tsx:86,334` 等约 20 处
- **问题**：大部分是 DELETE 会话、反馈上报等"最后一公里"操作，设计上可接受。但 `setFeedback`（点赞/点踩）的 POST 失败完全静默，用户点了赞但服务器没记录。
- **建议**：对用户主动操作的失败加 toast 提示；后台同步类操作保持静默可接受。

---

## 维度 4：可访问性与响应式（19 个：P0×3，P1×7，P2×9）

### P0

#### [P0] 会话列表项用 `<div onClick>` 实现，键盘用户无法切换/选择会话
- **位置**：`src/components/sidebar/SessionItem.tsx:83-88`；`Sidebar.tsx:311-319`（协作历史项）
- **问题**：会话主交互是 `<div className="session" onClick={...}>`，没有 `role="button"`、`tabindex`、`onKeyDown`。
- **影响**：键盘用户无法通过 Tab 聚焦并 Enter 切换会话；屏幕阅读器不把它识别为可点击元素。这是产品最核心的导航路径之一。
- **建议**：把整行 `<div>` 改为 `<button>`（或加 `role="button" tabIndex={0}` 并处理 Enter/Space）。

#### [P0] 暗色主题下会话行操作按钮 `opacity: 0` 直到 hover，键盘聚焦时不可见
- **位置**：`src/styles/codex-variables.css:142-156`
- **问题**：显示条件只挂在 `:hover` 和 `.session.active` 上，没有 `:focus-within` / `:focus`。
- **影响**：键盘用户 Tab 到删除/重命名/置顶/标签按钮时，按钮在屏幕上完全不可见，盲人和低视力用户无法确认焦点位置。
- **建议**：增加 `:root[data-theme="dark"] .session:focus-within .s-del, ... { opacity: 1 !important; }`。

#### [P0] 模型选择器/目录选择器/附件取消/图片放大等大量交互用 `<div>/<span onClick>`
- **位置**：`input/ModelSelector.tsx:35-44`、`DirPicker.tsx:138,145-150,181-192`、`input/AttachmentBar.tsx:24,33`、`WorkerModal.tsx:97-104`、`MessageBubble.tsx:174-181`、`MarkdownHeavy.tsx:211-217`
- **问题**：以上元素都是鼠标点击区域，但没有 `role`、`tabindex`、键盘事件，也没有 `aria-label`。
- **影响**：键盘用户无法操作模型切换、目录选择、附件移除、图片放大；屏幕阅读器完全不播报这些控件。
- **建议**：统一改为 `<button>`，或至少补 `role="button" tabIndex={0}` + Enter/Space 处理。

### P1

#### [P1] 全站没有任何 `aria-live` 区域
- **位置**：全仓库 Grep `aria-live` 返回 0 条
- **问题**：Toast、ErrorBar、连接状态横幅、流式输出、设置内搜索结果、命令面板结果都没有 `aria-live`。
- **影响**：屏幕阅读器用户收不到新消息、错误提示、连接断开、toast、搜索结果变化的任何播报。
- **建议**：Toast 根节点加 `aria-live="polite"`（error 用 `assertive`）；ErrorBar 加 `role="alert"`；流式消息区域加 `aria-live="polite"`。

#### [P1] 多个模态弹窗缺少 `role="dialog"` / focus trap / Esc 关闭
- **位置**：`ConfirmDialog.tsx`（无 Esc）、`DirPicker.tsx`（无 role/focus trap/Esc）、`Lightbox.tsx`（无 role/focus trap/Esc）、`Onboarding.tsx`（无 focus trap/Esc）、`WorkerModal.tsx`（无 role/focus trap/Esc）
- **问题**：模态打开后键盘 Tab 会跑到背景内容上；Esc 无法关闭部分弹窗；屏幕阅读器不把背景正确隐藏。
- **建议**：统一接入 `useFocusTrap` 并补 `role="dialog" aria-modal="true"`；Esc 处理收口到全局。

#### [P1] 多个输入框缺少 `<label>` 或 `aria-label`
- **位置**：`SettingsModal.tsx:358-365`、`ChatArea.tsx:337-346`、`CommandPalette.tsx:146-153`、`InputArea.tsx:499-500`、`DirPicker.tsx:122-129`、`WorkerModal.tsx:78-91`
- **问题**：只有 placeholder，无 `aria-label` 或 `<label htmlFor>` 关联。
- **影响**：屏幕阅读器朗读时只说"编辑框"，不告诉用户该输入什么。
- **建议**：加 `aria-label="..."` 或用 `<label htmlFor>` 显式关联。

#### [P1] 暗色主题下次要文字对比度不足 WCAG AA
- **位置**：`codex-variables.css:167-170`（`.s-model { color: #707070 }` 对比度约 3.2:1）、`codex-buttons.css:70-72`（`.s-del…{ color: #808080 }` 约 4.3:1）、`ui/input.tsx:14`（placeholder gray-500 约 3.4:1）
- **问题**：普通文本需 4.5:1，以上均未达标。
- **影响**：低视力用户难以辨认模型名、操作按钮文字、placeholder。
- **建议**：把 `#707070` 提到 `#9a9a9a` 以上；`#808080` 提到 `#a0a0a0`。

#### [P1] 展开/收起类控件缺少 `aria-expanded`
- **位置**：全仓库 Grep `aria-expanded` 返回 0 条。涉及 Sidebar 分组折叠、模板面板开关、压缩历史 popover、搜索结果下拉、ErrorBar/Toast 详情展开等
- **问题**：屏幕阅读器用户不知道当前是展开还是收起状态。
- **建议**：在所有切换显隐的按钮上加 `aria-expanded={open}`。

#### [P1] Tailwind `darkMode: ["class"]` 与实际使用的 `data-theme` 属性不匹配
- **位置**：`tailwind.config.js:3` vs `index.html:28`、`ChatArea.tsx:241`
- **问题**：配置 `darkMode: ["class"]`，但实际用 `data-theme` 属性切换。所有 Tailwind `dark:` 前缀类永远不会生效。
- **影响**：shadcn 组件（`ui/button.tsx`、`ui/tabs.tsx` 等）依赖 `dark:`，暗色主题下样式退化。
- **建议**：把 `darkMode` 改为 `"selector"` 并用自定义选择器 `:root[data-theme="dark"] &`。

#### [P1] `useFocusTrap` 焦点还原条件过于保守，且 FOCUSABLE 选择器漏项
- **位置**：`src/hooks/useFocusTrap.ts:6,59`
- **问题**：① 还原焦点条件 `if (previouslyFocused && container.contains(document.activeElement))` 意味着关闭弹窗时若焦点已跑到 body，焦点不会还到触发按钮。② FOCUSABLE 选择器没有包含 `[role="button"]`、`[role="tab"]`、`[contenteditable="true"]`。③ `offsetParent !== null` 对 `position: fixed` 元素恒为 null。
- **影响**：键盘用户关闭弹窗后焦点丢失；非标准可聚焦元素无法被 Tab 循环捕获。
- **建议**：关闭时无条件 `previouslyFocused?.focus()`；FOCUSABLE 追加 role 选择器；可见性判断改用 `getClientRects().length > 0`。

### P2

#### [P2] `Segmented` 控件缺少 `aria-pressed`
- **位置**：`ui.tsx:181-194`
- **建议**：加 `aria-pressed={value === o.id}`。

#### [P2] `Tabs`（ui.tsx 版）缺少方向键导航与 `aria-controls`
- **位置**：`ui.tsx:248-275`
- **建议**：补键盘方向键切换 + `tabIndex` 管理 + `aria-controls`。

#### [P2] 设置一级/二级 Tab 按钮缺少 `aria-current`
- **位置**：`SettingsModal.tsx:398-406, 419-429`
- **建议**：加 `aria-current="page"`。

#### [P2] 全站字体大小用固定 px，未用 rem/em
- **位置**：extra.css、style.css、codex-*.css 中 `font-size: 10.5px~13.5px` 等数百处
- **影响**：用户用浏览器"文本缩放"时布局不会随字号自适应。
- **建议**：长期方向改 rem；短期至少把最小字号（10.5–11px）上调到 12px。

#### [P2] 触摸目标在桌面端 < 44px
- **位置**：`extra.css:4622-4630` 只在 `@media (max-width:760px)` 下把图标按钮拉到 44px
- **建议**：把 44px 规则提到 `@media (hover: none)`。

#### [P2] `CardTitle` 用 `<div>` 而非标题元素
- **位置**：`ui/card.tsx:32-41`
- **建议**：改 `<h3>` 或传入 `headingLevel`。

#### [P2] 图标按钮的 `aria-label` 依赖 `title`，纯图标按钮无文字时 title 缺失
- **位置**：`Sidebar.tsx:304-308`、`ChatArea.tsx:350-352`、`ErrorBar.tsx:107`
- **建议**：统一走 `Button` 组件，或显式 `aria-label`。

#### [P2] 图片 alt 已覆盖，但点击放大的图片缺少键盘操作
- **位置**：`MessageBubble.tsx:174`、`MarkdownHeavy.tsx:211`、`UserContent.tsx:23`
- **说明**：alt 属性都有。但 `<img onClick>` 无法键盘触发（已在 P0 列出）。

#### [P2] `index.html` 基础元信息
- **说明**：`lang="zh-CN"` ✓、`<meta name="viewport">` ✓。未发现明显问题。

---

## 维度 5：性能与构建（12 个：P0×0，P1×3，P2×9）

### P1

#### [P1] SettingsModal 关闭后当前 Pane 仍挂载，后台轮询与 WS 订阅不释放
- **位置**：`src/components/SettingsModal.tsx:308-449`
- **问题**：SettingsModal 的 `open` 状态只控制 CSS class，modal-body 内的 `renderContent(tab, sub)` 无论 `open` 真假都执行。用户打开过 RuntimeLogsPane/AutomationPane/WorkersPane/LocalLlmPane 后关闭设置，这些 Pane 不会卸载：RuntimeLogsPane `setInterval(loadHealth, 10000)` 持续轮询、`ws.on("logs", ...)` 持续接收日志并 setState；其他 Pane 也各有 1.5s–15s 轮询。
- **影响**：关闭设置弹窗后，后台每 1-15 秒仍发 HTTP 请求、收 WS 日志并触发 React 重渲染；RuntimeLogsPane 的 `setLogs` 每帧 setState，造成 CPU 与内存持续消耗。
- **建议**：在 modal-body 外层加 `{open && renderContent(tab, sub)}` 条件渲染。

#### [P1] Sidebar / SessionItem 缺少 memo，流式输出时整条会话列表全量重渲染
- **位置**：`Sidebar.tsx:54`、`sidebar/SessionItem.tsx:37`
- **问题**：Sidebar 订阅整个 sessions 对象。流式输出期间 `patchLast` 每帧创建新 sessions 引用，Sidebar 每帧重渲染。SessionItem 无 `memo`，且 Sidebar 传给它的回调全部是新建内联闭包，即使加了 memo 也会因 props 变化而失效。
- **影响**：流式输出期间，侧边栏所有可见 SessionItem（约 10-20 个）全部重渲染，每个内部还有 `statusOf` 遍历、`sessionCost` 计算，与聊天区流式渲染争抢主线程。
- **建议**：① SessionItem 包 `memo`；② Sidebar 中用 `useCallback` 固化回调；③ Sidebar 订阅改为按 id 订阅单条 session。

#### [P1] ChatArea 订阅全部 traceEvents，流式期间每个 trace 事件都触发整棵组件树重渲染
- **位置**：`ChatArea.tsx:292` `const traceEvents = useTrace((s) => s.events);`
- **问题**：ChatArea 直接订阅 trace store 的 events 数组。Agent 执行期间 trace 事件高频推送，每次都让 ChatArea 重渲染。虽然 `cost` 用了 `useDeferredValue`，MessageBubble 也有 memo，但 ChatArea 本身的 render 函数仍每次执行：重新计算 virtualizer、重新 map 所有可见 MessageBubble、重新构造 `matches.includes(realIndex)`（O(n*m)）。
- **影响**：Agent 多工具调用期间，聊天区主线程被反复重渲染占用；低端机上流式输出掉帧。
- **建议**：① 用 `useDeferredValue(traceEvents)` 包裹整个订阅；② `matches.includes` 改为 `useMemo` 的 Set 查询；③ 将 trace 订阅下沉到 ExecutionTimeline。

### P2

#### [P2] MessageList.tsx 是死代码，从未被任何文件 import
- **位置**：`src/components/MessageList.tsx`
- **问题**：全仓 grep `MessageList` 仅命中自身定义。ChatArea 自己内联实现了虚拟滚动列表。
- **建议**：删除该文件。

#### [P2] 三张流程图库同时存在，重复打包
- **位置**：`package.json:14-16,30` — `@comfyorg/litegraph`、`@logicflow/core+extension`、`reactflow`
- **问题**：三个独立的图形/流程渲染库并存，都在 `program/` 下经 `ProgramStudio` lazy 加载。ProgramStudio chunk 会把三张图引擎一起拉下来。
- **影响**：ProgramStudio chunk 体积可能 1MB+。
- **建议**：统一到一张图引擎（建议保留 reactflow）；其余改为各自独立 lazy chunk。

#### [P2] MemoryGraph 静态 import mermaid，未走按需加载
- **位置**：`settings/MemoryGraph.tsx:2`
- **问题**：MarkdownHeavy 已经做了 mermaid 动态 import，但 MemoryGraph 用了静态 import。mermaid gzip 后约 300-500KB。
- **建议**：参照 MarkdownHeavy 的模式改为动态 import。

#### [P2] extra.css 185KB 手写 CSS 存在重复选择器，无 PurgeCSS
- **位置**：`src/styles/extra.css`（4638 行）
- **问题**：1673 个选择器，其中 98 处重复。Tailwind v4 只 purge Tailwind 工具类，不 purge extra.css 里的手写规则。
- **建议**：用 purgecss 做死规则清除；合并重复选择器；高频色值/间距收敛到 CSS variables。

#### [P2] 部分 `<img>` 缺少 loading="lazy"
- **位置**：`message/UserContent.tsx:23`、`ArtifactsPanel.tsx:178`
- **建议**：这两处加 `loading="lazy"`。

#### [P2] vite manualChunks 拆分粒度不足，chunkSizeWarningLimit 调到 900 掩盖了大包
- **位置**：`vite.config.ts:64,68-73`
- **问题**：manualChunks 只拆了 4 个。`chunkSizeWarningLimit: 900` 把警告阈值提到 900KB，掩盖了主 bundle 过大的问题。
- **建议**：跑一次 `vite build` 看实际 chunk 报告；把 `chunkSizeWarningLimit` 降回 500。

#### [P2] index.html 首屏优化不足
- **位置**：`index.html:17-19,35`
- **问题**：Google Font（ZCOOL KuaiLe）从 `fonts.loli.net` 加载，是渲染阻塞的 `<link rel="stylesheet">`。
- **建议**：字体加 `media="print" onload="this.media='all'"` 异步加载。

#### [P2] console.ts 39KB 单文件职责过多
- **位置**：`src/store/console.ts`（908 行）
- **问题**：混合了会话 CRUD、发送流程、附件上传、syncThread 重试队列、tombstone 管理、localStorage persist、多标签水合合并。
- **建议**：拆为 `session.ts`、`sendTurn.ts`、`sync.ts`、`upload.ts`。

#### [P2] api.ts 33KB 单文件，可按域拆分
- **位置**：`src/lib/api.ts`（834 行，60+ 导出函数）
- **问题**：覆盖 20+ 个域。所有设置 Pane 都静态 import 这个文件，导致 api.ts 整体被打进每个 lazy chunk。
- **建议**：按域拆为 `lib/api/skills.ts`、`lib/api/rag.ts`、`lib/api/settings.ts` 等。

---

## 维度 6：API 层与数据管理（19 个：P0×0，P1×7，P2×12）

### P1

#### [P1] 统一请求封装无超时、无 signal 透传、无鉴权头
- **位置**：`api.ts:107-166`
- **问题**：三个核心封装函数 `fetch(url, ...)` 均不接受 `AbortSignal`，也未设置任何超时。全项目无任何 `Authorization` / `Bearer` 注入，而后端已存在 `/api/security/api-keys` 鉴权端点。
- **影响**：弱网/后端 hang 死时面板 loading 永久旋转；API 密钥体系形同虚设。
- **建议**：增加可选 `signal` 参数并叠加 `AbortSignal.timeout(...)`；统一注入 auth 头。

#### [P1] 约 15 处业务调用绕过统一封装直接裸 `fetch`
- **位置**：api.ts 内部 10 处 + console.ts 内部 6 处（详见维度3 P0 与各报告）
- **问题**：这些函数各自重复手写 `{ok, data}` 解包逻辑，错误处理不一致——有的空 catch 静默吞掉，有的不判 `r.ok` 直接 `r.json()`。
- **影响**：同一类错误在不同面板表现不一致；修改统一错误文案时需逐处改。
- **建议**：把手写 fetch 合并走 `postJson`/`getJson`；console.ts 的会话 CRUD 收敛到 api.ts。

#### [P1] API 响应全部 `as T` 断言，零运行时校验
- **位置**：`api.ts:116/121/123/140/144/146/159/163/165`、`sse.ts:79`、`collabV2Api.ts:119/123`
- **问题**：典型写法 `d = (await r.json()) as ApiResponse<T>`，随后 `return d.data as T`。TypeScript 编译期通过，但运行时若后端字段缺失/类型错，不会在边界处报错。
- **影响**：后端协议变更时前端不报错，表现为 UI 字段空白/NaN，排查困难。
- **建议**：在边界引入轻量 zod 类型守卫，至少对列表响应做 `Array.isArray` 与关键字段存在性检查。

#### [P1] 删除/反馈操作先改 UI 后发请求，失败不回滚
- **位置**：`console.ts:514 delSession`、`console.ts:547 batchDel`、`console.ts:752 setFeedback`
- **问题**：`delSession` 先 `delete sessions[id]`，再 `fetch DELETE`，`.catch(() => {})` 静默吞错。`setFeedback` 先改 UI 再发请求，失败后 UI 显示已赞但服务端无记录。
- **影响**：网络抖动时用户以为会话/点赞已提交，实际丢失，无任何提示。
- **建议**：失败时 toast 提示并回滚本地 state；或在乐观更新前先记快照，catch 中恢复。

#### [P1] CollabV2WsClient.disconnect() 后仍会自动重连
- **位置**：`collabV2Api.ts:215-217, 224-232, 276-280`
- **问题**：`disconnect()` 调用 `this.ws?.close()` 后没有 `manuallyClosed` 标志，`onclose` 无条件触发 `tryReconnect()`。对比全局 `ws.ts` 有 `manuallyClosed` 字段防护，CollabV2 漏了这一层。
- **影响**：用户关闭协作面板后，后台仍持续重连 WS 并消耗资源。
- **建议**：增加 `private closed = false`，disconnect 时置 true，`tryReconnect` 开头检查。

#### [P1] WS 消息无请求-响应关联、无消息 ID 去重、心跳无 pong 检测
- **位置**：`ws.ts:50-61, 158-163`、`collabV2Api.ts:206-213`
- **问题**：① `ws.send({type:"ping"})` 发出后无任何 `pong` 匹配机制；30s 心跳若服务端半挂，`onclose` 不会触发。② 无消息 ID 去重：服务端重连后重发历史推送，前端会重复处理。
- **影响**：重复日志条目、重复 hitl 卡片；半挂连接无感知。
- **建议**：ping 后启动 10s 无 pong 计时器主动 close；服务端推送带 `event_id` 时前端维护去重窗口。

#### [P1] 开发期 WS 代理未配置
- **位置**：`vite.config.ts:10-14`
- **问题**：`PROXY_PATHS` 不含 `/ws`，且 proxy 项 `ws: false`。`ws.ts:26` 在 dev 下会连 `ws://localhost:5173/ws`，Vite dev server 不转发。
- **影响**：`npm run dev` 模式下实时推送（日志/hitl/会话同步）全不可用。
- **建议**：把 `/ws` 加入 `PROXY_PATHS` 并把对应 proxy 项的 `ws` 改为 `true`。

### P2

#### [P2] `collabV2Api.ts` 有独立的第二套 request 封装
- **位置**：`collabV2Api.ts:112-124`
- **问题**：自己的 `request<T>()` 函数，无超时、无缓存、无重试，与 `api.ts` 风格重复。
- **建议**：复用 api.ts 的封装。

#### [P2] 审查范围内 `any` 落点
- **位置**：`sse.ts:79`、`api.ts:625`、`ws.ts:7,148`、`collabV2Api.ts` 多处、`console.ts:41`
- **问题**：WS 消息事件总线完全无类型约束，下游 `data.xxx` 拼写错误编译期不捕获。
- **建议**：把 `WsEventHandler` 收窄为 `Record<string, unknown>` 联合。

#### [P2] 缓存覆盖不全，设置/模型/会话列表每次切换仍重拉
- **位置**：`api.ts:229 fetchModels`、`api.ts:277 fetchSettings`、`console.ts:816 hydrate`
- **问题**：`memoGet` 仅覆盖 3 个不变资源。`fetchModels`、`fetchSettings` 等均走 `safeGet`（无缓存），每次打开设置面板都重新请求。
- **建议**：对 `fetchSettings`、`fetchModels` 加短 TTL memoGet。

#### [P2] `deleteMessage` 已有 undo 但无服务端回滚
- **位置**：`console.ts:580-612`
- **问题**：删除后 `_syncAndBroadcast` 把"已删"状态推给服务端；若服务端实际未持久化，undo 恢复后再次 sync 会再删一次。
- **建议**：删除操作走 tombstones 机制，undo 时清 tombstone。

#### [P2] 分页 API 已存在但前端无"加载更多/去重/无更多"闭环
- **位置**：`api.ts:737 fetchReplays`、`collabV2Api.ts:162 getMessages`
- **问题**：会话列表全量加载到内存；collab store 无 `hasMore` 状态。
- **建议**：在 console store 增加 `sessionsCursor` 与 `loadMoreSessions()`。

#### [P2] SSE 多行 `data:` 不拼接、不处理 `event:` 自定义事件
- **位置**：`sse.ts:155-165`
- **问题**：每行独立 `JSON.parse`，多行 data 会各自解析失败被跳过。`event: xxx` 自定义事件类型行被直接忽略。
- **建议**：按 SSE 规范累积 `data:` 数组，dispatch 时 join("\n")。

#### [P2] 未处理 `data: [DONE]` 与 `:` 注释心跳行
- **位置**：`sse.ts:155-194`
- **问题**：OpenAI 风格的 `data: [DONE]` 结束标记未识别。
- **建议**：识别 `data: [DONE]` 提前 break。

#### [P2] `ChatMessage` 几乎全字段 optional，失去类型保护
- **位置**：`types.ts:52-91`
- **问题**：约 20 个字段全部 optional。`toWireMessages` 被迫 `m.content ?? ""` 兜底。
- **建议**：把"前端必然有"的字段改为必填；按用途拆分为 `UserMessage` / `AssistantMessage` 交叉类型。

#### [P2] 多处冗余/混乱类型
- **位置**：`types.ts:548`（`string | unknown`）、5 处 `[k: string]: unknown` 索引签名、`ChatJsonResponse` 与 `SseEvent done` 字段重复
- **建议**：抽公共字段集合并复用；清理 `string | unknown`。

#### [P2] 错误解包逻辑在 6 处复制粘贴
- **位置**：`api.ts:114-123`、`138-146`、`157-165`、`445-448`、`470-473`、`483-485`
- **建议**：抽一个 `unwrap<T>(json: unknown): T` 工具函数。

#### [P2] 时长格式化重复实现
- **位置**：`format.ts:2 fmtMs`、`usage.ts:177 fmtDuration`
- **建议**：合并到 `format.ts`，删除 usage.ts 中的副本。

#### [P2] 无环境变量支持多环境部署
- **位置**：全 src 仅 `main.tsx:9` 使用 `import.meta.env.PROD`
- **问题**：无 `.env` 文件，无法通过环境变量切换后端地址。
- **建议**：增加 `VITE_API_BASE` 并在 api.ts 封装中读取。

---

## 汇总表

### 按维度统计

| 维度 | P0 | P1 | P2 | 合计 |
|------|----|----|----|------|
| 1. UI/UX 与视觉一致性 | 0 | 9 | 9 | 18 |
| 2. 交互与状态管理 | 0 | 4 | 12 | 16 |
| 3. 错误处理与加载状态 | 1 | 6 | 7 | 14 |
| 4. 可访问性与响应式 | 3 | 7 | 9 | 19 |
| 5. 性能与构建 | 0 | 3 | 9 | 12 |
| 6. API 层与数据管理 | 0 | 7 | 12 | 19 |
| **合计** | **4** | **36** | **58** | **98** |

### 按优先级排序的 Top 修复建议

**第一梯队（P0，立即修）**：
1. 插件管理三函数加错误处理（`api.ts:650-677`）
2. 会话列表项改 `<button>` 或补 role/tabindex/键盘事件（`SessionItem.tsx:83-88`）
3. 暗色主题操作按钮补 `:focus-within` 显示（`codex-variables.css:142-156`）
4. 模型选择器/目录选择器/附件取消/图片放大改 `<button>`（多处）

**第二梯队（P1，本周修）**：
- **核心体验**：useThrottledValue 节流失效修复（流式打字机效果）、SettingsModal 关闭后条件渲染（后台轮询泄漏）、SSE 中断加重试按钮、REST 请求加超时
- **视觉统一**：删除 `ui/` 死代码目录、codex-buttons.css 暗色隔离、合并滚动条/弹窗壳
- **可访问性**：全站加 aria-live、弹窗统一 focus trap + Esc、输入框补 aria-label、提对比度
- **数据安全**：editAndResend busy 检查、乐观更新回滚、CollabV2 disconnect 防重连
- **开发体验**：dev 期 WS 代理配置

**第三梯队（P2，渐进优化）**：
- 代码质量：api.ts/console.ts 拆分、extra.css purge、死代码清理
- 性能：Sidebar memo + useCallback、ChatArea trace 订阅下沉、mermaid 按需加载
- 类型安全：ChatMessage 字段收窄、引入运行时类型守卫
- 细节：草稿 flush、删除会话 undo、数值校验、z-index token

---

## 项目亮点（未发现问题的维度）

以下方面经实际代码验证实现良好：
- **SSE 心跳超时**：90s 无数据主动 cancel，区分超时与用户 abort
- **断连恢复**：WS 指数退避重连（1s→30s），onReconnected 触发 hydrate
- **流式渲染节流**：doTurn 用 requestAnimationFrame 合并 token
- **localStorage 防抖写盘**：300ms 防抖 + beforeunload/pagehide flush
- **虚拟滚动**：@tanstack/react-virtual 正确接入 ChatArea
- **代码分割**：SettingsModal/TracePanel/ArtifactsView/CanvasView/ProgramStudio 全部 lazy，SettingsModal 内 20+ Pane 全部 lazy
- **mermaid/katex 按需加载**：MarkdownHeavy 动态 import + 防卸载后 setState
- **全局错误收集**：ErrorBar 监听 window.onerror + unhandledrejection，可展开详情、复制、重试
- **ErrorBoundary 降级 UI**：有图标、重试按钮、刷新按钮、错误详情展开
- **会话同步**：tombstone + pending 重试队列 + 多标签水合合并
- **图片 alt**：全部 `<img>` 均有 alt 属性
- **减少动画**：三处 `@media (prefers-reduced-motion)`，含全局 `*` 兜底
- **移动端**：visualViewport 键盘避让、760px 下输入框 16px 防缩放、44px 触摸目标
