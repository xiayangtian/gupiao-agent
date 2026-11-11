# 可信报告元数据 D2：受控本机单文件确认入口

状态：设计待审，尚非实施授权。任务：TASK-20261111-003；关联 PDF 来源任务：TASK-20261111-002。

## 1. 目标与已确认边界

为已交付的 D1 SQLite 登记内核提供本机命令入口，逐份将操作者声明绑定到实际 PDF 字节 SHA-256。用户已确认采用当前部署的固定目标白名单，并使用独立私有元数据目录，不修改现有 reports/data 权限。

本阶段只登记，不下载、解析正文、OCR、摄取、embedding、建立 PDF/analysis 血缘或启用研究取证。不新增 HTTP/UI，不切换生产研究路由。实施和测试只用临时合成文件；入口开发验收不是读取、确认真实 PDF 的授权。未来真实使用须由用户显式指定单份文件与动作。

用户确认是公司、报告类型和期间的声明，不证明 PDF 内容符合声明，也不证明财务事实准确。PDF 头只是格式提示，不宣称已通过结构或来源真实性校验。

## 2. 事实与旧计划的替代关系

基线 main `f7cb77d`：

- `trusted_metadata.py`/`trusted_metadata_models.py` 已提供 D1 的 asset、不可变 revision、hash 冲突阻断、locator、操作幂等及审计。
- 旧 `2026-11-09-trusted-metadata-d1-d2.md` 的 D2 仍待审批：其“所有目录拒绝 symlink”和 `data` 必须 0700 的策略无法支持当前部署。
- main 工作区的 reports/data 是指向实际项目根的符号链接；实际 reports/data 属当前用户、权限 0755。只核验目录元信息，未枚举或打开用户资料。

本设计获批后，以本设计替代旧 D2 的固定根、DB 位置与入口范围提案。D1 不重写；旧 D2 大段示例不是可直接粘贴实施的依据，新实施计划单独编写。可信 PDF 页级证据、版本索引与运行绑定是后续独立交付。

## 3. 方案比较与选择

1. **固定目标白名单（已选）**：只承认当前两个已知链接及目标，保留现有部署，新增私有登记目录；实现需显式检查链接和目标。
2. **全部拒绝链接**：边界简单，但当前 main 部署无法使用，需搬移部署，不采用。
3. **任意路径 resolve 后接受**：方便但会放开未批准的目录和符号链接，不采用。

## 4. 模块与调用边界

- `trusted_metadata_files.py`：POSIX 目录 fd、单文件打开、hash、同 fd 重检，无 DB、网络或 PDF 内容解析。
- `trusted_metadata_deployment.py`：固定部署目标、目录/权限检查、私有目录和 DB 安全创建，不导入应用。
- `trusted_metadata_cli.py`：参数、TTY、只读预检、二次确认、D1 调用与安全输出。
- D1 增加可复用的只读打开/校验能力（如确有必要），避免 CLI 复制 schema 校验；只读方式不得建表或迁移。

独立入口为 `python -m financial_report_fetcher.trusted_metadata_cli`。包导入无 IO，不导入 `server`、`__main__`、RAG、模型客户端或服务日志初始化。不新增依赖，不从工作目录定位数据。

## 5. 固定部署与权限契约

### 5.1 唯一允许的生产映射

| 含义 | 固定位置 |
| --- | --- |
| 生产源码根 | `/Users/xiayangtian/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options` |
| 源码根 reports 链接目标 | `/Users/xiayangtian/Desktop/code/gp-agent/reports` |
| 源码根 data 链接目标 | `/Users/xiayangtian/Desktop/code/gp-agent/data` |
| 新私有目录 | 上述实际 data 下 `trusted-report-metadata`，0700 |
| 唯一 DB | 私有目录下 `report_metadata.sqlite3`，0600 |

生产部署映射由受版本控制的服务端常量提供，不接命令参数、环境、cwd 或客户端配置。隔离测试通过私有 Python 装配接口注入合成目录，命令行不能启用该接口。未在允许源码位置启动的生产入口拒绝操作，不自动回退到当前目录。未来部署搬迁须审查白名单变更。

### 5.2 校验顺序

1. 检查真实终端与参数；然后从 `/` 开始逐组件用目录 fd 和 `O_NOFOLLOW` 打开源码父目录和实际目标的祖先；拒绝额外链接、非常规目录及不安全权限。
2. 祖先属主只能为 root 或当前有效 uid，拒绝 group/world writable；reports/data 目标必须属当前 uid 且不可被 group/world 写入。现有 0755 可接受，不 chmod。
3. 仅源码根下 reports/data 两个目录项允许是链接。使用父目录 fd 读取链接，目标字符串必须精确等于表内绝对路径；不先 resolve、也不通过该链接直接打开用户文件。
4. 独立打开白名单实际目标并持有 fd；记录链接 lstat、目标与父目录的设备/inode/权限信息，在文件重检及进入 DB 写路径前复核。命令执行中位置被替换、链接被改、权限变差时拒绝。中间路径变化不能默默落到另一目录。
5. 私有目录若存在，必须为无链接的当前 uid 所有目录、精确 0700。DB 若存在，必须为普通文件、非链接、单硬链接、当前 uid 所有、精确 0600；未知 schema 或完整性失败拒绝。

不自动修复不安全权限，不接受替代 DB。缺少 POSIX `dir_fd`/`O_NOFOLLOW` 能力时拒绝，不降级到普通 open。此处防意外替换和较低权限访问，不防恶意同 uid 进程、管理员或可改受信源码的攻击者；不承诺跨命令长期固定目录 inode。SQLite 按受保护目录内固定路径打开，同 uid 恶意替换不在承诺内。

## 6. 首次交付命令范围

只提供四种显式单对象操作：

- `prepare --basename <name.pdf>`：第一阶段，只读指定 PDF 计算 hash；若私有 DB 已存在，以只读事务读取该 basename 的 locator、asset、revision 和阻断状态。不扫描目录，不创建目录/DB，不写审计。
- `confirm --basename <name.pdf> [...]`：创建新声明，或用显式 asset ID 对已有资产作 D1 允许的版本追加；不按业务 report_id 猜测关联。
- `inspect --basename <name.pdf>`：仅从已存在 DB 查看单位置声明，不打开 PDF；明确展示“未核验当前文件字节”。若 DB 不存在则显示尚未登记，不建库。
- `revoke --asset-id <id> [...]`：显式撤销指定版本，读 DB 不读 PDF，同样需要二次确认。

不提供 list、扫描、批量、自动确认、`--yes`、自定义 root/db/actor/source、URL 或任意文件路径。locator 重绑和标为 unavailable 暂不开放，D1 原语保留；用户误操作不通过隐藏接口自动补救。

`confirm` 必须显式给出 company_ref、report_type、period_start/end、period_kind、expected_hash、expected_revision、expected_locator_version、operation_id 和 reason；disclosure_date 可缺，不从文件名、公告年或月份补猜。新资产 expected_revision=0；已有资产必须显式 asset_id。沿用 D1 枚举与 hash 冲突规则；“更正”不绕开同 hash 身份永久冲突阻断，也不提供解封。

operation_id 为调用者选定的 1–120 位 `[A-Za-z0-9_-]`，为 `_confirm` 后缀留空间。新资产创建操作使用 `asset_` 加完整确认意图规范 JSON 的 SHA-256：含调用者 operation_id、basename、expected hash/revision/locator version、actor、reason 及全部 Claim 字段，规范 JSON 使用排序键、紧凑分隔符和 ASCII 转义；版本字段为 1。该摘要用于恢复绑定，不证明事实真实性，也不是保密措施。操作者固定为 OS `local-uid:<geteuid()>`，来源固定 user_declaration。reason 是用户显式提供并将被审计保留的文本，应提示不得包含秘密；不自动持久化终端输出、PDF 正文、模型结果或配置。

## 7. 单文件读取与二次确认

1. stdin、stderr 必须均为终端，拒绝管道/重定向；生产读取和确认只通过该终端，不接受环境变量代填确认。stdout 不输出业务数据。
2. basename 限一个 PDF 名称（大小写扩展名均可），拒绝目录分隔符、URL、NUL、控制字符和终端转义；以受控 reports fd 打开：`O_RDONLY|O_NOFOLLOW|O_NONBLOCK`，随后 fstat 拒绝目录、设备、FIFO、socket 和多硬链接。
3. 大小限制为 1–100 MiB；读取累计字节同样限额，以 64 KiB 流式块计算 SHA-256。仅检查 `%PDF-` 头，不做内容/财务审计。全程不落盘副本。
4. 记录设备/inode/大小/mtime_ns/ctime_ns，同 fd hash 前后检查 stamp，并用父 fd 核对目录项仍指向该对象；任何变化拒绝。
5. 只读预检 Claim、expected 值、locator、revision、hash block 和历史 operation。预检失败或 EOF/取消，零业务写入，包括不创建私有目录或空库。
6. 终端展示经过安全转义的 basename、实际 hash、所有声明字段、expected 值、来源与 actor、审计 reason，以及“声明不等于内容核验，登记不等于已可检索”的提示。要求精确输入 `CONFIRM <expected-hash>`；revoke 使用 `REVOKE <asset-id> <expected-revision>`。仅移除行尾换行，输入长度有界，不 trim 后宽松接受。
7. 确认后，同一个仍打开的 fd 重新完整 hash，再检查目录项、部署根和 expected 条件；最后才创建必要的私有目录/DB 并调用 D1 写事务。

新目录通过安全父 fd 排他 mkdir(0700)，新 DB 排他创建(0600)。若并发创建则重新严格验证已有对象，不截断、不覆盖、不 chmod；初始化使用 D1 schema 事务。只有用户输入有效确认后的失败才可能留下安全空目录/空库，必须如实报告，不自动删除。

同 fd 检查不能证明文件在最终检查后永远不变，文件系统与 SQLite 也不是跨存储原子。D2 只记录声明；后续发布和每次取证必须再次验证 hash，不允许凭 D2 确认直接相信当前路径内容。

## 8. 幂等、崩溃与并发

新资产先 `create_asset(asset_<意图摘要>)`，再 `confirm(<id>_confirm)`；这是两个 D1 事务，不伪装成原子确认。中间崩溃可留下 pending asset，不自动判为 confirmed。仅原始完整意图可匹配创建操作重放；其他操作或更改任意意图均不得认领 pending。显式 asset_id 不接受无声明的 pending。确认操作已存在而创建操作不匹配时预检拒绝；并发仍由 D1 事务守卫，可能留下待处理 pending。该标识调整由用户在发现恢复缺口后另行确认，未迁移旧数据。

精确重试原命令时，只读预检先核对已保存的规范 operation 请求/结果：

- 只有原 create 操作的精确成功重放才能复用它创建的 pending asset；不同 operation ID 不能因为 basename 相同而自动认领。
- 成功重放不新增 revision/审计；失败重放返回原错误，不重复写失败审计。
- 同 operation ID 不同规范请求，不伪装成取消或另生成 ID；经用户再次确认后交给 D1 审计 operation_id_reuse。
- 文件动作的成功重放仍要检查当前实际 hash 与位置；若已变，拒绝，不谎称“当前文件已确认”。

只读预检后发生并发竞争，D1 的 expected revision/hash/locator 事务检查负责拒绝，可写失败审计；必须区别于“确认前零写取消”。同 hash 冲突保持 hash 级阻断；不自动修正旧声明。SQLite 锁等待有界，失败不自动生成新 operation 重试。检查/撤销操作不触发 PDF 读取。

## 9. 输出、错误与存储安全

- 状态码：0 成功或只读完成；1 操作者取消/EOF；2 参数、非终端、路径/权限/文件变化、陈旧条件或业务冲突拒绝；3 存储不可用。
- 仅输出白名单错误码和简短提示；不将异常、SQL、绝对文件路径、PDF 内容或未经转义的终端控制字符直接打印。
- 本机 uid 是审计归属，不是多用户认证。没有 HTTP 写入口，不把 localhost/CORS/session/provider key 当认证。
- 只读打开 DB 采用 URI `mode=ro` 和 query_only，不建表、不跑 migration；已存在 WAL 的只读访问可能涉及 SQLite 临时锁/sidecar 行为，不把它宣称为磁盘逐字节零变化。验收的“零写”指无登记、schema、审计、目录/DB 创建和业务内容修改；合成测试另检查常规关闭态文件无变化。
- 元数据 DB 保存声明和 reason，不保存 PDF bytes。仍不承诺 WAL/备份/介质物理擦除。已有非本路径数据库不扫描、不迁移；旧资料、索引和会话全部保留。

## 10. 验证与交付门

仅用临时合成目录、PDF 提示字节、SQLite 与伪终端；禁网络，不加载真实配置或服务。合成目录模拟已批准映射，不读取生产 reports/data 的内容。

覆盖：

1. 白名单精确目标、额外/祖先链接、链接中途替换、属主/权限错误、缺 POSIX 能力；0755 现有父目录不被 chmod，私有目录/DB 创建权限准确。
2. 单文件上限、流式累计上限、FIFO 非阻塞拒绝、设备/目录/多硬链接、控制字符；同 fd 替换/改写、hash 不符。
3. prepare/inspect/取消/非 TTY/陈旧预检零业务写；未知 schema、DB 损坏或 DB 链接拒绝，不自动修复。
4. 新建确认、已有 asset 确认、撤销、hash 冲突；精确操作重放与 ID 复用；只读 inspect 不触发文件读取。
5. 新建 asset 后 SIGKILL，再以原 operation 恢复；并发预检竞争、锁超时、初始化故障，确认 pending 不升信且不重复 revision。
6. 真实 PTY 子进程验证二次确认、EOF、输出转义和退出码；模块导入不得触发服务、RAG、配置或数据 IO。
7. 独立 `git archive` 禁网复测 D1/D2 新增及直接相关回归、compileall、diff check。无需 Web 浏览器矩阵，因为无界面变更。

设计批准后另写实施计划并审批；只有实现、适用验证通过并合入 main，才更新 D2 为已实现及功能目录/README。没有真实 PDF 登记、可信 RAG 发布或研究接线的交付证据，不声称这些能力已可用。

## 11. 审阅结论与待批准范围

固定目标白名单方向已由用户确认。本完整设计的入口命令、100 MiB 上限、TTY 流程、私有 DB 位置、首期不含 locator 维护及错误/重放行为仍须整体审阅批准，随后编写可执行实施计划。没有把本设计当作对旧 D2 全部任务的执行授权。
