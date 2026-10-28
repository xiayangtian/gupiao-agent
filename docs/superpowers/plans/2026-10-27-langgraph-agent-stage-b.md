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
- Modify `financial_report_fetcher/rag/qa.py`：复用已有 scoped `retrieve()`，新增不触发模型/工具循环的 `retrieve_context()` typed/bounded projection；`answer_stream()` 旧 API 暂时兼容，但新图不调用。
- Modify `webapp/server.py`：按服务端解析后的路径将 general/financial/RAG/user clarifications 转发新图；行情/研究仍走阶段旧路径。
- Create `tests/unit/test_agent_graph_rag.py`、`test_agent_graph_tools.py`、`test_agent_graph_routing.py`、`tests/browser/test_chat_langgraph_general.py`。
- Extend `tests/fixtures/chat_agent_contract_cases.json` 中阶段 B cases。

## Task 1：公开 RAG retrieval primitives，禁止双重 tool loop

- [x] 红测 `tests/unit/test_agent_graph_rag.py`：检索节点仅调用一次 retrieval；问题/公司/报告过滤和优先文档进入结果；失败/无结果按当前 RAG contract 返回；生成节点收到 typed Evidence，不调用 RagQA answer_stream。
- [x] 先运行 `python3 -m pytest tests/unit/test_agent_graph_rag.py -q`，确认缺少 retrieval node contract 时测试失败。
- [x] 保留既有 `RagQA.retrieve()` 的过滤/priority/rerank 行为；新增 `retrieve_context(...) -> RagRetrievalContext`，只返回最多 300 字的 selected passage、evidence/report IDs、retrieval/budget 状态，不带完整原始 hit；retrieval error 只记录异常类型、不调用 AI、不泄露异常文本。旧 `answer_stream` 路径的行为不变。
- [x] 在 graph `retrieve` node 调用新接口并填入 state `retrieval_hits`、`retrieval_report_ids`、`retrieval_degraded`；禁止存储完整非授权库数据或将原文内容作为 system instruction。
- [x] 运行 `/tmp/gp-agent-lg-venv/bin/python -m pytest tests/unit/test_agent_graph_rag.py tests/unit/test_agent_graph_state.py tests/unit/test_rag_context.py tests/unit/test_rag_qa.py tests/unit/test_chat_scope.py -q`（117 passed）。

## Task 2：实现服务端路由、澄清与普通问答图

**Interfaces:** router 消费已校验 `intent_decision`/`scope`；返回仅限 Literal path `clarification|direct_knowledge|local_rag|general_web|legacy_market|legacy_research`；未知/缺失为 `blocked`，不能模型自由选择 fallback 扩权。

- [x] 红测：每条固定 contract case 选择唯一路径；显式股票和日期优先；scope 缺失时返回 awaiting-input clarification event；不允许 report scope 未授权跨到 whole corpus。
- [x] 执行 `/tmp/gp-agent-lg-venv/bin/python -m pytest tests/unit/test_agent_graph_routing.py -q`，先确认缺少 general graph 时失败。
- [ ] 实现 `intake -> freeze_context -> route`；将旧 request resolution 与 follow-up/context helpers 作为确定性函数注入，graph state 只接收它们验证后的序列化结果。
- [x] 实现 `direct_knowledge` 和 `clarification` terminal paths；direct answer 先写 candidate，再映射到显式 `model_knowledge_unretrieved` AnswerRun；缺信息时不得调来源。
- [x] 运行 `/tmp/gp-agent-lg-venv/bin/python -m pytest tests/unit/test_agent_graph_routing.py tests/unit/test_chat_request_resolution.py tests/unit/test_chat_followups.py tests/unit/test_chat_context_budget.py -q`（84 passed）。

**Progress:** FastAPI adapter 现在先调用既有 request resolver/follow-up/scope/policy，再将冻结 contracts 与最多 20 条有界历史（含相关个人背景标签）交给图；已消费的澄清继续请求可进入图，行情/研究仍走唯一旧 handler。普通/RAG/general-web graph 的 ASGI 接入已启用，source/provider/checkpointer 不可用时保存 failed AnswerRun 并 fail-closed，不回落到隐藏旧 Agent loop。图事件经 allowlist projection；断线时仅 detach SSE consumer，worker 继续核验并持久化，显式取消保留 stopped 运行。阶段 B 仍需与 A-E 后续迁移一起合入。

## Task 3：迁移模型/工具循环至 LangGraph nodes

- [x] 红测：无工具 query 生成候选答；tool call 先验证白名单/schema/budget，再执行一次并把安全结果返给下一模型节点；重复工具请求按 SourceRuntime 幂等缓存复用；达到预算时不再执行。
- [x] 先运行 `/tmp/gp-agent-lg-venv/bin/python -m pytest tests/unit/test_agent_graph_tools.py -q`，确认缺少 graph tool dispatch 时失败。
- [x] 用显式 typed graph nodes 建立 `agent -> dispatch_tools -> agent`；模型可见工具仅由 ToolPolicy 与已注册、当前来源授权的 specs 交集生成。
- [x] 每次执行经 `SourceRuntime` 过滤、去重与物理预算；state 仅存 bounded tool transcript；工具结果经敏感串脱敏并限制长度。持久 SQLite source-call ledger 在副作用前 claim、成功后缓存；重启时复用已完成结果，未知 outcome fail-closed 不重发；只存参数 hash 与有界/脱敏文本。
- [x] `RagQA.answer_stream` 仅保留旧调用兼容；新 graph path 用 monkeypatch spy 验证不调用。
- [x] general-web graph route 已串接受控工具循环；dispatch 将同轮结果投影为 web EvidenceArtifact/ToolArtifact/Fact，失败或缺少可复用投影时标记降级。
- [x] 运行 `/tmp/gp-agent-lg-venv/bin/python -m pytest tests/unit/test_agent_graph_*.py tests/unit/test_source_call_ledger.py tests/unit/test_source_runtime.py tests/unit/test_source_adapters.py tests/unit/test_rag_policy_m2.py tests/unit/test_chat_execution.py tests/unit/test_agent_graph_checkpoint.py -q`（更新后 511 项聚焦范围全通过，含后续核验、RAG 与通用 Web 回归）。

## Task 4：生成、事实核验与 AnswerRun 投影

- [x] 红测覆盖 direct-knowledge 核验、scoped Fact/Artifact 支持、unsupported numeric partial、越权事实 hard block、retrieval degraded 不获准，以及 verification report/status 投影。
- [x] Direct-knowledge graph path 已改为 `generate_candidate -> verify_answer -> finalize`；最终 `AnswerRun` status 来自核验节点，不再硬编码 completed；无来源时记录 `knowledge_basis=model_knowledge_unretrieved`，不伪造 citation。
- [x] RAG graph 已接入 citation ID → PDF EvidenceArtifact → Fact/Conflict 归一化；无可用 PDF 页证据时移除对应引用标记并标记 partial。
- [x] 实现 scoped RAG candidate generation、空/降级/超上下文预算的明确 fallback、provider stream 中断时丢弃半截回答；AnswerRun 可经 `ChatStore.append_turn` 持久化并回读。
- [x] 阶段性聚焦验证：`/tmp/gp-agent-lg-venv/bin/python -m pytest -q tests/unit/test_agent_graph_*.py tests/unit/test_source_call_ledger.py tests/unit/test_source_runtime.py tests/unit/test_source_adapters.py tests/unit/test_rag_policy_m2.py tests/unit/test_chat_execution.py tests/unit/test_chat_facts.py tests/unit/test_chat_evidence.py tests/unit/test_chat_verifier.py tests/unit/test_rag_context.py tests/unit/test_rag_qa.py tests/unit/test_chat_scope.py`（511 passed）；`compileall` 与 `git diff --check` 通过。

## Task 5：FastAPI/SSE 按已迁移路径接入新图

- [x] 红测在真实 ASGI `/api/chat/stream` fixture 驱动 direct knowledge、scoped RAG 与 general web 图，断言 event order/terminal、session ID、历史单次 append、刷新历史接口与无内部 state 泄漏。
- [x] `chat_stream` 使用服务端 resolver 冻结 route；只有 direct/RAG/general-web 进入 graph，行情/研究仍走单一旧 handler；已迁移路径在图基础设施/来源不可用时持久化失败并 fail-closed。
- [x] graph 事件只经 `project_graph_event` 投影；ASGI 回归覆盖断线后 worker 持久化、协作式取消后保存 stopped run；context-only follow-up 使用有界历史进入图。
- [x] 运行 `python3 -m pytest tests/unit/test_server_api.py tests/unit/test_chat_refresh_recovery.py tests/unit/test_chat_runs.py tests/unit/test_chat_agent_contract_baseline.py -q`：API/recovery 聚焦测试执行；`test_server_api.py` 289 passed、12 failed，失败集此前在基线 `855131b` 已复现（237 passed、12 failed），不归因于本阶段；`test_chat_runs.py`、refresh recovery、contract baseline 50 passed。
- [x] 新增 browser fake app 与 `tests/browser/test_chat_langgraph_general.py`；该自动化因本环境 agent-browser CLI preflight 不可用而 skipped。使用真实 browser 工具在本地 fake app `http://127.0.0.1:8765/#/chat` 完成流式回答、SSE 结果展示、刷新自动恢复历史与 390×844 检查；无控制台/页面错误、无横向溢出。

## Task 6：阶段 B 门禁

- [x] 聚焦 graph/RAG/policy/scope/API/recovery 验证：Agent graph/来源/上下文/RAG/请求解析/ASGI/运行恢复/历史契约共 606 passed。`compileall` 与 `git diff --check` 通过。
- [x] 合同对比以 run status、冻结 scope、工具策略、物理预算、证据 artifact/fact、历史单次持久化、断线/取消终态为判据；未以措辞相似性推断质量提升。general web 无可核验来源时返回受控 limitation，财报答案缺页码引用时标 partial。
- [x] 只切换普通知识/RAG/general-web 图路径；行情/研究未迁移且仍只进入旧 handler。此为阶段 B，不声明全体 Agent 已迁移。
- [x] 本地 `main` 从 `855131b` 快进至 `10e0b7c`；合入后聚焦 graph/RAG/policy/scope/API/recovery/history suite 606 passed。功能目录与设计台账记录该 SHA；远端 push 未授权，未执行。
