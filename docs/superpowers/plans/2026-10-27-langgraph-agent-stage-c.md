# LangGraph Agent 迁移阶段 C：行情与金融领域约束

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将行情报价、走势、大盘复盘、多轮市场上下文及来源降级路径迁入 LangGraph，同时保持现有金融范围、来源预算、时点和主张核验约束。

**Architecture:** 主图根据已经冻结的 `IntentDecision`/window 进入 market subgraph；数据由既有 quote/kline/MCP/Web adapters 提供；market evidence/claim verifier 仍作为图中必须通过的 deterministic nodes。市场 API 不允许模型将行情意图改写成一般常识/无授权搜索路径。

**Tech Stack:** 阶段 A/B 的 LangGraph runtime、现有 `source_runtime.py`、`source_adapters.py`、`market_answer_evidence.py`、`chat_verifier.py`、腾讯/MCP/Web adapters。

**Spec:** `docs/superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md` §6–9、阶段 C。

## Global Constraints

- `market_quote`、`market_trend`、`market_recap` 的权威意图、证券身份、日期/交易日窗口和 ToolPolicy 由服务端确定且不可由 graph/model 扩大。
- 每个实际外部 HTTP/MCP 请求计一次预算；checkpointer replay 不得重复发已完成请求或恢复已耗尽预算。冻结行情计划预算也必须存进 graph state，恢复时不依赖当前服务配置重算。
- 市场 claim 必须经过现有事实身份、period/unit/source/lineage 核验；事件归因不能由指数涨跌替代来源正文。
- 继续复用阶段 B API/SSE projection；阶段 D 研究流程仍沿旧 handler，不能重复执行。
- Provider 验收分合成离线与受限真实请求两类，测试不可把 synthetic success 宣称为 live quality。

---

## 文件结构

- Create `webapp/agent_graph/nodes/market.py`：quote/kline/recap/overview/web-enrichment 节点及受控 subgraph。
- Modify `webapp/agent_graph/state.py`、`builder.py`、`tools.py`：增加 market window/evidence typed state 和 market subgraph route。
- Reuse `webapp/source_runtime.py`、`source_adapters.py`、`webapp/market_answer_evidence.py`、`webapp/chat_verifier.py`、`financial_report_fetcher/market/`；仅暴露公共 adapter，不复制业务逻辑。
- Modify `webapp/server.py`：启用 LangGraph 时，行情计划只由 `webapp/agent_graph/market_plan.py` 按冻结意图/范围/预算确定；为保持现有 SSE `execution_plan` 事件顺序，端点在启动 worker 前预计算，图入口节点会重新构造并逐字段校验。市场图直接调已授权的来源适配器，不调用旧 `ExecutionPlanner.plan` 或 `ExecutionExecutor.execute`；两者只保留给显式回退开关。
- Create `webapp/agent_graph/market_plan.py`、`tests/unit/test_agent_graph_market.py`（含恢复故障注入）、`tests/browser/test_chat_langgraph_market.py`。
- Extend `tests/fixtures/chat_agent_contract_cases.json` 包含报价/走势/复盘、数据缺失、归因证据负例。

## Task 1：Market intent contract 映射到图

- [x] 红测：含显式代码/名称 quote/趋势/复盘映射到匹配 subgraph；基金/非 A 股范围不自动变 A 股；时间窗口缺项触发既有澄清；conversation follow-up 只继承允许字段。
- [x] 从现有 `chat_policy.py`、`chat_request_resolution.py`、`chat_followups.py` 的确定性函数构造 router input；router 只消费冻结结果，不再让 LLM 二次决定来源类型。
- [x] 实现 market subgraph branches `quote|trend|recap|awaiting_input|blocked`，unknown intent fail-closed。
- [x] 验证 `tests/unit/test_agent_graph_market.py`、`test_chat_policy.py`、`test_chat_request_resolution.py`、`test_chat_followups.py`、`test_chat_horizon_matrix.py`；Stage C 聚焦回归最终记录于 Task 5。

## Task 2：迁移 quote/trend 的来源执行与 evidence binding

- [x] 红测：同一 frozen symbol/window 输出来自既有腾讯/K线 adapter 的 structured SourceResult；有效时点进入 evidence; missing/invalid/mismatched date 和 source error 不进入成功 Fact。
- [x] 写测试确认重复 graph resume 不重复实际 provider call；预算物理请求计数，timeout/transport uncertain 记为 unknown outcome 不盲目重试。
- [x] 新节点只调既有 provider functions，通过 `SourceRuntime` 授权、去重、预算；写入 bounded raw-safe output，不将 HTTP client 注入 state。
- [x] 将结构化数据映射成现有 `Fact`/`EvidenceArtifact`，用 `validate_market_answer_claims`/`ClaimVerifier` 做最终约束；覆盖同证券/日期冲突快照。
- [x] 聚焦验证见 Task 5；恢复/安全覆盖另见 `tests/unit/test_agent_graph_market.py` 与 `test_source_call_ledger.py`。

## Task 3：迁移 market recap 聚合 / Web attribution

- [x] 红测：指数采样、overview MCP 各自占实际 budget；overview 在预算允许时作为可选步骤调度，失败不阻断可用指数事实的综合且终态降为 partial；market source partial 保留已有事实；归因请求只有带可引用事件正文才生成归因 claim。
- [x] 实现 `indices -> optional overview -> optional web enrichment -> synthesis -> claim verification` graph dependencies；无有效来源不得调用 synthesis 生成确定性复盘结论。
- [x] 来源结果用 source_id 与 Fact/Artifact 绑定；市场覆盖 summary/as_of/fetched_at 恰当，未知时间留空且披露；重复内容不视为独立佐证。
- [x] 聚焦验证见 Task 5；无事件正文不归因回归在 `tests/unit/test_agent_graph_market.py`。

## Task 4：checkpoint/replay/预算与新图 API 接线

- [x] 在实际 graph + sqlite saver 下模拟暂停于 market source 前、source 完成后、答案合成后，关闭/重启再恢复；已成功来源不重发，物理预算和模型调用不重复。
- [x] 同 run admission/cancel 共享既有 run lease；市场图单测验证用户取消后不启动下一来源或合成，ASGI/general run admission 回归验证并发与 session/run 隔离。
- [x] server 市场路径进入 market subgraph；SSE 只投影安全状态；断开 SSE 后 worker 持续并只持久化一次的 shared ASGI 契约由阶段 B 回归覆盖。图路线失败不回退旧答案路径。
- [x] 运行 market、ASGI、refresh、run admission、run persistence 和完整 `test_server_api.py`。API 文件 12 个失败与基线 `855131b` 已知失败一致，详见任务台账。
- [x] Browser fixture quote/trend/recap、partial 状态、刷新恢复及移动端检查：`tests/browser/test_chat_langgraph_market.py`。

## Task 5：阶段 C live gate 与完成记录

- [x] 无需真实 provider 的 focused unit/ASGI/Browser 测试均通过（当前证据：697 passed、浏览器 3 passed）；`compileall`、`git diff --check`通过。Stage C 未修改依赖；共享 `system-site-packages` 的 `pip check` 有与本阶段无关的既存冲突（LlamaIndex/LangChain/OpenTelemetry 等）；干净 venv 复核因配置的 pip index 无可用 `langgraph==1.2.18` 分发包而无法创建。依赖集合未变，Stage A 已在干净环境验证过该依赖集。
- [x] 未执行 real endpoint check；本阶段未调用真实金融 Provider，不据合成 fixture 声称 live quality。
- [x] 独立 reviewer 未发现 Critical/Important；复核确认默认行情入口进入 graph、旧 planner/executor 只留显式回退开关。针对其 Minor 建议，checkpoint-backed recap 回归已断言 overview 不可用时终态 `partial`。
- [ ] 更新功能目录、设计台账和 task evidence；验证后提交 `feat: migrate market agent paths to LangGraph`。
