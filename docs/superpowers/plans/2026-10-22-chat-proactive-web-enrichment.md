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
- 今日 A 股复盘主动搜索增加最多 1 个 WebSearch 调用槽：默认硬上限/配置默认从 15 调为 16，显式更低配置不提高；其它市场/普通问答预算保持原样。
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
- Modify: `financial_report_fetcher/rag/config.py`
- Modify: `webapp/chat_execution.py`
- Test: `tests/unit/test_execution_planner.py`
- Test: `tests/unit/test_execution_plan.py`
- Test: `tests/unit/test_server_api.py`
- Test: `tests/unit/test_chat_execution.py`
- Test: `tests/unit/test_chat_answer_depth.py`

**Interfaces:**
- 新增纯 helper `ensure_analysis_web_search(plan: ExecutionPlan, *, enabled: bool, max_external_calls: int, step_costs: Mapping[str, int] | None = None) -> ExecutionPlan`：仅在分析/研究计划、当前实际工具可用且现有预算有余量时，插入单一 `web_search` 步骤；步骤位于最终 `answer` 之前，并加入 answer dependencies；相同搜索已存在时幂等返回。预算不足/工具不可用/直接问数时返回原 plan。
- 由服务端使用 `resolve_answer_depth` 及已解析分析 category/task metadata 决定 `enabled`，不从模型回答文本反推权限；显式“不要联网/仅基于本地材料”时禁用新增搜索。Search query 继续使用经 `normalize_search_query` 约束的计划 query，缺少时才使用既有安全 fallback。
- 今日 A 股复盘默认硬上限提高且仅提高 1 次（15→16），释放一个资讯搜索槽；显式配置低于 16 时尊重该值，预算不够时不突破。

- [x] **Step 1：写行为测试**：覆盖结构化证据充足时分析/研究计划加入 web、direct/local/budget/tool unavailable 不加、重复注入幂等、answer 依赖、原来源合同保留，以及复盘 16/显式 15 上限。
- [x] **Step 2：测试验证**：新增/扩展 Planner、Plan、Server API、深度识别及预算测试；汇总聚焦回归通过，详见 Task 5。
- [x] **Step 3：实现纯 helper 并接线**：仅在最终计划校验前注入；预算/步骤数不足时不突破限制；保留结构化来源与显式较低预算。
- [x] **Step 4：运行 GREEN**：Planner、Plan、Server API、Executor 与 RAG 聚焦回归通过。
- [x] **Step 5：验证直查与来源合同**：离线 direct-fact 0 次 WebSearch；结构化行情与复盘计划保留，配置默认预算更新为 16，显式 15 仍受尊重。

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

- [x] **Step 1：写行为测试**：离线研究搜索成功后 Web Artifact 持久化；RAG 搜索异常时已有 PDF 证据仍参与并返回答复；direct 不强制搜索。
- [x] **Step 2：测试验证**：`test_rag_qa.py`、research 合成/执行及运行级评测回归通过；失败场景覆盖 RAG 降级，不宣称完成端到端真实搜索异常质量评估。
- [x] **Step 3：实现最小修改**：复用现有工具、来源 runtime、artifact normalization 和已完成步骤持久化；一次/任务限次，搜索失败可降级，不将网页摘要伪造成数值 Facts。
- [x] **Step 4：运行 GREEN**：RAG、research agent/executor/store 与 Server API 聚焦回归通过。
- [x] **Step 5：恢复合同复核**：成功 Web Artifact 已断言落入已完成 retrieve step；复用既有恢复语义，不新增恢复循环或重搜路径。

### Task 4：运行级病例、来源融合评分与最终对照

**Files:**
- Modify: `tests/fixtures/chat_runtime_eval_cases.json`
- Modify: `tests/fixtures/chat_runtime_eval_corpus.json`
- Modify: `webapp/chat_runtime_eval_report.py` only if a missing deterministic metric is required
- Test: `tests/unit/test_chat_runtime_eval_cases.py`
- Test: `tests/unit/test_chat_runtime_eval_runner.py`
- Test: `tests/unit/test_chat_runtime_eval_report.py`

- [x] **Step 1：病例**：复用/扩展固定离线行情分析、公司趋势、Web unavailable（保留本地证据）与 direct-query 场景；无真实 URL、凭证或外网请求。
- [x] **Step 2：评分测试**：候选计数断言、direct 0 搜索、Web artifact 持久化及 comparator 对策略预期调用增长的界定均通过；未使用资讯不计为质量提升。
- [x] **Step 3：离线 runner 验证**：`test_chat_runtime_eval_cli.py`、`test_chat_runtime_eval_cases.py`、`test_chat_runtime_eval_runner.py` 与 `test_chat_runtime_eval_report.py`：107 passed；runner 拒绝外网。
- [x] **Step 4：基线/候选对照**：输出 `/tmp/chat-proactive-web-base.json` 和 `/tmp/chat-proactive-web-candidate.json`；20 cases、0 harness errors、0 blocking、20/20 终态匹配；comparable=true、无意外调用回归。候选 10 次 WebSearch / 8 个 case；direct 查数 0 次；成本和真实语言质量未验证。
- [x] **Step 5：人工评审包**：生成 `/tmp/chat-proactive-web-review.json`（10 个待审病例）；尚无人工 adjudication 或真实 Provider 证据，因此不宣称真实答案质量提升。

### Task 5：集成验证与交付记录

**Files:**
- Modify: `docs/superpowers/DESIGN-REGISTRY.md`
- Modify after merge only: `docs/FEATURE-CATALOG.md`, `README.md`
- Test: `tests/unit/test_design_registry.py`

- [x] **Step 1：运行直接影响测试**：相关单测文件聚焦回归 565 passed、3 deselected（并发阈值及一个在基线 22e11e6 复现的上下文查询断言）；运行评测相关回归 107 passed。
- [x] **Step 2：附加检查**：目标 Python 文件 `compileall` 与 `git diff --check` 通过。
- [x] **Step 3：离线 CLI 与安全扫描**：重跑基线/候选；检查报告与评审包，不含测试查询词/URL/密钥标记，runner 使用固定离线替身并拒绝外网。
- [x] **Step 4：更新 Registry**：加入独立条目，状态实施中，记录分支、验证、对照与真实/人工质量边界；合入前不登记已实现。
- [x] **Step 5：集成**：检查目标 main worktree 仅含未跟踪 `data/`、`reports/`；合入路径不在其中且未 stage 用户数据；`feat/chat-analysis-engine` fast-forward 至本地 `main`，SHA `6706f23`。未 push 远端。
- [x] **Step 6：更新功能目录/README 并服务验证**：合入后已更新 `docs/FEATURE-CATALOG.md` 与 `README.md`；本机 port 8000 `/api/health` 返回 200，但服务需重启才能加载新代码。未执行重启：未发现安全的项目服务管理流程，配置 `config.yaml` 指向含用户改动的根工作区，main worktree 另有本地 `data/`、`reports/` 与其他用户运行服务；避免误动数据/进程。没有宣称服务已生效。

## 暂停条件与完成定义

- 新搜索因预算、授权或工具不可用不能运行时，不绕过 Runtime/ToolPolicy，保留已有分析并报告限制。
- 结构化行情/财报证据、搜索来源和研究恢复无法稳定持久化时，先停下修正方案，不把搜索文本临时塞进答案提示充作完成。
- 有效交付要求聚焦测试/离线评测/差异检查通过，源政策与 direct case 不回归，分支和文档状态如实记录；离线替身及未执行真人评审不能宣称真实质量已显著提升。
