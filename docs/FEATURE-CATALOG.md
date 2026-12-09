# 功能目录

> **用途：** 让后续迭代能从“用户可见能力”快速定位到当前代码、契约、测试和变更原因，而不是仅靠提交日志猜测。  
> **适用范围：** 已合入 `main` 的功能；未合入分支的设计和实现不得写成既有能力。

## 使用方式

1. 先按下表找到要修改的功能；阅读其“实现入口”“不变量”和“验证”。
2. 再打开关联的设计/计划，了解为何采用当前方案。
3. 每次功能变更验证并合入后，执行者自动更新本目录中受影响功能的“最近变更”；若入口、契约或不变量改变，也同步更新对应字段。

本目录是**导航与维护索引**，不是实现真相来源：最终以 `main` 上的代码、测试和 API 为准。已确认设计的执行状态仍以 [方案设计台账](superpowers/DESIGN-REGISTRY.md) 为准。

## 功能总览

| 功能 | 用户能力 | 实现入口 | 验证入口 | 最近变更 |
| --- | --- | --- | --- | --- |
| [可信报告元数据 D1 登记内核](#trusted-metadata-d1-kernel) | 独立内核，不接入在线问答 | `financial_report_fetcher/trusted_metadata.py`、`financial_report_fetcher/trusted_metadata_models.py` | `tests/unit/test_trusted_metadata_{faults,locators,models,schema,transactions}.py` | `16cdeff`：建立可信登记与审计内核，合成 SQLite 聚焦验证 102 passed；不改变现有在线路径 |
| [可信报告元数据 D2 本机确认](#trusted-metadata-d2-local) | 固定部署、单文件终端确认、检查和撤销；不接检索 | `financial_report_fetcher/trusted_metadata_cli.py`、`trusted_metadata_deployment.py`、`trusted_metadata_files.py`、`trusted_metadata_preflight.py` | `tests/unit/test_trusted_metadata_*.py` | `00eaa61`：安全单文件声明及绑定完整意图的崩溃恢复；独立归档禁网合成测试 178 passed |
| [可信索引 D3a 发布权威](#trusted-index-d3a) | 内部 SQLite 登记内核；不构建或暴露索引 | `financial_report_fetcher/trusted_index_models.py`、`trusted_index_schema.py`、`trusted_index_authority.py` | `tests/unit/test_trusted_index_*.py`、`test_trusted_metadata_*.py` | `2db1332`：显式 v2 升级及发布事务；独立归档禁网合成测试 224 passed |
| [可信索引 D3b 页级候选](#trusted-index-d3b) | 内部候选构建，不发布、不接检索 | `financial_report_fetcher/trusted_index_candidate.py`、`trusted_index_process.py`、`trusted_index_document_embed.py` | `tests/unit/test_trusted_candidate_*.py` | `adf8869`：固定字节、物理页切片和禁网 worker；合入后独立归档聚焦测试 268 passed，真实模型未验收 |
| [财报发现、下载与预览](#report-download) | 查询公司、下载本地 PDF、在浏览器预览 | `datasource.py`、`downloader.py`、`webapp/server.py` | `test_downloader.py`、`test_download_flow.py` | 见设计台账登记证据 |
| [证据化财报分析](#evidence-analysis) | 对单份财报生成可回溯分析、事实和证据 | `analysis_pipeline.py`、`evidence/`、`facts.py` | `test_analysis_pipeline.py`、`test_evidence_*.py` | 见设计台账登记证据 |
| [分析阅读、历史与可视化](#analysis-reading) | 渐进式主题阅读、历史报告、财务结构图表 | `analysis_workflow.js`、`analysis_visualizations.js`、`history.py` | `test_progressive_analysis_ui.py`、`test_visualizations.py` | `17e4dab`、`1107509` |
| [RAG 知识库与检索](#rag) | 手动加入报告、本地 Qwen3 或 FastEmbed 检索、可选重排序 | `financial_report_fetcher/rag/ingest.py`、`financial_report_fetcher/rag/qwen_embedding.py`、`financial_report_fetcher/rag/qa.py` | `test_rag_*.py`、`test_qwen_*.py` | `6906a3d`、`5305ef3`：手动空库及本地模型，保留旧库 |
| [可信智能问答](#trusted-chat) | 多轮聊天、明确澄清场景提供可点击选项、受限研究计划、研究工作台、研究纪要导出、离线质量观测与运行级评测、检索证据窗口与上下文预算、冻结范围与时间、运行级来源授权/预算/去重、证据持久化与诚实失败状态、普通自然语言数值核验观察模式（默认不因 `unsupported_numeric_claim` 或缺少证据单独屏蔽候选，结果保持 partial）与期间核验、来源链接、短期行情正文表格、多指数相对走势与个股原价折线图、上下文展示追问及 WebSearch 查询词溯源、会话历史、标题稳定会话 ID 一键复制与 session ID 反馈定位（历史列表隐藏 ID）、授权补充财报、受限未检索常识回答、按任务选择简洁/分析型/研究型回答深度与离线深度评测、分析/研究任务授权且预算允许时主动 WebSearch 补充资讯并保留失败降级、五级困难金融运行评测和人工复核包、异步执行/进度/协作取消、SSE断线不自动取消且刷新后只读恢复原run与持久化答案、行情回答数字证据核验（quote/trend/recap）、行情缺省 A 股/今日及多轮槽位补全、助手回答安全富结构呈现、仅智能问答的个人记忆与相关问答个性化；行情 quote/trend/recap 默认由 LangGraph 执行并可通过显式开关回退 | `webapp/agent_graph/market_plan.py`、`webapp/agent_graph/nodes/market.py`、`webapp/agent_graph/`、`webapp/source_call_ledger.py`、`webapp/chat_scope.py`、`chat_policy.py`、`webapp/chat_answer_depth.py`、`chat_facts.py`、`chat_verifier.py`、`webapp/chat_followups.py`、`chat_request_resolution.py`、`execution_plan.py`、`execution_planner.py`、`webapp/chat_runs.py`、`webapp/source_runtime.py`、`source_adapters.py`、`chat_execution.py`、`webapp/execution_executor.py`、`webapp/evidence_identity.py`、`webapp/research_*.py`、`webapp/chat_evaluation.py`、`webapp/chat_runtime_eval_cases.py`、`webapp/chat_runtime_eval_runner.py`、`webapp/chat_runtime_eval_report.py`、`webapp/chat_retrieval_window.py`、`webapp/chat_context_budget.py`、`scripts/run_chat_evaluation.py`、`scripts/run_chat_runtime_evaluation.py`、`scripts/probe_chat_live.py`、`financial_report_fetcher/rag/qa.py`、`webapp/static/app.js`、`webapp/static/chat_rendering.js`、`webapp/static/chat_market_charts.js`、`webapp/static/style.css` | `test_chat_*.py`（含 `test_chat_refresh_recovery.py`、`test_chat_refresh_recovery_ui.py`、`test_chat_causal_routing.py`、`test_chat_named_index_causal.py`、`test_chat_causal_synthesis.py`）、`test_market_answer_evidence.py`、`test_chat_runs.py`、`test_execution_executor.py`、`test_source_runtime.py`、`test_source_adapters.py`、`test_rag_context.py`、`test_research_*.py`、`test_evidence_identity.py`、`test_rag_policy_m2.py`、`test_chat_source_runtime.py`、`test_chat_reliability_p2.py`、`test_chat_reliability_p3.py`、`test_chat_runtime_eval_*.py`、`test_chat_retrieval_window.py`、`test_chat_context_budget.py`、`test_chat_live_probe.py`、`test_chat_trust_flow.py`、`test_research_agent_flow.py`、`test_research_workspace_flow.py`、`test_chat_memory.py`、`test_chat_memory_error_privacy.py`、`test_chat_memory_preference_recall.py`、`test_chat_memory_service.py`、`test_chat_memory_store.py`、`test_chat_memory_wiring.py`、`test_agent_graph_*.py`、`test_source_call_ledger.py`、`test_chat_langgraph_asgi.py` | `8044d4c`：SSE断开不再取消已准入问答worker，刷新后按session轮询原run并恢复持久化答案，保护session隔离与显式取消；行情因果问题（含具名指数）路由到WebSearch，只有可引用事件正文才调用模型归因，无证据时生成前返回“无法确认归因”，不把点位涨跌当因果。最终聚焦OS sandbox验证309 passed、3 warnings；Browser QA `http://127.0.0.1:8798/#/chat` desktop/tablet/mobile 无console/page errors，直接检查请求均200，QA汇总另报告1条无明细4xx；只用隔离合成fixture。只读Reviewer verdict OK。`3cd7deb`：不明确的金融意图和其他已枚举多选澄清返回结构化选项；聊天提供可点击按钮，选择会带回原问题继续提交。聚焦回归 253 passed、1 deselected；Browser QA `http://127.0.0.1:8791/#/chat` desktop/tablet/mobile 无 console/page errors，按钮在桌面/390px 手机可操作且无横向溢出。`1db656a`：仅 market_quote/trend/recap 使用结构化行情主张，服务端绑定本轮可见来源/Facts 并核验主体、窗口、单位、数值与派生 lineage；行情正文在终态验证后发布，财报/web 行为不变。聚焦回归 383 passed；未推送远端。`4d79eb8`：短期行情正文表格；`03df820`：第四阶段运行级离线评测、检索证据窗口与上下文预算；第三阶段异步执行见 `ee3c3d6`；`1188365`：多指数行情图表；`35e4c06`：默认数值观察不再因缺证据单独屏蔽候选（仍保留 blocked/partial 并允许显式恢复严格模式），其他硬阻断保持 fail-closed；移除低信息“本次分析依据”和指定旧兜底句；聊天 PDF 引用改为历史页内嵌阅读器页码跳转。聚焦验证：单测/API/结构化研究/市场用例及浏览器回归通过；`tests/unit/test_chat_policy_eval_cases.py` 的 7 项失败已在变更前主分支复现。`e202467`：智能问答新增明确自述驱动的个人记忆、跨主题回答偏好召回及显式遗忘/清空；记忆仅作个性化背景，不进入金融证据、报告或导出。记忆管理额外调用配置Provider；本地文件基于OS权限保护、不承诺加密。Host与OS sandbox聚焦测试各256 passed，Provider合成定向复测4/4通过。`10e0b7c`：阶段 A/B 将普通常识、scoped RAG、general-web 工具与确定性澄清接入 LangGraph/SQLite checkpointer；SSE、AnswerRun/ChatStore、来源预算和 fail-closed 核验契约保留。聚焦 suite 606 passed；API 文件 12 个既有失败在基线重现；当时行情/研究仍旧路径，未宣称回答质量提升，未 push。`94d5f1a`：Stage C 将 quote/trend/recap 行情计划迁入 LangGraph，默认启用、`CHAT_AGENT_GRAPH_MARKET_ENABLED=0` 可显式回退；SQLite checkpoint 保存计划预算，durable source-call ledger 避免恢复时重发已完成请求，来源与金融 claim verification 仍 fail-closed。复盘 overview 在预算允许时可选调度，失败后可使用指数证据并诚实标为 partial。聚焦 unit/ASGI 697 passed、market browser 3 passed，compileall/commit whitespace check 通过；12 个完整 API 测试失败在基线复现。共享环境 pip check 存在既存无关冲突，隔离环境复核因 pip index 无可用分发包受阻；无真实金融 Provider 验收，不代表答案质量提升，未 push。 |
| [行情与 MCP 基本面](#market-mcp) | 实时行情、K 线、基本面/MCP 工具与 A 股日/周复盘 | `financial_report_fetcher/market/tencent.py`、`financial_report_fetcher/market/mcp_client.py`、`financial_report_fetcher/rag/mcp_tools.py`、`webapp/execution_executor.py`、`webapp/mcp_guard.py` | `test_market_*.py`、`test_mcp_*.py`、`test_execution_*recap.py` | `61135a2`：受控 A 股复盘市场概览 |
| [投资资讯](#investment-news) | 本地市场与最多 20 只共享自选股资讯、原文回链、定时任务窗口自动刷新、日期与个股筛选（两类资讯统一按发布时间倒序；市场资讯无个股筛选；自选股资讯限已添加股票）、按日回看的 AI 综述、自选股资讯卡片突出展示关联股票名称 | `webapp/investment_news_store.py`、`investment_news_sources.py`、`investment_news.py`、`investment_news_scheduler.py`、`webapp/server.py`、`webapp/static/investment_news_polling.js`、`webapp/static/investment_news.js` | `test_investment_news_*.py`、`test_investment_news_polling_js.py`、`test_server_api.py`、`test_investment_news_status_ui.py`、browser QA fixture `investment_news_test_app.py` | `c1899a4`：定时运行按时窗轮询并自动刷新，修正筛选/排序布局；`956728a`：综述日期入口置顶、分开市场/自选股快捷日期，并服务端限制自选股要点引用范围；`21b3d2a`：采集后定位最新资讯日、自选股日期区间与历史综述回看；`53fc9e5`：突出显示最近成功运行时间并自动隐藏终态提示；`7df28fa`：单机投资资讯与独立综述流程；`ec9e7bd`：投资资讯分页导航、综述运行状态持久化和失败提示优化、自选股资讯卡片展示关联股票名称。相关单测/API 共 211 passed，资讯与聊天目标浏览器回归 21 passed |
| [任务与运行可靠性](#runtime) | 分析任务后台执行、取消、恢复和 SSE/轮询 | `webapp/tasks.py`、`task_store.py`、`server.py` | `test_tasks.py`、`test_server_api.py` | 见设计台账登记证据 |
| [本机 Pi 代码改进闭环](#pi-improvement-loop) | 开发者显式启动本机 Pi，在隔离 worktree 内默认/最多 20 轮改进并逐轮离线验证；`repo_search` 支持目录递归或单文件目标，并沿用忽略、路径与符号链接保护；`extension_error` 在每轮最多自动重试一次；不参与在线应用请求，不自动合并/推送/重启 | `scripts/pi_improvement/cli.py`、`controller.py`、`pi_runner.py`、`pi_tools.ts`、`pi_tools_core.mjs`、`validation.py`、`worktree.py`、`reporting.py` | `tests/unit/test_pi_improvement_cli.py`、`test_pi_improvement_controller.py`、`test_pi_improvement_runner.py`、`test_pi_improvement_validation.py`、`test_pi_improvement_worktree.py`、`test_pi_improvement_tools.py` | `3a52df1`：阶段 1 CLI、有界控制器、固定工具边界与 fail-closed sandbox 验证已快进合入；宿主聚焦回归 108 passed，clean-worktree sandbox 回归 106 passed / 2 skipped；无真实 Pi/Provider 请求。`c86b85d`：preflight 增加 run-id 目标唯一性与 main worktree 改动数量检查，报告路径与 controller sidecar 对齐；仅本地只读检查。`add1345`：将 `setActiveTools` 延后到 Pi `session_start`，修复当前 Pi CLI 的扩展加载失败；宿主111 passed、sandbox 109 passed / 2 skipped，PI_OFFLINE 无 prompt RPC 扩展加载 smoke 成功。`a7a3c1c`：runner新增allowlist失败分类与usage保留，原始stderr/provider错误仅在进程内分类、不写入报告；聚焦回归115 passed。`a4519cc`：CLI验证context-file后传递相对路径，供新建目标worktree读取基线文件；宿主聚焦回归116 passed，sandbox 60 passed。`f5df4a9`：repo_read支持有界1-based `start_line`/`max_lines` 分块读取大文件（4 MiB文件/24 KiB响应上限），路径保护不变，`repo_edit`文件上限320 KiB、`repo_write`保持128 KiB；宿主聚焦121 passed、sandbox 31 passed。`9559c8b`：repo_edit对既有常规文件支持≤320 KiB唯一精确替换，repo_write仍128 KiB；host suite 124 passed，sandbox 34 passed。`99e7759`：`repo_search` 支持指定单个文件并保留目录搜索行为；显式文件目标继续遵循 `.gitignore`、路径保护、大小/输出限制和不跟随符号链接规则。固定 sandbox 聚焦验证 27 passed；Node 语法检查与 `git diff --check` 通过；无真实 Pi/Provider 请求。`097c1be`：Pi 调用在 `extension_error` 时先校验工作区路径，满足安全条件则同一改进轮自动重试一次；重试提示不包含原始错误，usage/诊断逐次记录，重复错误仍停止。OS sandbox 的 controller/runner 聚焦测试 46 passed；`compileall` 与 `git diff --check` 通过。`8229d33`：修复20轮容量遗漏的扩展硬编码5轮上限；runner从共享 `MAX_ROUNDS` 注入可信环境，`pi_tools.ts`/core统一校验轮号，权限边界不变。固定 OS sandbox 的 CLI/controller/models/runner/worktree/tools/design registry 测试 125 passed；Node core语法检查和 `git diff --check` 通过。`0142cf3`：固定验证器输出上限不再把已通过的沙箱验证变成失败：超出 256 KiB 时保留 192 KiB 头部 + 64 KiB 尾部并标记省略字节数，`passed` 仅由 pytest 与 `git diff --check` 退出码决定；新增两项有界进程回归，固定 OS sandbox 验证 validation/runner/controller/tools/design registry 94 passed / 2 skipped |

---

<a id="trusted-metadata-d1-kernel"></a>
## 可信报告元数据 D1 登记内核

**目的与边界**：`16cdeff` 建立独立登记内核；不接入真实 PDF、在线旧库或现有财报问答，不代表可信问答已上线。

**实现入口**：`financial_report_fetcher/trusted_metadata.py` 与 `financial_report_fetcher/trusted_metadata_models.py`。操作和审计保持事务一致；相同操作 ID 重放原结果或失败，异参复用审计；永久 hash block 和不可变历史受保护，`require_confirmed` 才是当前可信使用门，历史重放及 `get.status` 不是使用许可。

**验证入口**：`tests/unit/test_trusted_metadata_faults.py`、`test_trusted_metadata_locators.py`、`test_trusted_metadata_models.py`、`test_trusted_metadata_schema.py`、`test_trusted_metadata_transactions.py`（均在 `tests/unit/`）。合入后 git archive、合成 SQLite、禁网络 sandbox 聚焦 102 passed；sandbox 不提供文件隔离。

<a id="trusted-metadata-d2-local"></a>
## 可信报告元数据 D2 本机确认

**边界**：`00eaa61` 提供固定部署路径下单 PDF 的 `prepare`、`confirm`、`inspect`、`revoke`；不接入 Web、RAG 或研究路由，不自动读取或登记真实文件。声明不是内容真实性证明。

**不变量**：只允许固定 reports/data 链接目标、单文件 no-follow fd 与 100 MiB 上限；确认前只读且取消零业务写，确认后重检同 fd 和部署。新建资产及确认是两笔事务；创建 operation 绑定版本化完整确认意图的 SHA-256，pending 只能由原意图恢复，非原意图不得认领。私有目录/库分别 0700/0600；reason 原样审计且不得包含秘密。

**实现及验证**：`financial_report_fetcher/trusted_metadata_{cli,deployment,files,preflight}.py` 和 D1 内核；`tests/unit/test_trusted_metadata_*.py`。独立源码归档、临时合成 PDF/SQLite、禁网 sandbox 178 passed，含真实 PTY、SIGKILL、重放、竞争和权限检查；未验证真实报告。

<a id="trusted-index-d3a"></a>
## 可信索引 D3a 发布权威

**边界**：`2db1332` 仅提供数据库内核，不提供生产迁移命令、不读取或迁移真实登记库、不构建或查询 PDF 索引，不接 Web 或研究图；D3b 候选内核已合入，D3c 和 D4 仍未实现。

**不变量**：显式升级前一致备份并核对，v2 与 D2 只读严格校验；D1 v1 写构造器保留用户选择的历史兼容语义。发布记录在元数据同一事务重检声明/hash/locator 和 parent CAS；历史结果不代表当前许可。数据库记录本身不证明文件封存、页码或模型权重可信，组件身份格式检查不替代 D3b/c 实物核验。

**验证**：`tests/unit/test_trusted_index_*.py` 与 `test_trusted_metadata_*.py`；合入后独立归档、合成 SQLite 和禁网 sandbox 224 passed，包括 D2 兼容、SIGKILL、竞争及损坏保护。

<a id="trusted-index-d3b"></a>
## 可信索引 D3b 页级候选

**边界**：`adf8869` 是仅供内部使用的候选构建内核，没有生产命令、发布入口、查询路径或研究路由；D3c 的封存及 D4 授权仍未实现。未使用真实 PDF 或模型权重，不能声称模型质量或吞吐已验证。

**不变量**：同一来源 fd 复制和重检；仅从私有副本按实际 PDF 页顺序抽取，每个 chunk 是单页精确切片；保存空白与低质量页覆盖状态。解析和 embedding worker 在 macOS 自启 OS 禁网 sandbox，进程组有时限与 RSS 采样，输出受限；不支持禁网时拒绝。候选 manifest 不等于发布权威；重新校验是内部一致性检查，不提供签名或抵御同 uid 对整个候选与 manifest 的协同篡改，D3c 必须封存并复核外部绑定。

**验证**：源码归档内合成 PDF 和假模型聚焦 268 passed、compileall 通过；worker 实际 loopback 禁网对照通过。测试主进程无 OS sandbox，仅用隔离 HOME/TMPDIR 与网络 API 阻断。合入后扩展台账测试 275 passed、3 failed，3 项在合入前基线复现。

<a id="report-download"></a>
## 财报发现、下载与预览

**用户行为**：按股票代码或名称检索可披露报告，页面报告列表统一按真实报告期从新到旧排列，不按年报/半年报/季报类型分组；下载到本地 `reports/`；Web 可预览 PDF。本地已有有效文件应复用，不重复下载。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `financial_report_fetcher/datasource.py`（报告元数据）、`downloader.py`（下载与落盘）、`report_identity.py`（报告身份）、`webapp/autocomplete.py`、`webapp/server.py`、`webapp/static/app.js`（报告列表排序） |
| Web/API | 报告列表、PDF 预览及下载相关路由定义在 `webapp/server.py`；启动与配置见 [`docs/startup.md`](startup.md) |
| 关键不变量 | 报告列表严格按真实报告期降序排列，类型只作标签、不参与优先级；`report_id` 采用 `ticker:真实报告期:report_type`；无法可靠识别报告期时拒绝猜测；PDF 须通过严格结构检查后才使用或原子落盘，失败保留原文件；结构校验不证明来源真实性或绝对完整 |
| 验证 | `tests/unit/test_report_exact_match.py`、`test_datasource.py`、`test_downloader.py`、`test_models.py`、`test_server_api.py`、`test_analysis_workflow_js.py`、`tests/integration/test_download_flow.py` |
| 设计与记录 | [财报分析前端界面](superpowers/specs/2026-08-03-财报分析前端界面-design.md)、[P0 可靠性修复](superpowers/specs/2026-08-30-P0可靠性修复设计.md) |

**变更记录**

- `da4c9df`：PDF 大屏阅读：财报分析与历史记录均可将原 PDF 面板展开至浏览器内容区；切换不重新设置 iframe URL、不移动或重建预览。支持按钮退出、页面 Escape、路由切换清理和空白预览禁用；浏览器 PDF 插件独立接管键盘时可用顶部退出按钮。入口 `webapp/static/pdf_viewer.js`、`app.js`、`index.html`、`style.css`；回归 `tests/unit/test_pdf_viewer_js.py`，108项前端聚焦回归通过；Chrome 实际 PDF 可读，翻至第2页后退出/展开仍停留第2页；财报页与历史页均填满视口，退出恢复焦点，切换路由清理状态。
- `b2672ce`：下载及使用前执行严格 PDF 结构校验，失败保留已有文件；加密或无法解析的 PDF 不再被接受，结构校验不证明来源真实性。
- `f287771`：查询财报时只接受标题能唯一识别且落在目标范围的报告期与类型；单份报告不再选择最接近的其他期间。来源失败返回 503，智能问答补报明确提示来源不可用。兼容影响：模糊或包含多个不同年份的标题会被跳过；标题声明不等于已验证 PDF 可信身份。禁网聚焦回归 80 passed。
- `23c745b`：修复行情/金融回答被“数值暂时无法核验”单独屏蔽的问题。市场路径的强制标记不再把纯 `unsupported_numeric_claim` 当成事实错误；候选回答保留、运行降为 `partial`，并附加待核对提示。若同范围、同指标、同期间已有已核验事实且数值确实冲突，仍硬拦截并优先返回已验证数据。市场概览失败但部分行情证据可用时继续生成有边界的分析，不再提前只输出数据摘要；没有有效候选时仍使用安全兜底。新增回归覆盖数值观察模式、明确冲突硬拦截、缺市场概览仍分析、无效行情草稿兜底。固定 sandbox verifier/registry 49 passed；聚焦 API+verifier 回归 51 passed。
- `4524139`：为“为什么今天跌得这么狠”这类无显式行情词、且意图模型低置信误判为通用金融知识的宽市场归因问题，增加窄条件的确定性回退到 A 股大盘复盘路径，启用现有指数/市场概览/可用网页证据链；仍明确排除股票代码/已识别个股、财报指标、非 A 股资产，不扩大个股授权。新增 request-resolution 与 ASGI 测试；固定 sandbox 的 request-resolution、intent、registry 110 passed，受影响 API 聚焦集成与 resolver 57 passed。
- `5347710`：修正复测发现的第二层降级：对无显式市场对象、但表达“今日显著涨跌原因”的问题，即使意图模型标成 `attribution/event`，仍优先保留 `market_recap`（指数/概览/可用网页来源），避免 web-only 工具不可用后退回空泛知识回答；显式宽市场归因继续保持既有 web-only 规则。固定 sandbox 110 passed、聚焦 API/resolver 57 passed。真实复测返回指数日线和有限分析（run=partial）；概览来源失败、网页来源部分取得，故仍未确认下跌原因。
- `df97e35`：修复同会话单只股票行情追问丢失标的/窗口的问题。紧邻上一轮单公司行情的“后续走势、低点/高点”等追问会沿用该标的、行情路径和上一轮时间窗口；已存在的明确新代码/其他标的不会继承旧标的。即使追问曾因范围识别错误得到一次公司澄清，下一次重试也只在该澄清紧跟同一单公司行情上下文且没有新代码时恢复原上下文。新增 resolver、context builder 和 API 回归；固定 sandbox 118 passed，聚焦 resolver/context/API 65 passed。
- `de57a7c`：兼容历史范围澄清被保存为“completed 但无 scope/plan”的 contextless run：对紧邻的单公司行情追问且助手刚要求补公司名时，context builder 恢复前一条有效行情 run；其他无关澄清及显式不同股票代码不恢复旧标的。当前真实会话 `9f140da31bc8` 的离线持久化解析可恢复海尔智家与原 20 日窗口。
- `fdf6bb1`：智能问答多维分析覆盖（阶段 B）合入 main。新增严格 `AnalysisCoverage` 契约与运行级覆盖推导（任务/状态/缺口原因闭合、证据 ID 不可变），把分析覆盖写入 `AnswerRun` 并拒绝跨会话/不安全字段；补齐多目标任务解析、无显式周期时 20 交易日默认、走势不得降级为报价、趋势至少两个不同日期采样、显式财报期间与中文期间解析等边界。评测侧新增 `chat-runtime-offline-v6` 离线门禁（21 场景、harness_errors 0、status_matches 21、blocking 0）与受限真实来源评测 `webapp/chat_live_analysis_eval.py` + `scripts/run_chat_live_analysis_eval.py`：闭合白名单用例、非生产 profile、只读 preflight、按物理 HTTP send 预扣的 source/answer_model 预算账本、脱敏报告。真实 live 实测两批（source 20/20、answer_model 20/20）：行情报价/走势可用，大盘复盘（含 MCP）在预算内仍失败，故真实来源能力未达验收；`live-market-quote` 暴露的“一次逻辑调用两次 HTTP”已在 `454cccb` 修正为按物理请求记账。兼容性：`AnswerRun` 新增可选字段，历史记录缺字段仍可读。
- 历史实现已在设计台账中确认；原始合并记录缺失，详见[RAG 知识库与通用问答](superpowers/DESIGN-REGISTRY.md#rag-knowledge-qa)等台账条目。
- `b1e5188`：财报分析列表移除报告类型优先排序，统一按报告期降序展示，确保各类报告按时间交错排列；新增前端排序回归测试。

<a id="trusted-chat"></a>
## 证据化财报分析

**用户行为**：对一份 PDF 生成财务、风险、经营等分析；输出 Markdown/JSON，并为事实、数值和结论保留可核验的 PDF/结构化数据证据。文本不足的页可按需进入 OCR，不阻塞已有结论。

`ff753a9`：新分析记录财务核验规则版本；缺少版本的历史报告提示重新分析并核对原文，兼容旧版维度和渐进式结果且不改写历史文件。版本标记不表示所有结论均已核验；聚焦回归 424 passed、1 skipped。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `financial_report_fetcher/analyzer.py`、`analysis_ai.py`、`analysis_interests.py`、`analysis_pipeline.py`、`analysis_result.py`、`facts.py`、`financial_calculations.py`、`financial_report_fetcher/evidence/models.py`、`financial_report_fetcher/evidence/resolver.py`、`financial_report_fetcher/evidence/ocr.py`、`financial_report_fetcher/evidence/ocr_worker.py`、`financial_report_fetcher/evidence/ocr_financial_rows.py`、`financial_report_fetcher/evidence/structured.py` |
| 前端 | `webapp/static/analysis_workflow.js`、`webapp/static/analysis_visualizations.js`、`webapp/static/app.js` |
| 数据契约 | `Evidence`、`FinancialFact`、`ValidationSummary`；当前分析文档为 `schema_version=3`（含可视化时为 `4`），携带 `evidence_catalog` / `evidence_summary` 与 `facts` / `validation`，证据可选保存期间、币种、调整口径和原始片段血缘；`schema_version=2` 仅为旧版 `AnalysisReport` 兼容路径，读取时归入 `LegacyAnalysisDocument` |
| 关键不变量 | 数值事实须经过有限值、期间、单位和范围校验；证据冲突不得伪造单一确定结论；OCR 失败时保留已完成内容并标记降级 |
| 验证 | `tests/unit/test_s8_repairs.py`、`tests/unit/test_analysis_pipeline.py`、`test_analysis_result.py`、`test_facts.py`、`test_evidence_models.py`、`test_evidence_resolver.py`、`test_ocr_enrichment.py`、`test_ocr_financial_rows.py`、`test_structured_data.py`、`tests/quality/test_financial_artifact_evaluation.py` |
| 设计与记录 | [动态证据化财报分析](superpowers/specs/2026-09-01-动态证据化财报分析-design.md)、[财务结构可视化](superpowers/specs/2026-09-10-财务结构可视化-design.md) |

**变更记录**

- `c5d90b0`：直接引用 PDF/OCR 披露比率时，结论中明确写出的年份必须与报告证据期间一致；快速和详细分析聚焦回归 257 passed。
- `c6d6ebb`：单位或币种为 unknown、N/A、空白等占位值时，不参与跨来源核验或财务比率计算；重新分析可能得到更少的已核验数据。财报与 OCR 回归 525 passed、1 skipped。
- `3e04a71`：简单比率按展示精度四舍五入后与唯一计算结果一致，但引用缺少输入时，快速和详细结论保留并标记待核；聚焦回归 177 passed。
- `f229293`：比率输入仅标通用 reported 时，必须来自同一原始报表记录才能组合；不同记录即使标签相同也不能证明调整口径一致，因此部分比率会保留待核。财报回归 500 passed、1 skipped。
- `1ddc7f8`：来源的通用 reported 标签不代表明确的调整前或调整后，不能据此跨来源验证或判断冲突；部分证据重新解析后会降为单来源。财报回归 499 passed、1 skipped。
- `ede1466`：币种或调整口径未知的跨来源证据不再相互验证或仅凭差异判冲突，同一来源记录内部矛盾仍保留；旧数据可读，部分此前标记为已核验的证据在重新解析时会降为单来源。财报回归 497 passed、1 skipped。
- `a71001c`：比率输入的调整口径缺失或未知时，仅同一来源、同一原始记录和内容可证明口径一致，禁止不同记录因同时缺失口径而被当作可比；兼容影响是部分比率不再程序计算。财报回归 492 passed、1 skipped。
- `cc0e00c`：在主体、人民币元、调整口径与定位均明确时，支持以 `YYYY年度` 重组对应年末的年度利润表行，保存全年起点；仍须独立来源的同主体、期间和调整口径匹配才参与结论。财报回归 488 passed、1 skipped；真实扫描件及该年度链路尚未实测。
- `b9dec76`：对当前无法计算、但引用了相关同报告结构化事实的简单比率，保留并标明依据不完整；无关来源、主体不明、明确矛盾不放行，待核结论不标为已核验风险。财报聚焦回归 284 passed；并未验证这些待核数值。
- `72eebd9`：对紧邻营业收入或营业总收入名称、单位明确的金额，按人民币元/万元/亿元和显示精度与可比来源核对，拦截两类收入数值对调；局部明确年份不一致也被拦截。复杂句、非人民币及含普通原文引用的情形不在该规则内；财报聚焦回归 245 passed。
- `5e05abb`：严格 OCR 利润表行重组识别“一、”“其中：”等明确前缀，仍区分营业收入与营业总收入，并拒绝其他科目近似匹配；财报回归 479 passed、1 skipped。贵州茅台 2025 年报第 61 页转图片：800 像素下漏识营业收入金额；1200 像素下两项名称与金额均被识别且位置同行，耗时约 29–35 秒。此为数字版转图片的单页实验，尚非真实扫描件或全面准确率验收，缩图未接入正式流程。
- `c232397`：当结论引用语义明确的重组 OCR 财务行时，同样检查营业收入与营业总收入是否混用；普通 PDF/OCR 文本不套用该确定性判断。财报与 OCR 聚焦回归 218 passed。
- `b1d7055`：OCR 工作进程在返回基础文字后再返回错误时，保留已识别文字、标记图表未完成并关闭进程；OCR 和渐进分析聚焦回归 130 passed。
- 2026-11-23 本地 OCR 实测：工商银行 2026 年半年报物理第 60 页为机构分布图片页，独立 OCR 以 120 秒上限运行后超时；缓存的 PaddleOCR v5 文字识别在同原图 90 秒上限也超时。将图片缩至最长边 800 像素后，独立文字识别约 10.86 秒、73 行，现有结构化识别约 16.6 秒；四个人工核对的机构名称两种方式均识别。这不是全文准确率，缩图可能遗漏小字。该页不是扫描财务表格，不能用于评价扫描财表或图表识别准确率；缩图尚未接入正式流程，测试进程已清理，未调用模型服务。
- `30c69b0`：严格单季度 OCR 利润表重组增加营业收入行，与营业总收入分开；仅同原始字段语义的独立来源可交叉核对。合成 OCR 与财报回归 472 passed、1 skipped，真实扫描件尚未验收。
- `4b8001a`：快速分析、主题规划和详细分析的模型输入明确区分营业收入与营业总收入，并向两个指标附加中文名称；聚焦回归 225 passed，尚未进行真实模型效果评测。
- `b00e128`：质量评测对结构化资产总计/负债合计的 PDF 对照页重新检查期末表头、行名、金额、主体、币种、页码和坐标后计入页码覆盖；不能据此证明整条模型结论。评测与证据回归 160 passed、1 skipped。
- `fdedc1a`：结论引用其他结构化财务事实时，仍检查所引用的营业收入与营业总收入是否匹配文字；有 PDF 等其他来源或同时涉及两种收入时不做该项判定。聚焦回归 198 passed。
- `6a47688`：结构化来源与 OCR 分开保存营业收入 `revenue` 和营业总收入 `total_revenue`，净利率仅使用明确营业收入；仅针对纯收入类结构化引用阻止名称混用。新核验版本为 2，旧报告提示重新分析且不改写。贵州茅台 2025 旧报告与年报第 6 页人工核对四项数值 3/4、直接 PDF 页证 0/4：收入来自营业总收入而非营业收入；此为旧产物单份离线检查，新模型效果未验证。财报回归 461 passed、1 skipped。
- `2d7c331`：对明确单一年份、单指标且引用完整公式输入的直接比率，拦截与公式数据期间不一致的年份；多年份、同比环比等复杂文本未覆盖，财务分析聚焦回归 268 passed。
- `1f98aff`：保留待核比率时，明确写出的年份必须与公式输入期间一致；此约束目前仅覆盖该待核路径，不代表全部结论的年度已校验。聚焦回归 253 passed。
- `4964527`：保留待核比率前，引用必须包含至少一个实际公式输入，防止无关来源被当作计算依据；分析与前端聚焦回归 252 passed。
- `d0d1e4a`：仅当简单比率与唯一可复算值完全一致但引用缺少计算输入时，保留结论并标注计算依据不完整；证据冲突、多个可比计算、数值不符和口径歧义不借此放行。详细结论不标为已核实风险，待核原因可恢复；覆盖范围有限，财报回归 452 passed、1 skipped。
- `f6cff7c`：快速结论和详细发现增加独立的 `claim_verification` 字段，当前均为 `unverified`，不得从来源状态、历史文件或模型声明推断已核验；旧报告缺少字段仍可读取。已有来源核验字段语义不变，逐条核验尚未实现。财报分析聚焦回归 446 passed、1 skipped。
- `3590a24`：Tushare 利润表和现金流量表推断期间前校验公司与日期；旧报告没有经过验证的期间字段时显示“期间待核”，不再仅凭来源编号猜测。聚焦回归 422 passed、1 skipped。
- `dc9a175`：Tushare 记录的公司代码与期间必须和请求一致；旧资产负债表仅在来源代码、日期有效时恢复明确的时点语义，显式未知保持未知且旧证据 ID 不变。聚焦回归 420 passed、1 skipped。
- `6189278`：仅对时点、合并口径且原始字段、币种、单位和金额与 PDF 当前列完全一致的资产总计/负债合计添加原文对照页，不改变核验等级。长江电力 2025 年报总资产离线匹配到第 81 页；此为单项定位试验，非真实模型评测。聚焦回归 414 passed；浏览器回归 2 skipped。
- `a40cda8`：评测在标注提供期间起点、期间类型、币种或调整口径时严格匹配，并拒绝口径重叠的重复标注；证据目录新增可选币种与调整口径字段，旧报告仍可读取，但缺失字段不会匹配明确标注。聚焦回归 409 passed。
- `a0fba4f`：结构化网关或 PDF 提取单独失败时保留另一来源的快速分析并提示；两者均不可用仍失败。结构化记录的报告 ID 和期间、PDF 提取报告 ID 与所选报告不符时排除。聚焦回归 399 passed。
- `b426837`：OCR 财务行遇到冲突单位或币种注释时不升级为事实，明确的人民币币种注释纳入来源血缘；聚焦回归 392 passed。独立 OCR 对合成文字页耗时 40.5 秒且误识一个英文词；两份本地数字版季报的实际表头、单位与调整标识不满足当前严格重组条件，不代表真实扫描件验收。
- `1e43c66`：首次图表模型初始化前暂存同页基础识别，后续超时或进程退出时保留文字并标记图表未完成；连续图表超时仍受页面上限约束，取消会停止进程。合成协议及财报、历史回归 389 passed；未验证真实图表模型识别质量。
- `4f23299`：OCR 重组行必须与不同来源的结构化数据核验，同一 PDF 的文字提取不能作为独立来源；聚焦回归 382 passed。
- `73dd73f`：对单页、单表、明确单季度合并利润表、人民币元及当前列调整口径的高置信 OCR 片段保守重组营业总收入、净利润和归母净利润；原始字段语义与独立来源一致且交叉核验后才参与主题更新，来源片段可追溯到原页。多表、错列、低置信或口径不明不升级；OCR 块置信度改为同文本同位置匹配，解析版本 v3。合成链路及事件、历史等回归 381 passed；尚未用真实扫描报告验证，覆盖范围有限。
- `7237718`：重组证据可保存原始 OCR 片段标识，旧证据 ID 保持不变；主题更新检查至少三个同报告、同页、同来源且有可靠定位的原始片段。真实行重组尚未实现；证据、历史和分析聚焦回归 283 passed。
- `10ae1eb`：为经过交叉核验、具备明确报告/主体/期间/调整口径和定位的重组 OCR 财务行，按匹配事实重算受影响的既有主题，并推送新证据目录；失败或取消保留原主题。普通 OCR 结果尚未生成此类重组财务行，因此真实年报尚未验证触发效果；聚焦回归 272 passed。
- `fd69ecd`：结构图表格证据改在快速结果发布后按需提取；提取失败不阻断快速与详细文本，实时及历史结果说明结构图未完成。聚焦回归 254 passed。
- `c4c85cd`：详细主题规划或评分失败时保留快速结论，继续 OCR，并在进行中与历史报告提示详细分析未完成；聚焦回归 251 passed。
- `6639e8d`：快速结果事件携带来源与证据问题，前端在详细分析进行中即时提示，快照及终态继续保留；聚焦回归 248 passed。
- `16ead98`：快速阶段发现财务证据冲突时，发布前移除依赖冲突的快速结论并提示核验；避免把已有冲突错误归因于 OCR。财务证据及前端聚焦回归 247 passed。
- `7500790`：结构化财务来源失败或全部无数据时保留 PDF 分析，并在实时及历史结果标记部分完成和原因，不暴露提供方异常细节；OCR 与财务分析聚焦回归 245 passed。
- `4b84f66`：极端有限数值比较溢出时安全标记冲突，避免终止财报分析；相同有限值仍可比较。OCR 与财务分析聚焦回归 241 passed。
- `02c834e`：财务交叉核验的相对和绝对容差拒绝非有限值，避免无穷容差错误通过；OCR 与财务分析聚焦回归 240 passed。
- `4893b09`：OCR 表格数值置信度不足时保留文本，将报告标为部分完成并在实时及历史结果提示页码；OCR、财务证据和前端聚焦回归 234 passed。
- `0628f7a`：OCR 表格单元格缺少有效置信度时只保留文本，不以整页分数代替；无效坐标不再存入证据。OCR、财务证据与分析聚焦回归 233 passed。
- `ec6ecee`：连续两页 OCR 超时后停止本次剩余页面识别，记录每个跳过页面并保留已有结果；成功页面会重置连续超时计数。OCR、财务证据和前端聚焦回归 229 passed。
- `84ed539`：未知期间起点不再被跨来源误判为已核验，期间未知的比率仅在同一原始记录可证明一致时计算；非有限数值标记冲突并隔离。现有结论可能从已核验降为单来源；证据与分析聚焦回归 213 passed。
- `484abc1`：收入、净利润和经营现金流标成时点口径时不计算期间比率；同页多图仅部分识别时保留已有图表并标记页面未完成。图表数量以版面检测与解析块数量保守估计，仍需真实样本验证；财务证据、OCR 与分析回归 207 passed。
- `86d0693`：OCR 环境不可用时本次分析只尝试一次，逐页保留未完成记录；普通单页失败仍继续处理后续页面。OCR 与分析回归 108 passed。
- `39b801f`：多个分析共用 OCR 时，排队请求可及时取消；OCR 与分析回归 107 passed。
- `834b64f`：支持独立 OCR 环境与可取消的本机进程，服务关闭时释放进程；仅在检测到图表时尝试加载图表模型，失败保留其他识别结果并提示页码。合成文字页可识别，但有识别错误；合成图表首次处理超过 5 分钟且未验证成功，尚不能视为图表解析可用。OCR 及分析聚焦测试 106 passed；完整接口测试存在改动前可复现的失败，工作区配置还影响两项检索开关测试。
- `9ce4f0f`：按可定位栅格图片实际占页面积识别需要增强的页面，避免文字充足时漏掉大图；文字充足的图片页默认最多增强 8 页，按关注点优先，超额页保留可恢复的未完成状态。低文字量/乱码页不受该图片页上限影响；缺少 OCR 依赖时页面明确提示。依赖清单按 [PaddleOCR 文档](https://www.paddleocr.ai/v3.3.0/en/version3.x/installation.html) 增加 `doc-parser`；合成 PDF 及聚焦回归 293 passed、1 skipped，真实年报第 60 页图片面积约 8.6% 被选中，未验证真实 OCR 识别质量。矢量图和嵌套图像仍可能漏检。
- `0315da3`：OCR 页面同时保留解析出的整表和单元格，避免一张表识别出单元格时丢失同页其他表；两种表示可能重复，尚未形成表格行重组或主题增量分析。解析版本更新为 `pp-structure-v3-normalize-v2`；聚焦回归 282 passed、1 skipped，版本调整后 OCR/管线 44 passed；未用真实扫描报告验证。
- `f130bf4`：Tushare 单条缺失或无效报告日期不会导致整个来源取数失败，其他合法记录仍保留；Tushare 与 AKShare 在请求前拒绝不可能的报告日期。聚焦回归 281 passed、1 skipped。
- `d2653cc`：当原文明确披露比率且与可计算结果一致时，允许直接引用原文，无需重复引用公式输入；存在计算不一致时仍过滤。仅覆盖可识别的单指标、单数值句，聚焦回归 279 passed、1 skipped。
- `a41d388`：对识别到的单指标、单数值净利率及现金流/净利润比，如果缺少可计算的完整输入，必须有同期间原文附近直接披露的匹配比率，否则过滤；同比、环比和复杂多数值句仍不在该规则覆盖范围。聚焦回归 278 passed、1 skipped。
- `343ee67`：对 Tushare 和 AKShare，期间起点未知时仅同一原始报表行内的指标可计算比率；跨利润表/现金流表的比率需有可对齐的起点。兼容影响：部分经营现金流/净利润比不再由程序计算；无法计算不代表相关模型陈述已全面核验。聚焦回归 276 passed、1 skipped。
- `a80266e`：财务证据可选保存期间起点和口径，Tushare 单季度与资产负债表分别标识季度起点和时点；缺少依据的报告期起点不猜测。计算与交叉验证按口径及起点隔离，元数据和来源类型冲突时标记冲突；旧证据缺字段仍可读且稳定 ID 不变，新来源解析版本为 `tushare-http-v3`。聚焦回归 274 passed、1 skipped；其他来源期间尚未完整识别。
- `d3ae590`：同页多个文本证据参与限额抽样时按稳定证据 ID 确定顺序，避免输入顺序或集合顺序改变抽样结果；聚焦回归 84 passed。
- `3361944`：引用明确单季度证据的快速结论与详细发现须标明季度，拒绝明显的全年、错季度和错年份表述；主题标题与摘要也受同类保守检查。该规则是有限文本匹配，无法核验所有复杂句；聚焦回归 253 passed、1 skipped。
- `f24591c`：财报结论旁显示简洁的结构化数据来源，并在可识别时标注单季度、报告期或时点数据，其他期间显示待核；同类来源去重。前端及分析聚焦回归 141 passed；真实历史年报页面已核对 AKShare 来源及期间提示。
- `fc6eb53`：按 [Tushare 报表类型说明](https://tushare.pro/document/2?doc_id=33) 区分明确的单季度和报告期数值，避免它们互相验证或合并成同一结论；向模型和计算结果传递已知期间口径，未知仍标未知。已知期间数值与期间未知的收入、利润及现金流等不混用；其他来源及起始日期尚未形成完整期间合同。聚焦回归 248 passed、1 skipped。
- `69acaf6`：历史报告详情徽标根据报告实际阶段显示“部分完成”，不把部分完成的缓存一律显示为已分析；前端与管线聚焦回归 105 passed。浏览器验证普通历史报告可打开，部分完成样例仅经自动测试。
- `b3e5b96`：同页同时包含合并和母公司报表，或母公司报表前存在另一报表结束标志时，页面证据主体保守标为未知，避免整页误归母公司；尚未将此类页面拆分成独立主体片段。聚焦回归 224 passed、1 skipped。
- `6228bd5`：检索和主题评分统一识别关注方向的英文编号与中文名称；模型返回对应中文标签时仍能匹配用户选择。仅映射内置方向，不推断任意标签含义；聚焦回归 222 passed、1 skipped。
- `c80919c`：将已选关注方向编号映射到中文检索词及少量常见用语，使相关年报页能优先进入模型上下文；这是关键词检索，不限制动态主题，也不代表语义检索已完成。聚焦回归 221 passed、1 skipped。
- `07868bf`：证据冲突、主体不明或混用、报告身份混用等不合格主题不再降级展示为参考观察；深度生成后出现不合格状态时也记录过滤原因并移出观察，聚焦回归 219 passed、1 skipped。
- `ae76328`：快速结论拒绝未知主体、混用母公司与合并主体或混用不同报告身份的引用；暂不支持在单条快速结论中进行跨主体比较，聚焦回归 211 passed、1 skipped。
- `ff57805`：文本证据超过预算时先为多个关注点各保留一个命中页，同页相距较远的关注点分别保留简短摘录；仍是关键词匹配，不保证语义召回，聚焦回归 210 passed、1 skipped。
- `c8065e0`：实时及历史结果的部分完成状态说明未能识别的 OCR 页码，不展示内部错误细节；聚焦回归 208 passed、1 skipped。
- `72d7fde`：OCR 块页码与请求不一致时拒绝该页；无识别内容时记录页码、推送空结果状态并将报告标记为部分完成，其他页和已完成分析继续保留。未知主体和期间仍不升级为财务事实；聚焦回归 207 passed、1 skipped。
- `d5e9b94`：单报告结论中同时出现归母净利润及未注明口径的单一净利率，且两类利润率均有可计算证据时，过滤该模糊结论；同比和多指标复杂语句仍不构成全面核验。聚焦回归 110 passed、1 skipped。
- `499d1dd`：对单一指标、单一数值的明确净利率等陈述，按展示精度与程序结果及输入引用核对；同比、环比、变化描述及复杂多数值句保守跳过，不构成通用财务陈述核验。聚焦回归 109 passed、1 skipped。
- `3e2b3bc`：比率计算向模型明确标示全部净利润与归母净利润口径；多个来源得到相同结果时，只需其中一组完整输入血缘。聚焦回归 107 passed、1 skipped。
- `c5eec08`：归母净利率与总净利率分别按归母净利润及净利润计算并绑定各自输入证据，避免相同数值时交叉引用；聚焦回归 106 passed、1 skipped。
- `1d92953`：新图表带数值核验版本；历史报告详情读取时隐藏无新版本标记的旧图表并提示重新分析，原文件不改写。聚焦回归 181 passed、1 skipped；agent-browser 自动回归因缺少 CLI 跳过，实际浏览器打开了 v3 历史报告，旧 v4 图表提示仅经单测验证。
- `62f20da`：黄金报告文件存在性检查显式返回 `evaluation_status=not_evaluated`，避免误认为执行了真实分析质量评测；聚焦回归 92 passed、1 skipped。
- `4b8d085`：对相邻页的明确合并报表，按上一页表头、双列数值锚点和本页科目、坐标保守提取跨页图表证据；来源记录表头页及数据页。真实长江电力 2025 年报样本恢复第 81 页资产和负债以及第 88 页三项现金流，其他跨页版式不保证覆盖；聚焦回归 187 passed、1 skipped。
- `f8252d1`：财务结构图每一行必须与同一本期合并 PDF 单元格的科目、显示名、人民币单位和数值相符；不匹配或缺少单位时不展示。值以亿元展示，允许最多 0.005 亿元的显示舍入差。历史已保存图表不会自动重算，重新分析时证据不足可能不再生成图表；聚焦回归 90 passed、1 skipped。
- `85ce824`：仅在合并利润/现金流表明确披露全年期间、人民币元、双年度及行列无歧义时重组年度表头。真实长江电力 2025 年报第 84 页恢复两条收入单元格，跨页及其他版式仍未完整覆盖。
- `b468a66`：明确的合并报表内，项目/附注及双日期表头被拆字时可保守重组；仅在人民币元、当前日期在前、行名精确匹配且本期/上期各一个数值时恢复左对齐行名。真实长江电力 2025 年报第 80 页恢复 1 条货币资金单元格；跨页、年度与其他版式未覆盖，不代表整体召回率。聚焦回归 83 passed、1 skipped。
- `0cf5797`：同一来源返回同口径但数值超出容差的记录时，统一标记冲突，不再作为单来源有效事实；聚焦回归 88 passed、1 skipped。
- `cc0236d`：PDF 文本坐标合并页面变换矩阵；结构图单元格仅取有明确合并三大报表标题的页面，拒绝变动列和数字行名。复杂跨页/拆字表头可能缺少可视化；真实长江电力 2025 年报样本仍未提取到合格单元格，不能据此声称召回已改善。聚焦回归 82 passed、1 skipped。
- `75a20ff`：单报告快速和主题结论中，明确写出与程序计算一致的净利率/现金流净利润比时，要求引用全部计算输入；这是有限的文本匹配，不是任意财务数字或推理的完整核验。聚焦回归 95 passed、1 skipped。
- `21de1f8`：单报告快速与主题分析输入增加同来源、同报告、主体、期间、单位、币种及调整口径的净利率和经营现金流/净利润比，程序计算记录两个输入证据 ID；缺少可比数据、冲突、分母非正或计算溢出时不计算。同一 Tushare 报表类型才可组合。当前要求模型引用输入，但尚未形成完整的结论级公式核验；聚焦回归 93 passed、1 skipped。
- `d903f1e`：财报主题和用户关注点可在文本页内选择命中位置附近的有界片段；超出页数上限时优先保留命中页，未命中保留原抽样。证据 ID 与单页边界不变，不保证语义检索召回；聚焦回归 66 passed、1 skipped。
- `90e15c1`：OCR 补充证据冲突时，从最终报告移除依赖冲突证据的快速结论和主题，保留冲突状态并标 partial；不代表已完成 OCR 主题增量重分析。聚焦回归 53 passed、1 skipped。
- `8512db2`：OCR 页面异常保留已有结果，记录失败页并将报告标为 partial；聚焦回归 52 passed、1 skipped。
- `b319ca7`：Tushare 返回行须匹配请求的股票代码，缺失或不匹配的行不附着到目标报告；聚焦回归 77 passed、1 skipped。
- `810e877`：财报证据比较同时区分报告身份与调整状态，避免不同公司或调整前后数据互相验证；聚焦回归 80 passed、1 skipped。
- `b95a689`：AKShare 每股收益保留 `yuan/share` 单位；不再将股东权益合计当作归母权益。影响新生成证据，历史已保存报告不会自动更新；聚焦回归 74 passed、1 skipped。
- `b0c54de`：财报质量评测中同口径证据带冲突标记时禁止计为匹配。
- `7d3d943`：来源比较的 1 元绝对容差按金额单位折算，百分比等未知单位不套用金额下限；新增独立标注与分析产物证据比对，空样本准确率及无耗时数据返回 null。页码匹配不等于完整论断支持；真实报告与人工质量复核尚未执行。
- `5aa99f7`：AI 请求头或编码无效时改为固定错误提示，避免泄露密钥；其他错误处理保持原路径，分析事件与 SSE 保留安全提示。
- 历史实现已在设计台账中确认；原始合并记录缺失，详见[动态证据化财报分析](superpowers/DESIGN-REGISTRY.md#dynamic-evidence-analysis)等台账条目。

<a id="analysis-reading"></a>
## 分析阅读、历史与可视化

`ce15035`：分析结果有内容时提示结论及计算仍需结合原文核对，避免将来源核验等同结论核验；这是报告级提示，逐条结论核验仍在实施中。前端、分析与历史聚焦回归 245 passed。

`8a891bd`：分析任务结束后继续分批读取剩余事件，避免事件多于单批上限或完成时发生并发写入时截断重放；财报分析回归 430 passed、1 skipped，追加边界回归 21 passed、1 deselected。

`6d583ee`：刷新或其他标签页首次恢复进行中的分析时，从头重放任务事件以恢复已有快速结论和详细内容；已有页面继续增量接收。财报分析聚焦回归 429 passed、1 skipped。

`e4c891c`：修复断线轮询关闭后旧请求仍可能更新新任务页面或再次重试的问题；关闭期间尚未发出的请求也不会启动，重新连接同一任务互不干扰。财报分析聚焦回归 427 passed、1 skipped。

`ff753a9`：旧版历史报告详情展示财务核验提示，保留原有报告内容；新版本分析不会显示该提示。详情接口新增可选 `needs_financial_recheck` 标记，旧报告文件不变。

**用户行为**：分析过程通过 SSE 渐进展示；快速结论优先，详细主题按证据质量动态出现并排序。历史结果可重开；结构性财务数据以图表/卡片展示；PDF 引用可定位页码。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `webapp/history.py`、`webapp/server.py`、`financial_report_fetcher/visualizations.py` |
| 前端 | `webapp/static/analysis_workflow.js`、`analysis_visualizations.js`、`app.js`、`style.css` |
| 关键不变量 | 主题不能因固定 Tab 占位而展示空内容；结论标签必须反映实际完成/降级状态；PDF 页码链接仅在可信、本地服务路径可用时生成 |
| 验证 | `tests/unit/test_progressive_analysis_ui.py`、`test_analysis_workflow_js.py`、`test_analysis_visualizations_js.py`、`test_visualizations.py`、`tests/browser/test_analysis_tab_priority.py`、`test_financial_structure_visuals.py` |
| 设计与记录 | [渐进式财报报告阅读体验](superpowers/specs/2026-09-08-渐进式财报报告阅读体验-design.md)、[主题 Tab 优先级](superpowers/specs/2026-09-10-分析主题Tab优先级-design.md) |

**变更记录**

- `6189278`：PDF 对照页以实时事件推送并写入报告；任务快照同步保存来源错误、图表、证据目录、OCR 页状态与主题状态，切页或刷新可恢复。聚焦回归 414 passed；浏览器回归 2 skipped。
- `17e4dab`：主题 Tab 优先级。
- `1107509`：财务结构可视化。

<a id="rag"></a>
## RAG 知识库与检索

**用户行为**：默认由用户单独选择 PDF 或分析报告手动加入知识库；可按公司、报告期等条件检索并问答；在启用配置时，为分析提供检索上下文；检索质量不足时可选本地 reranker 精排。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `financial_report_fetcher/rag/file_catalog.py`、`financial_report_fetcher/rag/model_assets.py`、`financial_report_fetcher/rag/qwen_embedding.py`、`financial_report_fetcher/rag/chunking.py`、`financial_report_fetcher/rag/embedding.py`、`financial_report_fetcher/rag/ingest.py`、`financial_report_fetcher/rag/store.py`、`financial_report_fetcher/rag/snapshot.py`、`financial_report_fetcher/rag/snapshot_builder.py`、`financial_report_fetcher/rag/qa.py`、`financial_report_fetcher/rag/analysis.py`、`financial_report_fetcher/rag/reranker.py`、`financial_report_fetcher/rag/web_search.py` |
| CLI/API | CLI 入口在 `financial_report_fetcher/__main__.py`；Web RAG/聊天路由在 `webapp/server.py` |
| 关键不变量 | `report_id` 过滤贯穿检索；索引缺失诚实降级；向量和 manifest 仅以不可变候选快照及单一 `active.json` 一起发布，失败保留旧版本，读租约保护旧集合；直接 upsert/delete 禁用；旧库默认不打开或迁移，仅离线显式确认后读取隔离副本；同路径单进程 owner；模型身份必须与活动版本一致；网页搜索失败不返回原始异常文本 |
| 验证 | `tests/unit/test_qwen_*.py`、`test_rag_manual_*.py`、`test_rag_model_assets.py`、`test_rag_readonly_status.py`、`tests/unit/test_rag_snapshot*.py`、`test_rag_ingest.py`、`test_rag_store.py`、`test_rag_cli.py`、`test_rag_qa.py`、`test_rag_analysis.py`、`test_rag_reranker.py`、`test_server_api.py` 对应 RAG 与补报节点；`scripts/benchmark_rag_snapshot.py` 仅用新建目录和合成数据 |
| 设计与记录 | [RAG 知识库与通用问答](superpowers/specs/2026-08-17-RAG知识库与通用问答设计.md)、[RAG 增强多维度分析](superpowers/specs/2026-08-18-RAG增强多维度分析设计.md) |

**变更记录**

- `6906a3d`、`45980b9`、`5305ef3`：默认关闭自动摄取，Web 支持单来源手动加入及同任务去重，本地 Qwen3 固定 revision 校验与文档/查询独立编码；新目录显式初始化空库，非空目录不导入，旧 FastEmbed 快照身份保持兼容。独立归档禁网聚焦 347 passed；隔离合成文件的桌面/平板/移动浏览器验证成功与失败恢复，未验证真实报告检索质量。
- `0e8d6de`（含 `e9db005`、`720166d` 等）：索引更新、删除及 manifest 原子快照发布，故障不破坏已发布版本；旧索引不自动迁移、查询与写入需先离线显式初始化；同一路径不能跨进程并用。资源限额和临时空间成本见 README；真实旧索引导入须单独授权，未执行。
- `5aa99f7`：Web 初始化将报告和分析目录绑定至真实摄取服务，避免使用错误目录；网页搜索异常返回固定失败提示以防泄露，失败接口结构保持不变。

<a id="trusted-chat"></a>
## 可信智能问答

- `92c7e8d`（2026-12-02）修复 `108849601a57` 公司经营问答在本地无报告时的计划与权限冲突，单公司网页恢复路径启用既有身份查询绑定，模糊自动补全不再误判普通词为其他公司。查询加入截至日期并优先当年披露。原问题实测会话 `2492934f8693` 返回2026三季报经营分析，历史正文一致，浏览器核对正文与来源链接；数字未形成结构化核验，仍为部分完成。139项聚焦回归和2项API回归通过。

- `a1da08e`（2026-12-01）验收补修：对上一轮大盘判断的数据依据追问，在确认未切换主体后保留行情取证与数字核验，避免误入通用知识路径。四轮真实会话 `0f5fc010b665` 均保存18条事实，第四轮记录原运行来源复用，流式正文与历史回读一致。最终带主体校验版本在会话 `420ab32524f1` 双轮复测通过，第二轮保留18条事实和原运行ID，浏览器刷新后数据表与正文一致。282项聚焦回归、3项API回归通过。

- `5c60f0a` 修复行情归因连续追问、网页优先取证及来源等待上限，388 项相关回归通过，3 项聚焦 API 回归通过。直接行情接口故障时保留网页来源和部分完成状态。

- `fea48eb`：行情回答突出开篇判断，区间涨跌幅与采样日期默认可见，走势图和逐期明细支持展开。验证入口为 `tests/unit/test_chat_rendering_js.py`。

`19e47f0`：离线评测接入图路由的固定模型替身，冻结请求解析时间，避免股票代码被替身误识为年份，并让报价样例使用新版结构化输出；主动搜索测试按当前单公司范围权限检查。评测器版本改为 v4，与旧版不可直接比较；图工具调用及其他行情结构化样例仍不完整，不能据此评价真实模型质量。评测及关联回归 149 passed；21 个离线样例中 18 个状态符合预期、6 个触发评分问题，仍需逐项核查。

`12121be`：报价目标只有在正文实际包含匹配的报价数值时才可标记已覆盖，避免共享来源的其他结论冒充报价完成；无法识别的表达仍保守标记待核。相关回归 162 passed。

`1371e4e`：指数降级分析仅在同一来源快照内比较，拒绝跨快照拼接、歧义来源、无效或未来日期和非正指数值；可能使此前可用的跨源比较降级为单点说明。行情、问答及核验回归 346 passed。

`8e97c07`：对模型识别的两个及以上行情或财报目标，最终结果和会话历史记录保守的逐项状态；仅来源、时点、主体、事实身份和正文核验均匹配的受控报价标为已覆盖，其他目标暂标结果待核并使整轮为部分完成。状态不等于分析质量审阅，尚不自动判断走势、财报披露、风险等目标已完成；旧会话无该字段仍可读，新 `answer_unreviewed` 原因值要求读取端支持新版。关联回归 586 passed，合成 API 4 passed；旧报价 API 用例在变更前同样失败。

`334ece2`、`f6d27f6`：在全库范围内，复合问题明确询问财报披露日期且搜索已获授权、预算足够时，可安排一次可选搜索；该记录的默认公司网页限制仍适用；2026-12-02 起，公司经营的无本地报告、未指定报告期恢复路径可显式启用受公司身份绑定的网页查询，普通全库查询及历史期规则沿用原合同。披露日期区分报告期、预计与实际日期；是否有可靠日期来源尚未自动判定为完成。权限边界及问答回归 264 passed。

`22d1a90`：意图识别可返回有界多任务建议，并在图检查点、行情及普通问答生成中传递；提示对证据不足的目标明确缺口，建议本身不扩大来源权限。兼容旧单任务输出；来源规划、各项完成度推导及质量审阅尚未贯通，不能据此认定任务已回答。问答及图执行关联回归 497 passed，合成 ASGI 覆盖；真实模型效果未验收。

`42329c5`：报告问答区分营业收入与营业总收入；同一分句混合两项收入或两类利润且数值归属不明时不强行生成或核验单项事实。历史会话不自动改写，重新分析应用新规则。问答、财务和行情回归 557 passed。

`b03522a`：从报告片段提取及核验财务数值时，分别识别归母净利润、全部净利润与母公司报表净利润；归母并不自动表示母公司报表主体，无法确认主体时保留未知。历史会话事实不自动改写，需重新分析以应用新口径。问答、财务计算及证据核验回归 552 passed；完整经营质量分析仍在实施中。

`50a7f93`：同比及其他派生比较不再把未知主体、期间类型、单位或公司视为可比口径；重新分析时部分缺乏口径的数据不生成派生结论。问答、行情及证据核验回归 492 passed。

`acb532c`：多日大盘复盘在生成前提供窗口内可复算的指数区间变化与输入血缘，单日比较使用最近一条较早采样；同指标存在冲突或来源快照不同则不组合计算。历史派生值复核增加篡改反例。问答、行情及核验回归 475 passed；这是计算依据改进，不代表模型分析质量已验收。

`9790816`：指数行情降级回答对同一时间窗口的样本指数先给出同向、持平或分化及相对强弱，并说明市场广度、成交额和原因判断需要的依据；不把样本结论扩展为全市场结论。行情、回答与核验关联回归 430 passed；真实模型的深度分析质量仍待验证。

`367c999`：引入可选的结构化追问承接合同；服务端仅从同会话最近有效运行恢复可确认的单一公司或 A 股大盘、冻结行情窗口及有限的明确财报年度。当前用户的新对象和期间优先，旧模型响应兼容，历史回答不作为新事实或来源授权。已知限制：其他主体、多公司、复杂财报期间及跨轮事实引用尚未统一支持；真实模型多轮效果未验收。关联回归 293 passed、API 聚焦 5 passed；旧海尔报价测试在变更前同样失败。

`a1ee0ed`：等待用户补充行情主体时，简短回复“大盘”等会继承该轮已冻结的时间范围并转入大盘复盘；明确的新话题不继承旧待补条件。问答、历史与图执行聚焦回归 239 passed，新增会话 API 测试 1 passed；不表示一般多轮记忆已全面解决。

`ccf6e2d` 增加可选的分析判断合同和会话字段：判断必须引用该次回答的可用事实或来源，模型不能自报核验通过；`60d98c3`、`8bba8df` 保持问答图与旧检查点兼容。合同尚未接入实际生成或追问，不能据此认定分析质量已提升或阶段已验收。问答链路聚焦回归 308 passed，新增引用边界测试 2 passed。

分析判断增量（`db05760`、`fd315e0`）：分析型回答提示优先给出有依据的判断；指数规则降级仅在同一窗口下给出相对强弱；紧邻大盘回答的短归因追问承接对象和冻结窗口。无可引用事件新闻时，行情因果路径可保留当前已取得指数支持的分化判断，但不能确认具体原因。历史事实选择及原运行 ID 校验是内部组件（`5ad2996`、`94234e4`，`webapp/chat_followup_evidence.py`，测试 `tests/unit/test_chat_followup_evidence.py`），当前修复已接入完整四指数日线的来源复用，盘中快照超过两分钟重新取数；原因追问保留行情路径并按冻结日期搜索，无日期匹配结果时追加一次查询。行情来源等待限为每次6秒且最多2个后台工作，网页搜索优先执行；无直接行情时可基于带时点的网页报道生成部分完成答案。2026-11-30 实测会话 3a2dd9f82d43 三轮原问返回且历史一致，浏览器核对来源链接。直接行情源仍故障，完整升级继续实施；行情核验与来源授权不变。

财报期间澄清支持经主体验证的新鲜待补槽位中的两位年份；明确切换公司或大盘时不继承旧公司，多离散期间需先澄清。实现 `550461c`；聚焦回归 394 passed，相关 API 选择的 4 个失败与 main 基线一致；未运行真实提供方。

**用户行为**：从财报或聊天页发起多轮流式问答；简单问题保持简洁，复杂金融分析按事实、计算、推断、情景假设与未知组织回答；复杂研究任务会展示受限计划和实时步骤状态，可停止、重开并仅恢复未完成步骤；普通问答可新建/重开会话、停止生成；会话标题显示稳定可复制的 ID，历史列表隐藏 ID，反馈使用 session ID 定位，run ID 保留内部诊断；有界后台 worker 执行规划/取数，SSE 首帧提供运行身份和进度，支持协作取消与整轮超时。回答显示范围、运行状态和紧凑的“证据与来源”折叠区；助手回答按明确语义突出核心结论、比较与风险/限制，桌面比较并列、手机按字段纵向阅读，危险 HTML 不执行。聊天 PDF 引用进入历史页内嵌阅读器并定位页码，网页可打开来源，实时数据保留来源与数据截至时间；外部事实默认收起、按来源归组，展开后以表格显示对象/指标/期间/数值与单位，每组先显示 20 条。个股与大盘行情问题支持通用期限解析和短/中/长期默认窗口；短期行情在答案正文展示逐日收盘、相邻采样涨跌幅和区间变化，证据仍保留在来源区，冲突/单点不生成趋势；大盘复盘在多指数共享至少两个采样日期时展示相对涨跌图，个股至少两个合格日期采样时展示原始收盘价图，并保留收盘点位表和来源证据；上一轮图表/来源展示追问使用有界会话上下文且跳过检索，市场因果问题仍可搜索，来源详情展示安全转义后的实际搜索词；长区间按覆盖选择日/周/月 K 线，大盘中长期只描述主要指数并披露缺少同期全市场广度，覆盖不足时标记为部分完成。行情 quote/trend/recap 的模型草稿必须引用本轮可见来源或服务端 Fact，服务端核对来源、主体、日期、单位、数值与派生公式 lineage；未经核验的行情正文不会通过 SSE 或持久化。单公司问题缺少必要原文时，系统最多列出 5 份候选财报，用户明确选择并授权后才下载、索引并恢复原问题；重开会话可查看授权与补充结果。研究工作台按持久化的公司、行业、报告期、意图、状态和收藏筛选研究资产，支持收藏、编辑重问、分支追问和导出研究纪要；当结构化核验发现明确且可补的证据缺口时，仅在冻结范围内追加最多一次本地 PDF 定向检索；无新增证据即停止。研究 claim 的引用、Scope 与计算 lineage 校验仍 fail-closed；一般最终自然语言数值核验当前仅观察：Facts、EvidenceArtifact，或未降级且所有报告 ID 均在非 whole_corpus 冻结 Scope allow-list 内的 local PDF RAG 命中，均可在没有其他 blocker 时保留未被事实映射核验的候选并标为 partial；无报告 ID、越界/混合越界 ID、whole_corpus 仅有 ID 或检索降级仍 fail-closed。行情 quote/trend/recap 仍强制结构化来源与数值核验。工作台显示最近一次本地离线质量评测的健康与负向探针状态。助手回答继续以 Markdown/文本存储并通过白名单语义渲染突出结论、比较与风险；比较表桌面并列、窄屏按字段纵向阅读，行情方向标签只依据可计算结构化事实生成。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `webapp/chat_models.py`（运行/证据契约）、`webapp/chat_scope.py`（范围解析）、`webapp/agent_graph/request_contract.py`（新请求 Scope/Policy 契约）、`webapp/chat_policy.py`（意图与工具策略）、`webapp/chat_time.py`（上海时区及通用行情期限窗口解析）、`webapp/chat_runs.py`（有界 worker/事件通道/超时/取消）、`webapp/source_runtime.py`（运行级授权、调用预算与去重）、`webapp/source_adapters.py`（来源规范化）、`webapp/chat_execution.py`（证据投影与终态）、`webapp/execution_executor.py`（计划步骤/进度）、`webapp/chat_facts.py`（事实归一与冲突）、`webapp/chat_verifier.py`（论断核验）、`webapp/market_answer_evidence.py`（行情主张证据核验）、`webapp/chat_evidence.py`（证据标准化）、`webapp/chat_store.py`（持久化）、`webapp/chat_supplement.py`（一次性授权与受控下载）、`webapp/evidence_identity.py`（证据身份与受信页码规则）、`webapp/research_workspace.py`、`research_export.py`（工作台/导出）、`webapp/chat_evaluation.py` 与 `scripts/run_chat_evaluation.py`（固定产物回放）、`webapp/chat_runtime_eval_*.py` 与 `scripts/run_chat_runtime_evaluation.py`（运行级离线评测）、`webapp/chat_context_budget.py` 与 `webapp/chat_retrieval_window.py`（上下文预算和证据窗口）、`webapp/server.py`（SSE/API）、`financial_report_fetcher/rag/qa.py`（范围过滤、策略门控与上下文生成）、`financial_report_fetcher/rag/web_search.py`（出站查询规范化）、行情答案、个股/多指数图表和查询词详情由 `webapp/static/chat_rendering.js`、`chat_market_charts.js` 与 `style.css` 管理 Chart.js 实例；助手答案语义化 Markdown 由 `webapp/static/chat_answer_presentation.js` 控制；个人记忆由 `webapp/chat_memory.py`、`chat_memory_service.py`、`chat_memory_store.py` 管理 |
| 研究来源内部基础 | `webapp/research_source_authority.py`、`research_source_broker.py`、`research_source_adapters.py`、`research_source_deletion.py`、`research_deepseek_transaction.py`、`source_call_ledger.py`、`chat_store.py`；验证入口 `tests/unit/test_research_source_*.py`、`test_research_broker_sigkill.py`、`test_research_dispatch_permission.py`。仅内部切片，尚未接入生产研究路由；补报引用及 PDF/MCP 来源仍不支持。单活动应用写进程；持久授权 fresh 读取、版本绑定和未知结果不自动重发，不宣称跨 JSON/SQLite 原子或防同进程攻击。 |
| 研究图内部执行内核 | `webapp/agent_graph/research_graph.py`、`research_state.py`、`webapp/research_model_broker.py`、`research_model_ledger.py`；验证入口 `tests/unit/test_agent_graph_research*.py`、`test_research_model_*.py`。仅内部装配，支持预先冻结计划中的 Web 搜索、验证和综合；其他步骤拒绝或记录 partial，成功综合也只标 partial。模型每研究运行暂定最多 4 次，发送前预扣，未知结果不重发；模型结果仅保留在最多 128 条的进程内存中，进程退出或缓存淘汰后返回 partial，不重发；禁用模型调用的 LangSmith tracing。checkpoint 只保存游标和引用，恢复重读授权与 binding。生产研究路由与现有行为不变，不支持模型规划、PDF/MCP 或补报授权引用，未验证真实 provider。 |
| 前端 | `webapp/static/app.js`（会话、范围栏和流消费）、`chat_rendering.js`（回答/证据渲染）、`chat_answer_presentation.js`（助手答案安全 Markdown 语义渲染）、`chat_market_charts.js`（个股/多指数图表配置与生命周期）、`style.css` |
| API/数据契约 | `POST /api/chat/stream`；`POST /api/chat/runs/{run_id}/cancel`；`POST /api/chat/supplements/{supplement_id}/resolve`；`POST /api/chat/research/{run_id}/resume`；`GET /api/research/workspace`、`PATCH /api/research/runs/{run_id}/favorite`、`GET /api/research/runs/{run_id}/export`、`GET /api/research/quality`；本地质量命令 `scripts/run_chat_evaluation.py` 仍只回放固定 AnswerRun fixture；运行级离线评测另用 `scripts/run_chat_runtime_evaluation.py --cases tests/fixtures/chat_runtime_eval_cases.json --output <isolated-json> [--review-packet <isolated-review-json>]`；其 report schema v3 携带用例清单 canonical SHA-256 fingerprint，v1 用例清单仍可读取，跨 fingerprint/schema 报告不可比较；真实提供方入口 `scripts/probe_chat_live.py` 仅 dry-run 校验、不联网；`AnswerRun` 持久化 `scope`、`intent_decision`、`tool_policy`、`facts`、`conflicts`、`verification_report`、`artifacts`、`tool_artifacts`、补充摘要与运行状态；研究运行另持久化受限计划、步骤状态、版本化结构化分析产物及有界补证迭代/预算快照（旧运行缺少可选字段时按未知用量和空迭代安全读取）；工作台与质量侧车（`data/research_workspace.json`、`data/research_quality_summary.json`）不入库；旧答案可能不含证据包；执行计划 WebSearch query 最长 300 字，安全摘要写入 `ToolArtifact.arguments_summary` |
| 关键不变量 | 新请求统一冻结 Scope/Policy，来源开关相互独立，local-only 在执行门禁止外部来源；保留公司网页限制；worker 并发、事件缓冲和整轮期限均有上限；提交 worker 前登记 run，提交失败回滚登记；若执行器已接受任务后才抛错，不保证撤销已接受任务；同键来源调用锁等待支持协作取消，取消后不 claim 或启动来源；协作取消不保证中止在途同步调用或 SQLite 锁等待，超时/取消后不再启动下一来源；`company_only` 是硬 `report_id` 与外部工具身份边界，不能静默扩展到跨公司/跨期间；仅显式同业/比较问题才可扩至 `company_industry`，并标注“本地可检索同业样本”；工具只能来自意图策略允许集，网页查询/行情代码均绑定冻结 Scope；外部调用按实际尝试计入同一运行预算并去重，禁止执行计划和生成阶段重复自主取数；来源数据时间与获取时间分开保存，失败/未知时间不能伪装成成功；required 来源缺失时停止生成确定性结论，来源失败必须影响终态；研究计划不得扩权，检索步骤只持久化证据/事实/冲突与结构化分析，不以临时回答充当最终答案；补证只处理确定性验证缺口和计划/范围已授权来源，当前生产适配器最多执行一次本地 PDF 查询，不回退外部工具循环；started 请求先持久化，恢复时不重放未知结果，无新增证据停止，候选综合不得作为最终答案；最终综合仅消费已完成步骤产物，并校验 claim 引用、范围及计算 lineage，结构化主张无法验证时 fail-closed 为安全 partial；一般自然语言最终回答的 `unsupported_numeric_claim` 在默认观察模式下仅记录，不因缺少授权证据单独屏蔽候选；候选保留时核验报告仍为 blocked、运行标为 partial。`CHAT_ANSWER_VERIFICATION_ENFORCEMENT=1` 恢复数值阻断；其他/混合 blocker、Scope/来源完整性和未知问题仍 fail-closed。普通回答的授权 RAG 证据仍要求成功、未降级且报告 ID 全在非 `whole_corpus` 冻结 Scope allow-list；此判定不再是候选展示前提。行情 quote/trend/recap 与结构化研究引用、范围及计算 lineage 始终强制核验；步骤产物须立即持久化，恢复只重跑未完成步骤且复用原问题与冻结策略；SSE 只投影安全状态/摘要，不内联研究 artifacts；工作台筛选只依赖持久化元数据，收藏/导出/记忆只引用不可变运行与证据，删除会话保留独立记忆并披露数量；仅用户显式保存且已核验的 PDF 事实（正页码证据）、可用证据或含证据的决策可入记忆，`reference/conflict/unavailable` 与 stopped 残片一律拒绝，记忆读接口对异常侧车 fail-closed；质量端点只读预计算 health/probe 汇总且仅返回白名单 failure 码与计数，不回传原始用例、prompt 或失败文本；稳定 Fact ID 用于证据身份引用；缺少期间、口径、主体、单位或受控来源/时间的事实不得进入确定性结论，冲突必须披露；补充下载仅在同公司原问题获得一次性明确授权后执行，候选与选择均不超过 5，跨会话/跨问题/重放一律拒绝；仅 `source="pdf"` 索引成功的报告可进入恢复范围；短期行情表格只从同一对象的 market Fact 生成，至少两个一致日期采样才计算变化，不用价格序列证明涨跌原因；多指数图表仅使用当前 AnswerRun 的可信共同日期事实，至少两个指数且至少两个共同采样点，按首个共同点归一至 0%，冲突/混周期系列排除、不插值、不新增行情请求，图表失败时隐藏空 canvas 并保留表格与来源证据；个股图仅使用当前 run 中与冻结范围相符的合格 security price Facts，至少两个有效日期，纵轴保留原收盘价且 tooltip 明确显示较首点变化。行情回答仅在 `market_quote`、`market_trend`、`market_recap` 开启 JSON claim 解析；原始来源 pointer 要求完整 payload 在模型上下文可见，派生指标需服务端公式 Fact；模型 draft 不持久化，ClaimVerifier/coverage 终态通过后才释放正文。仅上一轮展示/来源追问走单步上下文回答并禁用检索和外部工具；其他问题仍按本轮意图规划，实际出站 WebSearch query 经限长/脱敏后按调用持久化并在来源详情安全转义展示；答案深度由服务端确定，只改变组织方式而不扩展冻结 Scope、ToolPolicy、来源授权或预算；简答只压缩表达，不放松证据和限制要求；不请求或持久化私有思维链；用户可见状态/错误不暴露逐回答 run ID，反馈提示使用会话 ID |
| 证据呈现规则 | 外部事实与来源默认收起，不显示原始摘要、片段或工具参数；按 provider/tool/数据时间/状态/实际搜索词归组，WebSearch query 仅以安全摘要持久化并以转义纯文本展示；利用 `source_id`/`evidence_ids` 关联事实，数据时间或状态不同不合并，无法匹配时明确标为未关联；结构化表格呈现对象、指标、期间、数值与单位，每组先显示 20 条，其余原生折叠查看更多；同 PDF 同页、同网页 URL 去重；单 PDF 超过 3 个不同页码仅保留首页链接；无可信 PDF URL 时只显示不可用状态，绝不伪造跳转；聊天 PDF 链接同源进入历史页内嵌阅读器，匹配本地报告后定位引用页，无匹配时留在历史页并提示不可用 |
| 验证 | `tests/unit/test_s2_request_contract.py`、`test_s2_source_authorization.py`、`test_s2_asgi_local_only.py`、`test_s2_web_entry.py`、`test_s2_ledger_recovery.py`、`test_s2_research_history_recovery.py`、`test_s2_market_overview_asgi.py`、`tests/unit/test_chat_runs.py`、`tests/unit/test_chat_answer_presentation_js.py`、`test_chat_models.py`、`test_chat_scope.py`、`test_chat_policy.py`、`test_chat_facts.py`、`test_chat_verifier.py`、`test_source_runtime.py`、`test_source_call_ledger.py`、`test_source_adapters.py`、`test_execution_executor.py`、`test_research_executor.py`、`test_agent_graph_market.py`（取消节点）、`test_rag_context.py`、`test_rag_policy_m2.py`、`test_chat_policy_eval_cases.py`、`test_chat_evidence.py`、`test_chat_store.py`、`test_chat_store_safety.py`、`test_chat_supplement.py`、`test_chat_supplement_ui.py`、`test_chat_rendering_js.py`、`test_server_api.py`、`tests/browser/test_chat_source_runtime.py`、`tests/browser/test_chat_reliability_p2.py`、`tests/browser/test_chat_reliability_p3.py`、`tests/browser/test_chat_trust_flow.py`、`tests/unit/test_chat_runtime_eval_cases.py`、`test_chat_runtime_eval_runner.py`、`test_chat_runtime_eval_report.py`、`test_chat_answer_depth.py`、`test_chat_retrieval_window.py`、`test_chat_context_budget.py`、`test_chat_live_probe.py`、`test_chat_policy_flow.py`、`test_chat_pdf_supplement.py`、`test_chat_horizon_matrix.py`、`test_chat_market_charts_js.py`、`test_chat_followups.py`、`test_execution_plan.py`、`test_execution_planner.py` |
| 设计与记录 | [可信 Agent 设计](superpowers/specs/2026-09-10-智能问答可信Agent升级-design.md)、[M1 计划](superpowers/plans/2026-09-10-智能问答可信Agent-M1.md)、[问答可靠性优化总设计](superpowers/specs/2026-09-24-chat-reliability.md)、[第一阶段实施计划](superpowers/plans/2026-09-24-chat-p1.md)、[第二阶段设计](superpowers/specs/chat-reliability-p2.md)与[计划](superpowers/plans/2026-09-24-chat-p2.md)、[第三阶段设计](superpowers/specs/chat-reliability-p3.md)与[计划](superpowers/plans/2026-10-08-chat-p3.md)、[第四阶段设计](superpowers/specs/chat-reliability-p4.md)与[计划](superpowers/plans/2026-10-08-chat-p4.md)、[市场链路修复设计](superpowers/specs/2026-10-09-chat-market-routing-repair-design.md)与[计划](superpowers/plans/2026-10-09-chat-market-routing-repair.md)、[通用期限行情设计](superpowers/specs/2026-10-09-individual-and-market-horizon-analysis-design.md)与[计划](superpowers/plans/2026-10-09-generic-market-horizon-analysis.md)、[外部参考展示设计](superpowers/specs/2026-10-12-ref-display.md)与[计划](superpowers/plans/2026-10-12-ref-display.md)、[短期行情答案设计](superpowers/specs/2026-10-12-short-market-answer.md)与[计划](superpowers/plans/2026-10-12-short-market-answer.md)、[多指数行情图表设计](superpowers/specs/2026-10-12-multi-index-market-chart-design.md)与[计划](superpowers/plans/2026-10-12-multi-index-market-chart.md)、[个股价格图表设计](superpowers/specs/2026-10-12-individual-stock-price-chart-design.md)与[计划](superpowers/plans/2026-10-12-individual-stock-price-chart.md)、[上下文追问与搜索溯源设计](superpowers/specs/2026-10-12-context-aware-followup-search-audit-design.md)与[计划](superpowers/plans/2026-10-12-context-aware-followup-search-audit.md)、[行情回答证据核验设计](superpowers/specs/2026-10-19-market-answer-evidence-design.md)与[计划](superpowers/plans/2026-10-19-market-answer-evidence.md)、[行情默认值与多轮补槽设计](superpowers/specs/2026-10-20-market-intent-defaults-followup-slots-design.md)与[计划](superpowers/plans/2026-10-20-market-intent-defaults-followup-slots.md)、[答案深度契约阶段 A 设计](superpowers/specs/2026-10-21-chat-deep-analysis-baseline.md)与[实施计划](superpowers/plans/2026-10-21-chat-deep-analysis-baseline.md)、[结构化研究产物阶段 B 设计](superpowers/specs/2026-10-21-chat-research-artifacts.md)与[实施计划](superpowers/plans/2026-10-21-chat-research-artifacts.md)、[有界补证阶段 C 设计](superpowers/specs/2026-10-21-chat-bounded-evidence-loop.md)与[计划](superpowers/plans/2026-10-21-chat-bounded-evidence-loop.md)、[困难金融评测阶段 D 设计](superpowers/specs/2026-10-21-chat-financial-evaluation.md)与[计划](superpowers/plans/2026-10-21-chat-financial-evaluation.md) |

**变更记录**

- `6946bac`（核心实现 `91231f5`）：阶段 D 切片 2 内部研究图、模型调用预算与内存结果边界；未接生产研究路由，能力和限制见上方。独立源码归档禁网合成回归 715 passed、阶段 A–C 关联回归 501 passed，含 SIGKILL 与存储隐私检查；真实 provider 未验证。
- `a7fa754`：合入阶段 D 研究来源可信基础切片 1，包含固定来源 adapter/broker、fresh 权威读取、版本化绑定、单次发送门和取消/删除恢复基础；未切换生产研究路由，不代表 Stage D 完成。旧任意 JSON 绑定仅作非可信兼容存储，不能升级为可信绑定。合入后独立归档禁网、合成数据聚焦 541 passed，包含来源及删除子进程崩溃窗口；未验证真实 provider 或生产投影。
- `d957f77`、`b3ba687`：会话存储损坏或无法无损归一化时保留可解析历史并阻止全部存储写入，固定 503 不泄露文件路径；缺失文件仍可创建，损坏的附属数据不会再被静默丢弃。会话文件为符号链接时只读以免原子替换覆盖链接；不保证其他进程同时改写文件的安全。禁网聚焦回归 272 passed。
- `ecfb585`、`bba5fc4`（验收代码快照）：模型解析失败或将问题误判为非金融/金融知识时，仅对整句匹配的无主体、无歧义大盘请求兜底为大盘行情；其他复杂或含歧义问题不扩展该兜底。显式本地限制按有限固定表达识别，有限否定识别避免部分非限制性表述误禁外部来源，并非通用自然语言否定解析。验证入口：`tests/unit/test_chat_intent_market_fallback.py`、`tests/unit/test_s1_broad_market_asgi.py`、`tests/unit/test_s2_asgi_local_only.py`、`tests/unit/test_s2_local_only_asgi.py`；隔离离线验收共 288 passed、exit 0，使用合成 provider，未验证真实来源。
- `e1ff561`：统一新请求 Scope/Policy，来源独立开关及 local-only 执行门，行情来源按次计费，保留公司网页限制。合入后私有归档、合成配置及禁网 sandbox 的 539 个指定节点全部通过；MCP 为合成夹具，不等于真实 MCP 验证，研究测试不等于真实研究执行后恢复或 graph checkpoint 端到端恢复验证。
- `6254ba5`（代码）、`c592ee7`（测试）：同键来源锁等待支持协作取消，覆盖锁竞争及取得锁后取消；不保证取消在途同步调用或 SQLite 锁等待。合入后私有归档、合成配置及禁网 sandbox 下六个完整测试文件与两个行情图取消节点共 104 passed。
- `4f85b32`：先登记聊天 run 再提交 worker，提交失败时回滚登记，避免竞态与残留；执行器接受任务后再抛错时不保证撤销任务。合入后私有 git archive、合成配置和禁网 sandbox 下运行 `tests/unit/test_chat_runs.py` 及 `tests/unit/test_server_api.py::test_cancel_chat_run_requires_matching_session_and_stops_active_worker`，18 passed。
- `708e06a`：按服务端解析的任务深度选择简洁、分析型或研究型回答契约；明确区分证据事实、确定性计算、推断、情景假设和未知。显式简答只缩短组织，不改变证据要求；深度不扩展权限/预算，离线运行评测覆盖 14 个场景。聚焦回归 394 passed、3 deselected；离线评测 14/14 状态匹配、0 blocking、0 harness errors。基线已有的 WebSearch 默认时间断言及设计台账完整性失败经 `496315d` 复现。
- `6706f23`：分析/研究类股票、财报与行情任务在 WebSearch 已授权且预算允许时，主动增加一次公开资讯证据；明确本地限定、直接查数和概念定义不强制搜索，搜索失败保留已有结构化证据。今日 A 股复盘预算默认硬上限 15→16，显式更低配置不提高。聚焦回归 565 passed、3 deselected；运行评测相关测试 107 passed；20 场景基线/候选均 0 harness errors/阻断、20/20 终态匹配，候选 10 次离线搜索、无意外调用回归。真实 Provider 与人工质量审阅未执行，不宣称真实答案质量提升。
- `0983b69`：助手回答增加白名单 Markdown 语义分区与响应式比较表；仍以 Markdown/文本存储、原始 HTML 不执行，且仅对可计算结构化行情变化着色并显示方向文字。修复嵌套风险标题区段与首样本/零前值误报持平，并保留 markdown-it 缺失时的安全文本回退。聚焦验证 82 passed，`test_design_registry.py` 9 passed，三项 JS 语法与 `git diff --check` 通过；Browser QA `http://127.0.0.1:8766/#/chat` desktop/tablet/mobile 无 console/page errors、无页面溢出，QA 汇总报 1 个无请求明细的 4xx，直接网络清单仅 200/304；AI 未配置、无 Provider 调用。未安全重启其他本地服务，未推送远端。
- `6276701`：可信问答 M1，加入范围、证据包、运行状态和持久化。
- `60f281c`：紧凑证据与来源展示；新增折叠、去重、三页阈值和无头浏览器回归。
- `b1cd505`：过滤模型误写进正文的 DSML 工具调用标记，保留其余回答文字。
- `9e9f2ff`：兼容真实提供方的双分隔符 `｜｜DSML｜｜` 格式，并以现场结构回归覆盖。
- `64d62b9`：复用 `AnswerRun.id` 作为可复制诊断 ID，并以该 ID 关联问答开始/终态日志。
- `55c3189`：诊断失败日志仅保留 `run_id`、状态和异常类型，不记录问题正文或 traceback。
- `9e8abed`：流式异常响应改为安全提示与诊断 ID；旧单报告问答回退日志补充报告代码与期间。
- `1132bc6`：单公司问答缺少原文时提供最多 5 份可选候选；仅经一次性授权后下载并以 PDF 索引证据恢复原问题，持久化补充摘要并在重开会话展示；兼容性要求为单进程部署，补充登记表不跨进程共享。
- `3c64060`：可信问答 M2，增加受控意图与工具策略、范围绑定的实时/网页查询、事实归一/冲突和确定性论断核验；外部数据仅作带来源与时间的参考，评测通过真实 RAG 策略门控。
- `dca62e4`：可信问答 M3，研究任务展示受限计划和流式步骤状态；真实 RAG 产物逐步持久化，支持停止、历史重开和仅重跑未完成步骤的安全恢复。
- `7d89a7e`：可信问答 M4，新增研究工作台（元数据筛选、收藏、导出、编辑重问与分支追问）、可复核纪要导出与离线金融问答评测门槛。
- `e0dcde6`：可信问答 M4 P2，新增稳定 Fact ID 与统一后端证据身份规则；质量评测分离健康集与负向探针，使用显式本地命令原子生成仅含安全聚合的摘要，工作台显示质量状态。
- `f9472e6`：移除研究记忆与研究决策；删除保存证据/决策、记忆 API/UI/侧车及会话删除保留计数。兼容性：历史 `data/research_memory.json` 在启动时被精确删除，不再提供迁移、导出或只读入口。
- `c1c9a78`：智能问答可靠性第一阶段；运行级来源授权、调用预算与去重贯通计划执行、RagQA 上下文生成和 SSE 持久化；UI 保留成功/部分/失败来源及分离的数据时间/获取时间。兼容边界：旧 CLI `answer_stream` 默认调用不变；不新增数据源；数字/时间口径与异步/取消仍属后续阶段。
- `d197b1d`：智能问答可靠性第二阶段；公司身份与本地报告解耦，未知公司/时间先澄清；意图及上海时区市场窗口确定性冻结；复盘只披露实际返回日期与来源覆盖，50 条池截断不称市场总量；数字按主体、单位、期间和证据类别核验，派生计算保留证据；稳定常识允许明确标记的无检索单步回答。复盘市场调用≤7、总调用≤9、网页调用≤2，仍受更低配置和来源授权限制。

- `ee3c3d6`：智能问答可靠性第三阶段；后台 worker 并发上限 4、每轮事件缓冲 64，普通/研究超时默认 120/300 秒；提供步骤进度、协作取消和来源调用门控，显式研究意图固定进入 ResearchAgent。取消不会强杀在途同步调用，之后不再启动新来源。
- `03df820`：智能问答可靠性第四阶段；新增 9 场景真实 SSE 离线运行评测和脱敏对照报告；相关证据窗口使目标引用支持由 0/1 提升至 1/1，长历史预算比较降低约 36% 字符估计且来源调用数不变。真实提供方探测入口仅 dry-run，不访问生产环境。
- `91a34d8`：流式答案透传模型 `finish_reason`，对长度终止、明显断尾及分析表格缺少结论执行最多两次同证据续写（续写禁用工具并限制输出）；续写耗尽时，行情仅用已验证的同主体日 K 事实生成完整短结论，其余回答以 `partial` 提示失败，不把残片标为完成。
- `bcf854c`：行情回答数字校验失败时，若有同主体、同窗口的行情事实，回退生成并重新核验确定性短答；区分答案校验失败与来源覆盖不足，并将安全 issue code 关联诊断 ID。
- `fd7d38a`：补全重试耗尽时也复用已取得并核验的行情事实生成短答，不再提前返回通用重试提示；无可用事实时使用行情专属提示。聚焦回归 286 passed；原 query `分析福耀玻璃近期行情` 本地端到端返回 completed、verification passed、5 条 K 线事实。
- `536043d`：在同一 fast-forward 中合入市场路由修复分支历史提交及个股/大盘通用行情期限、模糊短中长期默认值、日/周/月 K 线适配；大盘广度缺失时输出已核验的指数 fallback。聚焦回归 296 passed；Q1–Q15 本地接口验证已记录，覆盖不足按 partial 呈现。
- `4d79eb8`：短期个股/大盘答案正文展示逐日收盘、相邻采样涨跌和区间变化，避免无请求的中长期警示；单点/冲突事实不推导趋势。聚焦单测 125 passed，含行情表格的 desktop/tablet/mobile 布局回归 3 passed；browser QA 三视口无控制台/页面错误，仅 favicon.ico 404。
- `070002f`：外部参考事实改为默认折叠并按来源归组；通过证据 ID 绑定来源，以结构化表格显示数据，每组 20 条后可展开查看更多；保留不同数据时间/状态、冲突提示及安全链接。渲染与台账单测 43 passed，来源失败场景浏览器回归 1 passed。
- `1188365`：大盘复盘在共享日期充足时增加按共同首日归一到 0% 的多指数折线图；tooltip 同时提供原始点位和区间变化，颜色之外以线型/点型区分序列，图表实例随聊天 DOM 清理；原有点位表和来源证据保持不变。聚焦 unit tests 43 passed，行情布局与多指数浏览器回归 6 passed；browser QA desktop/tablet/mobile 无 console/page errors，仅 favicon.ico 404。
- `c1d2e99`：新增个股原价图（仅同范围、合格的当前 run 行情 Facts，tooltip 显示较首采样变化，保留点位表）；上一轮展示追问复用有界安全上下文且跳过检索，因果追问仍可 WebSearch；实际 WebSearch query 经限长/脱敏后写入来源证据并在折叠来源详情安全展示。聚焦单测 426 passed，相关浏览器回归 6 passed；Browser QA desktop/tablet/mobile 无 console/page errors，仅 favicon.ico 404。
- `8b7bb3f`：行情请求缺市场默认 A 股、缺期限默认今日；新会话孤立 `7天` 默认 A 股近 7 自然日。可信 pending 槽位及最近已完成行情上下文支持短回复补全/修正，保留意图、主体和期限；港股无授权 WebSearch 时明确降级且不调用 A 股行情源。聚焦回归 369 passed、1 deselected，compileall/diff-check 通过；设计台账唯一失败是两份历史 spec 未登记。未推送远端。
- `9daa767`：会话 ID 在标题一键复制、历史列表隐藏，逐回答 feedback/run ID 从状态与错误提示移除并提示以 session ID 反馈；Tencent quote 现转成绑定来源/证券/时点/单位的 point-in-time Facts，模型草稿不合格时仅使用同 call 已核验报价生成并再核验安全 fallback，无事实仍 fail-closed。聚焦单测 519 passed、2 deselected；相关浏览器回归 3 passed、1 deselected；`node --check`、`compileall`、`py_compile`、`git diff --check` 通过。desktop/tablet/mobile Browser QA `http://127.0.0.1:8000/#/chat` 无 console/page errors、无横向溢出；QA 汇总报告 1 个无请求明细的 4xx，直接检查到的请求均为 200；未推送远端。
- `6c3ef36`：修复跨 quote source 的同快照冲突检查：同证券、交易日期及精确 `as_of` 汇总价格/涨跌幅 Facts，同指标值不一致则不生成 fallback；值一致可安全使用，不同 `as_of` 作为不同快照并选较新时间。跨来源冲突参数化单测覆盖海尔智家、贵州茅台、平安银行；API/SSE fallback 覆盖农业银行、海尔智家、贵州茅台、平安银行（4 passed）。合并前目标套件 528 passed、2 deselected；合并后聚焦套件 527 passed、3 deselected（排除一个上下文搜索基线项及并发计时用例）。并发用例在合并后一次全套运行超出 0.55s 门槛、隔离当前代码复跑也失败；同一用例在 9daa767 基线隔离运行通过，且本次未修改其执行代码。`compileall`、`py_compile`、`git diff --check` 通过；服务 PID 15840→45761，`/api/health` 200、最新代码，索引未就绪。未推送远端。
- `1c3331d`：智能问答研究执行新增版本化结构化分析产物及独立后置综合；retrieve 仅持久化证据/事实/冲突，综合只消费已完成步骤产物并校验引用、范围和计算 lineage。失败时保留安全 partial；旧运行缺少 analysis 字段时兼容读取；SSE 不公开完整研究产物。company scope 下网页证据须可从标题/摘要/URL 与冻结公司名/代码建立确定性关联，否则拒绝。聚焦验证：研究单测 55 passed、Server API 41 passed/193 deselected、聊天渲染 JS 53 passed、研究浏览器流程 5 passed；`compileall` 与 `git diff --check` 通过。Reviewer 定向复审 RESOLVED / OK with notes；离线替身只证明契约/安全回归，不证明真实模型质量提升或成本变化。未推送远端。
- `9f26380`：智能问答阶段 C 增加有界证据缺口循环：结构化验证只映射确定性缺口，冻结 Scope 内最多一次本地 PDF 定向查询；started identity 持久化并防止恢复重放；新增 Fact/Evidence 才重新综合，blocked 候选不成为最终答案。聚焦测试 164 passed、研究/恢复 API 43 passed；离线评测 18 cases、0 blocking、18/18 状态匹配；只读 reviewer OK with notes。固定替身的单例支持率从 0/1 到 1/1，增加一次模型与一次本地检索调用；usage/cost unknown，不代表真实模型质量提升。
- `878aaa7`：阶段 D 将运行级离线病例扩展为五级难度及 health/negative_probe 覆盖，增加确定性期间/单位/实体/数值/公式/来源评分、人工复核包与 manifest fingerprint 比较门禁。报告 schema v3 防止 gold、Scope 或 provider fixture 漂移导致伪比较；v1 用例清单仍兼容。聚焦验证 195 passed、3 warnings；离线 19 cases、0 harness errors/阻断、19/19 终态匹配；五级 quality gate 均 `not_evaluated`，usage/cost unknown。人工 adjudication 与真实提供方质量未评估，不代表质量提升。
- `ee21cf0`：智能问答一般自然语言 `unsupported_numeric_claim` 默认改为观察模式；仅在本轮存在授权证据且没有其他 blocker 时保留原回答候选，原始核验报告仍 blocked、终态 partial。无授权证据、Scope/来源完整性及未分类阻断仍 fail-closed；行情 quote/trend/recap 和结构化研究引用/范围校验不变。设 `CHAT_ANSWER_VERIFICATION_ENFORCEMENT=1` 可恢复数值拦截。聚焦验证 352 passed、2 个基线失败用例 deselected、3 warnings；`test_design_registry.py` 9 passed；reviewer OK with notes，已补未知/混合 blocker 与无效配置值测试。
- `de26a91`：修正观察模式授权证据识别：无 citations/Facts 但有成功、未降级且 report IDs 全在非 whole_corpus 冻结 Scope 内的 local PDF RAG hits 时保留候选；无 ID、越界/混合越界 ID、whole_corpus ID-only 与检索降级仍 fail-closed。检索降级状态改为单调保持。聚焦聊天/研究/server 359 passed、2 个基线用例 deselected、3 warnings；RAG/设计台账 82 passed、3 warnings；compileall/diff-check 通过，Reviewer OK。

### 智能问答个人记忆

仅在智能问答中处理用户明确表达、对后续问答持续有用的投资背景、持仓/配置及回答偏好；模型只将相关内容作为用户自述背景，不作为金融证据或引用。明确遗忘/清空请求才删除；删除聊天历史不删除独立记忆。记忆管理失败不阻断普通问答。

| 项目 | 定位信息 |
| --- | --- |
| 存储与入口 | 默认位于`DATA_DIR/personal_chat_memory.json`；`webapp/server.py`仅从智能问答流调用记忆服务；锁内原子更新、严格schema/权限校验 |
| 隐私边界 | 默认依赖操作系统账户/磁盘权限，不提供文件级加密；当前消息与结构化记忆会发送给已配置Provider进行提取、更新和召回判断，产生额外调用成本 |
| 关键不变量 | 不从提问推断持仓，不保存研究结论或临时研究记忆；记忆不能成为金融claim/citation，不进入自动报告/导出；忘记请求必须明确且目标可映射；失败fail-open；清空聊天历史不删除个人记忆 |
| 验证 | `tests/unit/test_chat_memory.py`、`test_chat_memory_error_privacy.py`、`test_chat_memory_preference_recall.py`、`test_chat_memory_service.py`、`test_chat_memory_store.py`、`test_chat_memory_wiring.py`、`test_chat_context_budget.py`；Provider定向效果摘要见[`docs/memory-recall-eval.md`](memory-recall-eval.md) |
| 设计与计划 | [个人记忆设计](superpowers/specs/2026-10-22-personal-chat-memory-design.md)、[实施与评估计划](superpowers/plans/2026-10-22-personal-chat-memory-first-run.md) |

<a id="market-mcp"></a>
## 行情与 MCP 基本面

**用户行为**：查看实时行情、指数、K 线；调用受控的股票基本面和市场数据工具。RAG 问答可在配置允许时使用 MCP 工具，并显示其运行证据。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `financial_report_fetcher/market/tencent.py`、`financial_report_fetcher/market/mcp_client.py`、`financial_report_fetcher/rag/mcp_tools.py`、`webapp/mcp_guard.py` |
| API/CLI | Web 端 `/api/quote`、`/api/quote/kline`、`/api/quote/index`、`/api/stock/*`、`/api/stock/mcp/call`；CLI 的 `quote`、`mcp` 子命令 |
| 关键不变量 | 聊天行情来源受独立授权和 local-only 执行门限制，按实际调用逐次计费；MCP 仅执行配置白名单内工具；失败遵循熔断/冷却语义；外部工具文本在可信问答中只能作为 `reference`，不能自动成为未核验事实 |
| 验证 | `tests/unit/test_s2_market_overview_asgi.py`、`tests/unit/test_s2_source_authorization.py`、`tests/unit/test_market_api.py`、`test_market_tencent.py`、`test_market_mcp_client.py`、`test_mcp_client.py`、`test_mcp_guard.py`、`test_mcp_tools.py` |
| 设计与记录 | [问答接入 MCP 工具](superpowers/specs/2026-08-19-问答接入MCP工具设计.md)、[股票相关能力调研](stock-capabilities.md) |

**变更记录**

- 历史实现已在设计台账中确认（[问答接入 MCP 工具](superpowers/DESIGN-REGISTRY.md#chat-mcp-tools)）；原始合并记录缺失。
- 2026-11-23 东方财富现货接口探测：一次 3 条小样本返回逐条 `f124` 时间戳和 `total`（样本时间为当日）；随后 100、1000、10000 条及两个域名请求出现连接失败。全量覆盖和稳定性未验证，未将该接口接入正式复盘或恢复全市场涨跌家数。
- `452b945`：直接读取东方财富涨跌停接口返回的日期和总量，逐侧确认日期、六位代码唯一性、总量与返回行数一致后才生成总数事实；截断或缺元数据只保留样本。2026-11-23 当日单次真实来源实测两侧通过（涨停 146、跌停 3），不能代表多日稳定性；行情及 MCP 聚焦回归 370 passed，全市场现货日期仍不可核验。
- `1dd4784`：AkShare 日期限定涨跌停池未保留服务端总量时，只展示来源样本数，不生成全市场总家数事实；旧记录缺少总量核验标记也不升级为全市场事实。行情与授权聚焦回归 299 passed。2026-11-23 对当日公开来源做一次受限实测：返回涨停样本 146、跌停样本 3，总数为空、状态为部分完成；该次数不代表全市场总量或多日稳定性，未调用模型。
- `9276d82`：涨跌停池出现非记录行或非六位证券代码时，不把残缺列表作为完整计数；另一个正常池仍可使用。行情与授权聚焦回归 297 passed。
- `3191ea4`：当前全市场现货接口不提供可核验的交易日期，因此跳过此前获取后又被屏蔽的请求，直接查询带日期参数的涨跌停池；行情、问答与授权聚焦回归 295 passed，真实来源时延尚未测量。
- `1b359ee`：实时全市场快照不再冒充历史交易日；提供方未返回可核验交易日期时，屏蔽涨跌家数、成交额等无法核实时效的字段，保留按日期请求的涨跌停池并标记部分完成；旧快照缺少验证字段也不转成按日事实。行情与问答聚焦回归 282 passed，真实来源本轮未调用。
- `61135a2`：A 股日/周复盘新增 `market_overview`，服务端以固定时间窗口聚合指数、涨跌停池与行业资金流 MCP 产物；模型不能传递工具名、日期或参数，复盘默认不使用 RAG。

<a id="runtime"></a>
## 任务与运行可靠性

`2d0596b`：状态脚本只有在健康响应的进程 ID 与本工作区 PID 一致时才比较代码版本；其他实例或旧版无进程 ID 时明确提示归属未确认。服务脚本、任务与渐进分析回归 34 passed；实际其他工作区实例下已验证不误报当前工作区已加载。

`6d934f9`：启动前检测已有健康响应；启动后只接受进程 ID 与新进程一致的健康响应，旧前台进程退出不删除其他进程的 PID 文件；停止失败时不继续启动。服务脚本、任务与渐进分析聚焦回归 32 passed，实际 8000 端口已有其他工作区实例时已验证拒绝启动；Windows 脚本未变。

`a7cb7c0`：macOS/Linux `start.sh` 在未指定 `PYTHON` 时优先使用项目 `.venv/bin/python`，不存在时回退 `python3`；显式 `PYTHON` 覆盖保持有效。验证入口：`tests/unit/test_service_scripts.py`。

**用户行为**：Web 分析在后台运行，可查看进度、取消、重试并在刷新/短暂断线后恢复；任务和聊天会话各自持久化。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `webapp/tasks.py`、`task_store.py`、`server.py`、`browser_preflight.py`；聊天持久化见 `chat_store.py` |
| 关键不变量 | 合法状态转换受控；未知任务不得写入；后台任务有界准入，默认 3 执行加 8 排队，同一报告分析不得重叠；运行取消仅在 worker 结束后释放容量；服务重启后遗留运行任务诚实转为可重试失败；当前多进程 ownership/lease 尚未实现，生产部署必须保持单服务进程/单 TaskManager |
| 验证 | `tests/unit/test_tasks.py`、`test_task_capacity*.py`、`test_task_admission_integration.py`、`test_server_api.py`、`test_service_scripts.py`、`test_browser_test_safety.py` |
| 设计与记录 | [P0 可靠性修复](superpowers/specs/2026-08-30-P0可靠性修复设计.md)、[改进路线图](IMPROVEMENT_ROADMAP.md) |

**变更记录**

- `b2672ce`：后台任务增加有界准入和精确报告去重；等待队列默认 8，可用 `TASK_MAX_QUEUED` 配置；满载 503，重复分析 409，取消后运行任务仍占容量至 worker 结束。
- 历史实现已在设计台账中确认（[P0 可靠性修复](superpowers/DESIGN-REGISTRY.md#p0-reliability)）；原始合并记录缺失。

<a id="investment-news"></a>
## 投资资讯

**用户行为**：查看本地已采集的 A 股市场和最多 20 只共享自选股资讯并跳转原文；市场资讯可切换今天/昨天但不支持按股票筛选（市场快讯不含个股关联）；自选股资讯可切换今日/近 7 天/近 30 天并按已添加的共享自选股筛选；页面上方可独立按日期回看每日 AI 综述。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `webapp/investment_news_sources.py`（Eastmoney/AKShare 字段规范化）、`webapp/investment_news_store.py`（SQLite、分页、保留、指纹与最近成功运行查询）、`webapp/investment_news.py`（运行/采集/摘要协调）、`webapp/investment_news_scheduler.py`（Asia/Shanghai 调度）、`webapp/server.py`（API/生命周期/静态资源版本）、`webapp/static/investment_news_polling.js`（Asia/Shanghai 自动任务监听窗口）、`webapp/static/style.css`（投资资讯页响应式样式） |
| 前端与 API | `webapp/static/investment_news.js`；`GET /api/investment-news`（单日 `day` 或包含端点的 `start_day`/`end_day`；自选股单日可选 `first_collected_day=true`）、`/watchlist`、`/digest?day=...`、`/runs`、`/status`；`POST /collect`、`/digest`、`/watchlist`；`DELETE /watchlist/{code}` |
| 关键不变量 | 仅限用户选定的本机个人非商用范围；Eastmoney/AKShare 可用不证明授权、SLA 或覆盖。手动采集不调 AI、手动摘要不采集；自动采集每日 09:00–16:00 整点，自动摘要仅 09:00/15:00 且等待当时采集完成。自选股“今日”按上海时区首次采集日期过滤，排除此前已采集的重复资讯；其他日期范围与综述输入口径不变。最多 20 只共享自选股；市场只提供今天/昨天，个人自选股只提供今天及含当天计算的 7/30 日历天区间。摘要日期选择与资讯日期筛选相互独立；综述按日期保存，每日仅保留最新一份。自动综述成功后，页面日期选择与展示内容同步切换至最新成功综述日期；用户手动回看历史日期不受影响。自选股重点只允许引用当前自选股关联的 `kind=watchlist` 条目，服务端在分批生成和最终合并阶段都执行范围校验。个股筛选只对自选股资讯生效，范围限定为当前共享自选股；市场快讯没有个股关联，不能按股票筛选，界面以禁用样式和说明明确告知。自选股资讯Tab下的资讯卡片从当前共享自选股映射显示股票名，名称缺失时回退代码，不重复显示“自选股关联”标签。前端只在每小时自动任务前后各 5 分钟检查状态，间隔 30 秒；发现活跃任务/完成后持续跟踪，页面隐藏时不请求，返回前台立即检查。筛选范围/日期控件与股票筛选采用明确分组行，避免响应式 flex 自动重排；市场和自选股资讯统一按原始发布时间倒序，使用 Tab 切换资讯范围，不提供重要性排序选项。页面每页最多 20 条不限制收集和摘要输入。资讯片段与内容型日综述最多保留 90 天，运行状态元数据与摘要内容分开保存。页面持续展示最近一次成功采集与综述时间；终态操作提示短暂展示后清空，运行中进度保持可见。综述日期选择器仅展示上海时区近 30 个自然日内已有综述日期，不删除更早的历史数据；成功提示 5 秒后自动清空，标题下不额外展示描述行。来源失败不清空旧数据；摘要要点须引用有效条目；来源时间未知不得伪装为新鲜；同题转载不表示独立佐证；不提供投资建议。 |
| 验证 | `tests/unit/test_investment_news_store.py`、`test_investment_news_sources.py`、`test_investment_news.py`、`test_investment_news_digest.py`、`test_investment_news_scheduler.py`、`test_investment_news_api.py`、`test_investment_news_ui.py`、`test_investment_news_polling_js.py`、`tests/unit/test_server_api.py`、`tests/browser/test_investment_news_status_ui.py`；浏览器仅使用 `tests/browser/investment_news_test_app.py` 假来源/假 AI |
| 设计与记录 | [投资资讯页设计](superpowers/specs/2026-10-14-investment-news-page-design.md)、[实施计划](superpowers/plans/2026-10-14-investment-news-page.md) |

**变更记录**

- `d813f65`：自动综述从 16:00 调整至 15:00；自选股“今日”按首次采集日期而非发布时间筛选，排除重复采集的旧资讯。
- `7df28fa`：新增本机 A 股投资资讯页、Eastmoney/AKShare 来源规范化、90 天 SQLite 保留、最多 20 只共享自选股及 09/16 自动 AI 综述；采集与摘要可分开触发，摘要要点保留可验证原文链接。浏览器/测试只使用本地 fake source 与 fake AI。当前来源选择不代表 Eastmoney 许可，适用范围仅本机个人非商用。
- `53fc9e5`：页面长期突出显示最近成功采集/综述的本地时间，成功、失败等终态操作提示 5 秒后自动隐藏，运行中进度保持可见；不自动推断数据过期或要求手动触发。
- `21b3d2a`：采集成功/部分成功后日期自动切至最新资讯所属日；自选股资讯增加按所选结束日计算的近 7/30 天筛选；切换日期同步查看当日综述，综述保留每日最新一份。
- `956728a`：综述日期选择器置于页面上方且独立于资讯日期；市场资讯快捷切换今天/昨天，自选股快捷切换今日/近 7/30 天；服务端拒绝将市场或非当前自选股资讯用于“自选股重点”。
- `c1899a4`：前端仅在 Asia/Shanghai 每小时任务前后 5 分钟、每 30 秒检查自动运行状态；发现活跃任务持续跟踪，任务完成后更新列表/综述/状态，页面隐藏时暂停并在回到前台时检查。资讯范围与日期、股票筛选与排序改为明确分组行布局。
- `541c137`：市场资讯的股票筛选显式禁用并说明原因；切换到自选股资讯后启用并限定于已添加自选股，补充无障碍描述与浏览器回归测试。
- `6c2a532`：自动综述成功后，日期选择器与综述内容自动切换到最新完成的综述日期；保留用户主动回看历史日期的行为。补充真实浏览器回归覆盖自动任务完成后的刷新。
- `3a67674`、`24f0a09`：综述日期列表限于上海时区近 30 个自然日，早期历史仍保留在库中但不在页面展示；手动和定时成功提示 5 秒后清空，日期选择器下移除额外描述行。相关单测 15 passed、浏览器回归 18 passed，`node --check` 与 `git diff --check` 通过。
- `9a11cab`：重整投资资讯页的按钮层级、日期与筛选控件、综述/资讯卡片、状态提示及移动端布局；保留所有原有交互。UI 单测 4 passed，资讯单测 18 passed，浏览器回归 19 passed；支持 reduced motion，触控按钮最小高度 44px。
- `472bb8b`：将“自选股关联”和当前关联股票名移到资讯卡片元信息下方，以独立、可换行的标签突出显示；去掉重复的“自选股关联”分类标签，未映射到自选股时保留代码回退。浏览器回归 12 passed；desktop/tablet/mobile Browser QA 无 console/page errors，已检查到的网络请求均成功。
- `8e142d3`：综述状态改为反映是否已为目标日期生成；有综述即显示“已生成”，今日无综述时显示“今日待生成”，后续新增资讯不再触发“输入已变化”状态；移除摘要读取 API 中基于资讯指纹变化的过期标志字段。
- `d542e13`：定时综述成功后切换日期的提示复用 5 秒终态提示自动清除逻辑；运行中状态和失败提示逻辑不变。
- `ff73092`、`014427d`、`621b7c5`、`e38b411`、`d84a37e`：分页控件改为“跳至 [页码] 页 [确定]”紧凑组合；市场主题展示为“今日市场主线”，按单列卡片呈现并标注观察点数量；“已生成”徽标与日期选择框对齐。修正页码输入框样式、后缀 flex 与继承最小宽度冲突；UI 单测 4 passed，分页浏览器交互 1 passed。浏览器全套有 1 次启动超时，单项重跑通过。
- `bfc21e3`：移除切换资讯/分页时一闪而过的“正在读取资讯…”状态行，保留读取失败反馈。UI/API 单测 11 passed；资讯切换与分页浏览器交互 2 passed。
- `5d2b6a4`：资讯加载失败时改用原生弹窗提示，并清空状态行；空状态行不再保留占位高度。UI/API 单测 11 passed；资讯切换与分页浏览器交互 2 passed。
- `4b2737f`：自选股资讯卡片移除冗余的“自选股关联”标签，继续显示自选股名称或代码回退。UI/Store 单测 16 passed；关联股票名称、代码回退与筛选布局浏览器回归 3 passed。
- `4286016`：移除资讯排序选择器，市场和自选股列表统一按原始发布时间倒序；通过 Tab 切换范围，保留后端排序参数兼容。UI/API/Store 单测 23 passed；资讯 Tab、筛选和分页浏览器回归 3 passed。

<a id="pi-improvement-loop"></a>
## 本机 Pi 代码改进闭环

**开发者行为**：使用独立 CLI 为本地仓库指定一个明确目标；默认最多运行 20 轮（`--max-rounds` 1–20），验证通过的轮次才提交到隔离分支，最终保留报告与 worktree 供人工审查。每轮最多一次初始 Pi 调用和一次验证修复，潜在最多 40 次 Pi 调用；`no_issue` 等状态可提前结束。

| 项目 | 定位信息 |
| --- | --- |
| 核心代码 | `scripts/pi_improvement/cli.py`、`scripts/pi_improvement/controller.py`、`scripts/pi_improvement/models.py`、`scripts/pi_improvement/pi_runner.py`、`scripts/pi_improvement/pi_tools.ts`、`scripts/pi_improvement/pi_tools_core.mjs`、`scripts/pi_improvement/repo_path_guard.mjs`、`scripts/pi_improvement/validation.py`、`scripts/pi_improvement/worktree.py`、`scripts/pi_improvement/reporting.py` |
| 关键不变量 | Pi 只使用固定仓库工具和结构化报告，不开放任意 shell/MCP/网络工具；测试只执行固定 allowlist，在 Provider 凭据剥离的 macOS sandbox 中运行；验证失败不提交、不清理 worktree；不自动合并、推送或重启。Pi CLI 本身仍继承宿主权限，工具边界不等于完整 OS 沙箱。该开发工具不接入 Web 请求或后台任务。 |
| 验证 | `tests/unit/test_pi_improvement_cli.py`、`tests/unit/test_pi_improvement_controller.py`、`tests/unit/test_pi_improvement_models.py`、`tests/unit/test_pi_improvement_validation.py`、`tests/unit/test_pi_improvement_worktree.py`、`tests/unit/test_pi_improvement_paths.py`、`tests/unit/test_pi_improvement_tools.py`、`tests/unit/test_pi_improvement_runner.py`、`tests/unit/test_design_registry.py` |
| 设计与使用 | [用户指南](pi-improvement-loop.md)、[阶段 1 设计](superpowers/specs/2026-10-22-pi-improvement-loop-design.md)、[阶段 1 计划](superpowers/plans/2026-10-22-pi-improvement-loop.md)、[20 轮容量设计](superpowers/specs/2026-10-26-pi-loop-20-round-capacity-design.md)、[阶段 A 实施计划](superpowers/plans/2026-10-26-pi-loop-20-round-capacity.md) |

**变更记录**

- `3a52df1`：新增显式本机 Pi CLI、独立 worktree、最多五轮控制器、受限仓库工具、结构化脱敏报告与固定 offline sandbox 验证。合并后宿主聚焦回归 108 passed；干净目标 worktree 内 sandbox 回归 106 passed、2 skipped，另由宿主实际 sandbox smoke 覆盖嵌套限制项。开发测试使用 fake Pi/依赖，未请求真实 Provider；不改变线上应用逻辑。
- `add1345`：在真实集成首次启动中定位 Pi ExtensionAPI 生命周期错误；不在 factory 加载期调用 action method，改为 session_start 时启用固定 allowlist。主线验证宿主111 passed、sandbox 109 passed / 2 skipped，实际 PI_OFFLINE、无 prompt RPC 加载扩展成功；未发送模型请求。
- `a7a3c1c`：runner从Pi最终assistant错误事件和bounded stderr中只映射固定类别（认证、额度、速率限制、模型不可用、网络、扩展等），报告不保留原始错误文本；错误事件若提供usage则照常记录。fake-Pi回归覆盖敏感字符串不泄露；聚焦套件115 passed。
- `a4519cc`：CLI在调用worktree控制器前校验context文件，但把路径转换为repo-relative再传入；Pi从新建的main目标worktree读取对应基线文件，而不访问启动工具worktree的绝对路径。宿主聚焦套件116 passed；OS sandbox CLI/runner/controller 60 passed。
- `c86b85d`：preflight 增加目标 branch/worktree/report 冲突只读检查、当前 main worktree 改动数量摘要及验证脚本路径检查；修正阶段 2 计划中的 sidecar 报告路径，不改变 Web 在线逻辑。
- `3a723f7`：默认值与硬上限扩至 20 轮，统一 models/CLI/runner prompt/round commit 的边界，使用说明同步；每轮一次验证修复、OS sandbox、工具权限与提交流程不变。固定 OS sandbox 聚焦回归 91 passed，无真实 Pi/Provider 请求。

## 维护规则

- 影响用户可见功能、API 契约、数据模型、实现入口、不变量或测试入口的合并，必须更新对应功能条目。
- 影响用户可见的功能列表、使用方式、配置或启动方式的变更，必须同时更新 `README.md`（详见 `AGENTS.md`）。
- “最近变更”只记录**已合入 `main`** 的提交：短 SHA、改动目的和必要的兼容性说明；临时调试、重格式化和未合入分支不登记。历史功能无可核对合并记录时，写“见设计台账登记证据”并链向台账条目，不伪造 SHA。
- 新功能先在 [设计台账](superpowers/DESIGN-REGISTRY.md)登记设计状态；合入后再在本目录新增或扩展功能条目。
- 删除或替换功能时，保留最近变更记录，并明确迁移入口；不要让旧路径静默失效。
- 每次修改功能前，先阅读本目录对应条目和其列出的关键不变量；若文档与代码不一致，先以代码/测试修正文档，再继续迭代。

金融覆盖首批实现（2026-12-02，`5374a66`）：新增独立的 `requires_external_data` 意图字段，旧合同默认 false；一般金融类别可进入受控网页取证。自动范围新增只含明确股票索引身份的 `company_comparison`（2–8家），界面与历史合同兼容该范围；未扩展单公司行情操作的权限。无本地报告的指定期间查询保留期间后使用网页，聚焦报告及禁止外部来源的请求不走该恢复路径。一般网页问题使用服务端可执行计划，不再因计划模型失败丢失搜索或因复杂度误入研究工作台。入口为 `chat_intent.py`、`chat_request_resolution.py`、`server.py` 和 `webapp/agent_graph/request_contract.py`；回归见 `test_financial_question_coverage.py` 与 `test_server_api.py`。首轮真实问题回放及后续结果见 `docs/financial-question-coverage.md`。

覆盖实测后续修复（`5c3efbe`）：当前经营评估可使用最近披露，无须强制指定历史期间；行业与境外公司财报进入公开取证路径，不强索6位A股代码。工具协议文本在答案发布前阻断，并在总模型预算内仅允许一次无工具重生成，仍失败则返回受控失败；来源权限与工具额度不增加。新增 `scripts/evaluate_financial_coverage.py` 和 21 个版本化代表问题，默认预览，显式运行时逐条记录会话、来源、原文及历史一致性；结构覆盖无问题不代表分析正确率。

`11e77b6` 覆盖验收补充：保留有效计划的上下文搜索词，仅在计划无效时使用服务端网页恢复；空查询从原始用户问题和已确认主体生成，避免将服务端分析提示拼入搜索词。多公司比较追问继承全部已确认主体，明确新公司、单家公司或歧义单数指代不会自动扩展到全部公司。接口评测的默认会话文件、逐测试会话和图检查点均使用临时路径，避免影响运行中的本地服务。

2026-12-02 覆盖验收：21条代表问题及一条双公司追问经真实模型/SSE/历史读取完成覆盖检查，首轮保存失败已隔离测试路径后重跑；浏览器核对公司比较、历史期间和追问范围。数字核验及任意问句覆盖仍有缺口，详见 `docs/financial-question-coverage.md`，不以此宣称全量财务分析质量已达标。

`65ce1bb` 会话全选与批量删除修复（2026-12-03）：全选文案明确全部会话数量，工具栏固定可见，删除显示跨批进度并防止重复提交。`ChatStore.delete_sessions` 将每批最多100条改为一次筛选和一次原子保存，保留已删/缺失ID响应、关联授权/研究记录与收藏回调；失败不提前向内存读者报告删除。空历史加载不再隐式创建空会话，用户显式新建与首次提问逻辑保留。接口上限和返回合同不变，兼容旧版前端。入口 `chat_store.py`、`server.py`、`webapp/static/app.js`、`style.css`，回归见 `test_chat_bulk_delete.py`、`test_chat_rendering_js.py`、`test_server_api.py`。
