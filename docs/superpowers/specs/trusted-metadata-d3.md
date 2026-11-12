# D3：可信版本索引发布与精确页级来源

状态：用户已确认设计并要求继续编写计划；不是实施计划或数据执行授权。D3a/b/c 分阶段登记，实施分别取得计划确认。

## 1. 目标与边界

在 D1 登记内核、D2 固定部署单文件确认之上，建立独立、不可变、可验证的 PDF 页级索引版本。每个发布版本绑定 asset_id、PDF SHA-256、声明 revision、索引 generation 和完整解析/分块/embedding 身份。精确页码必须来自实际 PDF 物理页，不从文件名、章节首页或模型输出推断。

本阶段仅提供内部构建、发布与受控读取内核及合成验收。不得修改或初始化已有 RAG 目录、Qwen 活动集合、旧 manifest 或用户 PDF；不接 HTTP、Web UI、现有摄取命令、聊天、研究图或生产查询。D4 完成全部消费门之前，不开放真实在线发布。真实 PDF 读取、确认、复制、embedding 及索引发布均需另行明确授权。

页级定位不等于内容真实、抽取准确或财务事实已核验。D3 不处理 OCR、表格重建、analysis 血缘、版本自动选择、自动下载、历史扫描、索引清理或远端服务。

## 2. 已核验实现及差距

- `rag/chunking.py` 按章节聚合多页文字后将 chunk.page 标为章节首页，不能升为精确页级证据。现有业务 report_id 也不是可信身份。
- `evidence/document.py:DocumentExtractor` 按 PDF 阅读器顺序从 1 枚举物理页，但路径重开和单独 hash 不满足 D2 同 fd 的安全读取边界；只复用逐页抽取理念，不直接把生产路径交给该接口。
- `rag/snapshot.py` 的活动指针是 `active.json`；现有 descriptor 包含集合、manifest、模型及记录摘要，但没有 D1 revision 权威检查。不能把该指针和 SQLite 当作原子提交。
- `trusted_metadata.py` 的只读及既有库打开会严格验证 schema v1，私加表将被拒绝。因此 D3 若要与撤销/冲突事务串行化，必须显式设计 schema 版本升级，不能偷偷增加发布表。
- 当前 D2 的创建操作身份已绑定完整确认意图；D3 沿用“原意图重放、未知结果先查权威而非自动重发”的原则。

## 3. 方案比较与推荐

### A. 推荐：独立索引目录，D1 同库发布权威

索引内容写入新私有目录；在元数据 SQLite 的显式 v2 schema 中追加不可变发布事件，与声明、撤销及 hash block 共用事务锁。索引文件先完整落盘验证，SQLite 再发布，JSON 仅诊断投影。

优点：发布和撤销在同一权威内串行；没有双活跃指针。代价：须实现并验证受控 v1→v2 升级以及 D2 兼容。

### B. 独立发布 SQLite

无需修改 D1 schema，但跨库重检仍有竞争窗口，无法把“当时有效”声明和发布动作作为同一事务裁决。需要额外锁协议和更多恢复逻辑，本期不推荐。

### C. 以既有 active.json 为权威

复用面较大，但难以与可信登记原子关联，还可能暴露 staging 给旧消费者；不采用。

以下按用户已确认的 A 设计；不是已经执行的迁移。

## 4. 数据与存储契约

### 4.1 元数据 v2

保持 D1 已有表、不可变历史、操作结果与失败审计语义。新增命名隔离的 D3 操作/发布事件表，不能把 D3 结果塞进 D1 固定 codec；操作命名空间隔离。

发布事件至少包括 operation_id、canonical_request、asset_id、pdf_hash、metadata_revision、generation、parent_generation、descriptor_digest、source_blob_digest、parser/chunker/embedding 身份、chunk_count、结果及 actor/reason/time。成功事件不可 UPDATE/DELETE；每个资产的当前指针由最新成功发布事件推导，不另设 JSON 权威。不同资产分别发布；不同 hash 同身份不自动合并或选最新版。

同一 generation 全局唯一，绑定不可变；同一 operation 精确重放返回原结果，异参拒绝并审计。历史成功结果不是当前使用许可。发布 CAS 必须显式给出该 asset 的 expected_parent_generation，避免并发后写覆盖。

### 4.2 显式升级

D2 读写兼容经过严格校验的 v1/v2；普通打开、prepare/inspect、服务启动不得迁移。D3 显式维护升级仅针对批准的目标库，先拒绝未知版本/异常 schema，独占写事务内验证 v1、追加 D3 表/触发器、更新 user_version，再提交；崩溃结果只能为完整 v1 或 v2。不扫描 PDF，不改旧声明，不自动回退或修复。升级前备份及恢复流程在实施计划中明确，备份不得写入仓库。

旧版 D2 不支持 v2 并会拒绝，这属于明确兼容性影响；升级必须在兼容代码部署后且无不兼容写进程并用时显式执行。本轮不升级任何真实库。

### 4.3 新私有根

拟固定为批准 data 目标下 `trusted-report-index`，与现有 `rag` 和 `rag-qwen3-06b-v1` 完全分离。目录 0700、内容文件 0600，沿用 D2 固定映射与祖先/no-follow/所有权检查，不 chmod 既有目录。无环境变量或 CLI 任意路径覆盖生产目标。

内部布局：受控 staging、按 SHA-256 命名的源 PDF blob、generation 目录（descriptor、页文本及 chunk/vector 数据）。generation 在完整封存后不可写；应用层不可变并不防御同 uid 恶意进程。无自动清理或启动遍历。维护清理与旧运行引用保留另行设计。

## 5. 安全读取与物理页来源

### 5.1 固定字节

经显式授权的 basename 使用 D2 安全 fd：普通文件、单链接、100 MiB 上限、打开前后身份一致。将该 fd 的字节流复制到私有 staging 文件并流式 SHA-256；复制结束重检原 fd/path，必须匹配批准 hash。解析器只读已经封存并复核 hash 的私有副本，不能再打开原始业务路径。

发布前再次检查原 locator 与文件身份/hash，以及副本 hash。文件变化、缺失或声明变化即拒绝，不把旧副本当作继续使用许可；副本保留只是未来准确定位历史版本的基础。D4 才决定历史读取权限及运行时变化处理。

PDF 解析在有界子进程内执行，设置超时和可支持的内存/文件资源限制；超限或无法实施必要隔离则拒绝，不启动 OCR 或网络替代。子进程故障不触发发布。具体数值在实施计划固定并配边界测试，不能以 100 MiB 输入上限假装限制解压后的资源。

### 5.2 页与 chunk

- `physical_page` 从 1 到真实 page_count，PDF 印刷页码、页标签仅可作非权威展示，不能替代物理页。
- 每页独立抽取原生文本；存储带 parser/version 的精确页文本及摘要。chunk 只能从一个页面中切出，重叠也限制在同一页；跨页章节不能共用首页标签。
- 保存 page_text_digest、字符区间 start/end（Python Unicode 字符偏移，不是 PDF 字节偏移）和 chunk_text_digest；必须满足 `chunk.text == page.text[start:end]`。如有规范化，先固定其版本，再对规范化后的同一文本切片，不随查询变化。
- chunk ID 由 generation、asset/hash/revision、physical_page、偏移及文本摘要确定，不由文件名生成。
- 无法确认物理页或来源文本对应关系的文字不进入本期可信索引；不把未知页码写为 1。空白页不造 chunk，记录覆盖；低质量/扫描页记录缺口，不自动 OCR。全文件零合格 chunk 则不发布成功版本。
- 每个 chunk 都绑定 PDF/hash/revision/generation/source=pdf 及解析/分块身份。analysis、指标 JSON、旧章节 chunk 均不混入。

### 5.3 精确定位的含义

页号仅证明抽取文字来自固定字节版本的物理页；不保证字符布局、表格关系或财务事实。输出内部证据引用带完整版本元组及 chunk_id。D3 不修改旧浏览器引用或提供 PDF 下载接口；D4 不能把版本引用转换成裸 report_id 同名文件跳转。

## 6. 构建与发布协议

1. 准入：完整请求包含 asset_id、basename、expected hash/revision/locator version、expected parent、parser/chunker/embedding 身份及 operation_id。只读验证 D1 当前 require_confirmed、hash block、locator 和 D3 权威状态。操作不存在不代表授权存在。
2. 单写者：新索引根只有一个活动写进程；进程锁覆盖构建和发布。D1/D2 仍可正常追加撤销，D3 不在长计算期间持有元数据写锁。
3. 构建：按第 5 节固定字节，逐页 chunk，使用受控本地 embedding。首期不触发模型下载、外部 API 或未知 provider 重发；模型及 revision/权重身份不匹配即拒绝。资源预算覆盖页数、文本/向量字节、chunk 数、磁盘余量及总时间；继承现有有界处理理念，不能无限复制。
4. 校验与封存：每条向量维度/有限数值/文本摘要/页区间/元组一致；按稳定顺序计算全量记录摘要。descriptor 含 count、page coverage、各内容摘要及完整版本身份。落盘后 fsync 文件和父目录，原子封存 generation，再重读验证。任何失败都不能产生发布事件。
5. 权威提交：源文件重检后开启同一 SQLite `BEGIN IMMEDIATE`，fresh 检查有效声明、revision、hash block、locator version 与 expected parent；核对封存 descriptor 的绑定。写成功发布事件、操作结果和审计，一次提交。并发撤销先提交则发布拒绝；发布先提交后被撤销，发布记录留存但不能再作为当前使用许可。
6. 返回：提交确认后返回 generation。投影写失败不回滚已提交成功，也不重做 embedding。读取权威无法确定时返回 unknown/unavailable，不自行再次发送模型或重新发布。

SQLite 与文件系统不是原子事务：文件先落盘仍可有 orphan；提交后介质损坏也可能使已发布数据不可用。权威有记录而文件缺失、摘要错误时 fail closed，不回退前代、不切到现有 RAG。文件存在但无发布事件不可检索。SQLite 成功不保证磁盘永不故障。

每次受控读取都重新检查当前有效声明、revision、hash block、固定 generation 及 descriptor，查询限制在完整绑定资产集合；D3 仅暴露内部显式绑定读取入口，不让旧 report_id 查询见到 staging。读取与随后撤销的并发边界、运行冻结及后续停止由 D4 落实，不宣称 D3 已提供完整在线授权闭环。

## 7. 恢复与版本变化

| 故障时点 | 允许状态与恢复 |
| --- | --- |
| 复制/抽取/embedding 中途 | 无发布；保留或显式检查 staging，不启动重做 |
| generation 封存后、SQLite 前 | orphan 不可见；精确 operation 可先检查该候选并重验全部权威条件，显式恢复；不能凭目录名直接升信 |
| SQLite 提交中断、结果未知 | 查询相同 operation；成功返回原 generation，拒绝返回原错误；权威不可读返回 unknown |
| 提交后、投影/输出前 | SQLite 为准，精确重放不重复 embedding、不新增发布 |
| 声明撤销/更正、hash 冲突或源文件变化 | 当前使用拒绝；不删除历史 generation，不自动重绑或索引新 revision |
| 描述符/模型身份/向量损坏 | unavailable，不回退旧集合或旧版本 |

metadata-only 更正也需要新 revision/generation；首期不实现向量复用，避免以相同 PDF hash 推断完整兼容。没有当前权威资格时，历史成功操作只供诊断，不等于可查询。

## 8. 验收与交付分界

仅合成 PDF 和临时 SQLite/索引、禁网；独立 git archive 复测。

- 多物理页有不同唯一句，章节跨页、重复页眉、空白页、页标签与物理页不一致；每个 chunk 的页、切片和 hash 可独立校验，跨页污染必须失败。
- 路径替换、硬链接、超限输入、复制期间变化、解析炸弹/超时；无生产目录扫描、无旧库初始化、无 OCR/网络或模型下载。
- schema v1/v2 严格识别、显式迁移崩溃原子、D1/D2 回归，普通读取零迁移；未知 schema 和损坏 fail closed。
- 各持久化边界故障注入及真实 SIGKILL：封存前后、SQLite 提交前后；orphan 不可见、精确恢复不重复成功事件。
- 并发撤销/更正/locator 变化/hash 冲突/parent CAS 与锁超时；源/索引摘要损坏拒绝；历史重放不绕过当前资格。
- 新目录与旧 RAG 隔离，导入不加载服务或初始化真实存储；D3 不改变任何现有在线查询行为。

交付可拆为：D3a schema 与发布权威、D3b 页级候选构建、D3c 封存/发布/恢复集成。若实施计划拆成可独立交付阶段，分别登记状态和证据，不把部分完成写成 D3 全部实现。D4 未完成之前不启用真实在线查询。

## 9. 已确认的设计决策

1. 采用同库 schema v2 发布权威，显式升级且 D2 兼容 v1/v2；本轮不迁移真实数据。
2. 新私有索引根与旧 RAG 隔离，保留固定字节副本；没有自动清理，后续需单独设计磁盘维护。
3. 首期原生文本、单页 chunk，不 OCR；扫描/低质量内容可能缺失，诚实报告覆盖，不伪造精确引用。
4. D3 仅内部内核与合成验证，D4 再统一来源选择、在线门控、研究绑定与引用交付。

后续分别编写具体实施计划，固定表结构、模块接口、资源上限、迁移备份和逐项测试；不得将设计文档当成执行方案。D3a 计划见 `../plans/trusted-metadata-d3a.md`；D3b/c 尚未形成可执行计划。
