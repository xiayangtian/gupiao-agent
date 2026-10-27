# LangGraph Agent 迁移阶段 D：研究、补证与授权中断恢复

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将多步骤研究计划、步骤 DAG、补证循环、结构化综合、人工补充财报授权、取消/恢复和研究工作台历史投影迁入 LangGraph。

**Architecture:** graph subgraph owns task/control flow and durable run cursor; existing ResearchPlan/ResearchRun/AnswerRun and typed facts/claims remain the domain contract. LangGraph checkpoint IDs are internal runtime storage, not public run IDs. `ChatStore` continues writing canonical business run records and historical workspace projections.

**Tech Stack:** 阶段 A-C runtime、LangGraph `interrupt/Command(resume=...)`、SQLite checkpointer、本项目 `ResearchRun` models/planner/executor/verifier/store。

**Spec:** `docs/superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md` §5–9、阶段 D。

## Global Constraints

- 原 frozen Scope, ToolPolicy, source usage ledger and absolute deadline must be passed to every resumed graph run and cannot be restored from untrusted client state.
- User permission for report download is bound to user/session/request/report IDs and TTL; revalidate at resume and before every side effect.
- A graph node that calls a billable or external source must persist a run/node/idempotency key and budget reservation before dispatch; interrupted unknown result is not retried automatically.
- Existing ResearchRun/AnswerRun/ChatStore/ResearchWorkspace output schemas remain UI/history contracts; legacy incomplete research JSON is not forged into a checkpoint.
- Interrupt resume uses LangGraph `Command(resume=...)` with the same server-selected thread ID; raw graph state/debug is not exposed to clients.

---

## 文件结构

- Create `webapp/agent_graph/nodes/research.py` for plan validation, step dispatch, evidence synthesis, bounded loop and final verification subgraph.
- Create `webapp/agent_graph/nodes/authorization.py` for report supplement interrupt and server-side resume validation.
- Modify `webapp/agent_graph/state.py`, `builder.py`, `runtime.py`, `events.py` for ResearchRun projection, graph interrupt/error/terminal event mapping.
- Modify `webapp/server.py` research/resume/supplement endpoints to use the graph runtime after compatibility tests.
- Modify `webapp/chat_store.py` only to persist canonical projection/version metadata, not graph-native objects.
- Reuse `webapp/research_planner.py`, `research_executor.py` validation pieces, `research_models.py`, `research_synthesis.py`, `chat_verifier.py`, `chat_supplement.py` and `chat_store.py`.
- Create `tests/unit/test_agent_graph_research.py`, `test_agent_graph_authorization.py`, `test_agent_graph_research_recovery.py`, `tests/browser/test_chat_langgraph_research.py`.

## Task 1：把计划/研究 step DAG 作为 LangGraph subgraph

- [ ] 红测：validated ResearchPlan steps respect DAG dependencies, no plan can change frozen scope/tools, unsupported/duplicate/cyclic plan fails closed, at most existing 8 step ceiling, deterministic fallback preserved.
- [ ] `python3 -m pytest tests/unit/test_agent_graph_research.py -q` must fail before subgraph exists.
- [ ] 将 plan result 从现有 planner 序列化为 graph state；planner may propose only; reuse `validate_plan`; graph conditional edges execute only ready/authorized step handlers.
- [ ] 每个步骤状态转成既有 ResearchStepRun status; successful artifacts/facts/conflicts validate and append once; node crash resume skips persisted successes.
- [ ] Add fault injection after each step to prove restart resume does not rerun successful siblings and does not skip failed dependency.
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_research.py tests/browser/test_research_agent_flow.py tests/unit/test_research_executor.py tests/unit/test_research_models.py tests/unit/test_execution_plan.py -q`。

## Task 2：有界补证循环和结构化综合/核验

- [ ] 红测补证 edge cases：max iteration/source/elapsed exhausted, duplicate request, no-gain, cancelled before dispatch, source failure, unknown request outcome; persisted usage never regresses or resets on resume.
- [ ] 将现有 gap detection/resolver/budget rules 作为节点输入；每轮保留 current iteration id、normalized request hash、source budget delta；不持久化 raw provider args。
- [ ] 仅已授权 source result 可进入 analysis; structured claims reference existing evidence IDs; `validate_research_claims` 与 `ClaimVerifier` 必须在 terminal completion 前运行。
- [ ] 核验 blocked/partial/unsupported/analysis missing maps to existing honest AnswerRun status; model text alone cannot mark completed.
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_research.py tests/unit/test_research_agent_flow.py tests/unit/test_research_executor.py tests/unit/test_research_synthesis.py tests/unit/test_chat_verifier.py tests/unit/test_chat_execution.py -q`。

## Task 3：补充财报授权 interrupt/resume

- [ ] 红测: 只有当前 frozen-scope 缺失报告可产生 supplement interrupt；interrupt payload只含安全必要候选/理由/引用；未授权、错误会话、过期、越界 report IDs 拒绝；多次相同 resume 幂等。
- [ ] 将 `supplement_needed` 映射为 LangGraph interrupt；用户显式批准后的 resume handler 从服务端 supplement store 重新加载原始冻结请求、用户批准对象和有效期；不从 checkpoint 的 approval bool 直接放行。
- [ ] 下载/索引节点在授权二次校验及稳定 idempotency key 后执行；已完成下载不重发，未知结果进入保守恢复路径；输出复用当前 supplement endpoint response。
- [ ] `POST /api/chat/supplements/{id}/resolve` 维持既有 request/response contract，内部发送 `Command(resume=...)`；不让客户端选择 thread/checkpoint ID。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_authorization.py tests/unit/test_chat_supplement.py tests/browser/test_chat_pdf_supplement.py tests/unit/test_server_api.py -k supplement -q`。

## Task 4：研究中断、取消、resume 和旧记录投影

- [ ] 红测在 graph step 前后 cancel、deadline、worker shutdown、断线 detach；显式 cancel终态 stopped；断线后原任务继续；过期 run拒绝resume；跨 session resume始终 404/403 contract，不泄露存在性。
- [ ] 将现有 `/api/chat/research/{run_id}` 和 resume handler 映射 graph state；同 run 唯一 active lease；resume 使用服务端 run_id->thread_id映射；旧 `ResearchRun` 保持 legacy read-only 或走旧兼容 handler，禁止猜造 checkpoint。
- [ ] 在 `ChatStore` 写入 AnswerRun/ResearchRun canonical projection 与稳定 status；workspace/export 继续消费这些 typed records，而不直接解析 LangGraph state。
- [ ] 执行进程级 integration：启动 local app/SQLite，跑到中断，终止进程、重启 app、用户批准后恢复；验证已有已完成来源只执行一次。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_research_recovery.py tests/unit/test_chat_refresh_recovery.py tests/browser/test_research_workspace_flow.py tests/browser/test_research_agent_flow.py tests/unit/test_research_export.py tests/unit/test_chat_store.py -q`。

## Task 5：浏览器端研究回归

- [ ] Fake fixture 走真实 SSE API：计划、节点开始/完成、supplement interrupt、用户批准、resume、terminal answer；断开/refresh 回到原 session，只读发现原 run，不再次调用来源。
- [ ] 验证研究工作台、收藏、导出和历史会话里的新旧 records；不展示 graph thread/checkpoint/internal state。
- [ ] `python3 -m pytest tests/browser/test_chat_langgraph_research.py tests/browser/test_chat_refresh_recovery_ui.py -q`；检查 keyboard操作、可访问性和窄屏布局，不做真实生产账号操作。

## Task 6：阶段 D gate

- [ ] 运行阶段 D 单元/API/ASGI/Browser 测试及 stages A-C 回归；`python3 -m compileall -q webapp financial_report_fetcher`、`python3 -m pip check`、`git diff --check`通过。
- [ ] 逐项核对 lifecycle: planned→running→interrupt/partial/stopped/failed/completed、source usage、resume point、ChatStore projection、workspace visibility。
- [ ] 在真实 API/SSE 测试确认每个 agent request 只启动一个 graph；旧 ResearchAgent 不再被新研究路线调用。
- [ ] 更新 registry/task ledger 的 D 阶段证据；commit `feat: migrate research and authorization flows to LangGraph`。
