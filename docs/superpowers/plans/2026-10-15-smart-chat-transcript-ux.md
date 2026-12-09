# 智能问答逐消息时间戳与终态进度清理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 持久化并显示每条智能问答消息的上海时间，并在任何终态/断流后清除残留的临时“正在准备分析步骤…”提示。

**Architecture:** 在 `ChatMessage` 增加可选、带时区的 `created_at`；ChatStore 在服务端为新用户/助手消息生成时间并保持旧消息缺字段兼容，API 对实时流和历史会话返回同一时间。前端以 `<time>` 安全渲染消息时间。将 SSE transient stage 的清理集中到终态路径，共享清理逻辑保留已完成执行步骤，但移除正在进行中的 stage。

**Tech Stack:** Python 3.12、JSON 持久化、FastAPI/SSE、原生 JavaScript、HTML/CSS、pytest、项目 browser-goblin。

**Spec:** `docs/superpowers/specs/2026-10-15-smart-chat-transcript-ux.md`

## Global Constraints

- 新时间戳由服务端生成，使用含 `Asia/Shanghai` offset 的 ISO 8601；不可由浏览器自行生成最终持久化时间。
- 旧消息无逐条时间时保持未知；不得从 session `created_at`/`updated_at` 推断。
- 新增可选字段必须兼容已有会话 JSON、历史 AnswerRun 和补充澄清路径。
- 终态清理不得删除已完成的来源/工具证据展示，也不得清理其它会话的 DOM。
- 时间必须安全渲染并在移动端不产生横向溢出。

---

## 文件结构与职责

- `webapp/chat_models.py`：`ChatMessage.created_at` 校验、可选序列化和旧消息兼容。
- `webapp/chat_time.py`：若现有模块没有可复用的服务器时间格式，集中提供 `now_shanghai_iso()` 与安全展示格式化。
- `webapp/chat_store.py`：追加普通问答和澄清消息时为新消息赋时间；历史迁移不造时间。
- `webapp/server.py`：在 `session` / `scope_resolved` / `done` 等已有 SSE 事件中传递真实消息时间，不能对每条事件生成不同的时间。
- `webapp/static/app.js`：当前 user 消息和流式 assistant run 从服务端时间渲染；集中清理临时 stage 的终态流程。
- `webapp/static/chat_rendering.js`：session 历史加载时渲染消息时间；保证无时间旧消息正常显示。
- `webapp/static/style.css`：只在现有消息辅助文字样式需要时调整时间戳样式与窄屏布局。
- `tests/unit/test_chat_models.py`、`test_chat_store.py`、`test_chat_time.py`、`test_chat_rendering_js.py`：契约、持久化、格式和 DOM 单测。
- `tests/unit/test_server_api.py`、`tests/browser/test_chat_trust_flow.py` 或 `test_chat_reliability_p2.py`：真实 SSE 终态/时间与浏览器回归。

## Task 1: 给消息契约增加兼容的逐条时间

**Files:**
- Modify: `webapp/chat_models.py`
- Modify: `tests/unit/test_chat_models.py`

**Interfaces:**
- `ChatMessage(role, content, run=None, created_at=None)`；`created_at` 是可选 ISO 8601 字符串，存在时必须为合法 aware datetime。
- `to_dict()` 对时间为空的旧消息不添加 `created_at`；时间存在时完整序列化 offset。
- `from_dict()` 允许旧消息缺字段；不从其它字段派生时间。

- [ ] **Step 1: 写契约测试**
  - 对 user/assistant 消息传入 aware ISO 时间，断言 round-trip 后 offset 和精度一致。
  - 测试字段缺失旧 JSON、显式 null、naive 时间、非法日期、非字符串；旧消息 round-trip 不添加伪时间，非法非空时间拒绝。
  - 保留既有 assistant `AnswerRun` 内容一致性及 user 不可包含 run 的约束。
- [ ] **Step 2: 验证测试先失败**
  - Run: `python3 -m pytest tests/unit/test_chat_models.py -q -k 'message_timestamp or legacy_message_without_timestamp'`
  - Expected: 新增的时间测试失败，因 `ChatMessage` 尚无时间字段。
- [ ] **Step 3: 实现可选 aware 时间字段**
  - 使用 `datetime.fromisoformat()` 校验值并要求 `tzinfo`/UTC offset 存在；仅当字段为非空字符串时校验。
  - 旧消息不补值，序列化不因 None 改变已有 JSON shape。
- [ ] **Step 4: 跑消息模型回归**
  - Run: `python3 -m pytest tests/unit/test_chat_models.py -q`
  - Expected: 新增与既有模型测试全部通过。
- [ ] **Step 5: Commit**
  - Commit: `feat: add optional timestamps to chat messages`

## Task 2: 在 ChatStore 与 SSE 中生成并复用服务器时间

**Files:**
- Modify: `webapp/chat_time.py`
- Modify: `webapp/chat_store.py`
- Modify: `webapp/server.py`
- Modify: `tests/unit/test_chat_store.py`
- Modify: `tests/unit/test_server_api.py`

**Interfaces:**
- `now_shanghai_iso() -> str` 返回带 `+08:00` offset、秒精度的 ISO 时间。
- `ChatStore.append_turn(..., user_created_at=None, assistant_created_at=None)` 给新消息持久化时间；缺省时通过时钟函数生成。
- `ChatStore.append_clarification(...)` 对新增用户消息和助手澄清消息同样保存时间。
- SSE 事件引用 ChatStore 实际保存的消息时间，而不是单独另造一个近似值。

- [ ] **Step 1: 增加 store 测试**
  - 注入固定时钟，断言 `append_turn` 中 user 与 assistant 时间是上海 aware 时间并在重新加载后不变。
  - 对 `append_clarification` 断言新增两条消息各有时间。
  - 读取缺 `created_at` 的历史 v2 JSON 后，断言时间字段仍缺失；重存不会使用 session `updated_at` 补齐。
- [ ] **Step 2: 验证测试先失败**
  - Run: `python3 -m pytest tests/unit/test_chat_store.py -q -k 'timestamp or legacy_messages'`
  - Expected: 新增 timestamp 断言失败。
- [ ] **Step 3: 实现时间生成与持久化**
  - 复用现有上海时区 helper；所有 append paths 创建 `ChatMessage` 时设置 created_at；historical normalization 保持 None。
  - 找到 server 生成/持久化 user 和 assistant 的路径，将存储后的两个时间戳放入真实 SSE payload；done 不得另生成一个时间覆盖存储值。
- [ ] **Step 4: 运行存储与 API 聚焦回归**
  - Run: `python3 -m pytest tests/unit/test_chat_models.py tests/unit/test_chat_store.py tests/unit/test_chat_time.py tests/unit/test_server_api.py -q`
  - Expected: 消息持久化、历史兼容及当前 SSE 测试通过。
- [ ] **Step 5: Commit**
  - Commit: `feat: persist server timestamps for chat turns`

## Task 3: 实时和历史消息安全显示时间

**Files:**
- Modify: `webapp/static/app.js`
- Modify: `webapp/static/chat_rendering.js`
- Modify: `webapp/static/style.css`
- Modify: `tests/unit/test_chat_rendering_js.py`
- Modify: `tests/browser/test_chat_trust_flow.py`

**Interfaces:**
- `appendChatMsg(sel, role, content, createdAt = null)` 与 `appendAssistantRun(sel, message)` 支持可选时间戳。
- 单一格式化 helper 把带 offset ISO 值显示为 `YYYY-MM-DD HH:mm` Asia/Shanghai；旧值空/非法时不渲染日期。
- 时间 DOM 用 `<time datetime="原始 ISO">` + `textContent`/安全 DOM API；不拼接未经转义的原始时间。

- [ ] **Step 1: 增加 DOM 渲染单测**
  - 有效 offset 时间渲染 `<time>`，旧消息不渲染虚构时间，非法时间不抛错。
  - 日期格式在 `TZ=UTC` 的浏览器/Node 测试环境仍按 Asia/Shanghai 输出正确值。
  - 测试内容字符串中的标签仍被转义，时间不能插入 HTML。
- [ ] **Step 2: 验证渲染测试先失败**
  - Run: `python3 -m pytest tests/unit/test_chat_rendering_js.py -q -k 'timestamp or message_time'`
  - Expected: 新增行为失败。
- [ ] **Step 3: 实现可选时间渲染并连接 API 数据**
  - 历史消息 renderer 将 `created_at` 透传给 user/assistant renderer；当前输入 user message 在服务端返回 canonical timestamp 后补充/校正时间，assistant run 使用存储的完成时间。
  - 使用 CSS 次要文字 token；移动窄屏允许换行但不横向撑宽。
- [ ] **Step 4: 跑 JavaScript 与浏览器回归**
  - Run: `python3 -m pytest tests/unit/test_chat_rendering_js.py -q`
  - Run: `python3 -m pytest tests/browser/test_chat_trust_flow.py -q`
  - Expected: 历史和实时消息时间显示一致、旧消息正常、回答/来源布局不回归。
- [ ] **Step 5: Commit**
  - Commit: `feat: display persisted chat message timestamps`

## Task 4: 所有终态统一清除临时 stage

**Files:**
- Modify: `webapp/static/app.js`
- Modify: `tests/unit/test_chat_rendering_js.py`
- Modify: `tests/browser/test_chat_trust_flow.py`

**Interfaces:**
- `clearTransientChatStatus({toolStepsEl, stageEl, thinkingEl})` 或等效单一 helper 清掉所有 `.chat-tool-step.stage` 和 thinking bubble；如果执行步骤容器为空则移除容器。
- 已完成/失败的非 `.stage` 工具步骤保留；会话切换保护仍使用已有 stream identity/key。

- [ ] **Step 1: 写终态清理测试**
  - 对 `done`、`stopped`、`error`、EOF/断流场景注入 `reasoning_stage` 及执行步骤，断言临时 stage 消失、已完成结果保留、空容器删除。
  - 切换会话后再投递旧 stream 终态，断言新会话节点不受影响。
- [ ] **Step 2: 验证测试先失败**
  - Run: `python3 -m pytest tests/unit/test_chat_rendering_js.py -q -k 'terminal_stage or transient_status'`
  - Expected: 至少 `done` 场景复现当前 stage 残留。
- [ ] **Step 3: 将清理接入共享终态路径**
  - 所有正常完成、停止、错误、流读取异常及未收到终态的 EOF/断连路径调用同一个 helper；不删除 `executionRow` 等已完成证据节点。
- [ ] **Step 4: 浏览器真实流回归**
  - Run: `python3 -m pytest tests/browser/test_chat_trust_flow.py -q`
  - Expected: done/stopped/error 流结束后没有“正在准备分析步骤…”，已有工具结果仍可见。
- [ ] **Step 5: Commit**
  - Commit: `fix: clear transient chat progress after stream termination`

## Task 5: UI 复核与最终验收

**Files:**
- Modify: `docs/FEATURE-CATALOG.md`（仅当此阶段独立合入并改变用户功能入口时）
- Modify: `docs/superpowers/DESIGN-REGISTRY.md`

- [ ] **Step 1: 跑时间/渲染聚焦单测**
  - Run: `python3 -m pytest tests/unit/test_chat_models.py tests/unit/test_chat_store.py tests/unit/test_chat_time.py tests/unit/test_chat_rendering_js.py tests/unit/test_server_api.py -q`
  - Expected: 本阶段相关测试全通过。
- [ ] **Step 2: 跑浏览器流程**
  - Run: `python3 -m pytest tests/browser/test_chat_trust_flow.py -q`
  - Expected: 时间戳、正常回答、临时状态终态均通过。
- [ ] **Step 3: Browser QA 与窄屏验收**
  - Run 项目本地 Web 服务后对实际聊天 URL 执行 `browser_qa`，视口 desktop/tablet/mobile；检查页面错误、控制台、失败网络请求和移动端横向溢出。
  - Expected: 新消息有上海时间；旧消息不伪造；终态无临时进度；原有来源/答案可读。
- [ ] **Step 4: 静态检查**
  - Run: `node --check webapp/static/app.js && node --check webapp/static/chat_rendering.js && git diff --check`
  - Expected: 命令通过。
- [ ] **Step 5: Commit**
  - Commit: `test: verify chat timestamps and terminal progress lifecycle`
