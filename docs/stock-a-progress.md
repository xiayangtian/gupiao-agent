# 股票分析判断能力 A：实施进度

日期：2026-11-12。任务：TASK-20261112-005。

## 当前状态：A 阶段实施中，尚未交付

用户已确认 A/B 计划。遵循 A 计划 Task 1，未创建功能分支、未修改产品代码、未执行真实模型请求。

- 当前根目录为 detached HEAD `1fc4b15`；存在大量既有未提交和未跟踪内容。
- 本地 `main` 在 `.worktrees/main-chat-clarification-options`，HEAD 为 `44610c7`，是当前 detached HEAD 的后代。该 worktree 包含用户数据链接及保留目录，不能清理或覆盖。
- `main` 与根目录相关入口差异显著：`webapp/server.py`、`webapp/chat_models.py`、`webapp/chat_request_resolution.py`、`financial_report_fetcher/rag/qa.py` 共 2266 行新增、271 行删除；main 已含 `webapp/agent_graph/` 调度。此前设计与计划入口主要依据根目录代码检查，不能假定 main 具有相同执行链路。
- `http://127.0.0.1:8000` 健康接口可访问，进程 PID 9535，cwd 为 main worktree；该 worktree 的 `data` 链接指向根目录 `data`。健康接口返回 `started_at=2026-11-11T15:35:51`、`index_ready=false`，未提供运行代码 SHA；不能仅凭 cwd 推断进程加载的实际版本或案例实际由该进程生成。模型名称未核实，不读取或记录密钥。
- 另有 8011/8012 uvicorn 进程记录，但健康接口当前不可访问；8012 的 cwd 为 `/private/tmp/gp-stage-d-preview.PTkPhT`，不能视为当前用户服务。
- `agent-capabilities-task1-KzerxX` 包含大量既有未提交源码与测试变更，不作为本任务自动合并基线。
- `tests/unit/test_design_registry.py` 在本文任务登记前后均有既有 2 项失败、7 项通过：`trusted-report-metadata-design.md` 未登记，未完成索引排序与测试规则不符。无关历史文件未调整。

## 停点

用户已确认以 main 创建分支并在验证后合入；隔离分支 `feat/stock-analysis-a` 位于 `.worktrees/stock-analysis-a`，基线 `44610c7`。聚焦基线 `python3 -m pytest tests/unit/test_chat_answer_depth.py tests/unit/test_chat_followups.py tests/unit/test_chat_causal_routing.py -q`：45 passed。

main 的功能目录及代码表明：行情默认 AgentGraph，已实现回答深度、主动网页补查、AnalysisCoverage、数值核验观察模式，以及部分来源缺失不再无条件替换完整回答。原计划 Task 4/5 中部分工作已存在或与现有核验策略冲突，需复用而非重做；在确认适配后再按 TDD 修改。

用户已确认适配。修订范围：1. 先用脱敏样例在 AgentGraph 主路径及旧回退路径复现首轮和追问，确定缺口；2. 在现有 depth/coverage/market claim 合同上增强有依据的主判断与短追问证据承接，不平行建立未经验证的新框架；3. 只在已证实的问题分支局部修复与增强规则兜底，保留行情终态门禁与现有数值观察模式；4. 聚焦回归和真实模型评测后本地合入。B 仍依赖 A 验收，再以 main 实际财报管线细化。

目前已在隔离分支以 TDD 增强指数规则降级：对相同起止日及采样粒度的指数，输出相对强弱或涨跌分化的简短判断；不比较不同窗口，忽略失败来源。增强分析深度提示，要求明确判断、按证据排序解释、说明失效条件，移除行情提示中仅在明确问原因时才分析的限制。短追问“分析下原因”在有可信的大盘前轮窗口时，解析为前轮大盘和冻结窗口；这只是路由与窗口承接，尚未实现历史 Fact/来源链承接，也未证明生成质量。

先观察新增测试失败，再通过。系统 python3 缺少 langgraph；改用 main 既有 `.venv/bin/python`，相关路由、问答、核验及 AgentGraph/ASGI 测试 293 passed；`git diff --check` 通过。尚未完成用户案例的 AgentGraph 双轮端到端复现、追问证据承接、模型质量验收及合入。

第二批：`fd315e0` 在缺事件证据时保留由当前指数支持的分化判断，仍不调用模型猜测原因；`5ad2996`、`94234e4` 新增内部历史事实选择与会话来源校验，仅组件级能力，尚未接入 AgentGraph 问答。聚焦测试 348 passed，未做真实模型质量验收。A 仍在实施中，B 待实现。

2026-11-17：`ccf6e2d` 增加版本化判断合同、可选会话字段与来源 ID 检查；`60d98c3`、`8bba8df` 修复问答图和旧检查点兼容。模型提出的判断默认尚未通过质量核验。聚焦测试 308 passed，新增引用边界测试 2 passed；该合同尚未连接实际生成、追问和质量审阅，也未做真实模型验收，A 和 B 均未完成。

不得将本工作区未提交的设计/计划/台账整文件覆盖 main 现有版本；需要时仅迁移本任务精确条目，保留其他项目的已合入信息。
