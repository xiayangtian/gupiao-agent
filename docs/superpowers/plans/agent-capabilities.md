# LangGraph 多来源能力 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. 如继续采用用户此前要求的独立 agent，由父会话授权分派并逐任务审查，不允许自动并发写同一目录。

**Goal:** 在 LangGraph 内恢复 WebSearch、行情/MCP 和 PDF，并支持同一问题组合来源。
**Architecture:** 请求边界统一能力与权限语义；图内调度取证，沿用 SourceRuntime 和现有适配器；集中综合及核验，不回退旧 Agent。
**Tech Stack:** Python、LangGraph、FastAPI、现有 SourceRuntime、pytest、浏览器工具。
**Spec:** `docs/agent-upgrade.md`。
**Status:** 待确认；下面均为预期实现与验证，不是已执行证据。

## Global Constraints

- 保留 Stage D 所有未提交改动；不修改正在运行的 8012 快照。
- 不提交、合并、push；真实提供方仅有限 smoke；配置与测试产物不进 Git。
- 明确禁用来源继续生效；不绕过工具白名单和预算；历史 run 不扩权。
- 不要求完成研究持久授权体系，不宣称自动崩溃恢复或生产 broker 已接通。
- 先取得行为红测；缺 import/fixture 的失败不能代替行为失败。

## Task 1：隔离基线与实际故障定位

Files: 原工作区只读；新隔离目录的 `docs/agent-capabilities-progress.md`；`tests/unit/test_server_api.py`、`tests/unit/test_agent_graph_routing.py`。

- [ ] 保存原分支 HEAD、tracked diff、未跟踪源码哈希，排除 data/reports/cache/config/logs；创建独立分支并应用源码快照，不改变原工作区。
- [ ] 用已知解释器检查 requirements、pip check、langgraph store 导入；建立专用运行环境，安装 requirements 中已有的 fastembed，实际初始化 embedding 模型。依赖/模型失败则记录具体阻塞，不用健康接口冒充 PDF 可用。
- [ ] 以合成 transport 复现“今日行情”“黄金为什么大跌”“财报为什么利润下降”。逐边界记录：解析意图、原始请求开关、范围来源、规划能力、最终 graph route；不输出凭据或历史正文。
- [ ] 写 3 个入口回归：模拟可用来源，断言没有通用 route-blocked、预期来源确实调用且留下来源记录。先在当前实现运行并保存失败断言；若某案例已绿，改用真实失败请求结构复现，而非捏造红测。
- [ ] 进度文件明确根因与涉及分支；如果与设计假设不同，先修订计划再编码。

## Task 2：统一请求能力，不在执行时临时扩权

Files: create `webapp/agent_graph/request_contract.py`；modify `webapp/server.py`、`webapp/chat_request_resolution.py`、`webapp/agent_graph/routing.py`；test `tests/unit/test_graph_request_contract.py`。

Interface: `build_source_contract(scope: Scope, intent: IntentDecision, availability: ToolAvailability, *, web_enabled: bool, mcp_enabled: bool) -> tuple[Scope, ToolPolicy]`。输入开关先在 server 请求边界解析出显式语义；仅新请求调用，历史恢复不调用。ToolAvailability 沿用 `chat_policy.py` 的实际类型。

- [ ] 添加参数化测试：默认来源、显式关闭 web、use_mcp=false、部署无 key、无 PDF、单公司范围、历史恢复。断言 scope/policy 一致且不存在静默跨公司扩展。
- [ ] 运行 `python -m pytest tests/unit/test_graph_request_contract.py -q`，记录行为红测。
- [ ] 在实际缺陷边界生成一次权威合同，删除本路径重复的来源权限 patch；路由不再因历史 local_only 默认误拒绝已启用外部能力。
- [ ] 重跑 Task 1 的三个入口案例，加跑 `test_chat_policy.py`、`test_chat_request_resolution.py`、`test_agent_graph_routing.py`；显式禁用负例必须保留。

## Task 3：图内统一多来源执行

Files: create `webapp/agent_graph/source_dispatch.py`、`webapp/agent_graph/nodes/multisource.py`；modify `builder.py`、`state.py`、`server.py` 与必要的行情节点；test `tests/unit/test_agent_graph_multisource.py`。

Interface: `execute_source_step(step: ExecutionStep, *, services: Mapping[str, Any]) -> SourceResult`，复用 `ExecutionStep` 与 `SourceResult`；本地检索适配为 local SourceResult，传递 retrieval_hits。services 绑定本轮唯一 SourceRuntime、现有行情 adapter、RagQA.retrieve 和白名单 MCP 执行入口，不接受客户端 executor。

Graph: validate_request → execute_source_step → （下一步或 synthesize）→ verify → finalize。source_results 只保存有界投影；不要直接向 checkpoint 填任意原始供应商响应。

- [ ] 添加单来源 web/market/PDF/MCP、PDF+web、market+web 的测试：断言实际 adapter 调用序列、同 run 证据聚合、综合仅一次且综合阶段工具零调用。
- [ ] 添加失败与费用测试：可选 web 失败保留行情结论；必要 PDF 缺失不可编造公司事实；MCP 文本只作 reference；聚合行情步骤按既有 cost 计费，不重复 reserve；重复 query 不二次 dispatch。
- [ ] 先运行上述新测试确认失败，再实现最小 dispatcher、来源节点与 builder；server 仅装配服务与入口，不继续把核心循环堆入大文件。
- [ ] 单行情沿用现有专用图；混合模式复用行情取证/投影，不嵌套执行整套“取证+综合”造成双回答。保留既有报价/K线/复盘与图表不变量。
- [ ] 新普通/混合路径接入；原显式研究 run 继续按原契约处理，阶段二完成前不声称旧研究恢复已经支持新任务结构。
- [ ] 新用例与既有 `test_source_runtime.py`、`test_source_adapters.py`、`test_agent_graph_market.py`、`test_agent_graph_rag.py`、`test_agent_graph_tools.py`、`test_agent_graph_verification.py`、相关 server 路由回归一起运行；失败逐项定位。

## Task 4：真实体验与阶段验收

Files: `docs/agent-capabilities-progress.md`；必要时修改运行依赖说明，不改既有功能交付声明。

- [ ] 创建独立运行数据和新端口，复用配置但不回显凭据；禁用无关资讯调度；运行 snapshot 校验值必须与被测分支源码一致。
- [ ] 在临时 PDF 上真实执行摄取和定向检索，确认有索引 chunks/命中且无 fastembed 异常；不复制或重建用户真实数据库。
- [ ] 合成模型/来源的真实 SSE 入口覆盖 Task 3 全部来源，区分 HTTP 200 与最终 AnswerRun.status；重开会话保留来源与 partial 状态。
- [ ] 仅少量真实 smoke：今日 A 股、黄金原因、已索引财报、财报+新闻。保存 run_id、日期、提供方、实际调用次数、状态和失败码；不得为追求 completed 反复付费重试。
- [ ] 浏览器检查新测试 URL 的提问、进度、答案、来源及重开；不默认跑全量套件。如有 UI 改动，执行 UI 技能和 desktop/tablet/mobile browser_qa；记录 console/errors/network。
- [ ] 执行 `python -m compileall -q webapp`、`git diff --check`；记录实际命令与结果。阶段一通过只代表能力接通；请求用户体验，不合并、不替换 8012、不宣称阶段二或 Stage D 完成。
