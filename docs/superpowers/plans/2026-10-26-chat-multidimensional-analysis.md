# 智能问答多维分析覆盖与受控效果评测实施计划

> **For agentic workers:** 本阶段初始最多20轮 Pi improvement loop；用户于2026-10-27追加授权再执行最多20轮，累计上限40轮（每轮先写失败测试、聚焦实现并通过固定 OS sandbox 后才提交）。真实外部评测由父级运行受限 harness，不属于 Pi/sandbox 能力。

**目标：** 对问题中的多个分析目标分别授权来源、取证、核算和报告完成度；缺证据明确 partial/unavailable，不以股价替代业务、财报日期或其它问题。

**架构：** 基于现有 `ChatIntentAnalysis`、`ResolvedRequest`、`ToolPolicy`、`ExecutionPlan`、`SourceRuntime` 与 `AnswerRun`，增加 versioned `AnalysisCoverage` 边界，兼容单任务路径；服务端仅允许任务对应的已配置来源。使用固定离线 ASGI/SSE 评测闭环；loop 通过后才运行外层隔离的真实来源/回答评测。

**技术栈：** Python 3.12、FastAPI/TestClient、pytest、macOS `sandbox-exec`、本机 Pi CLI；真实评测可选已配置的非生产应用模型和现有数据源。

**Spec：** `docs/superpowers/specs/2026-10-26-chat-multidimensional-analysis-design.md`

## 全局约束

- 初始 Pi run 使用 `--base-ref main --max-rounds 20`；追加续跑使用经验证的候选 base、单run仍最多20轮，累计最多40轮/80次调用，每轮最多一次原始调用与一次验证修复；遇 `no_issue` 提前停止。报告 usage 未知时保持 unknown。所有既有 Pi run 分支/worktree/report 保留。每次 `repo_search` 的 `path` 必须为目录（优先仓库根目录 `.`）；查询单文件内容使用 `repo_read`，禁止把文件路径交给 `repo_search`。
- Pi 工具及其 OS sandbox保持无网络/无 Provider 凭据；不把真实 MCP/WebSearch/应用模型调用配置给 Pi。Pi 测试缺网络 stub 即失败，sandbox 不可用即停止。
- 使用固定合成问题和填充文本；绝不复制私有会话的原问句、回答、数字、长文本、搜索词或身份到 cases、spec、report、日志。真实线上评测只使用公开 A 股代码和合成问题，隔离临时会话/索引，不读写用户真实 `data/`、`reports/` 或记忆。
- 真实线上验证只可由独立外层固定评测器执行：真实外部行情/财务 MCP/Tencent/AkShare/WebSearch**物理请求合计 ≤20 次**，真实应用回答模型**物理请求 ≤10 次**；包括 list-tools、失败、重试和所有网络 attempts。评测前必须以进程内原子预算账本拦截超限请求，重试不能复位计数；无法在请求发出前硬拦截时不得启动 live 请求。
- 不操作生产 Web 服务或 production-profile provider；账号 profile 必须可验证为 `non-production`，否则只跑离线验收并报告 live 部分阻塞。不得将真实回答/凭据完整写入仓库、UI history、报告或 stdout。
- 现有 scope、来源/数值/引用核验、取消、请求时限和隐藏思维链保护是硬边界；不新增 provider、不自动交易、不把记忆当金融证据、不扩大用户授权的本地财报下载。

## 离线基线版本与预备验证

- 阶段 B 首次 run 在首轮被离线 ASGI startup 的默认 TaskManager 数据库路径阻塞；保留该 blocked run 与报告，不放宽 sandbox、不访问主工作区 `data/`。已消耗 1/20 轮及 1 次 Pi 调用；续跑使用新 run id `chat-analysis-coverage-resume-20261026`、`--max-rounds 19`，旧 run 不复用、不覆盖。
- 基线隔离修复 `f246a7b` 只改评测 harness/fixture：每次 `OfflineChatHarness` 把 `TASK_DB_PATH` 指向本轮 workspace，并在退出时恢复原环境；版本标识更新为 suite/harness `chat-runtime-offline-v3`、provider fixture `fixed-offline-v2`。
- 固定合成路由实际计数包含 intent、plan、answer 及研究/Web 工具轮次。19 个 case 的 `max_calls.model` 按隔离 fixture 的已观测物理调用上界更新；不放宽真实线上评测的 20 external / 10 answer-model 预算。suite fingerprint 变化，旧版本结果不得直接比较。
- 在固定 OS sandbox、无 Provider 凭据下，评测 cases/runner/report、任务库隔离及设计注册表聚焦验证 115 passed、3 warnings，`git diff --check` 通过。阶段 B loop 基线从含此评测基础修复、但尚无阶段 B 产品改动的 `main` (`5e564b7`，含 `f246a7b` 与本计划基线记录) 开始。
- 续跑 `chat-analysis-coverage-resume-20261026` 在该基线上完成 5 个提交轮；第 6 轮报 `extension_error` / `pi_error`，调用 usage 未知。加上首次 blocked run 后累计 7/20 轮尝试、7/40 Pi 调用；按每轮最多两次调用，剩余最多 13 轮且至多 26 次额外调用。分支/worktree/report 保留，未合并；原因未明前不自动重试。
- 用户要求继续后，`chat-analysis-coverage-followup-20261026` 完成4个提交轮；第5轮因回归失败停止。固定 OS sandbox 复现：模型建议时间应被忽略时，候选修改同时把用户明确但不可解析的时间误当作“未指定”，破坏澄清行为；未提交候选与报告保留。
- 后续 `chat-analysis-coverage-continue3-20261026` 的首轮因 `repo_search` 收到文件路径而返回 `path must be a directory`，无提交、无验证。启动命令中反引号触发 shell command substitution，意图中的合成例句未传给 Pi；该次仍消耗1次 Pi 调用。报告/worktree保留。
- 用户再次授权后，`chat-analysis-coverage-continue4-20261026` 完成2个 Pi 提交轮；第3轮的验证工具输入被拒绝。父级使用同一固定 OS sandbox validator、仅传规范测试路径复验 `test_chat_time.py`、`test_chat_request_resolution.py`、`test_chat_horizon_matrix.py`，89 passed、`git diff --check` 通过，并将该最小修复提交为 `0328bbd`；未读取原始错误或会话日志。Pi run 原报告仍标记 blocked，未合并。
- 累计16/20轮尝试、16/40 Pi调用；剩余最多4轮、8次调用。下一续跑必须从已验证提交 `0328bbd` 开始，并在任何工具/验证错误后停止。
- `chat-analysis-coverage-continue5-20261026` 首轮新增复合目标回归后，单次修复验证仍有1 failed、37 passed：第三季度报告时间污染行情窗口。该run无提交，未提交改动与报告保留。
- 用户批准后，父级在隔离候选分支按TDD修复：先复现6 failed、54 passed，再提交 `e1f936a`。通过固定OS sandbox的 `test_chat_time.py`、`test_chat_request_resolution.py`、`test_chat_horizon_matrix.py`：96 passed，`git diff --check`通过。修复将报告季度词从行情期限扫描中排除，保留明确滚动窗口与20交易日趋势默认。该提交仅在阶段B候选分支，未合入main。
- 续跑 `chat-analysis-coverage-continue6-20261026` 使用原预算剩余3轮：前两轮分别提交 `09d06b7`（走势请求不降级报价，103 passed、3 warnings）和 `fec8373`（趋势覆盖要求至少两个不同日期，53 passed），均通过固定OS sandbox；第3轮因 `repo_search` 把文件路径当目录导致工具拒绝，按约束停止。报告/worktree保留。原20轮预算已耗尽；调用统计20/40（历史一调用usage仍未知）；真实来源/应用回答模型请求为0。阶段B仍未完成，候选代码未合入main。
- 用户于2026-10-27授权在原20轮之外追加最多20轮（累计最多40轮/80次调用）。对当前候选能力的代码/测试检查显示：AnalysisCoverage严格数据契约、AnswerRun可选序列化、复合任务解析元数据、20交易日默认与至少双日期趋势门槛已存在；但server终态尚未生成AnalysisCoverage，任务维度未驱动来源授权/执行计划/答案综合；fixture中缺少复合披露日期/经营/估值等目标，尚无可量化的端到端多维覆盖评测。因此能力为“安全脚手架和行情趋势子集部分完成”，不满足设计目标。追加run应先建立合成多维基线，再优先完成 coverage 到来源执行/答案终态的离线闭环；不调用真实来源/回答模型，直到离线门槛通过。

---

## 文件与责任

| 文件 | 责任 |
| --- | --- |
| `webapp/chat_intent.py`、`chat_intent_analyzer.py` | 兼容地解析旧单一任务与受控多个请求任务；输出不是来源授权 |
| `webapp/chat_analysis_coverage.py`（新增） | 闭合任务 enum、coverage item/result 契约及服务端完成度推导；不存原句/推理 |
| `webapp/chat_request_resolution.py` | 多目标、默认窗口与 Scope/澄清冻结；保留旧 route/window 接口兼容 |
| `webapp/chat_policy.py`、`webapp/chat_models.py` | 按明确任务授予窄 MCP/Web families，并序列化 safe coverage |
| `webapp/execution_plan.py`、`execution_planner.py`、`execution_executor.py`、`source_runtime.py`、`source_adapters.py` | 受控复合步骤、来源可用性/调用成本、物理调用 attempts 与结果映射 |
| `webapp/server.py`、`financial_report_fetcher/rag/qa.py` | 接入coverage、模型综合与 terminal AnswerRun status；不将其他问题改写为报价兜底 |
| `tests/fixtures/chat_runtime_eval_cases.json`、`chat_runtime_eval_corpus.json` | 新版合成案例、证据与区间 fixture；不含会话文本/真实披露内容 |
| `tests/unit/test_chat_analysis_coverage.py`（新增）和现有 request/policy/plan/runtime tests | 子任务解析、最小授权、范围、coverage、来源失败、回归 |
| `scripts/run_chat_live_analysis_eval.py`（新增，保留现有 `probe_chat_live.py` 的 dry-run 语义） | 线上固定案例、临时存储、provider白名单、跨轮预算账本、脱敏聚合结果 |
| `tests/unit/test_chat_live_analysis_eval.py`（新增） | fake provider下物理请求上限、失败重试计数、隔离存储和无输出原文契约 |

---

## Task 1：建立合成多维基线和回归案例

- [ ] 在 `tests/fixtures/chat_runtime_eval_cases.json` 添加稳定 fixture ID（不带真实用户原文）：
  - 单纯最新报价（不得触发冗余全面分析）；
  - 未指明周期的个股分析（期望 20 个交易日 K 线和正确覆盖状态）；
  - 明确“今日”分析（当日和上一交易日比较）；
  - 个股走势 + 第三季度报告披露日期的复合目标（走势和披露日期必须分别回答）；
  - 业务构成/主要产品，财报营业收入/利润/现金流跨期变化，PE/PB 时点估值，显式行业/可比公司比较，事件归因/反证，资金流/市场广度；
  - 区间只有单日/不足两采样、报告未索引、行业不具可比性、MCP不可用、Web失败、事实冲突、预算刚好够/超限等负向情况。
- [ ] 每条 case 用固定假数据、清楚的 evidence IDs、日期/单位/期间和 `max_calls`；不使用真实问答、外部网络或模型自评作为 gold。
- [ ] 先用新增 case 和现有 runner 执行当前 main 基线，记录每条路由、来源 attempts、证据 IDs、终态与遗漏数；结构化结果不输出答案正文。
- [ ] 先跑 `python3 -m pytest tests/unit/test_chat_runtime_eval_cases.py tests/unit/test_chat_runtime_eval_runner.py tests/unit/test_chat_request_resolution.py tests/unit/test_chat_policy.py -q`，新增断言需在当前代码失败。

## Task 2：实现受控 AnalysisCoverage 契约

- [ ] 新建 `webapp/chat_analysis_coverage.py`：
  - `AnalysisTaskKind` 闭合集合：`quote`, `trend`, `report_disclosure`, `business`, `financials`, `valuation`, `industry`, `event`, `risk`, `breadth`, `fund_flow`；
  - `CoverageStatus` 仅 `covered`, `partial`, `unavailable`, `needs_clarification`；
  - `AnalysisCoverageItem(kind, required, status, evidence_ids, missing_reason)`：`evidence_ids` 必须为去重且非空白的安全 ID；`missing_reason` 来自固定 enum，禁止自由原始错误文本；
  - `AnalysisCoverage(version=1, items, complete)`：`complete` 由服务端根据必需项状态推导，反序列化时核对一致性；合同不能包含原始问题、搜索词、提示或 `reasoning` 字段。
- [ ] 在 `tests/unit/test_chat_analysis_coverage.py` 对 unknown 字段/enum/空 ID/重复项/状态不一致/任意路径与私有思维字段添加红测，再实现严格 parser 与 serializer。
- [ ] 在 `webapp/chat_models.py::AnswerRun` 添加可选 safe `analysis_coverage`，更新 `to_dict/from_dict`，保留历史记录兼容；增加旧 AnswerRun读取及跨会话/非安全字段拒绝回归。

## Task 3：识别复合目标并冻结 20 日默认窗口

- [ ] 在 `webapp/chat_intent.py` 保持旧 schema 的单 `task_kind`；接受 versioned extended response 的 `task_kinds` 数组，拒绝重复、未知任务和新旧字段同时产生矛盾的输出；`ChatIntentAnalysis.task_kind` 的旧读取行为保持为首个/主任务兼容属性。
- [ ] 在 `tests/unit/test_chat_intent.py` 覆盖旧单任务、复合趋势+披露日期、财报+估值和非法/矛盾输出；原 model output contract 缺字段时仍 fail closed/使用确定性 fallback。
- [ ] 在 `webapp/chat_request_resolution.py` 把模型建议与原问题词/显式 session slot 交叉校验，按用户要求抽取子目标；不扫描完整 transcript。单公司“分析/行情/走势”无窗口时设置 rolling trading-days=20；“今日”设置目标日与前一交易日比较；显式区间优先；主体不明时走现有 clarification，不自行猜股票。
- [ ] `_SOURCE_KINDS`/ResolvedRequest 以只读、可测试字段保存任务类型与冻结来源意图；兼容现有单任务 request resolution，增加边界测试保证问题中自然语言和聊天历史不能增加 Scope/权限。

## Task 4：按任务授权现有 MCP/Web/财报来源并执行复合步骤

- [ ] 在 `webapp/chat_policy.py` 为已发现的 MCP 工具增加明确闭合 family predicate：
  - company profile：仅 `get_stock_basic_info`；
  - financial statements/metrics：`get_financial_metrics`, `get_balance_sheet`, `get_income_statement`, `get_cash_flow`；
  - valuation：仅 `get_stock_indicator`；
  - industry：仅 `get_industry_chain`；
  - funds：仅 `get_fund_flow`；
  - earnings forecast 仅用户明确要求且可用时开放，不作为默认分析。
  每项必须和本轮 validated task、subject scope、runtime availability 取交集；未知 provider tool 永不进入 allowed_tools。
- [ ] 对混合任务只合并必需的最小工具 families；受 `ToolPolicy.max_calls/max_rounds/timeout` 限制，来源不可用/调用预算不足则标缺。禁止把全量 `FALLBACK_MCP_TOOLS` 或运行工具目录注入所有问题。
- [ ] 在 `webapp/execution_plan.py`、`execution_planner.py` 和 executor 对照 `AnalysisCoverageItem` 校验必需步骤、依赖、每种工具与冻结对象/期间/成本；来源步骤可以按依赖串行或去重，但 coverage 项不能被无关来源满足。需要支持复合步骤时维持明确 max-step 和 shared external-call cap。
- [ ] 将各来源返回值按现有 `SourceRuntime` / `normalize_source` 转为 `Fact` / `EvidenceArtifact` / `ToolArtifact`；估值标单位/观察日、财务标报告期间/累计或单季、行业比较标口径与对象、报告日期与报告期分开。
- [ ] 在 `tests/unit/test_chat_policy.py`, `test_execution_plan.py`, `test_execution_planner.py`, `test_execution_executor.py`, `test_source_runtime.py` 添加 fake tool-list/tool-call测试：允许项生效、unknown工具拒绝、禁用工具不授权、调用数/重试不超、发生失败仍保留coverage缺口。

## Task 5：综合答案前强制 coverage 核对

- [ ] 在 `webapp/server.py` 的普通问答终态组装路径调用纯 coverage 函数；填入每个请求子项的真实 evidence IDs 和来源状态。
- [ ] 修改 `financial_report_fetcher/rag/qa.py` 的 final synthesis 合同，使分析回答按已请求维度回应：行情区间/报告日期/业务/估值等明确分项；仅输入 verified artifacts/facts 和 safe coverage，不凭没有工具证据的输出声称覆盖。
- [ ] 必需项仍 `unavailable/needs_clarification/partial` 时，最终 AnswerRun 状态不得标 `completed`；不可删掉未知项或静默回退到 `market_quote`。失败来源给出通用固定说明，不流出原始 provider/error data。用户只问报价则保持短答案，不强行附加其他维度。
- [ ] 继续让行情引用、来源、Scope、主体、日期、单位、数值核验作为 hard blocker；已验证数值/经营事实、确定性计算、推断、假设与未知清晰区分，不把模型背景知识变成 evidence。
- [ ] 在 `tests/unit/test_chat_runtime_eval_runner.py`, `test_chat_answer_depth.py`, `test_chat_causal_synthesis.py`, `test_market_answer_evidence.py` 新增失败/coverage回归；再验证刷新恢复/取消行为无交叉影响。

## Task 6：离线门禁、两轮运行级对照与审查

- [ ] 全套新旧合成案例在离线固定 ASGI/SSE runner 执行；汇总每层 coverage、intent、source attempts、evidence/period/unit、状态和答案结构合同。工具调用多、输出变长或分类模型自评不能作为质量提升分。
- [ ] 阻断项：漏必需子问题却 completed、错误主体/日期/报告期间/单位、无来源的关键数字/事件原因、未授权 MCP、跨 Scope 证据、超外部预算、工具重试超额。
- [ ] 在干净隔离 worktree 执行固定 OS sandbox 聚焦验证（20 个 `--test-path`，不超过现有 allowlist 上限）；Pi 每轮只提交它本轮实际执行并通过的聚焦用例：

```bash
python3 -m scripts.pi_improvement.validation --worktree "$PWD" \
  --test-path tests/unit/test_chat_intent.py \
  --test-path tests/unit/test_chat_analysis_coverage.py \
  --test-path tests/unit/test_chat_request_resolution.py \
  --test-path tests/unit/test_chat_policy.py \
  --test-path tests/unit/test_execution_plan.py \
  --test-path tests/unit/test_execution_planner.py \
  --test-path tests/unit/test_execution_executor.py \
  --test-path tests/unit/test_source_runtime.py \
  --test-path tests/unit/test_source_adapters.py \
  --test-path tests/unit/test_chat_runtime_eval_cases.py \
  --test-path tests/unit/test_chat_runtime_eval_runner.py \
  --test-path tests/unit/test_chat_runtime_eval_report.py \
  --test-path tests/unit/test_chat_answer_depth.py \
  --test-path tests/unit/test_chat_causal_synthesis.py \
  --test-path tests/unit/test_market_answer_evidence.py \
  --test-path tests/unit/test_chat_verifier.py \
  --test-path tests/unit/test_chat_execution.py \
  --test-path tests/unit/test_server_api.py \
  --test-path tests/unit/test_chat_live_analysis_eval.py \
  --test-path tests/unit/test_design_registry.py
```
- [ ] 同一版本化 synthetic suite 在 loop 前/后按相同代码/fixture contract 重跑；如果 suite/harness fingerprint 变化，先更新 baseline 并报告不可直接比较项，不能伪称 score 提升。

## Task 7：构建并执行受限真实来源效果评测

**2026-10-27 实施记录**：新增 `webapp/chat_live_analysis_eval.py`、`scripts/run_chat_live_analysis_eval.py` 与
`tests/fixtures/chat_live_analysis_cases.json`（`chat-live-analysis-v1`，3 个固定 A 股合成用例）。
已实现并在固定 OS sandbox 验证：

- 白名单严格闭合：拒绝未知字段、URL/shell 字符集外的问句、非 A 股代码、非 `market|web|mcp` 来源、未知 intent、重复 id；最多 5 个用例。
- `--allow-live` 缺失时只做只读 preflight（不 import `webapp.server`、不读凭据、不发请求）；`CI` 环境与 `--account-profile production` 直接拒绝；
  凭据只从 allowlist 环境变量读取（`AI_API_KEY`/`AI_BASE_URL`/`AI_MODEL`/`DEEPSEEK_API_KEY`/`TAVILY_API_KEY`/`STOCK_DATA_MCP_CMD`），
  构造 `AIClient` 时显式传入因此不会回落读取 `config.yaml`；缺少 `AI_API_KEY` 时 fail closed。
- `LiveBudgetLedger` 在发送前预扣 source(≤20)/answer_model(≤10)，超限抛固定类别 `live_budget_exhausted` 且不触达 provider；
  超时/异常与重试同样消耗额度。叠加 `PhysicalRequestGuard` 统计真实 HTTP send，出现未记账请求即报 `live_unaccounted_request`。
- 每个用例在独立临时目录运行（`ChatStore`、`SearchUsageStore`、`TASK_DB_PATH` 均落在该目录），不读取主工作区 `data/`。
- 报告只含用例 id、终态、事件数、调用数、usage 是否有值、固定失败类别与日期；不含问句、答案、来源片段或密钥；
  未通过时 `run_suite` 在预算耗尽后立即停止后续用例。
- 固定 OS sandbox 验证 `tests/unit/test_chat_live_analysis_eval.py` + `test_design_registry.py` 40 passed；
  预检命令 `python3 scripts/run_chat_live_analysis_eval.py --cases tests/fixtures/chat_live_analysis_cases.json --account-profile non-production`
  返回 `executed=false` 且额度未消耗。


- [ ] 新建 `scripts/run_chat_live_analysis_eval.py`，只接受仓库版本化 case whitelist，不接受任意 URL、symbol list、shell command 或 provider executable；case 只覆盖公开固定 A 股代码和合成问句。真实账号 profile 必须显式为 `non-production`，CI 拒绝运行，未给出 `--allow-live` 或 `--execute` 即只做只读 preflight。
- [ ] 为聊天存储/研究记忆/RAG/cache 注入唯一临时目录；不得 import/读取主工作区 `data/` 或写入本地 8000 服务 history。case/output 全程仅进程内处理；终端与 Markdown report 只写 fixture ID、状态、cover item 数、实际 calls/usage、日期标签与固定脱敏失败类别，不写 query/answer/source snippet/API key。
- [ ] 建 `LiveEvalBudgetLedger`：原子预记每一次实际 provider request 再发请求，分项维护 `source_attempts<=20` 与 `answer_model_attempts<=10`；计入 Tencent/AkShare/stock-data MCP list/call/web search、provider 自动/手工重试和模型 tool/function call；达上限直接 raise 固定类别并停止，不再重试。若当前 SDK/runtime 无法拦截物理 attempts 或 usage hooks 不可验证，dry-run 检查失败并不调用网络。
- [ ] 在 `tests/unit/test_chat_live_analysis_eval.py` 使用 fake model/MCP/Web/Tencent验证：无 allow-live零调用、生产 profile拒绝、未知工具拒绝、prompt不读session、聊天和记忆落点均为临时目录、request在网络前计数、timeout/exception retry仍消耗预算、attempt达到 cap 后下一请求在网络前被阻止、报告不包含 query/answer/secret。
- [ ] 使用同一评测脚本分别对冻结 baseline 与 candidate 跑合成 case。脚本以固定 Git SHA 为目标、校验目标为已提交对象后执行 `git archive <sha>` 到系统临时目录；不会把 `main/data/`、配置文件或非跟踪内容复制进评测。评测进程 cwd 与 `DATA_DIR` 都落在该临时副本，ChatStore/RAG/记忆/缓存仅写该临时目录；进程完成后由 `TemporaryDirectory` 仅清理本次生成的临时树。provider 凭据只从明确 allowlist 的环境变量读取 (`AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL`, `DEEPSEEK_API_KEY`, `TAVILY_API_KEY`, `STOCK_DATA_MCP_CMD`)，不读取或复制 `config.yaml`/`.env`/本地服务的 data；需要未列出的环境变量即 fail closed。baseline SHA 取 Stage A 合入且 Stage B 代码变更前的 `main`；candidate SHA 取 loop 最终提交。baseline预算最多 **8 external + 4 answer model**，最终预算最多 **12 external + 6 answer model**；两者使用同一总计数账本，连同 targeted query 不得超过 **20/10**。实际请求/usage未能可靠计数时停止，不尝试用服务日志猜测补数。
- [ ] Live run 仅在全部离线测试通过、代码审阅和两个限额预检通过后执行。报告日期/数据即时性、Coverage与各域数据可用性；可获取模型答案只在进程内由人工观察，不保留原文。若线上数据不足、provider不在non-production profile、账户价格/usage未知或预算保护异常，保留已验证离线实现但不声称真实线上能力通过。

## Task 8：最终文档、合并与交付

- [ ] `docs/FEATURE-CATALOG.md` 更新实现入口/测试及合并短 SHA、兼容影响和离线/线上实际结果；`docs/superpowers/DESIGN-REGISTRY.md` 两阶段分别更新，A、B分别记录合并 SHA、验证命令、实时请求计数/未验证限制。
- [ ] 若功能改变问答用户体验或可用工具配置，在 `README.md` 说明多问题覆盖、20日默认与数据缺口行为；不写未合入/未验证效果。
- [ ] 主 worktree 合并前只检查 tracked/untracked summary；不得 add/reset/clean 用户 root worktree 修改或 `data/`、`reports/`。候选分支通过适用离线/线上验收后合入本地 `main`；不 push。
- [ ] 主项目本地服务若安全配置可重启，则验证 PID/cmdline/cwd 后按项目脚本重启，`/api/health`=200 并确认最新 main；只用临时 synthetic session验证 live harness，不在用户生产服务运行真实问答。
- [ ] 合并后重复适用聚焦 sandbox验证及 `git diff --check`；只有全部通过后将阶段 B标 `已实现`。离线或线上门槛失败时阶段 B保持未完成并保留 branch/worktree/report。
