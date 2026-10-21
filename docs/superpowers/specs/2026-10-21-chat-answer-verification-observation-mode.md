# 智能问答数值回答核验观察模式

## 目标与范围

暂时停止智能问答最终自然语言中的“无可核验数值”拦截与降级替换，使已取得授权证据但没有可映射 Fact 的回答候选不再被整段替换；核验报告仍保留原始 blocked 结果用于诊断。仅影响智能问答，不影响自动财务报告生成。

## 行为契约

- 默认 `CHAT_ANSWER_VERIFICATION_ENFORCEMENT=0`：当本轮存在授权 Facts、EvidenceArtifact，或成功且未降级的 RAG 命中报告 ID（仅在非 whole_corpus Scope 有显式报告 allow-list、所有 ID 均在列表内且本轮允许 local_pdf 时），并且阻断问题仅为 `unsupported_numeric_claim` 时，显示模型候选回答，运行状态降为 `partial`，原始 VerificationReport 仍记录 `blocked`。没有 citations/Facts 的 scoped RAG hits 仍表示模型上下文中确有本轮获准文档证据；报告 ID 缺失、越界、混合越界 ID 或检索降级不算授权证据；whole_corpus 没有可验证的显式报告 allow-list，因此仅靠 report IDs 不足以放行。检索降级标志在单轮事件流中单调保持：一旦为 true，后续缺少/false 字段不得清除。
- 设置 `CHAT_ANSWER_VERIFICATION_ENFORCEMENT=1` 可恢复原有数值拦截与降级替换。
- 没有本轮授权证据、范围违规、PDF 证据无效、未分类/未知阻断问题仍 fail-closed。无效配置值按开启拦截处理。
- 结构化研究主张的证据引用/Scope/计算 lineage 校验、行情 `quote/trend/recap` 的结构化草稿与来源绑定校验、ToolPolicy、冻结 Scope、来源授权和调用预算不变；行情链路继续强制执行全部答案核验。
- 不关闭 ClaimVerifier 诊断，不改变持久化字段或 SSE 安全投影；不将候选答案标记为已验证。

## 风险与非目标

观察模式可能把未被事实级验证的数字显示给用户；`partial` 与 `verification_report=blocked` 是风险提示，不代表数字真实。此改动不提升答案分析深度，不修复“仅罗列数据”，不启用新来源或额外调用，也不覆盖通用金融报告生成器。

## 验收

- 回归覆盖默认观察、显式恢复拦截、无授权证据仍阻断、范围违规仍阻断。
- 标准问答和 ResearchAgent 不再仅因 unsupported_numeric_claim 替换候选；结构化研究和市场主张检查继续 fail-closed。
- 聚焦相关单测/API 回归、Python 编译和 `git diff --check` 通过后方可集成。
