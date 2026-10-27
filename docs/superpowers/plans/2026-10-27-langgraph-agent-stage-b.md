# LangGraph Agent 迁移阶段 B：通用问答、RAG 与受控工具

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将所有非行情/非研究专用网页 Agent 路径（常识、财报/RAG、general web、澄清与工具循环）迁到阶段 A runtime，停止在图外使用 RagQA 自建 Agent/tool loop。

**Architecture:** 复用阶段 A `AgentGraphState`、`AgentGraphRuntime`、持久 checkpointer、模型 provider 和 SSE projection。将 RAG retrieval、scope/filter、tool source runtime、答案生成及核验拆成图节点；受控工具用图内 tool dispatch，不能调用一个隐藏的第二套循环。

**Tech Stack:** LangGraph、langchain-openai、现有 RAG/Chat models/SourceRuntime/FactVerifier、FastAPI SSE。

**Spec:** `docs/superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md` §4–9、阶段 B。

## Global Constraints

- `Scope`、`IntentDecision`、`ToolPolicy`、时间窗与物理工具 budget 仍由服务端解析并冻结。
- 外部工具由一个受控 execution registry 提供；不授权工具不得被传入 model schema 或 ToolNode。
- 新图中生成节点无权直接发起未授权来源请求；图内 RAG/工具输出需映射为既有 EvidenceArtifact/Fact contracts。
- 保持 API、SSE、ChatStore、历史 AnswerRun 兼容；新图 feature 未完成的研究/行情路径继续走旧分支，不能重复运行两条链。
- 每条迁移路径使用 fake providers 做离线 ASGI/SSE 验证；无真实用户会话重放。

---

## 文件结构

- Create `webapp/agent_graph/nodes/intake.py`、`routing.py`、`retrieval.py`、`generation.py`、`verification.py`。
- Create `webapp/agent_graph/tools.py`：按已冻结 ToolPolicy 过滤并建工具表。
- Modify `webapp/agent_graph/state.py`、`builder.py`、`runtime.py`：加入普通/RAG图节点与入口。
- Modify `financial_report_fetcher/rag/qa.py`：暴露检索与上下文构造 primitives；旧 public API 暂时兼容，不再用于新图 Agent loop。
- Modify `webapp/server.py`：按服务端解析后的路径将 general/financial/RAG/user clarifications 转发新图；行情/研究仍走阶段旧路径。
- Create `tests/unit/test_agent_graph_rag.py`、`test_agent_graph_tools.py`、`test_agent_graph_routing.py`、`tests/browser/test_chat_langgraph_general.py`。
- Extend `tests/fixtures/chat_agent_contract_cases.json` 中阶段 B cases。

## Task 1：公开 RAG retrieval primitives，禁止双重 tool loop

- [ ] 红测 `tests/unit/test_agent_graph_rag.py`：检索节点仅调用一次 retrieval；问题/公司/报告过滤和优先文档进入结果；失败/无结果按当前 RAG contract 返回；生成节点收到 typed Evidence，不调用 RagQA answer_stream。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_rag.py -q`，确认 retrieval node contract 失败。
- [ ] 将 `RagQA` 的检索、context assembly、citation/evidence normalization 抽为可直接调用的接口（例如 `retrieve_context(...) -> RetrievedContext`）；`RagQA.answer_stream` legacy path 原有行为不变。
- [ ] 在 graph `retrieve` node 调用新接口并填入 state `retrieval_hits`、`retrieval_report_ids`、`retrieval_degraded`；禁止存储完整非授权库数据或将原文内容作为 system instruction。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_rag.py tests/unit/test_rag_context.py tests/unit/test_rag_qa.py tests/unit/test_chat_scope.py -q`。

## Task 2：实现服务端路由、澄清与普通问答图

**Interfaces:** router 消费已校验 `intent_decision`/`scope`；返回仅限 Literal path `clarification|direct_knowledge|local_rag|general_web|legacy_market|legacy_research`；未知/缺失为 `blocked`，不能模型自由选择 fallback 扩权。

- [ ] 红测：每条固定 contract case 选择唯一路径；显式股票和日期优先；scope 缺失时返回现有 awaiting input 事件；不允许 report scope 未授权跨到 whole corpus。
- [ ] 执行 `python3 -m pytest tests/unit/test_agent_graph_routing.py -q` 确认失败。
- [ ] 实现 `intake -> freeze_context -> route`；将旧 request resolution 与 follow-up/context helpers 作为确定性函数注入，graph state 只接收它们验证后的序列化结果。
- [ ] 实现 `direct_knowledge` 和 `clarification` terminal paths；答案先写候选，后通过统一 finalize 状态映射；缺信息时不得调来源。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_routing.py tests/unit/test_chat_request_resolution.py tests/unit/test_chat_followups.py tests/unit/test_chat_context_budget.py -q`。

## Task 3：迁移模型/工具循环至 LangGraph nodes

- [ ] 红测：无工具 query 返回模型最终答；tool call 先验证白名单/schema/budget，再执行一次并把安全结果返给下一模型节点；重复工具请求按 idempotency ledger 拒绝/复用；达到预算时输出 partial/blocked，而非再执行。
- [ ] `python3 -m pytest tests/unit/test_agent_graph_tools.py -q` 确认图尚无 tool dispatch。
- [ ] 用 LangGraph tool routing (`ToolNode` 或显式 typed tool node) 建立 `agent -> tools -> agent` 图；模型可见工具只由 `ToolPolicy.allowed_tools` 与当前 run 可用源的交集生成。
- [ ] 所有工具执行调用 `SourceRuntime`，物理请求由预算账本扣减；ToolNode 不能直接持有 unrestricted MCP/web/RAG clients；工具结果先经 adapter 归一化并设 payload cap。
- [ ] `RagQA` 的工具 loop保留仅旧调用兼容，新增图路径不调用它；使用 monkeypatch spy 验证。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_tools.py tests/unit/test_source_runtime.py tests/unit/test_source_adapters.py tests/unit/test_rag_policy_m2.py -q`。

## Task 4：生成、事实核验与 AnswerRun 投影

- [ ] 红测覆盖 citation IDs、Fact/Conflict、retrieval degraded、unsupported claim、invalid output、核验 partial/blocked；最终 AnswerRun 字段与旧 `ChatStore` writer 完全相容。
- [ ] 实现 `generate_candidate -> normalize_evidence -> verify_answer -> finalize` 节点；生成输出不能直接写 completed；所有 terminus status 从校验结果计算。
- [ ] 未检索场景不伪造 citation；RAG fallback 只陈述已验证范围及缺口；provider error 不把半截 token 当作 completed，沿用既有安全失败/partial规则。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_rag.py tests/unit/test_chat_facts.py tests/unit/test_chat_evidence.py tests/unit/test_chat_verifier.py tests/unit/test_chat_execution.py -q`。

## Task 5：FastAPI/SSE 按已迁移路径接入新图

- [ ] 红测在真实 ASGI `/api/chat/stream` fixture 驱动新图，断言 event type/order/terminal、session ID、历史 append 次数、无内部 state 泄漏；旧行情/研究路径仍只调用旧执行器一次。
- [ ] `chat_stream` 在任何 worker/外部调用前完成确定性 route selection；只有完成迁移的路径调 graph runtime，其余路径走单一既有 handler。
- [ ] graph `messages/custom/updates/interrupt` 只经 `project_graph_event` 投影；执行器断线时 detach consumer、worker继续持久化；cancel/reconnect 仍通过 `ChatRunRegistry`/现有恢复路径。
- [ ] 运行 `python3 -m pytest tests/unit/test_server_api.py tests/unit/test_chat_refresh_recovery.py tests/unit/test_chat_runs.py tests/unit/test_chat_agent_contract_baseline.py -q`。
- [ ] Browser fake app验证普通/RAG/澄清/预算失败展示、刷新历史打开和移动端无横向溢出；`python3 -m pytest tests/browser/test_chat_langgraph_general.py -q`。

## Task 6：阶段 B 门禁

- [ ] 测试 `test_agent_graph_*.py`、受影响 RAG/policy/scope/API/recovery 单测及浏览器 fixture。
- [ ] 汇总 baseline/new path：状态一致率、Scope/工具授权通过、物理调用数、证据 ID 一致性、断线后持久化一致；不得以模型措辞相似性替代安全契约。
- [ ] 检查生产普通/RAG/通用问答入口已由 LangGraph 运行，研究/行情路径仍有且仅有一个旧 handler；不宣布全体迁移完成。
- [ ] 更新功能目录与设计台账阶段 B 证据；commit `feat: migrate general chat agent to LangGraph`。
