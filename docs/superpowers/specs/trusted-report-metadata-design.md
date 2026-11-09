# 可信报告元数据架构设计

> 状态：正式中文设计稿，待审；不是实施计划或已实现功能。产品约束按本次用户已确认规则整理；模块名、schema 细节和阶段安排为设计提案，未据此获得编码、历史读取或迁移授权。
>
> 项目根短入口：`docs/report-metadata-design.md`（可用 `cat docs/report-metadata-design.md` 查看入口）。正式文档位于 `docs/superpowers/specs/trusted-report-metadata-design.md`。

## 1. 目标、边界与确认等级

目标是在不改写旧资料的前提下，以独立可信登记把“报告属于谁、是什么类型、覆盖哪个期间”与 PDF 字节及索引版本绑定，再决定新财报问答可使用的证据集合。文件名、现有业务 report_id、索引命中和模型理解均不是可信元数据证明。

本文区分三种陈述：

- **已确认约束**：本次用户确认的行为边界，后续实施不得以草案旧示例覆盖。
- **设计提案**：满足约束的技术安排；具体接口及实现需另编计划并获确认。
- **待决策项**：尚无批准结论，集中列在第 11 节；未决时不得猜测或开放能力。

本次仅新增设计文档与短入口，不修改源码、设计台账、功能目录、README、配置或用户数据，不运行项目、真实历史扫描、迁移、索引重建、下载或服务重启，不提交、合并或推送。也不把“设计已写成”当成实施完成。

## 2. 已确认的不变量

1. 使用独立 SQLite 登记 PDF 内容 hash、公司、报告类型、报告期起止、确认来源与版本；公告日独立保存，不以公告日反推报告期或反向补公告日。
2. 手动文件名只能提供候选提示，确认后才能进入可信选择。用户确认是元数据声明，不等同系统核验 PDF 内容与声明一致，更不等同财务事实审计。
3. 自动来源仅明确提供的字段可作为来源声明；标题、月份、类别推断、公告年份回退或其他补值均不能自动升信。当前 CNINFO 推断结果须待确认。
4. 纯“2025年”优先按年报解释，不泛化为该年所有报告；明确年报、半年报、自定义范围须精确对应。focus 与显式问题冲突、缺元数据或不能唯一定位时澄清，不靠月份或文件名补猜。
5. 文件 hash 变化不得继承旧确认；同 hash 身份冲突 fail closed（拒绝继续使用）并审计。不同 hash、同业务 report_id 的 PDF 不自动绑定；analysis 与 PDF 即使 report_id 相同，也不自动建立血缘。
6. 未确认旧资料不参与任何新财报问答；旧文件、旧索引和历史回答保留。不启动自动扫描、读取、迁移、失效或删除，不自动把旧资料补成 confirmed。
7. 新 run 冻结 PDF hash、元数据 revision、索引 generation。运行中撤销、冲突或文件变化时停止后续取证，不切到替代版本；已保存内容保留。旧 run 缺绑定只能查看，不能恢复取证。
8. 选择结果与既有公司/报告权限、Scope、来源授权取交集，不能扩大用户来源或权限。业务空集不等于全库。主查询、priority、恢复、分析增强和 CLI 不能旁路。
9. 首期采用本机受控确认命令；不开放无认证 HTTP 写接口。Web UI 确认需独立安全门，不能把 localhost、CORS、session_id 或 provider API key 当调用者认证/CSRF 防护。认证具体机制尚未获批。
10. staging/publish 必须考虑跨存储崩溃；现有初始化删除 quarterly 索引的副作用必须在未来集成中受控处理，不能借本设计擅自更改真实数据。

## 3. 源码基线与实际接缝

本次只读核查的 `main` 为 `30573cd4dc7a1cde253fdfd52b285e549fc010ee`。先完整阅读仓库外草稿 `/tmp/trusted-report-metadata-design-draft-30573cd.md`、主工作区 `docs/FEATURE-CATALOG.md` 与 `docs/superpowers/DESIGN-REGISTRY.md`；源码事实按 `git show main:<path>` 核对，不把工作区改动当 main 能力。

未读用户配置、实际 manifest、向量库、PDF、分析产物或会话；没有调用真实 provider、导入应用或运行测试。以下是源码契约，不是存量数据盘点。定位以函数名为准。

| 接缝 | main 现状 | 设计要求 |
| --- | --- | --- |
| `models.py:ReportMeta` | 单一 `period`、company/type/title/URL 与独立可缺的 `disclosure_date`；无可信 revision、期起止和 hash | 新登记独立建模，不把旧字段齐全视为确认 |
| `datasource.py:CNINFODatasource.fetch_reports/_infer_period` | 公司取股票映射，类型取请求类别，期间由标题推断，缺年份回退公告年；无明确期起止映射 | adapter 逐字段区分明确声明与推断；当前期间 pending |
| `downloader.py:ReportDownloader.download_one` | PDF 头校验、同名复用及原子替换，不代表元数据核验 | 对实际保存字节绑定 hash；同名跳过不能继承来源证明 |
| `report_identity.py` | `code:period:type` 业务身份及文件名/analysis 推导 | 保留兼容标签，不当资产或内容版本主键 |
| `server.py:_find_report_meta/_report_type_for_period` | 按月份猜类型、选择离目标 period 最近的报告 | 新可信定位有歧义时拒绝默认最近或最新 |
| PDF 预览/下载路由 | `/api/reports/{code}/{period}.pdf` GET 也可能下载并提交摄取；路径不含文件版本 | 预览/下载不能隐式确认；新引用必须定位冻结版本 |
| RAG 文件/摄取路由 | `/api/rag/files` 为服务端目录清单；单文件 ingest 收 `report_id/source`，未找到 PDF upload 接口 | 不虚构已有上传确认；不新增客户端任意 path/URL 写入 |
| `rag/ingest.py:IngestionService` | JSON manifest 管增量；初始化调用 `_migrate_identity_version`，可删旧 quarterly chunk/manifest；旧索引 hash 为 SHA-1 | 独立 SQLite 非 manifest 替换品；接线前防自动迁移副作用，不能仅新增表即声称历史安全 |
| `rag/chunking.py`、`rag/store.py` | 业务 report_id/source chunk，无新 hash/revision/generation 绑定 | 新 chunk 和发布门须具备版本绑定；旧 chunk 保留但不升信 |
| `chat_scope.py:ScopeResolver` | focus 优先，`{code,period}` 可按月份推 report_id；whole_corpus 表示不限制 | 显式冲突澄清，可信选择必须独立存在，空集禁止落成 whole_corpus |
| `chat_time.py`、`chat_request_resolution.py` | 可解析期间与请求，但不按可信登记选报告；半年期间会丢失报告种类语义 | 在来源/计划冻结前新增报告选择，保留类型与期间口径 |
| `rag/qa.py:_query_with_priority/_resolve_where/_priority_where` | Scope 存在时可忽略 filters；priority 另查，不附原 filters | 不能仅加前端 filters；主/priority 同门、同绑定 |
| Graph `nodes/retrieval.py` | 调用 `retrieve_context` | Graph 与旧 retrieve/stream 都须接可信选择 |
| `rag/analysis.py:RagAnalysis.build_context`、CLI | 分析增强直接按 report_id 查询；CLI 有独立摄取/问答入口 | 统一信任门，不能只保护 Web |
| `chat_supplement.py:SupplementExecutor.run` | 下载后 `auto_ingest_pdf=True` 即记摄取成功 | 下载授权不等于元数据确认；pending 不自动恢复精确回答 |
| `server.py:resume_research_run`、历史模型 | 恢复复用旧研究 Scope/策略，但没有新可信绑定 | 缺绑定只读；新 run 恢复验证冻结版本，不从当前登记补绑 |
| Web 安全入口 | 已核入口未找到调用者认证/CSRF/Origin 安全门；未核外置部署 | 不声称可复用已存在认证；新增 Web 写能力需单独审查 |

项目功能目录仅描述已合入功能；设计台账是执行状态唯一来源。本文仍待审，本次不登记。未来设计批准后按独立阶段登记计划与证据；实施前标实施中，只有适用验证通过且合入 main 才标已实现。

## 4. 身份与 SQLite 登记模型（技术提案）

### 4.1 身份分层

- **报告主体**：归一公司标识（明确代码体系），公司名仅显示快照；未知或映射冲突要澄清。首期不扩展全球证券身份或多租户模型。
- **声明主体**：受控本机操作者的 `user_declaration`，或允许 adapter 的 `source_declaration`。actor 由可信执行上下文生成，不接收客户端自称 trusted/provider。
- **PDF 资产**：opaque `asset_id` 表示受控对象，`sha256:<hex>` 表示字节身份，locator 仅定位。同字节改名可保留确认但定位重绑审计；同路径新字节必须成为待确认的新版本。
- **业务标签**：保留旧 `report_id` 兼容 Scope，不以它决定更正版、custom range 或 PDF/analysis 血缘。

### 4.2 建议逻辑记录

标准库 sqlite3 独立存储，建议应用数据根下 `report_metadata.sqlite3`，具体目录/schema/名称由实施计划确定，不接受 HTTP 指定数据库路径。

| 记录 | 建议内容 |
| --- | --- |
| 不可覆盖声明 revision | schema_version、asset_id、revision、status、PDF hash、company_ref、report_type、period_start/end、period_kind、可缺 disclosure_date、confirmation_source、confirmed_at、supersedes_revision、reason |
| 字段来源 | 字段、声明值、明确/候选等级、source reference、adapter/version、observed_at；不保存密钥或完整 provider payload |
| 受控 locator | asset 与本机受控文件定位关系、可用性、检测时间；不在普通响应泄露绝对路径 |
| 发布绑定 | asset、source、content_hash、metadata_revision、index_generation、chunking/embedding 版本、chunk_count、发布状态 |
| 审计/操作 | actor、操作类型、前后 revision、hash、原因、operation_id、时间及结果；事务写入，保留失败/冲突事件 |

建议声明状态为 pending/confirmed/revoked/conflicted，文件缺失或索引未发布另记可用性，不能伪装成内容核验状态。必需字段不全保持 pending。更正新增 revision，禁止覆盖历史；并发使用 expected_revision/hash，幂等 operation_id。未知 schema、登记损坏或读失败时拒绝新可信取证，不回退文件名或旧 manifest。

hash 是内容身份而非真实性证明；用户对 hash 绑定字段的确认也不证明 PDF 内页一致。公告日允许 unknown；上游日期异常的查询日期回退不得写成可信公告日。

### 4.3 PDF 与 analysis

analysis 是独立 artifact，有自己的 hash、artifact_id、source。仅生成时的受控关系或显式人工补证才能记录 parent_pdf_asset_id/hash；同业务 ID、同目录、同标题都不建立关系。

PDF hash 与 analysis hash 本就不同，不要求相等；旧 manifest SHA-1 与新 SHA-256 不混用。analysis-only chunk、`source=pdf` 的旧 chunk 数、同 report_id 均不能证明目标 PDF 存在、被确认或匹配。没有可信 parent 的 analysis 保留历史，但不能作为新财报问答证据；即使有 parent，仍服从原来源权限。

## 5. 确认、更正与自动来源

### 5.1 本机受控确认建议

首期建议命令只操作显式指定、服务端已知资产，不在启动时扫描目录。流程为：展示候选及“声明不等于内容核验”提示 → 操作者指定公司/类型/期起止 → 校验预期 revision/hash → 读取获授权对象的稳定字节快照 → 事务追加声明和审计。确认、撤销、更正是不同动作；命令名称与操作者归属机制待计划确认，不在本文虚构可运行命令。

拒绝任意 provider URL、数据库路径和受控根外文件；校验 resolve 后目录包含关系、符号链接逃逸、非常规文件与 hash 后替换（TOCTOU），通过同一打开文件或稳定快照避免检查对象与摄取对象不一致。客户端提供 hash 只作并发条件，服务器必须自行核对。真实文件读取需另有明确范围授权，本设计不是读取授权。

未来若开放 Web 确认或上传，须另行批准认证/授权、Origin 与 CSRF 防护、重放/票据、大小和数量限制、路径保护、敏感响应与审计测试。只绑定 localhost 或设置 CORS 不足；session 所属校验不是调用者认证。不得为了本任务悄悄引入多用户登录，也不得先开放裸写 API 再补安全。

### 5.2 自动下载

adapter 必须逐字段给出明确来源或候选推断及证明引用。只有明确且完整的身份/类型/期起止声明，并与实际下载字节有可证明关联，才可形成来源确认。不能用 `ReportMeta.period` 非空替代字段来源。

当前 CNINFO 的标题期间、公告年份、类别赋类型均不能笼统视为上游明确声明；期间保持 pending，公司映射和类别能否采用要逐项批准并测试。公告时间异常保持 unknown，不补成查询日。下载成功或 SKIPPED 均重新核实际产物；已有同名文件与来源缺关联证明时不继承确认。下载失败绝不确认。

supplement 保持既有一次性、同公司、同问题、来源和预算边界。“批准下载”与“确认元数据”分开；pending 可记录下载完成但停止自动恢复，不能因摄取成功扩到别期或新版本。

## 6. 报告期间与选择契约

### 6.1 已确认的选择行为

| 用户表达/情形 | 必须行为 |
| --- | --- |
| 纯“2025年” | 优先年报，不选该年所有季报或最近公告；无已确认匹配年报则缺资料/澄清，不自动替代 |
| “2025年年报” | annual 与已声明年度起止精确对应，不凭 12 月末猜财政年 |
| “2025年半年报” | semi_annual 与对应已声明半年度起止精确对应，不以任意半年窗口或下半年代替 |
| 明确自定义起止 | 对应精确报告范围，不默认相交/包含/end落窗；报告级范围与指标级范围歧义待澄清 |
| focus 与显式公司/期间/类型冲突 | 澄清；不能用旧 focus 悄悄覆盖新问题或扩权 |
| 缺元数据、同身份多版本、旧 focus 不能唯一定位 | 澄清或提示缺已确认资料，不能默认最新/最近/月份类型 |

report_type 与 period_kind 不能混同；单季 Q3（7–9月）与前三季度累计（1–9月）不同。报告覆盖声明不等于其中每个指标的期间，Fact 期间核验继续保留。“近三年”、多期比较、custom range 如何映射多份报告及枚举细节仍待决策，不以待决策推翻上述精确约束。

### 6.2 选择流水线提案

1. 在向量查询和来源/研究计划冻结前解析公司、类型、起止及 focus；保留显式表达和解析来源。模型只能提供候选，冲突先澄清。
2. 在一致登记快照选 confirmed、无冲突、实际 hash 匹配的资产；pending/revoked/conflicted 不参与**任何新财报问答**，不是仅排除精确查询。不同版本不自动选最新。
3. 与 Scope、公司/报告权限、用户允许来源取交集，形成明确 asset/hash/revision/generation/source 集合。whole_corpus 仍受可信门过滤；空集直接不查询，不映射无限范围。
4. 将最终选择冻结到 request、计划、图状态及 run；旧 report_id 仅辅助兼容，不能代替资产绑定。明确多份比较必须按已解释的有限集合处理。
5. 主查询、priority、reranker 输入、Graph、定向补证、旧 stream/retrieve、研究恢复、分析增强和 CLI 共用冻结集合。priority 仅集合内加权；自由 filters 不能覆盖授权。
6. 查询前组合绑定条件，命中后复核，拒绝无绑定旧 chunk；不能先全库 top_k 再筛，也不能仅加 year。查询前及返回证据时检查撤销/冲突/变化，不能将已失效在途结果交给后续步骤。
7. 无命中诚实提示“缺少该期间已确认且已发布索引的资料”；不切到别年、全库或外部来源。补充下载仍需既有明确授权。

新门上线后旧财报库可用集合可能为空，这是明确兼容性影响，不以“保留旧索引”为由继续用于新回答。非财报能力保持原有来源/权限；不得为避开新门将财报请求降级为一般检索。

## 7. 版本、冲突与运行冻结

- 撤销新增 revision 和理由，关闭新请求活跃资格；更正不改历史。相同 PDF hash 的公司/类型/起止身份冲突，阻断该 hash 的活跃使用并审计，不能 last-write-wins 或换 asset_id 绕过。
- 同字节多个 locator 可关联，但需身份一致；不同 hash 同业务身份视为并列候选，可能更正也可能误标，不自动覆盖/绑定。优先更正版关系、谁能选版本、跨来源撤销权限尚待决定。
- 文件变化即撤掉该位置旧绑定的当前可用资格，重新确认后才能发布；不自动删除旧文件/索引。若保留不可变旧字节，能否作为显式历史版本选择仍需明确规则；运行中检测到变化按已确认约束停止后续取证。
- 新 run/checkpoint/证据引用固定 hash/revision/generation。后续登记更正不得改写已保存结果；运行中撤销、冲突、变化均停止后续取证并提示新建运行，不重绑替代版本，不伪装完成。已完成结果只读保留。
- 旧 run 缺绑定可读且标 legacy/确认未知，但不能恢复取证；从当前登记补绑不能让它恢复为可信。只展示已有完成步骤不等于恢复执行。
- 新 PDF 引用按冻结资产版本定位，旧引用缺 hash 不得静默指向同 report_id 新 PDF；可标 legacy 或不可用。文件缺失显示不可用，不伪造引用。
- 应用审计受本机文件权限保护，不承诺抵御主机管理员篡改。

## 8. staging、发布与崩溃边界（技术提案）

PDF replace、Chroma 写和 manifest replace 不是跨存储事务。拟以 SQLite 活跃发布指针作为新检索唯一入口，而非声称三者同时 rename 即原子。

1. 校验版本/hash、固定受控文件快照，登记幂等 pending operation。
2. 将 chunk 写入隔离 generation；chunk ID 及 metadata 包含 asset/source/hash/revision/generation，验证计数与版本。不得先删除活跃旧 chunk。
3. SQLite 事务内重检声明、冲突和文件版本，写审计并切活跃 generation 指针。未发布 staging 不可被任何裸 report_id 查询看到；因此所有消费者接入发布门是在线写 staging 的前置条件。
4. manifest 仅兼容投影，写失败记录滞后，不能凭其反向升信。metadata-only 更正也发布新 revision/generation；仅在证明确为相同 chunk/embedding 版本时考虑复用，不修改旧 run。
5. 切指针前崩溃：未发布代次不可见；旧版仅在绑定仍有效时可用，变化不能借旧指针继续取证。切换后崩溃：以提交指针恢复，不能重复下载/embedding/provider 调用或自动扫描文件。
6. 孤立 staging、旧 generation 清理由显式维护执行，不能启动即清理或删除旧 run 依赖。磁盘旧字节不在时旧引用不可用，不跳新文件。

未来集成必须先隔离或改造 `IngestionService.__init__` 中自动删除季度索引的迁移接线；本次只识别风险，不运行构造器或修改任何索引。不能用现有自动删除实现新架构的兼容策略。

## 9. 历史资料：保留与另行授权

上线启动、GET/files/history/chat 均不得触发历史扫描、hash 读取、analysis 解析、重建或迁移。登记 schema 升级也不能夹带数据补证。旧资料保持未确认，不参与新财报问答，历史可看。

未来历史工具为独立需求，默认 dry-run 不等于获准读内容：

- 分开授权“仅文件名盘点”“读取 bytes 算 hash”“读取 analysis meta/PDF 内容”“确认声明”“更新索引”；本次均未获真实执行授权。
- 用合成资产先验收。dry-run 清单列工具版本、范围、登记快照、候选来源等级、缺字段/冲突、拟读写数量及计划 digest，零登记/索引写入；不得自动把候选确认。
- 执行另需批准特定 digest、资产集合和动作；执行前重检 revision/hash，变化拒绝旧计划。按资产可重入并审计部分成功/失败，不可用文件留缺证，不删旧库。
- 同业务 ID 的旧 PDF/analysis 不自动接血缘；仅有 analysis 或旧 hash 不补造 PDF 绑定。支持先仅登记、后另行授权索引发布，不以工具实现代替数据执行许可。

## 10. 独立交付阶段与验收证据

以下为阶段建议，不是已确认实施计划；每阶段须独立计划、状态与实际证据。总体设计不得以单一“已实现”掩盖未完成阶段。

| 阶段 | 可独立交付范围 | 验收与必存证据 |
| --- | --- | --- |
| D0 设计审阅 | 确认已批准边界及第11节决策，编阶段计划 | 审阅结论、未决项归属、计划链接；本次仅文档，不声称后续完成 |
| D1 SQLite 登记内核 | 契约、revision、hash、审计、并发与冲突服务 | 临时库合成测试：缺字段、日期/未知schema、同hash冲突、撤销更正、并发/幂等；不接在线查询或历史读取 |
| D2 受控确认/来源 | 经批准的本机命令及 adapter 字段证明，受控下载产物接线 | 合成文件验证路径/TOCTOU/陈旧hash、明确字段与推断区分、SKIPPED关联不足、下载授权非确认；确认旧迁移副作用未触发；不暴露未审HTTP写 |
| D3 版本索引与发布 | chunk绑定、generation、发布指针、manifest投影 | 各写入点故障注入、指针回滚/提交后恢复、staging不可见、旧索引保留、启动零扫描/零迁移；未完成所有查询门前仅隔离测试、不在线发布 |
| D4 选择与运行贯通 | 公司/类型/期间选择、Scope交集、全部查询消费者、新旧run | 纯年份优先年报、半年/自定义精确、focus冲突、空集零query、主/priority/Graph/恢复/CLI/分析无绕过；撤销/变化停止及旧run只读；D3/D4均验收才可启用 |
| D5 显式历史工具 | dry-run清单与digest授权执行工具 | 合成旧库零写dry-run、权限粒度、变更拒绝、部分失败重入、不删旧库；真实执行仍须另行批准 |
| 可选Web阶段 | 独立安全门后的确认UI，上传另开范围 | 未认证/跨站/Origin/CSRF/重放/越权/路径泄露测试及浏览器隔离验收；机制批准前不开放 |

未来验证仅用临时目录、合成 PDF 字节、假 embedder/provider，不碰真实用户数据或网络。实施计划可从现有 `test_models.py`、`test_datasource.py`、`test_downloader.py`、`test_rag_ingest.py`、`test_rag_chunking.py`、`test_rag_store.py`、`test_rag_qa.py`、`test_rag_analysis.py`、`test_chat_time.py`、`test_chat_scope.py`、`test_chat_request_resolution.py`、`test_chat_supplement.py`、`test_chat_models.py`、`test_chat_store.py`、`test_server_api.py` 等入口扩展；这些是导航，不是断言已存在或本次已运行的证明。

每阶段实际交付记录必须含变更范围、验证命令/退出码/摘要、合成夹具与故障点、未覆盖边界、审阅结论；实现合入后再记录真实合并短 SHA。工具实现验收与真实历史执行证据分别记录，不伪造数据验证。

## 11. 尚未确认、实施前需决策

以下不得把“建议”写成批准；也不重开已确认的 SQLite、本机命令入口、纯年份优先年报、旧资料退出新财报问答和运行中停止规则。

1. **期间细节**：period_kind 枚举、非自然财政年表述、单季/累计、近三年及多期比较的有限集合语义；custom range 是报告覆盖还是指标查询、无精确范围报告时怎样澄清。未决不默认包含/相交，不自动扩大。
2. **自动来源可信字段**：adapter 允许清单、公司映射/类别是否及如何成为明确字段、声明与下载字节关联证明、证据引用保留规则；不能整包信任当前 ReportMeta。
3. **文件更正与版本选择**：不同 hash 同身份的显式选择/首选更正版规则、版本关系、谁有权撤销或解决其他来源冲突。未决按歧义拒绝自动选版。
4. **入口与认证**：本机命令的操作者归属和本机权限模型；若需Web，独立认证/授权、Origin/CSRF/重放机制与部署边界。外置认证存在与否尚未核验。
5. **落盘契约细节**：SQLite路径/schema、字段枚举、服务/模块边界、generation及不可变文件快照保留、历史引用不可用时的具体UI；本文命名仅提案。
6. **未来历史工具权限**：盘点、hash、analysis/PDF读取、确认与索引更新的授权载体、digest与维护清理规则。任何真实历史动作另行批准，本次设计审阅不能替代。

## 12. 本次文档验证与自审边界

- 完整阅读指定草稿、功能目录及设计台账；只读核对 main 的模型、CNINFO推断、索引初始化迁移、Scope、主/priority检索、Web报告/摄取/恢复入口、supplement、Graph及分析增强。
- 新路径先检查不存在再创建；用户已有脏文件不改、不覆盖。新增短入口只链接本文，不创建第二份内容真相。
- 本次验证仅文件 UTF-8 可读、短入口可达与长度、文档空白及Git范围/暂存检查；没有新增或运行项目测试，没有运行真实历史扫描/读取/迁移。
- 静态未找到安全门不等于完整部署安全审计；provider明确字段、认证方案和版本选择仍须按第11节解决。发布及防绕过是未来验收要求，不是当前能力。
- 全局任务台账工具在本子代理不可用，本子代理未登记；交由父级处理。项目设计台账按本次“待审、不修改”边界保持原状。
- 未完成开发/实施与适用运行验证链路，不进行知识沉淀。
