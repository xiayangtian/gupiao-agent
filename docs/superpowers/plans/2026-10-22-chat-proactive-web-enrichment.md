# 智能问答主动 WebSearch 分析增强实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans。步骤使用 checkbox 逐项跟踪。

**Goal:** 对分析型股票/财报/市场问题，在已有结构化证据之外主动检索相关公开资讯并参与综合；搜索失败时仍保留可用部分答案。

**Architecture:** 复用现有 `ExecutionPlanner`、`ToolPolicyResolver`、`SourceRuntime`、DeepSeek→Tavily 路由、ResearchRun 产物与 `synthesize_research_answer`。为分析/研究深度增加受服务端保证的有界 WebSearch 步骤；搜索结果沿既有证据/来源流持久化。普通直接查数不强制搜索，WebSearch 不可用不阻断已有结构化答案。

**Tech Stack:** Python/FastAPI/SSE、现有 execution/research/source runtime、pytest、离线 Runtime evaluation fixtures；不新增依赖。

**Spec:** `docs/superpowers/specs/2026-10-22-chat-proactive-web-enrichment.md`

## Global Constraints

- 复用 A–D 已完成的深度契约、结构化产物、Gap loop 和评测；不得重建或放宽已存在的 Scope/ToolPolicy/来源授权/调用预算。
- 仅分析/研究股票、公司、行情、财报任务主动搜索；直接查数、稳定概念、显式本地限定/不联网不强制搜索。
- 搜索失败/空结果不可抹掉有效行情、PDF、事实或确定性计算；将资讯缺失作为限制并以现有 partial/来源状态合同呈现。
- 搜索摘要不能伪装成精确行情/财报事实或因果证明；数据日期、来源、获取时间及外部参考身份保留。
- 不执行真实 Provider 探测、生产帐号请求或新来源集成；测试默认离线替身并禁止网络。
- 功能目录/README 只在合入后更新；根工作区与 main worktree 中既有未跟踪文件不得纳入提交、覆盖或清理。

---

### Task 1：为分析型意图授权 WebSearch 且保留直查边界

**Files:**
- Modify: `webapp/chat_policy.py`
- Modify: `webapp/execution_plan.py`
- Test: `tests/unit/test_chat_policy.py`
- Test: `tests/unit/test_execution_plan.py`

**Interfaces:**
- `ToolPolicyResolver.resolve(IntentDecision("company_trend"/"research_task"/分析类意图), scope, availability)` 将允许集合限制为现有 `web_search` 家族；不得新增 MCP 工具权限。
- `validate_execution_plan(...)` 对 `financial_trend`、`market_trend` 与 `market_quote` 保持原必需结构化步骤，同时只允许已授权的 `web_search` 补充步骤；`report_fact` 的直接问数计划不自动开放搜索。

- [x] **Step 1：写失败测试**：分别验证 `company_trend` 和 `research_task` 在 WebSearch 可用时允许现有搜索工具，`report_fact` 不允许；趋势计划可包含结构化行情/本地检索与 WebSearch，越权 source mode、未知步骤仍拒绝。
- [x] **Step 2：运行 RED**：`python3 -m pytest -q tests/unit/test_chat_policy.py::test_analytical_company_trend_and_research_allow_search_but_fact_lookup_does_not tests/unit/test_execution_plan.py::test_analytical_plan_can_add_authorized_web_search_after_required_structured_source tests/unit/test_execution_plan.py::test_financial_fact_contract_does_not_allow_extra_web_search_step`。3 项新增行为测试按预期失败。
- [x] **Step 3：最小实现**：扩充 intent→工具族映射和具体意图执行合同；不修改 Scope 或 SourcePolicy 的身份约束，不提高 resolver 的既有 max_calls / max_rounds。
- [x] **Step 4：运行 GREEN**：`python3 -m pytest -q tests/unit/test_chat_policy.py tests/unit/test_execution_plan.py tests/unit/test_execution_plan_recap.py`：36 passed，3 dependency deprecation warnings。
- [x] **Step 5：检查差异**：确认只开放预先存在的 WebSearch 工具名，MCP 新家族未授权。

### Task 2：服务端确保分析深度计划主动搜索

**Files:**
- Modify: `webapp/execution_planner.py`
- Modify: `webapp/server.py`
- Test: `tests/unit/test_execution_planner.py`
- Test: `tests/unit/test_execution_plan.py`
- Test: `tests/unit/test_server_api.py`

**Interfaces:**
- 新增纯 helper `ensure_analysis_web_search(plan: ExecutionPlan, *, enabled: bool, max_external_calls: int, step_costs: Mapping[str, int] | None = None) -> ExecutionPlan`：仅在分析/研究计划、当前实际工具可用且现有预算有余量时，插入单一 `web_search` 步骤；步骤位于最终 `answer` 之前，并加入 answer dependencies；相同搜索已存在时幂等返回。预算不足/工具不可用/直接问数时返回原 plan。
- 由服务端使用 `resolve_answer_depth` 及已解析分析 category/task metadata 决定 `enabled`，不从模型回答文本反推权限。Search query 继续使用经 `normalize_search_query` 约束的计划 query，缺少时才使用既有安全 fallback。

- [ ] **Step 1：写失败测试**：覆盖 `analytical/research + full structured data + search available` 必须有 web step；`direct/report_fact` 不加；budget 用尽或 WebSearch 不在 capabilities 时不加；重复调用不重复插步骤；answer 依赖 web；原步骤和 source mode 均保留。
- [ ] **Step 2：运行 RED**：`python3 -m pytest -q tests/unit/test_execution_planner.py tests/unit/test_server_api.py -k 'analysis_web_search or analytical or planned_query'`。
- [ ] **Step 3：实现纯 helper 并接线**：将搜索注入限制在最终计划校验前；更新意图合同以允许分析类别的既有 web step；原市场/财报必需结构化来源仍必需。步骤超出既有 4 步限制或调用预算时不偷偷加预算，继续结构化分析并标资讯增强不可用。
- [ ] **Step 4：运行 GREEN**：重跑 Planner、Plan、Server 直接测试和 `test_chat_execution_plan.py`。
- [ ] **Step 5：验证直接查询不退化**：已有 report fact/direct case 的 SSE 工具调用计数仍为零；已有 market trend 必需 K 线和 market recap source 合同未改变。

### Task 3：研究路径主动搜索并保留搜索失败时的已有证据

**Files:**
- Modify: `webapp/chat_policy.py`
- Modify: `financial_report_fetcher/rag/qa.py`
- Modify: `webapp/server.py`
- Test: `tests/unit/test_rag_qa.py`
- Test: `tests/unit/test_research_synthesis.py`
- Test: `tests/unit/test_server_api.py`

**Interfaces:**
- 对明确 analytical/research depth 的 RAG/Research prompt，工具可用时指示模型在分析综合前主动调用一次受控 `web_search` 扩展相关资讯，即使当前结构化证据足够；显式直接查数不触发该指示。
- 研究 retrieve handler 将 `RagQA.answer_stream` 发出的 WebSearch 来源与已有本地/行情 Facts 一并归入已完成研究步骤；综合仍只消费持久化步骤，WebSearch 单独失败时保留其它来源并继续输出部分综合。

- [ ] **Step 1：写失败测试**：离线 fake 中结构化证据完整、analysis depth 时模型被提供搜索工具且使用后 Web Artifact 可出现在研究产物；WebSearch exception/empty 但已有 Facts 时最终 synthesis 仍调用且保留答案内容；direct depth 无新增搜索要求。
- [ ] **Step 2：运行 RED**：`python3 -m pytest -q tests/unit/test_rag_qa.py tests/unit/test_research_synthesis.py tests/unit/test_server_api.py -k 'web_search or research'`。
- [ ] **Step 3：实现最小修改**：复用现有 tool family、source runtime、artifact normalization 与 persisted step contract；Web 失败作为可降级来源状态，不改变其它 source 的状态/事实；不把裸网页摘要强行转换成结构化数值 Facts。
- [ ] **Step 4：运行 GREEN**：执行上述聚焦用例与 `tests/unit/test_research_agent.py tests/unit/test_research_executor.py tests/unit/test_research_store.py`。
- [ ] **Step 5：验证恢复行为**：恢复只重跑未完成步骤，已成功的搜索 source artifact 不会再次调用；若已完成 retrieve 已含 WebArtifact，不重复搜。

### Task 4：运行级病例、来源融合评分与最终对照

**Files:**
- Modify: `tests/fixtures/chat_runtime_eval_cases.json`
- Modify: `tests/fixtures/chat_runtime_eval_corpus.json`
- Modify: `webapp/chat_runtime_eval_report.py` only if a missing deterministic metric is required
- Test: `tests/unit/test_chat_runtime_eval_cases.py`
- Test: `tests/unit/test_chat_runtime_eval_runner.py`
- Test: `tests/unit/test_chat_runtime_eval_report.py`

- [ ] **Step 1：添加病例**：至少一个结构化行情充足但要求市场分析的 Web-search healthy case、一个财报/公司趋势带搜索的 case、一个分析型 Web unavailable 的降级 case、一个 direct query 不搜索 case。所有 provider fixtures 固定、无 URL/凭证/外网。
- [ ] **Step 2：写评分测试**：断言分析病例在 source_attempts 中包含一次 web search、direct case 没有；Web unavailable 不应变成 harness error 或丢失已完成 Facts；必须来源被最终研究产物引用/标记，未使用资讯不得伪报质量提升。
- [ ] **Step 3：运行 RED/GREEN**：先运行 `python3 -m pytest -q tests/unit/test_chat_runtime_eval_cases.py tests/unit/test_chat_runtime_eval_runner.py tests/unit/test_chat_runtime_eval_report.py` 确认失败，再实施 fixture / 评分改动并重跑通过。
- [ ] **Step 4：运行对照离线 CLI**：分别写至 `/tmp/chat-proactive-web-base.json` 与 `/tmp/chat-proactive-web-candidate.json`；保持 suite/corpus/provider/clock/budget 不变，candidate 仅声明 proactive-web 策略变化。核对每级 source count、final artifacts、终态和 blocking codes；不以固定模型替身宣称自然语言质量显著改善。
- [ ] **Step 5：人工评审包**：使用现有金融 review packet 机制抽样查看 fixture-backed 答案合同及因果克制；若没有真实提供方调用/人工评审证据，结果写明“运行路径通过，真实答案质量仍未验证”。

### Task 5：集成验证与交付记录

**Files:**
- Modify: `docs/superpowers/DESIGN-REGISTRY.md`
- Modify after merge only: `docs/FEATURE-CATALOG.md`, `README.md`
- Test: `tests/unit/test_design_registry.py`

- [ ] **Step 1：运行直接影响测试**：`python3 -m pytest -q tests/unit/test_chat_policy.py tests/unit/test_execution_plan.py tests/unit/test_execution_planner.py tests/unit/test_execution_executor.py tests/unit/test_rag_qa.py tests/unit/test_chat_answer_depth.py tests/unit/test_research_agent.py tests/unit/test_research_executor.py tests/unit/test_research_synthesis.py tests/unit/test_research_store.py tests/unit/test_source_runtime.py tests/unit/test_server_api.py tests/unit/test_chat_runtime_eval_cases.py tests/unit/test_chat_runtime_eval_runner.py tests/unit/test_chat_runtime_eval_report.py tests/unit/test_design_registry.py -k 'not chat_stream_concurrent_sessions'`。
- [ ] **Step 2：附加检查**：`python3 -m compileall -q webapp financial_report_fetcher tests/unit` 与 `git diff --check`。
- [ ] **Step 3：离线 CLI 与安全扫描**：重跑候选运行评测；确认输出不包含 prompts、答案正文、search raw query、密钥或敏感路径，出站网络在 runner 中仍被拒绝。
- [ ] **Step 4：更新 Registry**：加入一条本阶段独立记录，状态仍为实施中，列分支、测试结果、离线对照、真实/人工质量验证边界；合入本地 main 后才登记已实现及合并 SHA。
- [ ] **Step 5：集成**：检查 main worktree 的 dirty/untracked 文件，确认目标文件不冲突且不会被 staging；测试全过后 fast-forward 合入本地 main，绝不 push 远端。若不能证明安全合入，保留功能分支并报告阻塞。
- [ ] **Step 6：更新功能目录/README 并服务验证**：仅合入后同步记录能力入口/评测；检查本地服务是否能安全重启，若对根工作区用户文件或现存服务有风险则不重启并报告。

## 暂停条件与完成定义

- 新搜索因预算、授权或工具不可用不能运行时，不绕过 Runtime/ToolPolicy，保留已有分析并报告限制。
- 结构化行情/财报证据、搜索来源和研究恢复无法稳定持久化时，先停下修正方案，不把搜索文本临时塞进答案提示充作完成。
- 有效交付要求聚焦测试/离线评测/差异检查通过，源政策与 direct case 不回归，分支和文档状态如实记录；离线替身及未执行真人评审不能宣称真实质量已显著提升。
