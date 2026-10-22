# 实施计划：智能问答回答展示与 PDF 页内跳转

> 设计：`docs/superpowers/specs/2026-10-22-chat-answer-output-and-pdf-navigation.md`

## 实施约束

- 在独立 worktree/分支实施；不得清理或改动现存 `data/`、`reports/` 等用户数据。
- TDD：先增加失败测试，再实现，最后运行聚焦回归。
- 变更仅限智能问答与已有历史 PDF 阅读器的接线，不触及自动财报生成器。
- 保留 Scope、ToolPolicy、来源授权、预算和独立硬阻断；不添加新依赖。

## 步骤

1. **核验观察模式边界（TDD）**
   - 在 `tests/unit/test_chat_verifier.py` 增加无授权证据、纯 `unsupported_numeric_claim` 默认放行的回归；断言原核验报告仍 blocked、调用方可标 partial。
   - 保留 enforcement=1、无效配置、其他/混合 blocker、行情结构化核验和 Scope/来源完整性用例。
   - 调整 `webapp/chat_verifier.py`：观察模式默认不再用授权证据是否存在来决定是否执行普通自然语言数字阻断；显式 enforcement 与强制核验路径不变。

2. **回答展示与兜底文案（TDD）**
   - 更新 `tests/unit/test_chat_rendering_js.py`、相关 API/浏览器测试，覆盖依据区块移除、观察模式候选保留、旧答案兜底句隐藏、硬阻断短提示和空回答气泡行为。
   - 调整 `webapp/static/chat_rendering.js`、`webapp/static/app.js`：移除“本次分析依据”；不渲染指定通用兜底句；真正硬阻断时只显示短提示；保持 partial/重试状态。
   - 必要时调整 `webapp/chat_verifier.py` 的硬阻断降级文本，确保指定句不进入新答案正文；核验报告与状态仍可诊断。

3. **内嵌 PDF 页码导航（TDD）**
   - 在聊天 PDF 渲染测试中断言链接不打开新窗口；增加浏览器回归。
   - 复用 `openHistoryEvidencePdfPage(page)`、`selectHistoryItem` 及现有 History iframe：通过同源 PDF URL 提取文件名和页码，导航到 `#/history`，选择匹配历史报告并定位页码。
   - 无法匹配本地历史记录时提供明确不可用反馈，不退化为新窗口 PDF。

4. **验证与集成**
   - 运行相关 verifier、rendering、server API、研究与行情核验测试，以及相关浏览器回归。
   - 运行 `node --check`、`python3 -m compileall -q webapp`、`git diff --check`。
   - 对本地 Web 页面执行必要浏览器检查，确认页面错误、控制台、失败请求和窄屏溢出情况。
   - 通过后合入本地 `main`，更新功能目录和设计台账；按项目规则检查服务是否可安全重启并核对健康状态。远端不 push。

## 风险/兼容性

- 观察模式会让无证据支持的自然语言数字候选可见，按用户明确要求保留 partial 状态提醒；不因此放宽来源访问或结构化行情核验。
- 历史会话可能已持久化旧兜底句；前端兼容渲染需确保旧内容也不会再次显示。
- 历史页不存在匹配 PDF 时不允许打开未经匹配的窗口链接。
