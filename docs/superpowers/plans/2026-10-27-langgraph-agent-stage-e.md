# LangGraph Agent 迁移阶段 E：全量切换、清理与关闭

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将全部网页用户侧 Agent 调用默认切换到 LangGraph，删除已被替代的旧 Agent 编排/工具循环，同时保持非 Agent 功能、历史兼容和运维边界；完成迁移验收但不声称回答质量自然提升。

**Architecture:** 阶段 B/C/D 功能均通过同一个主图入口；feature switches/legacy routing 仅留作阶段发布窗口，验收完成时移除持续双栈。LangGraph checkpoint、ChatStore 与 source runtime 的运维/数据生命周期明确，Langfuse 只作独立可选 instrumentation。

**Tech Stack:** LangGraph runtime、现有 FastAPI/ChatStore/source adapters、OpenTelemetry API（仅当受控集成通过安全门禁）。

**Spec:** `docs/superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md` §2、§7–11、阶段 E。

## Global Constraints

- 阶段 A–D 各自验收、合入和 registry 证据齐全后才进入 E；E 不补救未完成 domain contract。
- 不允许所有用户 Agent 请求双执行；不保留常驻旧/新 runtime fallback；无效 checkpoint 不默默重放 provider side effect。
- 保留 `AIClient` 给非 Agent 财报一次性分析/综述等用途，不做无关重写。
- ChatStore旧 schema 和用户历史持续可读；除非单独批准，不批量迁移/删除历史和 checkpoint。
- 可观测事件默认脱敏；Langfuse 可完全禁用，离线/本地运行不依赖它。
- 只在所有入口/契约核对与适用验证通过并合入 main 后关闭迁移。

---

## 文件结构

- Modify `webapp/server.py`：统一所有 user-facing Agent endpoints 到 LangGraph runtime，删除旧 executor branches。
- Modify/delete `webapp/execution_planner.py`, `execution_executor.py`, `research_agent.py`, `research_executor.py`、`research_planner.py`、`financial_report_fetcher/rag/qa.py` 的 Agent orchestration-only segments；保留可复用纯业务函数/RAG retrieval/compatibility readers。
- Modify `webapp/chat_runs.py`：只保留 API worker admission/cancel/detach 所需 control plane；删掉被 graph runtime 完全接管且无其他调用方的 state transitions。
- Modify `webapp/chat_store.py`、`webapp/agent_graph/*`：明确历史与 checkpoint cleanup/backup/recovery lifecycle。
- Modify `requirements.txt` / `requirements-agent.txt` only if final direct dependency set changes; run `pip check`.
- Modify `README.md`、`docs/FEATURE-CATALOG.md`、`docs/startup.md`、`docs/superpowers/DESIGN-REGISTRY.md`。
- Create/extend `tests/unit/test_chat_agent_no_legacy_route.py`, full agent integration smoke, old history fixtures, graph checkpoint cleanup tests, browser migration coverage.

## Task 1：穷举所有 user-facing Agent 路径并移除旧路由

- [ ] 增加静态/动态 contract test：枚举 `/api/chat/stream`、研究resume、supplement resolution、chat contextual/follow-up paths，断言都进入 `AgentGraphRuntime`; `scripts/pi_improvement/` 不在 webapp imports/route.
- [ ] 测试红测现存哪些旧入口仍调用 `RagQA.answer_stream`、`ResearchAgent.run/resume`、`ExecutionPlanner`/`ExecutionExecutor`。
- [ ] 删除旧入口分支，将 endpoint 输入适配为 graph state，所有 route classifications在图内可审计；任何 path没有迁移对应节点时必须拒绝，不以静默fallback旧runner掩盖。
- [ ] 静态 `rg`/pytest 断言无 production route 直接触发旧 Agent loop；保留纯 utility APIs和读取历史代码。
- [ ] 执行 `python3 -m pytest tests/unit/test_chat_agent_no_legacy_route.py tests/unit/test_server_api.py tests/unit/test_rag_qa.py -q`。

## Task 2：移除重复编排代码与未用依赖

- [ ] 用 `rg`/静态 import graph 确认旧 `ResearchAgent`、`ResearchExecutor`、`ExecutionPlanner/Executor`、RagQA tool loop 的剩余调用点。
- [ ] 每次仅移除无调用方且不承担纯业务服务/兼容 reader 的代码，先删除关联测试中的旧实现细节断言，再增加 graph contract 对应断言；不删金融验证/权限/业务逻辑。
- [ ] 删除为旧编排专用且没有其他调用方的依赖；保留 `AIClient` 为非 Agent consumers 服务。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_*.py tests/unit/test_execution_plan.py tests/unit/test_execution_executor.py tests/browser/test_research_agent_flow.py tests/unit/test_research_executor.py tests/unit/test_rag_qa.py -q`；旧 domain pure-function tests应仍有覆盖，若模块删除则迁移其测试到 new owner。

## Task 3：数据生命周期、备份、清理与恢复运维

- [ ] 新增运行文档：checkpoint DB 位置、配置项、备份/恢复步骤、保留/清理方式、单机并发限制、SSE断线 vs 用户取消语义、未知外部调用状态策略。
- [ ] 实现后台/维护接口或明确停机清理命令；只删除已终结且超过保留策略的 checkpoints，执行dry-run和run ownership检查；ChatStore 会话/历史不随 checkpoint cleanup 删除。
- [ ] 测试 backup/copy of closed SQLite file→new path→resume completed/interrupted thread，DB损坏时报可操作 error，不默认重置或删除数据库。
- [ ] 测试 config disabled/unset/default path behavior、文件权限和敏感状态不出日志；未部署 Langfuse 时 graph照常运行。
- [ ] 若启用 OTel/Langfuse，测试脱敏 whitelist 和 exporter failure不影响回答；trace payload不包含 secret、full PDF、full user memory。
- [ ] 运行 checkpoint lifecycle、privacy、server lifespan、workspace/history 集成套件。

## Task 4：全量合同回归、离线评测与性能/成本对比

- [ ] 对固定 fixtures 执行所有迁移 paths 的真实 ASGI/SSE，断言 terminal/Scope/tool-policy/events/citation/usage/idempotency/old history conditions。
- [ ] 测试 service restart、SQLite busy/corrupt、long stream disconnect、explicit cancellation、duplicate resume、deadline、per-session isolation、parallel sessions。
- [ ] 对齐 migration baseline/after report：物理来源调用数、provider attempts、模型 tokens/usage、耗时、状态/证据支持与质量 case results；未取得 usage 时填 unknown，不推估成本。
- [ ] 运行项目焦点测试：Agent graph、chat models/policy/scope/facts/verifier/source runtime/RAG API/store/research/workspace/server、相关 browser suites；仅用户明确提出完整测试时才扩全量项目 suite。
- [ ] 固定命令 `python3 -m compileall -q webapp financial_report_fetcher && python3 -m pip check && git diff --check` 全部 exit 0。

## Task 5：切换默认、文档、registry 与本地服务验证

- [ ] 删除所有临时 graph feature flags、stage fallback code 和旧 Agent orchestration branches；保留业务兼容API和历史读取。
- [ ] 更新 README 的 Agent architecture dependency/use notes；更新 `docs/FEATURE-CATALOG.md` 的实现入口/不变量/验证/merge SHA；更新 `docs/startup.md` 的 checkpoint path/backup/recovery operations。
- [ ] 每阶段独立更新 `docs/superpowers/DESIGN-REGISTRY.md` 实施状态与实际证据，不用总体状态掩盖尚未完成阶段。
- [ ] 保护 main worktree 既有未跟踪 `data`, `data.preserved-before-service-link-20261020/`, `reports` 等内容；合并前检查所有脏文件，不 stage/clean/覆盖它们。
- [ ] 只有验证通过后快进合入本地 main，重启安全的本地 Web 服务并健康检查真实服务使用最新代码；不 push remote。
- [ ] 记录迁移未验证的 provider/live效果限制，并确认 `scripts/pi_improvement/`、非 Agent `AIClient` 调用和资讯数据行为没有被迁移。
- [ ] 提交 E gate verification；将每个 stage 及总 ledger按实际结果分别标完成/阻塞。
