# LangGraph Agent 迁移阶段 C：行情与金融领域约束

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将行情报价、走势、大盘复盘、多轮市场上下文及来源降级路径迁入 LangGraph，同时保持现有金融范围、来源预算、时点和主张核验约束。

**Architecture:** 主图根据已经冻结的 `IntentDecision`/window 进入 market subgraph；数据由既有 quote/kline/MCP/Web adapters 提供；market evidence/claim verifier 仍作为图中必须通过的 deterministic nodes。市场 API 不允许模型将行情意图改写成一般常识/无授权搜索路径。

**Tech Stack:** 阶段 A/B 的 LangGraph runtime、现有 `source_runtime.py`、`source_adapters.py`、`market_answer_evidence.py`、`chat_verifier.py`、腾讯/MCP/Web adapters。

**Spec:** `docs/superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md` §6–9、阶段 C。

## Global Constraints

- `market_quote`、`market_trend`、`market_recap` 的权威意图、证券身份、日期/交易日窗口和 ToolPolicy 由服务端确定且不可由 graph/model 扩大。
- 每个实际外部 HTTP/MCP 请求计一次预算；checkpointer replay 不得重复发已完成请求或恢复已耗尽预算。
- 市场 claim 必须经过现有事实身份、period/unit/source/lineage 核验；事件归因不能由指数涨跌替代来源正文。
- 继续复用阶段 B API/SSE projection；阶段 D 研究流程仍沿旧 handler，不能重复执行。
- Provider 验收分合成离线与受限真实请求两类，测试不可把 synthetic success 宣称为 live quality。

---

## 文件结构

- Create `webapp/agent_graph/nodes/market.py`：quote/kline/recap/overview/web-enrichment 节点及受控 subgraph。
- Modify `webapp/agent_graph/state.py`、`builder.py`、`tools.py`：增加 market window/evidence typed state 和 market subgraph route。
- Reuse `webapp/source_runtime.py`、`source_adapters.py`、`webapp/market_answer_evidence.py`、`webapp/chat_verifier.py`、`financial_report_fetcher/market/`；仅暴露公共 adapter，不复制业务逻辑。
- Modify `webapp/server.py`：阶段 C route 进入 graph，不再运行旧 execution planner/executor。
- Create `tests/unit/test_agent_graph_market.py`、`test_agent_graph_market_recovery.py`、`tests/browser/test_chat_langgraph_market.py`。
- Extend `tests/fixtures/chat_agent_contract_cases.json` 包含报价/走势/复盘、数据缺失、归因证据负例。

## Task 1：Market intent contract 映射到图

- [ ] 红测：含显式代码/名称 quote/趋势/复盘映射到匹配 subgraph；基金/非 A 股范围不自动变 A 股；时间窗口缺项触发既有澄清；conversation follow-up 只继承允许字段。
- [ ] `python3 -m pytest tests/unit/test_agent_graph_market.py -q` 确认 market router 还未接图。
- [ ] 从现有 `chat_policy.py`、`chat_request_resolution.py`、`chat_followups.py` 的确定性函数构造 router input；router 只消费冻结结果，不再让 LLM 二次决定来源类型。
- [ ] 实现 market subgraph branches `quote|trend|recap|awaiting_input|blocked`，unknown intent fail-closed。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_market.py tests/unit/test_chat_policy.py tests/unit/test_chat_request_resolution.py tests/unit/test_chat_followups.py tests/unit/test_chat_horizon_matrix.py -q`。

## Task 2：迁移 quote/trend 的来源执行与 evidence binding

- [ ] 红测：同一 frozen symbol/window 输出来自既有腾讯/K线 adapter 的 structured SourceResult；有效时点进入 evidence; missing/invalid/mismatched date 和 source error 不进入成功 Fact。
- [ ] 写测试确认重复 graph resume 不重复实际 provider call；预算物理请求计数，timeout/transport uncertain 记为 unknown outcome 不盲目重试。
- [ ] 新节点仅调既有 provider functions，通过 `SourceRuntime` 授权、去重、预算；写入 bounded raw-safe output，不将 HTTP client 注入 state。
- [ ] 将结构化数据映射成现有 `Fact`/`EvidenceArtifact`，用 `validate_market_claims`/`ClaimVerifier` 做最终约束；覆盖同证券/日期冲突快照。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_market.py tests/unit/test_market_answer_evidence.py tests/unit/test_source_runtime.py tests/unit/test_source_adapters.py tests/unit/test_chat_facts.py tests/unit/test_chat_verifier.py -q`。

## Task 3：迁移 market recap 聚合 / Web attribution

- [ ] 红测：指数采样、overview MCP 各自占实际 budget；budget 不足时 required/optional semantics 产生正确状态；market source partial 保留已有事实；归因请求只有带可引用事件正文可生成归因 claim。
- [ ] 实现 `indices -> optional overview -> optional web enrichment -> synthesis -> claim verification` graph dependencies；无有效来源不得调用 synthesis 生成确定性复盘结论。
- [ ] 来源结果用 source_id 与 Fact/Artifact 绑定；市场覆盖 summary/as_of/fetched_at 恰当，未知时间留空且披露；重复内容不视为独立佐证。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_market.py tests/unit/test_execution_market_recap.py tests/unit/test_chat_causal_routing.py tests/unit/test_chat_named_index_causal.py tests/unit/test_chat_causal_synthesis.py tests/unit/test_market_answer_evidence.py -q`。

## Task 4：checkpoint/replay/预算与新图 API 接线

- [ ] 在实际 graph + sqlite saver 下模拟暂停于 market source 前、source 完成后、answer 前，关闭/重启再恢复；已成功来源不重发，预算值不增加。
- [ ] 同 run 并发resume/cancel race 仅允许一个活跃执行 lease；用户取消后不启动下一个 provider node；不同session/run隔离。
- [ ] server 的市场路径进入 market subgraph；所有 internal graph events 只经 safe projection；断开 SSE 后 worker 持续运行并写 AnswerRun 一次。
- [ ] 运行 `python3 -m pytest tests/unit/test_agent_graph_market_recovery.py tests/unit/test_chat_refresh_recovery.py tests/unit/test_chat_run_admission.py tests/unit/test_chat_runs.py tests/unit/test_server_api.py -q`。
- [ ] Browser fixture检查 quote/trend/recap 的事件顺序、来源区、partial限制、刷新恢复及错误提示：`python3 -m pytest tests/browser/test_chat_langgraph_market.py -q`。

## Task 5：阶段 C live gate 与完成记录

- [ ] 无需真实 provider 的 focused unit/ASGI/Browser 测试全部通过；`python3 -m compileall -q webapp financial_report_fetcher`、`python3 -m pip check`、`git diff --check`通过。
- [ ] 若执行 real endpoint check，使用现有受限 live evaluation harness、合成/公开 query、明确的单次预算；先检查配置且不得使用存档私人会话。记录物理 send 与 provider result；额度不足/来源中断如实保留失败。
- [ ] 只有所有行情 Agent 入口进入 graph、硬金融 contract 零回归、无绕过旧 executor，阶段 C 才标完成；live quality 不足另记实际限制，不以 graph migration 隐藏。
- [ ] 更新功能目录、设计台账和 task evidence；commit `feat: migrate market agent paths to LangGraph`。
