# 网页 Agent → LangGraph 迁移实施计划

设计方案：[`设计文档`](superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md)

按阶段顺序实施；阶段 A 的兼容、持久化与安全门禁通过后，才能切换后续用户路径。

1. [阶段 A：基线与持久运行底座](superpowers/plans/2026-10-27-langgraph-agent-stage-a.md)
2. [阶段 B：通用问答、RAG 与受控工具](superpowers/plans/2026-10-27-langgraph-agent-stage-b.md)
3. [阶段 C：行情与金融领域约束](superpowers/plans/2026-10-27-langgraph-agent-stage-c.md)
4. [阶段 D：研究、补证与授权中断恢复](superpowers/plans/2026-10-27-langgraph-agent-stage-d.md)
5. [阶段 E：全量切换、清理与关闭](superpowers/plans/2026-10-27-langgraph-agent-stage-e.md)

状态以 `docs/superpowers/DESIGN-REGISTRY.md` 的五个阶段条目为准。每个阶段只有真实实现合入并完成适用验证后才能标记已实现。计划中的自动测试命令是验收范围，不代替实际执行结果。
