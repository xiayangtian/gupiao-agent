# 智能问答模型驱动的金融需求分析 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用模型在入口语义理解金融/非金融需求，并在无工具数据时沿用原金融请求作诚实降级回答，替代写死的 `QuestionRouter` 入口决策。

**Architecture:** 新增严格的 `ChatIntentAnalysis` JSON 契约和受控模型分析器；SSE worker 先获得结构化类别/对象/任务/时间，再由服务端解析证券身份、固定授权 Scope、可用工具、预算和时间上限。执行计划器只在服务端映射完成后规划；来源没有证据时仍走金融回答路径，但 prompt/verifier 限制其不得声称当前行情或公司财报事实。模型失败或 JSON 无效时不回退到旧关键词路由。

**Tech Stack:** Python 3.12、FastAPI/SSE、项目现有 AI client、pytest。

**Spec:** `docs/superpowers/specs/2026-10-15-smart-chat-intent-analysis.md`

## Global Constraints

- 金融意图分为行情分析、财报分析、其他金融知识；非金融需求拒答。
- 模型负责语义分类；服务端继续负责 Scope、来源授权、调用预算、时间窗、报告身份和事实核验。
- 行情对象可识别个股、行业、大盘、商品和境外市场；此阶段不得声称未接入的资产源已可查。
- 无行情/财报证据时不得编造当前价格、涨跌、事件或公司财报事实。
- 不保存模型思维链；模型输出只接受严格结构化字段。
- 不保留外层 `IntentRouter` 绕过入口分析决定研究超时；所有路径必须有 worker 超时硬上限。

---

## 文件结构与职责

- `webapp/chat_intent.py`：类别/对象/任务枚举、不可变数据类、严格解析和字段验证，不执行模型调用。
- `webapp/chat_intent_analyzer.py`：依赖注入的结构化模型分析器、JSON 输出和安全错误映射。
- `webapp/server.py`：SSE worker 内调用分析器；将分析映射到 `ResolvedRequest`/Scope/来源策略，处理金融无数据降级；不再用固定文本词组决定类别。
- `webapp/chat_runs.py`：若超时策略需要按模型分类调整，提供不会延长总硬上限的 deadline 更新接口。
- `webapp/execution_plan.py` / `execution_planner.py`：只增加服务端金融无来源回答合同，不让用户或模型计划扩权。
- `tests/unit/test_chat_intent.py`：schema、无效结构、模型调用与失败行为。
- `tests/unit/test_chat_policy.py`、`test_chat_request_resolution.py`：类别映射、时间/主体解析与旧关键词误判回归。
- `tests/unit/test_execution_plan.py`、`test_execution_planner.py`、`test_server_api.py`：来源权限、超时、无数据降级和 SSE 终态回归。
- `tests/fixtures/chat_intent_cases.json`：输入、可注入分析结果、预期类别/对象/澄清/能力边界。
- `docs/FEATURE-CATALOG.md` 与 `docs/MARKET-HORIZON.md`：合入后更新分类、安全边界与未接入行情对象行为。

## Task 1: 定义需求分析合同和严格解析

**Files:**
- Create: `webapp/chat_intent.py`
- Create: `tests/unit/test_chat_intent.py`

**Interfaces:**
- `ChatIntentAnalysis` 字段为 `category`, `subject_kind`, `subject_name`, `stock_code`, `task_kind`, `time_expression`, `needs_clarification`, `clarification_question`。
- `parse_chat_intent_analysis(raw: Mapping[str, Any]) -> ChatIntentAnalysis`：拒绝未知字段、未知枚举、非法代码、过长文本和互相矛盾的类别/字段组合。
- Category: `market_analysis`, `financial_report`, `financial_knowledge`, `non_financial`, `unclear`。
- Subject kind: `equity`, `industry`, `broad_market`, `commodity`, `overseas_market`, `other`, `none`。

- [ ] **Step 1: 写 schema 测试**
  - 构造结构化字典覆盖市场、财报、金融知识、非金融和不清楚类别。
  - 覆盖 subject 对象类型、6 位代码约束、必需字段、未知键、非法类型、超长名称、非金融请求携带股票代码等拒绝情形。
  - 覆盖 `分析今日a股行情`、`分析黄金近期走势`、`看看美股今天表现` 的模型结果结构，不以 parser 测试模拟关键词分类。
- [ ] **Step 2: 验证测试先失败**
  - Run: `python3 -m pytest tests/unit/test_chat_intent.py -q`
  - Expected: FAIL，因类型和解析器尚不存在。
- [ ] **Step 3: 实现不可变数据类与严格解析器**
  - 对字段集合、枚举、字符串长度和可选值逐项校验；类型非法抛出统一的 `ValueError` 子类。
  - Parser 不做证券查询、来源授权、范围扩张或模型调用。
- [ ] **Step 4: 验证 schema 测试通过**
  - Run: `python3 -m pytest tests/unit/test_chat_intent.py -q`
  - Expected: 所有 schema 测试通过。
- [ ] **Step 5: Commit**
  - Commit: `feat: define structured chat intent contract`

## Task 2: 实现模型分析器，模型失败不退回关键词分类

**Files:**
- Create: `webapp/chat_intent_analyzer.py`
- Modify: `tests/unit/test_chat_intent.py`

**Interfaces:**
- `ChatIntentAnalyzer(json_call).analyze(question: str, context: str = "") -> ChatIntentAnalysis`。
- `json_call(system_prompt: str, user_prompt: str) -> Mapping[str, Any]` 由调用者注入；分析器自身只负责 schema prompt、解析和异常归一化。
- 无效 JSON、非法结构、模型超时/异常统一返回 `ChatIntentAnalysisError`，不调用 `QuestionRouter` 作为 fallback。

- [ ] **Step 1: 增加 fake json_call 测试**
  - 断言 user question 和有界 conversation context 传入调用函数；system prompt 要求只返回 schema JSON、不得输出思维链；结构化响应按原字段解析。
  - 分别测试 JSON 解析错误、缺字段、模型异常，断言均抛出 `ChatIntentAnalysisError` 且调用次数不超过一次（模型 JSON 修复重试若保留则最多两次，并严格验证重试同一输入）。
- [ ] **Step 2: 验证分析器测试先失败**
  - Run: `python3 -m pytest tests/unit/test_chat_intent.py -q`
  - Expected: 新增分析器测试因类或方法不存在而失败。
- [ ] **Step 3: 实现可注入分析器**
  - 建立清晰的中文分类提示，要求从语义识别金融类别、资产对象、用户任务和原始时间表达，不从模型输出直接执行工具。
  - 调用方包装现有 AI client 的 JSON mode；不在测试中连接真实提供方。
- [ ] **Step 4: 验证分析器测试通过**
  - Run: `python3 -m pytest tests/unit/test_chat_intent.py -q`
  - Expected: fake model 正常和失败矩阵全部通过。
- [ ] **Step 5: Commit**
  - Commit: `feat: add model-backed chat intent analyzer`

## Task 3: 在 SSE worker 接入需求分析并替代前置固定分类

**Files:**
- Modify: `webapp/server.py`
- Modify: `webapp/chat_runs.py`（仅在按模型类别设置运行期限需要时）
- Modify: `tests/unit/test_server_api.py`
- Modify: `tests/unit/test_chat_policy.py`
- Modify: `tests/unit/test_chat_request_resolution.py`

**Interfaces:**
- `_chat_stream_impl` 在选择 `QuestionRoute`、要求公司代码、创建来源计划之前获得 `ChatIntentAnalysis`。
- 模型类别到现有 route 的映射是服务端显式白名单；股票代码用现有 symbol resolver 验证，时间表达用现有市场时间窗口解析和硬上限校验。
- 外层 `chat_stream()` 不再用 `IntentRouter.classify()` 决定是否为研究任务；worker 先用最大硬期限启动，分类后只能收紧或选择已配置的类别期限，不能重置运行开始时间或突破硬上限。

- [ ] **Step 1: 增加 API 行为测试**
  - 用 fake analyzer 对同一个 `/api/chat/stream` 返回不同类别：金融知识、非金融、市场大盘、商品/境外、财报。
  - 断言用户输入 `分析今日a股行情` 和大写版本使用同一 market route，不触发“请明确公司名称或 6 位股票代码”。
  - 断言非金融请求不启动财报/行情/Web 工具；财报请求仍受公司/报告范围校验；大盘类不被要求公司代码。
  - 断言分类模型失败产生安全错误终态，不运行旧关键词路由或工具。
- [ ] **Step 2: 跑新测试并确认失败原因**
  - Run: `python3 -m pytest tests/unit/test_server_api.py -q -k 'intent_analysis or lowercase_a_share or non_financial'`
  - Expected: 新行为用例失败，展示固定路由仍控制请求。
- [ ] **Step 3: 在 worker 前置集成分析器**
  - 把 AI client JSON 调用注入 `ChatIntentAnalyzer`；先完成 schema 解析，再生成服务端 route 和 `ResolvedRequest`。
  - 移除入口处依赖 `QuestionRouter`/`IntentRouter` 的分类分支。保留时间窗口解析、股票 identity、Scope 和白名单校验，不把这些安全校验交给模型。
  - SSE 分类期间继续由有界 worker 执行；若需要调整超时，`ChatRunControl` 的新 deadline 只允许在 worker 启动上限内选择类别时限。
- [ ] **Step 4: 跑意图与解析聚焦回归**
  - Run: `python3 -m pytest tests/unit/test_chat_intent.py tests/unit/test_chat_policy.py tests/unit/test_chat_request_resolution.py tests/unit/test_server_api.py -q`
  - Expected: 所有意图/请求解析/API 测试通过，既有授权和 Scope 断言保持有效。
- [ ] **Step 5: Commit**
  - Commit: `feat: route chat requests using model intent analysis`

## Task 4: 实现金融无数据降级、补齐矩阵、文档和最终验证

**Files:**
- Modify: `webapp/server.py`
- Modify: `webapp/execution_plan.py`
- Modify: `webapp/execution_planner.py`
- Modify: `tests/unit/test_execution_plan.py`
- Modify: `tests/unit/test_execution_planner.py`
- Modify: `tests/unit/test_server_api.py`
- Create: `tests/fixtures/chat_intent_cases.json`
- Modify: `tests/fixtures/chat_policy_eval_cases.json`（若该文件存在）
- Modify: `docs/FEATURE-CATALOG.md`
- Modify: `docs/MARKET-HORIZON.md`

**Interfaces:**
- 新增 server-owned answer-only financial fallback plan/source mode；模型执行计划器不能自行请求该模式，也不能从金融模式转成非金融。
- 无市场数据时答案提示明确声明“本轮没有取得可核验的当前行情数据”，允许一般金融分析但禁止当前数值/事件断言。
- 财报证据为空时提示缺少公司特定数据，不能输出未检索到的公司财报事实。

- [ ] **Step 1: 写失败优先的无数据回归测试**
  - fake 行情 source 返回空和不可用；断言最终回答仍属于金融请求、状态说明数据不可用、不含伪造当前价格/涨跌，并没有生成“请明确股票代码”。
  - fake 财报 retrieval 返回空；断言回答不生成公司特定营收/利润事实，仅提供资料缺失说明或通用指标解释。
  - fake `financial_knowledge` 不调用任何 retrieval/market/web provider；fake 非金融不触发最终答题模型。
  - execution plan 尝试自行选择 server-only fallback mode 时必须拒绝。
- [ ] **Step 2: 运行测试并确认红灯**
  - Run: `python3 -m pytest tests/unit/test_execution_plan.py tests/unit/test_execution_planner.py tests/unit/test_server_api.py -q -k 'no_data or financial_fallback or unsupported_asset'`
  - Expected: 新无数据/来源权限用例失败。
- [ ] **Step 3: 实现来源不足时的受控金融回答**
  - 只有服务端检测到没有匹配工具或没有已核验的相关证据时构造 fallback plan；将数据状态显式传给最终回答 prompt/verifier。
  - 对实时/当前市场事实限定为“不可核实”，对财报事实限定为“缺少公司证据”；保留普通金融知识和分析框架。
  - 保留 source error、授权拒绝、预算耗尽、非金融拒答等不同终态，不把它们伪装成成功检索。
- [ ] **Step 4: 建立意图 fixture 矩阵并跑聚焦验证**
  - fixture 至少包含 A股大小写、股票、行业、大盘、黄金、美股、财报、金融概念、非金融、模糊问题、模型错误、来源空结果。
  - Run: `python3 -m pytest tests/unit/test_chat_intent.py tests/unit/test_chat_policy.py tests/unit/test_chat_request_resolution.py tests/unit/test_execution_plan.py tests/unit/test_execution_planner.py tests/unit/test_server_api.py -q`
  - Run: `python3 -m pytest tests/unit/test_design_registry.py -q`
  - Expected: 所有聚焦测试及台账约束测试通过。
- [ ] **Step 5: 更新功能目录并检查改动**
  - 记录实现入口、关键不变量、验证路径以及“可识别不等于已接行情源”。
  - Run: `git diff --check`
  - Expected: 无空白错误；功能目录链接有效。
- [ ] **Step 6: Commit**
  - Commit: `feat: handle unsupported financial market data safely`
