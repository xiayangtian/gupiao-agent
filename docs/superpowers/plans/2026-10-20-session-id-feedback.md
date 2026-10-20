# 会话 ID 复制与反馈引用实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 当前会话 ID 可一键复制，侧栏隐藏 ID，回答 UI 不再展示逐轮反馈编号。

**Architecture:** 复用当前会话身份渲染入口，在标题 ID 附近添加原生 button；通过既有 chat session renderer 删去侧栏 ID 与回答反馈 ID；复制状态通过 aria-live 文案反馈。run ID 保留在数据层和日志。

**Tech Stack:** 原生 JavaScript、HTML、CSS、pytest + agent-browser。

**Spec:** `docs/superpowers/specs/2026-10-20-session-id-feedback-design.md`

## Global Constraints

- 保持同一会话 ID 稳定；run ID 继续作为逐轮内部诊断身份。
- 不新增依赖，不改变后端持久化/API 契约。
- 保留可见焦点、键盘操作和语义化按钮；复制成功或失败通过 aria-live 状态反馈。
- 移动端不得产生横向溢出。

---

### Task 1: 标题复制与身份展示回归

**Files:**
- Modify: `tests/unit/test_chat_rendering_js.py`
- Modify: `tests/browser/test_chat_reliability_p2.py`
- Modify: `webapp/static/chat_rendering.js`
- Modify: `webapp/static/app.js`
- Modify: `webapp/static/style.css`

- [ ] 先写单测，断言当前标题含可命名复制按钮，回答区和历史列表无反馈编号/会话 ID。
- [ ] 运行 `python3 -m pytest tests/unit/test_chat_rendering_js.py -q`，确认新断言因实现缺失而失败。
- [ ] 实现标题复制按钮及剪贴板反馈，隐藏侧栏 ID 与每回答反馈编号，保留 run ID 数据契约。
- [ ] 重跑渲染单测，并增加浏览器回归覆盖复制、多会话切换、反馈编号不显示。
- [ ] 运行目标浏览器回归与 desktop/tablet/mobile QA。
- [ ] 更新聊天功能目录，记录合并 SHA 和验证证据。

### Task 2: 会话 ID 反馈引用契约

**Files:**
- Modify: `docs/README.md`（仅当用户使用方式变化需要同步时）
- Modify: `docs/FEATURE-CATALOG.md`

- [ ] 确认 UI 只把 session ID 作为用户可提交的反馈定位信息，内部 run ID 仍只用于诊断/日志。
- [ ] 验证完成、partial、failed 回答均不渲染逐轮反馈编号。
- [ ] 检查无意改变后端 run ID 与 session ID 格式、生命周期或 API 契约。
