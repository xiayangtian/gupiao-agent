# LangGraph 任务规划与有界补查 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. 独立 agent 必须经父会话分派并遵守阶段汇报和停止契约。

**Goal:** 新框架按问题拆任务、评估证据，并选择补查或回答，而非固定模板跑完即结束。
**Architecture:** 在阶段一多来源执行器上增加版本化任务合同、子问题覆盖评估和有限决策循环；复用现有生成、Fact/Evidence 和 AnswerRun。
**Tech Stack:** Python、LangGraph、现有模型客户端与来源 adapter、pytest。
**Spec:** `docs/agent-upgrade.md`。
**Dependency:** 阶段一 `agent-capabilities.md` 适用验证通过；此前不开始本阶段代码。
**Status:** 待确认，未实施。

## Global Constraints

- 沿用阶段一隔离、不提交/合并/push、明确禁用来源与预算边界。
- 任务最多 8 个子问题；补查最多 3 轮，每轮最多 2 个动作。
- 决策模型最多 5 次调用：初始规划一次、JSON 修正最多一次、每轮下一步决策一次。
- 所有来源沿用同一运行预算；时间受既有绝对 deadline 限制，不重新计时。
- 新任务不自动恢复未知结果，不迁移或扩大旧研究 run 的权限。

## Task 1：版本化任务合同与计划校验

Files: create `webapp/agent_graph/task_contract.py`、`webapp/agent_graph/task_planner.py`；test `tests/unit/test_graph_task_planner.py`；modify `state.py`。

Interface: `TaskContract`(schema_version=1, objective, questions)；每个 `TaskQuestion` 含 id、question、required、source_kinds、company_codes、period、deliverable。source_kinds 只能是 pdf/web/market/mcp；公司/时间必须属于本轮合同。`plan_task(question: str, *, context: Mapping[str, Any], json_call: Callable[[str], str]) -> TaskContract`。

- [ ] 写测试：简单常识不取证；单行情短路径；公司跨期比较拆为数据+计算；黄金事件拆为报道与原因支持，不能自造未接入的黄金行情能力；无效 JSON 至多修正一次。
- [ ] 写越界测试：模型增加未请求公司、伪造来源、超过 8 子问题、重复 ID、超长字段都拒绝；模型无权变更 budget 或开关。
- [ ] 运行 `python -m pytest tests/unit/test_graph_task_planner.py -q` 取得红测，再实现 dataclass、严格解析和安全模板/澄清出口。字段限制：ID≤64 字符、子问题≤500、目标≤1000、整个计划 UTF-8≤16KiB。
- [ ] 将任务结构放入独立版本字段；旧 checkpoint 缺该字段继续走原契约，不尝试猜测升级。保存的仅为结构化计划，不保存隐式思维过程。

## Task 2：证据覆盖评估与受限下一步

Files: create `webapp/agent_graph/task_coverage.py`、`webapp/agent_graph/task_decision.py`；test `tests/unit/test_graph_task_coverage.py`、`tests/unit/test_graph_task_decision.py`。

Interface: `evaluate_coverage(task: TaskContract, evidence: Mapping[str, Any]) -> tuple[QuestionCoverage, ...]`，状态为 supported/partial/missing/conflict，含 evidence_ids 和 reason_codes。`choose_next_action(*, task: TaskContract, coverage: tuple[QuestionCoverage, ...], context: Mapping[str, Any], json_call: Callable[[str], str]) -> TaskAction`，kind 仅 collect/synthesize/clarify/stop。collect 动作最多两个，格式复用阶段一执行器的 ExecutionStep。

- [ ] 先写行为测试：成功空响应仍 missing；不同时期不能填同一缺口；价格涨跌不能支持原因；冲突不自动算 resolved；网页证据标注“报道指出”与已核实数据区分。
- [ ] 模型只提出证据与子问题的关联、缺口优先级及动作；服务端验证 evidence_id 存在、主体/期间匹配、来源可用、动作未重复。模型自报 confidence 不能覆盖确定性约束。
- [ ] 写行动测试：必要缺口优先于可选丰富；未知公司需要 clarify；无可用来源选择 partial 综合；明确禁用来源不可 collect；不得按证据总条数选择继续。
- [ ] 新测试先红后绿；评估结果必须包含可审计的 reason_codes，禁止在最终 UI 展示完整内部 prompt。

## Task 3：接入图循环与统一输出

Files: create `webapp/agent_graph/nodes/task.py`；modify `builder.py`、`state.py`、`server.py` 和必要的 synthesis 模块；test `tests/unit/test_agent_graph_task_loop.py`、`tests/unit/test_server_api.py`。

Graph: plan_task → assess_coverage → choose_next → collect/clarify/synthesize/stop；collect 后重新评估；synthesize 后 verify 并 finalize。collect 使用阶段一 `execute_source_step`，不可另建 SourceRuntime。

- [ ] 写流程红测：首轮只有价格→补查报道→有支持地回答；PDF+新闻→两类证据支持不同子问题；简单知识跳过计划/取证循环；必要来源缺失给部分答案。
- [ ] 写停止红测：3 轮耗尽、同查询去重、模型重复请求、增加无关证据无增益、超时、取消、source unknown；均不可再启动后续来源或重新分配额度。
- [ ] 无增益定义为：上一轮没有新增与任一未解决子问题相关的 evidence_id，且没有冲突状态改善。证据数量增加但问题覆盖不变时也停止。
- [ ] 实现运行状态：decision_calls、collection_rounds、executed_request_hashes、coverage、stop_reason；严格校验 checkpoint 尺寸和 JSON 类型，未知版本拒绝执行。取消沿用协作语义，不承诺中断在途同步调用。
- [ ] 最终综合仅消费当前 run 的有界证据与覆盖摘要，禁用工具；已有确定性数值/期间核验继续执行。答案分出结论、证据支持与限制，不把缺口列表直接当用户答案。
- [ ] AnswerRun 只增加可选版本化 task_summary；旧记录兼容，不在旧 ResearchRun 中塞入不合法状态。显式新研究请求可以进入任务图，但旧研究恢复仍走原图；新任务暂停后通过普通新轮次追问继续，不宣称原地自动恢复。
- [ ] 运行新用例与阶段一回归；查看最终图结构和 spy，证明没有隐式调用旧 answer_stream 或第二套开放工具循环。

## Task 4：能力收益评测与交付

Files: create `tests/fixtures/agent_task_cases.json`、`tests/unit/test_agent_task_cases.py`；记录 `docs/agent-reasoning-progress.md`。

- [ ] 固定至少 12 个离线场景：常识、今日 A 股、个股走势、黄金归因、PDF、PDF+新闻、行情+新闻、MCP 基本面、跨期比较、可选来源失败、必要来源失败、无增益；另加明确禁用、取消、预算与上下文展示追问负例。
- [ ] 同一组合成来源与模型脚本比较阶段一与阶段二。断言单来源无必要额外取数；缺口案例覆盖改善；不相关证据不刷分；重复 dispatch 为零；停止严格受限；缺失必要证据不能 completed。
- [ ] 评测同时保存来源调用数、决策/综合模型调用数、子问题覆盖、答案支持检查和 stop_reason；不只统计成功率或工具调用次数。先完成这些确定性证据，再做少量真实 smoke。
- [ ] 在新端口浏览器检查复杂问题的进度、partial、来源和历史重开；若修改展示，先用 UI 技能复核，再做 desktop/tablet/mobile browser_qa，不扩到无关全站矩阵。
- [ ] 记录真实提供方日期、run_id、费用性调用次数、覆盖限制和错误。真实市场数据缺失不能通过放宽事实核验伪造验收成功。
- [ ] 运行相关 pytest、compileall、git diff --check；实际证据回写阶段状态。完成分支测试后等待用户授权提交/合入；未经合入不更新功能目录为已交付，不将本升级完成等同 Stage D 总验收完成。
