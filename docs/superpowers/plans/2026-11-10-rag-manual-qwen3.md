# 手动建库与本地 Qwen3 Embedding：设计及实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 不授权子代理。

**Goal:** 旧索引保持不动，新知识库初始无文档，用户在页面点击某份 PDF 或分析报告的“加入”后才建该文件的索引。

**Architecture:** 沿用不可变快照和 owner 锁；新目录与旧索引隔离，显式离线初始化空快照，不在启动、列表或状态读取中初始化。添加本地 Qwen3 embedding 后端，文档与查询分别编码；不向外部 embedding API 发送报告。前端独立展示配置开关、索引可用性、模型状态和每文件摄取状态。

**Tech Stack:** Python、现有 Sentence Transformers/PyTorch、ChromaDB、FastAPI、现有原生 JavaScript 页面；保留旧 FastEmbed 后端兼容。

**Spec:** 本文件第 1–5 节为设计；第 6 节为实施计划。

**状态：已确认并实施；本地 main 已合入，真实新索引为空，旧索引未修改。** 下列复选框保留原计划清单，不单独作为验收证据；实际结果见设计登记与功能目录。

## 1. 已确认要求与环境

- 旧 RAG 保留，不自动导入；新库从空状态开始。
- 模型采用 `Qwen/Qwen3-Embedding-0.6B`，本地运行，无外部 embedding API。
- 用户点击文件“加入”才摄取该文件；下载、分析、查看、启动不自动摄取。
- 检查机器为 arm64、16 GiB 内存；项目已装 Sentence Transformers/PyTorch，但实际模型速度、内存和 MPS 可用性尚未验证。
- main 基线 `4e668e9`；当前 config 中 `enabled=true`、`auto_ingest=true`；运行接口返回 legacy_readonly，并非配置未开启。
- 模型依据：[官方模型卡](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)，0.6B 参数、最多 1024 维、32K 模型上下文。32K 不作为本项目默认处理长度或性能承诺。

## 2. 模型与检索契约

- 新配置：`embedding_backend=sentence_transformers`、模型名上述值、输出 1024 维，向量归一化；固定模型 revision，实际实施时从官方仓库解析并记录完整 commit SHA，不用浮动 main 作为最终身份。
- 文档编码不添加 query 指令；查询编码使用固定英文检索指令 `Given a financial report question, retrieve relevant passages that answer the question`，采用模型规定的 `Instruct: ...\nQuery: ...` 格式。
- 新增 `embed_documents(texts)`、`embed_query(text)`；保留旧 `embed(texts)` 为文档编码兼容入口。新 store query 使用查询接口；旧测试替身可适配，不让旧 provider 被误套 Qwen 指令。
- 批大小默认 4、最大输入长度默认 2048 tokens；设备配置支持 cpu/mps/auto，auto 只在 MPS 实际可用时选用。模型仅延迟加载一次，进程内锁防止同时加载和无界并行推理。
- 空字符串、非有限向量、维度不一致或零向量拒绝；模型身份包含 backend、模型 ID、revision、文档/查询格式版本、维度和归一化策略。编码策略改变视为新索引，不允许混入既有快照。
- 新目录固定用途隔离：`data/rag-qwen3-06b-v1`。旧 `data/rag` 不移动、不打开 Chroma、不重写 manifest。新目录已存在且非本方案身份时拒绝覆盖。
- 模型预先下载到专用缓存（计划位置 `data/models/qwen3-embedding-06b`），以固定 revision 获取权重/tokenizer；运行默认 local-files-only。下载代码/权重可以联网，报告内容不参与下载；`trust_remote_code=False`。
- 不保证性能或检索质量提升。先在合成中文财报片段上测耗时、内存与相关性；本轮不增加 reranker，不把 reranker 的独立模型准备混作 embedding 成功。

## 3. 空库生命周期与手动摄取

- 保留现有显式离线 snapshot-init 安全约束；不允许首个 HTTP 请求隐式初始化、不对 legacy 进行在线迁移。
- 部署时停止且确认唯一写服务退出后，在新目录显式初始化空快照。空库代表“可加入，0 份”，不是“RAG 未开启”；空快照初始化不需要读取 PDF 或生成 embedding。
- 初始化先校验目录身份、模型配置和锁；失败不覆盖已有发布记录，不清理未知文件；启动只打开已发布快照。
- 设置 `auto_ingest=false`；新安装默认 false，已有配置为 true 时明确保留配置语义，但本次真实部署显式改为 false。
- 用户手动“加入 PDF”仅摄取该 PDF；“加入分析”仅摄取该分析，不顺带摄取同报告其他来源；“全部加入”保留明确二次确认，仍是用户手动动作。
- 对同一 `(report_id, source)` 运行任务去重，重复 409；队列满 503；失败保留上一个已发布快照及旧文件状态。点击前检查模型文件就绪，不在任务中静默联网下载。
- 错误任务支持重新点击；已加入标识仅来源于成功发布的 manifest，不能将提交任务或模型加载成功当作加入完成。

## 4. 状态与页面

- `enabled` 表示配置开关，不再表示组件成功与否；新增/明确 `ready`、`writable`、`snapshot_mode`、`model_state`（missing/available/loading/ready/error）、安全 `error_code`、`manual_only`。
- `available` 只证明所需模型文件已检查，`ready` 模型状态仅用于进程实际加载并通过合成向量验证之后；状态 GET 不加载模型。
- 文件清单与索引服务解耦：不可用时仍展示可识别本地文件及明确状态；PDF 清单仅读取文件名/元数据，不解析 PDF。分析身份优先读取必要的 meta，不将正文发往前端状态接口。
- 未启用提示配置；未初始化提示管理员初始化；旧库提示保留待迁移/本方案使用新库；模型缺失提示准备模型；空可用库展示“已加入 0 / 未加入 N”。不可写时禁用加入并显示原因，不再误报请开启配置。
- “加入中”展示排队/加载模型/解析/向量化/发布和任务失败；轮询超时不冒充任务失败或重新提交，允许继续查看同一 task。
- 使用项目既有语义 HTML、状态样式和 token；按钮键盘可用、可见焦点、aria-live 状态、移动端无横向溢出；不引入新的前端依赖。

## 5. 安全与范围

- 真实 PDF 只在用户后续页面点击加入时读取。本轮部署验收不点击真实文件加入、不执行全部摄取，不迁移旧索引。
- 真实配置只改 RAG 新后端/路径/模型配置与 auto_ingest；先做受限权限备份，绝不打印密钥或覆盖其他配置段。模型下载缓存及真实配置不提交 Git。
- 仅操作 8000；部署前核查在途任务和唯一写进程，不能安全停服则报告阻塞；不动 8012、52005。
- 不改 Stage D 生产路由，不更改会话安全、PDF 校验、队列容量或旧快照的 fail-closed 约束。
- 模型下载失败、资源不足、依赖不兼容、需要读取真实 PDF 进行模型测试或更换模型时，停下报告；不得静默换云端或换模型。

## 6. 实施计划

### Task 1：本地 embedding 后端及模型身份

**Files:** `financial_report_fetcher/rag/embedding.py`、新增 `rag/qwen_embedding.py`（均以 financial_report_fetcher 为根）、`rag/config.py`、`rag/store.py`；`tests/unit/test_rag_embedding.py`、新增 `test_qwen_embedding.py`、`test_rag_snapshot_config.py`。

- [ ] 先写红测：查询前缀只加一次、文档无指令、维度/归一化、无网络加载、并发单次加载、错误脱敏；空模型不在构造或 GET 中加载。
- [ ] 新建后端工厂；FastEmbed 保留兼容，Qwen 指定 revision/local_files_only/trust_remote_code=False；store prepare 与 query 分别调用文档/查询编码。
- [ ] 测试不同 revision/backend/格式身份打开快照拒绝；旧 v2 描述文件仍可按原模型契约打开，不自动升级或重新打标签。
- [ ] 运行 `python -m pytest -p no:cacheprovider tests/unit/test_rag_embedding.py tests/unit/test_qwen_embedding.py tests/unit/test_rag_snapshot_config.py -q`；确认先失败后通过并提交。

### Task 2：空库 bootstrap 与模型准备命令

**Files:** `financial_report_fetcher/__main__.py`、`rag/store.py`、新增 `rag/model_assets.py`；`test_rag_cli.py`、新增 `test_rag_model_assets.py`、`test_rag_snapshot_init.py`。

- [ ] 红测离线初始化空新目录不触碰旧目录，未确认/模型身份冲突/目录非空不创建快照；空发布不要求模型推理。
- [ ] 增加显式模型准备 CLI（仅此命令联网），固定 revision 下载并校验本地必要文件；中断候选不标 ready。下载后合成文本向量验证与耗时/内存记录，不摄取任何真实文档。
- [ ] 扩展 snapshot-init 以存储完整 embedding 身份；仍要求 confirm-offline，禁止 web 自动调用。
- [ ] 运行 `python -m pytest -p no:cacheprovider tests/unit/test_rag_model_assets.py tests/unit/test_rag_snapshot_init.py tests/unit/test_rag_cli.py -q`，全部使用临时目录与合成模型替身，提交。

### Task 3：独立文件目录、状态和手动任务

**Files:** 新增 `webapp/rag_runtime.py`、`webapp/server.py`、`rag/ingest.py`、必要时新增 `rag/file_catalog.py`、`rag/config.py`；新增 `test_rag_manual_api.py`，现有 `test_rag_snapshot_web.py`、`test_rag_ingest.py`。

- [ ] 红测 disabled/legacy_readonly/uninitialized/active-empty/model-missing 分别返回正确状态及文件列表；GET 不读 PDF、不加载模型、不发布快照。
- [ ] `_init_rag` 委托 runtime 状态装配，避免失败把 enabled 与文件列表一起清空；模型错误为固定安全码。
- [ ] 红测下载/分析/启动从不摄取（manual_only 配置），单文件任务不连带另一来源，同文件重复 409、满队列 503、失败不改变已加入状态。
- [ ] 状态/任务返回 additive 字段并更新受影响既有断言；聚焦运行 `python -m pytest -p no:cacheprovider tests/unit/test_rag_manual_api.py tests/unit/test_rag_snapshot_web.py tests/unit/test_rag_ingest.py tests/unit/test_task_capacity.py -q` 后提交。

### Task 4：页面手动加入闭环

**Files:** `webapp/static/app.js`、`index.html`、必要时 `style.css`；新增 `tests/unit/test_rag_manual_ui.py` 和隔离浏览器夹具。

- [ ] 使用 ui-ux-pro-max、ui-styling 复核既有页面决策；先写状态文本、禁用条件、轮询不重发等失败测试，再实现。
- [ ] 模型缺失、未初始化、空库、排队、摄取失败、成功状态可区分，继续保留用户确认的“全部加入”。
- [ ] 在隔离测试服务使用合成 PDF 和假 embedding，完成单文件加入→成功→刷新仍已加入、失败可重试、重复点击不双发；执行 node --check。
- [ ] browser_qa 桌面/平板/移动端；最小必要 snapshot/交互，检查错误和失败请求；不操作真实文件或生产账户。

### Task 5：独立验证、合并与安全部署

**Files:** `README.md`、`docs/FEATURE-CATALOG.md`、设计登记与本计划验收记录；真实配置不提交。

- [ ] 聚焦新后端/模型资产/状态/手动任务及旧快照、会话保护、PDF、任务容量回归；测试禁网、合成数据，模型真实探针单独使用专用缓存。
- [ ] 记录实测资源、首个合成向量耗时、查询与文档输出 1024 维；模型吞吐仅报告实际数字，不代替真实财报质量验收。
- [ ] 提交后 git archive 独立复测、compileall/diff check；已知失败核对相同基线，不算通过，不默默排除新增回归。
- [ ] 用户确认本计划后按项目默认流程安全合入 main，更新功能目录和 README；不 push。保留真实配置和主工作区已有未跟踪文件。
- [ ] 确认无在途任务、安全停 8000；模型准备成功后备份配置，切到新路径、local-only Qwen、auto_ingest=false；显式创建空快照，重启仅一个服务。
- [ ] 健康 200；RAG 配置启用且可写、0 文档/0 片段；旧目录操作前后内容摘要相同；页面显示文件“未加入”，不点真实加入；模型错误时不宣称就绪。
- [ ] 失败时保留旧目录与配置备份，停止进一步切换；不删除未确认内容。完成后删除已合入本地分支，含数据或缓存的 worktree 脱离分支保留。

## 7. 验收边界

成功交付意味着：新库为空但可供手动加入、模型本地可运行、真实旧索引未修改、合成单文件加入闭环验证通过。未发生的真实报告加入、真实财报检索质量、后续 Stage D 功能均不计为已验收。
