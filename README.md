# gp-agent — 中国上市公司财报获取与 AI 分析工具

输入股票代码或名称，自动从巨潮资讯网（CNINFO）抓取年报 / 半年报 / 季报 PDF，
融合结构化财务数据、PDF 文本和按需 OCR 生成证据化分析，并支持针对财报内容自由追问。

## 功能列表

### CLI（`python3 -m financial_report_fetcher`）

- **download**：按股票代码 / 名称抓取年报、半年报、季报 PDF 到本地 `reports/`
  （存储目录可在配置文件中自定义）
- **analyze**：AI 分析财报 PDF，默认输出财务摘要 / 风险识别 / 经营亮点 / 盈利质量 /
  现金流分析五个维度（另有成长性、偿债、营运、治理、股东回报、研发、行业竞争等可选维度），
  结果落盘为 Markdown 与 JSON 双份文件；支持 `--all` 批量分析整个目录
- **chat**：与指定财报交互式问答，可多轮追问
- **金融问答覆盖**：支持经营与财报、会计、估值、市场行业、宏观汇率、基金债券与资产配置等问题。机制与方法问题直接解释，依赖现实数据的问题检索取证；明确的多公司比较及无歧义追问保留各公司范围，本地无对应财报时可查询公开披露，指定年份不改用其他期间。来源不足时标明可回答部分与缺口，具体数值仍需核验。
- **分析型问答主动补充资讯**：行情趋势、公司/财报分析与研究任务，在现有授权、搜索能力和预算允许时可主动检索公告、新闻或行业/政策背景；搜索失败仍基于已取得的结构化证据回答。直接查数/概念定义不强制搜索，明确要求不联网或仅用本地材料时遵从限制。

### 本地开发辅助

- **Pi 有界代码改进闭环**：开发者显式启动本机 Pi，在独立 Git worktree 中最多迭代 5 轮；每轮离线 sandbox 验证通过后才提交到本地分支。它不参与 Web 请求或后台任务，不自动合并、推送或重启服务。运行会调用已配置的模型并产生 API 成本；请先阅读[使用说明与安全边界](docs/pi-improvement-loop.md)。

### 股票行情 / 基本面（新增）

- **腾讯免费行情**（无需 key）：实时行情、指数行情、日/周/月 K 线
- **china-stock-mcp 财务/基本面**（30 个 MCP 工具）：公司基本信息、三大报表、
  财务指标、资金流、股东/高管/解禁/分红、筹码分布、研报、估值、技术指标、宏观数据
- **A 股日/周复盘**：智能问答以受控市场概览聚合指数、涨跌停池和行业资金流；今日复盘展示带日期、前一条可用采样的指数比较、来源及样本覆盖说明的行情摘要表，覆盖不足时诚实标为部分完成；默认不检索本地财报，并可用网页来源解释事件。指数规则降级在可比较窗口内提示相对强弱；紧邻大盘回答的原因追问与“哪些数据支持刚才判断”等依据追问可沿用对象和时间窗口，完整且仍有效的四指数日线证据按原来源复用，过期盘中快照重新查询；归因搜索按实际日期查询同期报道；缺少可引用事件新闻时，仍可展示当前指数数据支持的分化判断，但不确认具体涨跌原因。
- **区间指数分析**：大盘复盘在生成回答前使用同来源、同口径的窗口内首尾样本计算指数变化，并保留输入证据；同指标存在冲突或来源不可比时不生成该计算。单日比较使用最近的前一条可用采样，不假定它一定是上一交易日。
- **个股/大盘短中长期行情分析**：智能问答支持交易日、自然日、周、月、年及明确日期区间；“短期/中期/长期”默认映射为近 5 个交易日、6 个月、3 年。区间行情先展示分析和各标的实际采样日期、区间涨跌幅，走势与逐期收盘明细可展开查看，来源细节仍保留在证据区；较长区间按数据覆盖选择日/周/月 K 线，大盘中长期只描述主要指数并披露同期全市场广度缺失，数据不足时标记为部分完成。
- **多指数行情对比图**：大盘复盘在至少两个指数拥有两个以上共同采样日期时，以共同首日为 0% 绘制相对涨跌折线；悬停可查看原始收盘点位与区间变化。原始点位表和来源证据始终保留；数据不足或图表组件不可用时不显示空图。
- **个股价格走势与上下文追问**：同一轮至少两个有效收盘价采样时绘制原价图，并在悬停提示相对首个采样点的涨跌幅，事实表和来源不变；“上一轮为什么没图/来源是什么”等展示追问复用当前会话上一轮安全上下文，不额外检索，行情因果问题仍可搜索，实际搜索词可在来源详情中查看。
- **会话追问承接**：同一会话中，模型可建议沿用上一轮已确认的单一公司或 A 股大盘及相关期间；服务端校验后用于解析本轮请求，新指定的对象和时间优先。来源不明或主体不唯一时仍需澄清，上一轮回答不自动作为本轮事实；其他主体、复杂财报期间和跨轮引用仍在完善。
- **多目标问题**：问答可识别并在生成时参考多个分析目标；行情或财报问题识别出多个目标时，未经结果核验的目标标为待核，整轮显示部分完成，并在历史中保留。当前仅受控报价具备自动覆盖判定，其他目标暂时保守标为待核；识别不增加数据来源权限，完整质量审阅仍在完善。

### Web UI（FastAPI，浏览器访问）

财报问题需要补充期间时，在有效且公司身份可验证的澄清上下文中，可用“25年”等两位年份继续；切换公司或大盘不会沿用旧公司，多期间歧义会先澄清。

#### 投资资讯（本机个人非商用）

- 投资资讯页采集 A 股市场快讯和最多 20 只共享自选股资讯，存入本机 SQLite（默认 `data/investment_news.sqlite3`），保留来源标签、原文链接和有限来源片段；资讯片段与内容型日综述最多保留 90 天，运行状态等非内容元数据用于审计。
- Asia/Shanghai 每日 09:00–16:00 整点采集；自动 AI 综述仅在 09:00、15:00 的采集完成后运行，输入未变时跳过。手动“采集资讯”不调用 AI；手动“生成今日综述”只读已入库内容并强制生成。页面仅在定时任务时段前后各 5 分钟检查自动运行状态，发现任务运行后持续跟踪；切到后台暂停，回到前台立即检查。综述可在页面上方按日期回看；市场资讯可切换今天/昨天，因市场快讯没有个股关联而不支持股票筛选；自选股资讯可切换今日/近 7 天/近 30 天，并按已添加的共享自选股筛选；“今日”按上海时间首次采集日期筛选，不按发布时间，也不包含当日重复采集的旧资讯，近 7 天/近 30 天仍按原日期口径。单页最多 20 条，但分页不限制采集或综述输入。
- 资讯列表在市场资讯和自选股资讯中统一按原始发布时间倒序；通过“自选股资讯”Tab 查看自选股内容，不提供重要性排序切换。同题转载会保留原文链接，但不作为独立佐证。综述要点需关联有效资讯引用；“自选股重点”只接受当前自选股范围内的资讯引用，不构成投资建议。
- 来源为东方财富资讯接口（经 AKShare 调用）。当前选择仅适用于本机个人非商用场景；接口可访问不代表平台授权、服务承诺或法律确认。不要用于公开托管、多用户共享、商业用途或再分发；若范围变化，先停用来源或另行确认许可。此说明不构成法律意见。
- 可用 `INVESTMENT_NEWS_DB_PATH` 改 SQLite 路径；`INVESTMENT_NEWS_SCHEDULER_ENABLED=0` 可关闭后台定时任务。摘要需要配置 AI。

- 股票名称 / 代码**自动补全**（输入 ≥1 字符即触发）
- **财报列表**：按报告期展示，本地已下载的财报带 ✓ 标记；无法从公告标题唯一识别年份和类型的报告不会展示。单份报告只匹配确切的公司、类型和期末日期；数据源不可用会明确提示，而非显示为空。
- **PDF 预览**：浏览器内嵌 iframe 直接查看；财报分析与历史记录的原文均支持“全屏阅读”，占满浏览器内容区，顶部按钮退出；切换大小复用原预览，不重新加载 PDF。首次预览自动下载（下载期间 iframe 暂时空白）。下载前后检查 PDF 结构，损坏或加密文件不会作为有效下载；失败保留已有文件。结构校验不证明内容真实或绝对完整
- **渐进式证据分析**：首次分析和重新分析都可多选“关注方向”。快速结论优先返回，详细主题
  根据证据质量动态生成、过滤和排序，不再固定返回空 Tab；页面通过 SSE 自动追加内容，切换页面
  或刷新后仍可恢复状态。数值结论带可展开证据，冲突来源不会自动选一个确定值。
- **历史报告核验提示**：使用旧版财务核验规则生成的报告会提示重新分析并核对原文；原报告文件保持不变。新报告记录核验规则版本，但不表示所有结论均已完成核验。
- **结论核验提示**：报告会提醒结合原文核对结论和计算；来源核验状态不代表整条结论已经核验。
- **计算依据提示**：部分简单比率有相关财务来源但缺少完整计算依据时会保留并标注待核；复杂口径或存在冲突的数据仍需结合原文判断。
- **收入指标口径**：区分营业收入和营业总收入；计算净利率时仅使用可确认的营业收入，无法取得时不以营业总收入替代。
- **后台任务**：默认 3 个并行（`TASK_MAX_WORKERS`）和最多 8 个等待（`TASK_MAX_QUEUED`，允许 0）；队列满返回 503，同一报告分析未完成时重复请求返回 409；可停止分析，结果自动
  双份落盘到 `reports/analysis/`（.md + .json）。SSE 断开时前端自动改用 1–10 秒指数退避轮询。
- **本地服务启动**：启动脚本会确认健康响应属于新启动的进程；端口已有其他实例时会提示并停止启动，避免误报更新已生效。
- **报告问答入口**：从财报或历史报告跳转到智能问答并开启聚焦该报告的新会话，不在报告页内续聊
- **行情时间核验**：全市场快照缺少可验证交易日期时不用于生成按日涨跌家数或成交额，复盘标为部分完成；涨跌停池日期、总量和返回行数一致时展示总数，否则仅展示来源样本数。
- **智能问答**（RAG 通用问答）：答案流式输出（SSE），模型响应前显示「思考中」状态，
  可随时点击「⏹ 停止」中断生成（已生成部分自动保存）；多个会话可同时发起请求
  （各自独立流式、互不阻塞）；历史会话自动落盘保存，支持开启新会话与跳转历史会话继续追问；会话文件损坏、含无法无损处理的数据或本身是符号链接时，保留可读历史并禁止写入，需先由用户检查存储文件，不会自动重置或覆盖；当澄清存在明确的多个方向时，可直接点击选项继续；
  当前会话标题显示稳定且可一键复制的会话 ID，左侧历史列表不重复展示；反馈时提供当前会话 ID 定位对话。逐轮 run ID 不再作为反馈编号展示，仍保留在持久化记录与服务日志供内部诊断；复杂研究任务会先展示受限计划和实时步骤状态；检索步骤只保存证据与结构化分析，最终回答在独立综合步骤中生成，并区分事实、计算、推断、假设与未知；综合或核验失败时保留安全 partial，历史记录兼容旧格式，可停止、重开并只恢复未完成步骤；当验证发现明确证据缺口时，最多追加一次冻结范围内本地 PDF 定向检索，无新增证据就停止，不扩大来源权限；研究工作台可按公司、行业、报告期、意图、状态和收藏筛选历史研究，支持收藏、编辑重问、分支追问与导出研究纪要；可选运行 `python3 scripts/run_chat_evaluation.py --fixture tests/fixtures/chat_eval_cases.json --output data/research_quality_summary.json` 生成本地离线质量观测摘要（仅回放固定 fixture，不阻断发布）；每轮会显示本次查证方式、事实冲突和核验降级说明；外部参考事实默认折叠并按来源归组，展开后以表格显示对象、指标、期间、数值与单位，每组先显示 20 条并可继续展开；外部来源按运行级授权、预算与去重规则执行，失败来源和未知数据时间不会伪装成成功，生成阶段只消费已取得的受控上下文；财报问题仅使用冻结范围内的本地证据，实时/新闻问题的外部工具同样受公司范围、调用次数和超时约束；单公司问题缺少必要原文时，最多展示 5 份候选财报，必须由用户明确选择并授权后才下载、索引并恢复原问题
- **会话批量管理**：进入“管理”可全选全部会话，并查看总数和删除进度；大批量会话自动分批完成，失败保留未处理选择。删除全部后保持空历史，刷新不会自动新增空会话，显式新建或提问时才创建。
- **智能问答个人记忆**：只在智能问答中从用户明确自述提取持续有用的投资背景、持仓/配置及回答偏好，并仅向相关问答提供个性化背景；记忆不是金融证据，也不进入报告或导出。可在对话中明确要求忘记某项或清空全部；删除聊天历史不删除记忆。默认本地存储于`data/personal_chat_memory.json`，依赖操作系统账户/磁盘权限，不提供文件级加密。记忆判断会额外调用已配置模型，将当前消息与已有结构化记忆发送给 Provider，并产生额外成本；Provider或存储失败不会阻断普通回答。
- **智能问答回答展示**：助手回答仍以 Markdown/文本保存并安全渲染，按明确语义突出核心结论、比较和风险/限制；比较表在桌面并列、手机纵向阅读。行情方向标签仅基于可计算的结构化事实，并同时显示文字；无法计算时不伪装为持平。不改变用户输入、自动财报分析报告或导出格式。
- **智能问答可靠性第二阶段**：公司身份不依赖本地是否已有财报；缺少明确公司或时间范围时先澄清，不静默改用全库。财报经营趋势与股价走势分流，A 股日/周复盘按实际日期披露来源覆盖；涨跌停池最多返回 50 条，不视为市场总量，行业资金流不视为全市场资金流。行情结构化回答须核对主体、期间、单位及来源，派生数值保留底层证据。一般智能问答的自然语言数值核验暂为观察模式：本轮有授权证据（含成功、未降级且报告 ID 全在冻结 Scope 内的 local PDF RAG 命中，即使没有 citation/Fact；whole_corpus 仅有 ID 不算）但未能映射数值事实时，回答候选可能显示为 `partial`，核验报告仍标记 `blocked`；无授权证据、范围/来源完整性问题仍阻断。仅行情 quote/trend/recap 保持强制核验；设置 `CHAT_ANSWER_VERIFICATION_ENFORCEMENT=1` 可恢复一般数值拦截。稳定概念问题可明确标记“依据模型常识，未检索外部来源”后回答；时效性或公司具体事实仍须来源。
- **智能问答可靠性第三阶段**：规划及执行在有界后台 worker 中运行，SSE 立即提供运行身份和步骤进度；支持协作式停止、整轮超时和来源调用门控。普通问答与显式研究任务分流，研究停止后可恢复且不重跑已完成步骤。默认并发上限为 4，事件缓冲为 64；普通/大盘复盘/研究整轮超时默认为 120/180/300 秒，可用 `CHAT_RUN_MAX_WORKERS`、`CHAT_RUN_EVENT_BUFFER`、`CHAT_RUN_TIMEOUT_SECONDS`、`CHAT_MARKET_RECAP_TIMEOUT_SECONDS`、`CHAT_RESEARCH_TIMEOUT_SECONDS` 配置。取消不会强杀在途同步调用；它结束后不再启动后续来源。取消接口：`POST /api/chat/runs/{run_id}/cancel`。
- **LangGraph 智能问答迁移（阶段 A–C）**：普通常识、范围内财报 RAG、通用 Web 搜索及行情报价/走势/复盘通过 LangGraph 图运行，沿用既有范围、来源授权、来源预算、金融事实核验、SSE 与历史 AnswerRun 契约；研究专用 Agent 仍由原路径处理，尚不代表全量迁移或回答质量提升。图检查点默认保存在本机 `data/chat_agent_checkpoints.sqlite3`，适用于单机单服务进程；可用 `CHAT_AGENT_CHECKPOINT_DB_PATH` 改路径。紧急回退开关 `CHAT_AGENT_GRAPH_GENERAL_ENABLED=0` 暂时恢复旧普通问答路径，`CHAT_AGENT_GRAPH_MARKET_ENABLED=0` 暂时恢复旧行情问答路径；LangGraph 图执行失败不会静默切换到旧答案路径。
- **智能问答可靠性第四阶段**：新增真实 SSE 编排的离线运行评测、脱敏可比报告和检索失败阶段诊断；查询相关证据窗口与有界历史投影保留冻结 Scope 和必需证据，超预算时停止生成。运行评测入口 `scripts/run_chat_runtime_evaluation.py` 与固定产物回放 `scripts/run_chat_evaluation.py` 分离；`scripts/probe_chat_live.py` 只校验配置并 dry-run，不发起真实提供方请求。
- **股票行情 API**：`/api/quote`（实时）、`/api/quote/kline`（K线）、`/api/quote/index`（指数）
- **财务/基本面 API**：`/api/stock/info`、`/api/stock/financials`、
  通用 MCP 调用 `POST /api/stock/mcp/call`（body: `{"tool": "...", "arguments": {...}}`）
- 未配置 `AI_API_KEY` 时界面顶部显示提醒，分析 / 问答按钮禁用并给出引导

## 快速开始

建议使用 Python 3.12 和项目虚拟环境；macOS/Linux 启动脚本优先使用项目 `.venv`，也可用 `PYTHON` 覆盖。完整的 Linux、macOS、Windows 安装、
`config.yaml` 配置、前后台启停及故障排查流程见
**[安装、配置与启动指南](docs/startup.md)**。

最简流程：安装 `requirements.txt`，将 `config.example.yaml` 复制为
`config.yaml` 并填写 API Key，然后启动 Web 服务。

## CLI 用法

所有命令通过模块入口执行，先查看帮助确认参数：

```bash
python3 -m financial_report_fetcher --help
```

### 1. 下载财报

下载需要一份 YAML / JSON 配置文件（参考项目中的 `config_600900.yaml`）：

```yaml
# config_600900.yaml
storage_dir: reports  # 必填，PDF 保存目录
companies:
  - ticker: "600900"
    name: "长江电力"
report_types:
  - annual        # annual=年报 / semi_annual=半年报 / quarterly=季报
start_date: "2023"      # 支持 "YYYY" 或 "YYYY-MM-DD"
end_date: "2025"
max_count: 3
```

执行下载：

```bash
python3 -m financial_report_fetcher download --config config_600900.yaml
```

PDF 保存到配置的 `storage_dir` 目录（示例中为 `reports/`），
命名形如 `长江电力_600900_年报_2025.pdf`；已存在的文件自动跳过。

### 2. AI 分析财报

```bash
# 分析单份 PDF，结果保存为 reports/analysis/ 下的分析报告（.md + .json 各一份）
python3 -m financial_report_fetcher analyze --pdf "reports/长江电力_600900_年报_2025.pdf"

# 批量分析 reports/ 下全部 PDF
python3 -m financial_report_fetcher analyze --all

# 自定义 PDF 目录与分析结果输出目录
python3 -m financial_report_fetcher analyze --all --dir reports --output reports/analysis
```

分析报告默认落在 `reports/analysis/`，每个分析结果同时输出 Markdown 与 JSON 两份文件。

### 2.1 证据数据、OCR 与降级路径

- 结构化数据默认可使用无需 Token 的 AKShare。设置环境变量 `TUSHARE_TOKEN` 后会同时启用
  Tushare；Token 不写入 `config.yaml`。任一提供方失败不会中止分析，但结果会提示数据来源不可用；没有取得结构化数据时也会说明。
- PDF 原生文本始终是基础来源。结构化数据不可用时自动只用 PDF；PDF 无法读取但有结构化数据时仍可查看部分分析，页面会提示来源缺失。PDF 某页文本过少、疑似表格
  或图表时才进入 OCR 队列，OCR 不阻塞快速结论。
- 本地 OCR 为可选依赖。macOS/Linux 推荐在项目目录创建独立环境：
  `python3 -m venv .venv-ocr`，然后执行 `.venv-ocr/bin/pip install -r requirements-ocr-runtime.txt`。
  分析时自动使用该环境，避免改变主服务依赖；未创建独立环境时仍可按原方式在主环境安装
  `requirements-ocr.txt`。PaddleOCR 首次使用时会下载并缓存模型，图表模型仅在检测到图表时加载，
  可能需要较长时间；首次图表模型初始化超时或进程退出时会保留已经识别的同页文字并提示图表未完成。没有安装 OCR 或识别失败时，已有结论仍会保留并提示待核对的页码；连续两页识别超时后，本次分析会跳过剩余 OCR 页面并列出这些页码。
  少量口径和位置明确的 OCR 利润表行可在独立来源核验后更新对应主题；不满足条件的片段仅供核对，实际扫描报告识别效果尚未充分验证。也可设置 `analysis.ocr_enabled: false` 完全关闭 OCR。
- 证据缓存目录配置为 `analysis.evidence_cache_dir`（默认 `data/evidence_cache`）。启用缓存的流程
  若在该目录生成文件，需要清理时先停止服务，确认目录后删除其中的 `.json` / `.corrupt` 文件。

分析 API 为 `POST /api/reports/{code}/{period}/analyze`，请求体使用
`{"interests":["cash_flow","risks"]}`。响应中的 `event_url` 用于 SSE，`status_url` 用于刷新恢复
和断线轮询。快速阶段会先发 `quick.ready`，详细主题逐个发 `section.ready`，终态发送
`job.completed` / `job.partial` / `job.failed` / `job.cancelled`。

### 3. 与财报交互问答

```bash
python3 -m financial_report_fetcher chat --pdf "reports/长江电力_600900_年报_2025.pdf"
```

### 3.4 受控本机报告元数据（不接入检索）

D2 提供独立的 `python -m financial_report_fetcher.trusted_metadata_cli`，仅在固定部署工作区 `.worktrees/main-chat-clarification-options` 和交互式终端使用，不接受自定义根目录。先使用 `prepare --basename <文件名.pdf>` 查看单文件 SHA-256、已有资产、声明 revision 和 locator version；`inspect --basename <文件名.pdf>` 仅读登记库，不验证当前 PDF 字节。两者不建立登记库。

`confirm` 必须明确指定 `--basename`、`--company-ref cn-stock:六位代码`、`--report-type`、`--period-start`、`--period-end`、`--period-kind`、`--expected-hash`、`--expected-revision`、`--expected-locator-version`、唯一的 `--operation-id` 和 `--reason`；已有资产还需 `--asset-id`，可选 `--disclosure-date`。报告类型与期间类型允许组合为 `annual/annual`、`semi_annual/semi_annual`、`quarterly/single_quarter`、`quarterly/year_to_date`、`custom/custom`。核对终端展示后，按提示输入完整 `CONFIRM sha256:…` 才会写入。

`revoke` 需 `--asset-id`、`--expected-hash`、`--expected-revision`、唯一 `--operation-id` 和 `--reason`，按提示输入 `REVOKE <asset_id> <revision>` 确认；不会删除 PDF 或索引。原因会持久化至审计记录，请勿填写密钥等敏感信息。取消或确认前预检失败不创建登记库；确认后若发生故障可能留下待确认资产，应检查后使用完全相同的操作参数恢复，不要换 operation ID 认领。声明只反映用户确认，不证明报告内容真实；真实 PDF 的读取和登记需另行取得用户明确授权，本功能不摄取、不索引、不连接研究路由。D3a 已提供内部版本登记内核，D3b 已提供只供内部使用的页级候选构建；没有生产迁移、候选构建或可信 PDF 索引命令。D3c 封存发布与在线接入仍未完成；真实 PDF 和模型使用须另行授权。

### 3.5 股票行情（腾讯免费 API）

```bash
# 实时行情（批量）
python3 -m financial_report_fetcher quote realtime --symbols 600519,000001

# 指数行情
python3 -m financial_report_fetcher quote index --codes sh000001,sz399001

# 历史 K 线（日/周/月，支持前/后/不复权）
python3 -m financial_report_fetcher quote kline --symbol 600519 --period day --count 10
```

### 3.6 财务 / 基本面（china-stock-mcp）

```bash
# 公司基本信息
python3 -m financial_report_fetcher mcp info --symbol 600519

# 关键财务指标（归母净利润、ROE、周转率等，历史 20+ 年）
python3 -m financial_report_fetcher mcp financials --symbol 600519

# 三大报表 / 资金流 / 股东 / 业绩预测
python3 -m financial_report_fetcher mcp balance-sheet --symbol 600519
python3 -m financial_report_fetcher mcp income --symbol 600519
python3 -m financial_report_fetcher mcp cashflow --symbol 600519
python3 -m financial_report_fetcher mcp fund-flow --symbol 600519
python3 -m financial_report_fetcher mcp shareholders --symbol 600519
python3 -m financial_report_fetcher mcp forecast --symbol 600519

# 列出全部 30 个工具 / 通用调用任意工具
python3 -m financial_report_fetcher mcp tools
python3 -m financial_report_fetcher mcp call --tool get_realtime_data --args '{"symbol":"600519"}'
```

> china-stock-mcp 依赖 akshare（约 300MB），首次 `uvx china-stock-mcp` 会自动安装；
> PyPI 下载慢时可设置 `UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`。

### 3.7 RAG 知识库（可选）

将本地年报 PDF 原文与 AI 分析报告切块入库，提供跨报告通用问答，
并增强单报告对话（带引用来源）。默认 `rag.auto_ingest: false`，在 Web 知识库页选择单份 PDF 或分析报告点击“加入”；“全部加入”需要明确确认。下载、分析和启动不会自动摄取；若显式设为 `true`，沿用自动摄取行为。文件状态来自已发布的索引清单，不代表报告真实性。

**本地 Qwen3 空库（可选）：**先执行 `python3 -m financial_report_fetcher rag model-prepare --cache-dir data/models/qwen3-embedding-06b`，联网下载并校验固定版本；命令会输出完整模型目录。配置 `embedding_backend: sentence_transformers`、`embedding_model: Qwen/Qwen3-Embedding-0.6B`、`embedding_revision: 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`、`embedding_model_path: <输出的完整模型目录>`、独立空的 `store_path`，并设 `auto_ingest: false`。停止同一数据目录的所有服务与 CLI 后，使用下方 snapshot-init 命令并将模型名换为 `Qwen/Qwen3-Embedding-0.6B`。新 Qwen 库拒绝导入非空目录；旧索引需自行保留，不会自动迁移。模型运行只使用本地文件，不把报告发往外部 embedding API；首次加入需加载模型。

**FastEmbed 首次启用 / 旧索引迁移：**关闭所有使用同一 RAG 数据目录的服务及 CLI 进程，
确认已备份旧数据、磁盘空间充足后，才手动执行以下离线初始化。`--embedding-model`
必须与 `rag.embedding_model` 配置完全一致；模型身份是操作员声明，并非对旧数据的验证。
旧索引只在隔离副本中打开，原文件保留；旧版本的季度索引不会导入，需重新摄取。
未初始化时旧索引不提供检索或写入，也不会自动迁移。请勿在服务运行时执行：

```bash
python3 -m financial_report_fetcher rag snapshot-init --confirm-offline --embedding-model 'BAAI/bge-small-zh-v1.5'
```

替换命令中的模型名为实际配置后，再启动服务，或单独运行下列 CLI；同一索引目录
不能同时由不同服务或 CLI 进程打开。索引更新先创建并校验独立快照，再原子发布，
失败保留已发布版本；不支持自动回滚。默认单次快照 payload 上限 2 GiB、最低磁盘
余量 1 GiB、批次边界复制超时 120 秒（`rag.snapshot_*` 可配置），复制和旧库导入需
额外空间。限额不能保证断电耐久或大规模生产性能。

```bash
# 建立索引（首次摄取可能下载 bge 中文 embedding 模型，约 100MB）
python3 -m financial_report_fetcher rag ingest --all

# 查看索引状态
python3 -m financial_report_fetcher rag status

# 通用 RAG 问答（可 --ticker / --year 限定范围）
python3 -m financial_report_fetcher rag chat --ticker 600900

# 单份 PDF（连带其分析报告）
python3 -m financial_report_fetcher rag ingest --pdf "reports/长江电力_600900_年报_2025.pdf"
```

Web 端：`POST /api/chat/stream` 流式通用对话（SSE，携带 `session_id` 自动保存历史）、
`GET/POST /api/chat/sessions` 会话列表 / 新建、`POST /api/chat` 非流式通用对话（兼容）；
公司经营问答在未匹配本地报告且未指定历史期间时，可使用绑定公司名称与代码的网页搜索，优先检索截至查询日的最新披露，并注明实际报告期。

问答默认启用 MCP 工具（`rag.mcp_tools: true`，超时/轮数/白名单见 `config.example.yaml`）；行情问题未指定标的或时间时默认分析今日 A 股大盘，显式标的/期限优先，财报问题不受此默认影响；会话标题显示可复制的稳定 session ID，历史列表隐藏 ID，同一会话的多轮交互共用固定 ID；异常反馈请提供当前会话 ID，逐轮 run ID 仅用于内部诊断；智能问答先由模型生成受服务端校验的来源计划：A 股当日复盘使用受控 AkShare 指数日线与全市场快照，其他时间范围沿用腾讯指数行情；数据覆盖不足会标记为部分完成，不补造市场总数；默认不检索财报。非股票问题仅使用模型能力与受控网页搜索；只有明确要求财报、基本面或公司披露时才允许本地 RAG。即使未启用或未初始化本地 RAG 索引，流式智能问答仍可使用受控 MCP 与网页搜索，但会明确标注本地财报未核验；
网页搜索统一优先使用 DeepSeek Search（运行环境设置 `DEEPSEEK_API_KEY`），本项目按北京时间自然月将有结果的成功请求限制为 1,000 次；缺少密钥、达到上限或 DeepSeek 不可用时回退到 Tavily（需设置 `TAVILY_API_KEY`）。本地成功用量记录保存在 `data/deepseek_search_usage.sqlite3`，只统计本项目发起的搜索，不代表账号全局用量；密钥不得写入配置文件。DeepSeek 官方[计费说明](https://api-docs.deepseek.com/guides/search)为每 1,000 次成功搜索 $0.75（官方注明从 2026-11-01 开始按请求计费）；Tavily [Basic Search](https://docs.tavily.com/documentation/api-credits)每次消耗 1 credit，Researcher 免费计划每月 1,000 credits，其他计划额度/费用不同。

MCP 带熔断保护（连续失败自动暂停使用、冷却后自动探测恢复）与状态检测
（`GET /api/mcp/status`、`POST /api/mcp/diagnose`，RAG 页可视化）、
`GET /api/rag/status` 状态（`snapshot_mode`、`generation`、`ready`、`writable`）、
`POST /api/rag/ingest` 后台摄取索引；原"针对此报告的对话"在已索引时自动走 RAG 并返回引用。

需在 `config.yaml` 中开启 `rag.enabled: true`（模板见 `config.example.yaml`）。

**RAG 增强多维度分析**：启用 `rag.enhanced_analysis: true`（默认开启）后，`analyze` 与 Web 分析
任务使用已加入的报告；仅在显式设置 `rag.auto_ingest: true` 时才自动摄取。之后对每个维度按 `ANALYSIS_TEMPLATES` 中的检索策略（查询词 + 章节定向）
从向量库检索片段作为分析上下文；未启用 / 未索引 / 检索为空时回退原有截断全文，分析结果格式不变。
`rag.analysis_dimensions` 可配置分析页默认勾选的维度（缺省为内置 5 个默认维度）。

**自适应重排序（Rerank，可选）**：启用 `rag.rerank: true` 后，检索先放宽召回
（`rag.rerank_candidates: 30`），仅当首轮检索质量不佳 / 不确定时才用本地
cross-encoder 模型（`BAAI/bge-reranker-base`，首次运行自动下载约 1GB）精排取前
`top_k`；质量好时跳过精排以节省延迟。判定阈值 `rag.rerank_score_threshold`
（默认 0.5）与 `rag.rerank_margin_threshold`（默认 0.05）可配置。
需安装可选依赖（`requirements.txt` 含 `sentence-transformers`）；
未安装 / 模型加载失败时自动回退纯向量检索（零回归）。

### 4. 指定 AI 模型

```bash
python3 -m financial_report_fetcher --model DeepSeek-V4-Pro analyze \
  --pdf "reports/长江电力_600900_年报_2025.pdf"
```

## 启动 Web 界面

Linux / macOS：

```bash
./start.sh
```

Windows PowerShell：

```powershell
.\.venv\Scripts\python.exe -m uvicorn webapp.server:app --host 127.0.0.1 --port 8000
```

浏览器打开 <http://127.0.0.1:8000>，在搜索框输入「长江电力」或「600900」即可开始使用。
后台启动、停止、日志、健康检查和端口排查参见
**[安装、配置与启动指南](docs/startup.md)**。

## 运行测试

```bash
python3 -m pytest -q
```

离线黄金集会覆盖一致数据、来源冲突和扫描页。计算质量指标：

```bash
python3 scripts/evaluate_analysis_quality.py \
  --manifest tests/quality/golden_manifest.json \
  --output /tmp/analysis-quality.json
```

该命令只统计预制 fixture；`GOLDEN_REPORT_DIR` 仅用于检查清单中的本地 PDF 是否存在，
不运行真实报告分析。无样本的准确率与耗时为 `null`。

可将已完成的 v3/v4 单报告分析 JSON 与独立人工标注 JSON 比较：

```bash
python3 scripts/evaluate_financial_artifact.py --gold /path/to/gold.json \
  --document /path/to/analysis.json --output /tmp/financial-eval-new.json
```

标注格式为 `{"report_id":"报告ID","facts":[{"metric":"revenue","period":"2025-12-31","scope":"consolidated","unit":"yuan","value":"100","page":3}]}`；页码可省略。输出不能覆盖已有文件，包含匹配数、总数和输入文件哈希。结果衡量证据目录中是否存在匹配数据，不证明分析结论被证实，也不代表真实模型质量已通过评测。

AKShare 新生成的基本/稀释每股收益使用 `yuan/share` 单位；仅有股东权益合计时不再当作归母权益。已有分析结果不会自动重算。

新财报分析可在输入口径一致且证据可用时，以程序分别计算净利率、归母净利率及经营现金流/净利润比，并向模型提供计算及输入证据；结论仍需核对来源，不代表投资判断已被证实。

新分析中，资产总计和负债合计与 PDF 本期报表行完全匹配时会提供原文对照页，供用户核对；对照链接本身不改变核验等级。新生成的财务结构图会核对 PDF 单元格的科目、单位及数值；部分相邻跨页报表可识别，证据不足时不绘图。历史详情会隐藏未经过新规则核验的旧图表并提示重新分析，原报告文件不会修改。

需要 OCR 的页面如果识别失败或没有识别内容，分析会保留其他结果、标记为部分完成，并在结果页提示需要对照原文的页码。
文字充足但含较大栅格图片的页面也会进入 OCR 候选；此类页面默认最多处理 8 页，可通过 `analysis.ocr_max_visual_pages` 调整，超额页会提示未完成。OCR 安装方式见上文，矢量图与嵌套图片可能无法识别。

多关注方向会按中文财报用语优先保留各方向命中的报告页面；快速结论不会把母公司和合并报表混作同一口径。
存在证据冲突或主体不明等问题的主题不会作为参考观察展示。
财报分析会区分来源明确标注的单季度与报告期数值；期间口径不明时保留未知，不强行合并。
可确认的单季度起点和资产负债表时点会随证据保存；起点未知时不会推算。
跨报表比率需要期间能够对齐，缺少起点时部分比率不会自动计算。
部分明确的比率结论还要求可复算输入或原文直接披露；复杂表述仍需人工核对。
引用单季度数值的结论会检查季度表述；复杂句仍需结合原始证据核对。
结论旁会标明引用的结构化数据来源及可识别的期间口径，PDF 引用可打开对应页码。

## 目录结构

```
financial_report_fetcher/   # 核心库（数据源 / 下载 / 分析 / AI 客户端）
webapp/                     # Web 层（FastAPI 路由、任务管理、自动补全、静态前端）
tests/                      # 测试（unit / integration / property）
reports/                    # 下载的财报 PDF
reports/analysis/           # AI 分析结果（.md + .json）
```

## 免责说明

本项目数据来源为巨潮资讯网（http://www.cninfo.com.cn），仅供学习研究使用，
不构成任何投资建议。

第三方数据、模型与接口的使用须遵守其各自的服务条款和许可要求。

## 开源协议

本项目采用 [MIT License](LICENSE)，允许自由使用、修改、分发及商用，但须保留原版权与许可声明。

仓库内置的第三方前端资源遵循其各自许可证，详见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
