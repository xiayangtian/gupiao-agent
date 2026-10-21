# 实施计划：智能问答数值回答核验观察模式

## 范围与边界

按 [设计](../specs/2026-10-21-chat-answer-verification-observation-mode.md) 实施；不扩展到自动财务报告生成器。保留 Scope、ToolPolicy、授权来源、预算、结构化研究/行情主张校验和全部诊断报告。

## 步骤

1. 在 `chat_verifier` 增加可配置 enforcement 决策：仅将有授权证据时的 `unsupported_numeric_claim` 改为观察；授权证据包括 Facts、EvidenceArtifact，以及成功且未降级、report IDs 全部在非 whole_corpus Scope 的显式报告 allow-list 内的 local PDF RAG hits（即使没有 citations/Facts；whole_corpus 下仅 report IDs 不够，仍需 Facts/EvidenceArtifact）；retrieval_degraded 状态在同一事件流中单调保持，后续缺少/false 字段不能清除已发生的降级。未知 blocker、无证据、越界/混合越界 report IDs 和范围/证据完整性问题仍阻断，行情 quote/trend/recap 强制保留原拦截。默认关闭一般数值阻断，环境变量值无效时 fail-closed。
2. 在普通聊天终态与 ResearchAgent 后置回答处使用该决策：不替换观察模式候选，保留原始 VerificationReport；将纯数值核验阻断映射为 `partial` 终态。研究结构化 claim 校验保持独立且阻断。
3. 先写回归测试覆盖默认观察、开关恢复、无证据、范围违规、标准聊天与研究回答；运行受影响测试，修复直接回归。
4. 执行 verifier、研究、server API 聚焦测试，`compileall` 与 `git diff --check`；更新设计台账。集成前确认工作区用户数据未被触碰；不推送远端。

## 验收判据

仅满足设计列出的数值候选展示场景；`verification_report` 如实保留 blocked；无来源/授权越界仍不展示；研究与行情结构化范围校验仍有效；相关测试通过。
