# 阶段 D 切片 1：基于当前 main 的续作计划

状态：待用户确认，仅规划，未迁移或修改功能代码。
任务：TASK-20261110-002。
基线：main `29dafce`；原候选提交 `e423efb`，原工作区 `.worktrees/lg-migration-stage-d` 含未提交与未跟踪内容，全部保留。

## 目标与明确非目标

在当前 main 上整理和验证研究专用固定来源 broker、持久授权、不可变绑定、取消和删除恢复基础。切片 1 只交付内部基础，不切换研究生产路由，不表示阶段 D 完成。

不处理 RAG 模型、索引初始化、旧库迁移或真实 PDF；不新增 PDF/MCP operation；不发真实来源或模型请求；不操作 8000/8012/52005 服务及真实会话。用户手动加入 RAG 的事项不属于本计划。

上位文档：`docs/superpowers/plans/2026-10-27-langgraph-agent-stage-d.md`。
待整理的原始材料位于原工作区 `docs/research-source-design.md`、`docs/research-source-plan.md`、`docs/research-source-acceptance.md`。原材料的状态、勾选及测试记录相互不完全同步，不直接作为当前 main 的交付证据。

## 已核实边界

- 原分支只比 main 多一个已提交功能提交，main 比其多 51 个提交；不能整体覆盖文件或直接把旧提交当作可部署结果。
- 两边共同修改 `webapp/chat_store.py`、`webapp/server.py`、`webapp/source_runtime.py`。
- 当前 main 没有 research source broker/authority/adapters/deletion 模块，也没有阶段 D research/authorization 图节点。
- 原验收记录：来源组 402 passed、关联组 110 passed/1 failed、图组 62 passed、API 101 passed；均为历史隔离记录，本轮没有复跑，不能相加为当前验证结果。
- ChatStore 进程身份测试曾因受限环境无法执行 ps 而失败；同沙箱基线复现，但该测试仍未通过，不能简单排除后称全部验收成功。
- 原 broker 对非空补报授权引用拒绝，PDF/MCP 未支持，DeepSeek 未生产装配，投影冲突窗口和部分生命周期接线未完成。

## 代码处置表

| 类别 | 候选材料 | 处置 |
| --- | --- | --- |
| 可复用但需复测 | `research_source_adapters.py`、`research_source_broker.py`、`research_source_authority.py`、`research_source_deletion.py`、`research_deepseek_transaction.py`、对应合成测试 | 逐模块复制到新分支，审阅依赖与差异后适配；不复制 data/config/logs，不把“可复用”等同已验收 |
| 必须手工适配 | `chat_store.py`、`server.py`、`source_runtime.py`、`source_call_ledger.py`、`chat_supplement.py` | 禁止整体替换；以 main 契约为基线分块移植；只移植切片 1 必需能力 |
| 暂不移植 | 研究图节点、生产研究路由切换、原分支完整 server 补丁、浏览器全面切换 | 留到切片 2/3；不得为了满足模块导入而顺带迁移整个阶段 D |
| 明确拒绝 | 无稳定文档/页码派生链的 PDF operation、未逐工具审计的 MCP operation、旧任意 JSON binding 的可信升级 | 保持 unsupported/fail-closed，后续另案设计 |

## 必须保留的 main 不变量

1. ChatStore 损坏、重复 JSON key、符号链接或无法无损加载时只读；fresh 权威读取不得绕过 `require_writable`，不得将旧缓存写回覆盖原文件。新增生命周期写方法也必须受只读保护。
2. PDF 严格结构检查、失败保留原文件、后台任务总容量和同报告分析去重保持不变；本切片不改这些 API 行为。
3. RAG 快照与 legacy_readonly 状态不变；新增来源基础不得隐式打开真实库或初始化索引。
4. 普通聊天的来源权限、去重、预算和 DeepSeek 月额度契约不变。研究较低门槛只约束研究，未知结果不退款、不重发；本地计数不是供应商账单证明。
5. 仅支持单活动应用写进程。进程内代码属于可信边界，不宣称防 RCE；摘要只证明一致性，不认证来源。

## 建议执行顺序

> 确认本计划后使用 executing-plans；逐任务红绿测试，不授权子代理，不在原工作区编辑。

### Task 1：材料快照与依赖拆解

- [ ] 记录原工作区 HEAD、状态及 tracked diff；只对源码、测试、文档制作临时只读材料副本，不含 data、cache、配置、凭据、日志。
- [ ] 列出每个候选模块依赖的阶段 D 类型和 ChatStore 方法；若无法在不迁移生产研究路由的情况下解耦，暂停并列出具体依赖，不擅自扩大范围。
- [ ] 将来源设计和切片计划整理为当前 main 可执行版本，保留历史验收记录并标注未复跑；登记为独立“研究来源基础切片 1”，不把阶段 D 总条目标完成。

### Task 2：存储与 fresh 权威读取

- [ ] 先写红测：损坏会话只读、重复映射、错身份、撤权/取消/TTL、旧记录不升级、新增写方法不得绕过只读保护。
- [ ] 分块适配 ChatStore 生命周期锁与 fresh 读取、ledger 版本化归属/不可变绑定。fresh 读取不覆盖缓存；SQLite 和 JSON 跨存储不宣称原子。
- [ ] 保留完成与绑定两次提交；started 或 completed 缺有效绑定均拒绝且不自动重发。
- [ ] 临时真实 JSON/SQLite、多连接竞争及旧接口回归通过后提交本任务。

### Task 3：固定 web adapter 与 broker

- [ ] 移植固定 Tavily 与 DeepSeek 单次物理发送、响应大小/有界解压/白名单派生、研究额度协议；默认目录启用资格以逐项测试结果为准，不能只因模块存在就启用。
- [ ] 生产构造不接受请求提供的 callable/adapter/路径/计费或授权结论；无网络替身只能由可信测试装配。
- [ ] 完整验证 UTF-8 envelope 64 KiB、响应 1 MiB、字段/身份/派生篡改拒绝；仅必要白名单摘录可持久化。
- [ ] 非空补报引用先保持明确拒绝，不将其列为本切片支持；支持补报引用需要独立补齐 schema/TTL/effective scope 设计并确认，留切片 3。PDF/MCP 同样保持拒绝。

### Task 4：取消、删除及崩溃边界

- [ ] 单活动写进程下核实锁顺序：发送门 → 生命周期锁 → ledger 锁；不持生命周期锁等网络。
- [ ] 临时持久取消标记、pending/confirmed 及超时语义、删除 marker/启动续做核心全矩阵；不接生产 HTTP 或应用启动。
- [ ] 真实子进程覆盖 started 前后、在途、完成后绑定前、绑定后投影前；明确 dispatch 次数，重复恢复不增加调用。
- [ ] 明确投影部分写入的测试入口。若切片 1 没有业务投影入口，只能验证对伪造/冲突引用的拒绝；真实投影崩溃窗口留切片 3，不虚构入口或声称覆盖。
- [ ] 进程身份测试采用允许读取自身进程元数据、仍禁网并仅写临时目录的验证环境；若安全环境中仍不可执行，记阻塞，不用 mock 取代真实能力门禁。

### Task 5：内部基础验收与交接

- [ ] 聚焦新来源/权限/绑定/额度/删除/恢复测试；回归 main 会话安全、来源 runtime、任务容量、PDF 下载及阶段 A-C 图契约。
- [ ] 所有测试使用独立源码副本、临时 HOME/TMPDIR、禁网、禁追踪及合成来源；不导入服务模块访问真实数据。
- [ ] 执行 compileall、diff check、依赖检查；提交后的独立 git archive 复跑目标测试；准确报告通过/失败/未执行。
- [ ] 输出独立提交链与范围审查结果，先保持分支、不合并、不重启。切片 1 是否合入需另行确认，特别是 schema 与取消/删除行为的兼容性。

## 暂不包含的剩余工作

- 切片 2：图真正接管模型/工具轮次，避免旧执行循环绕过 broker，checkpoint 仅保存受控引用。
- 切片 3：补报授权引用及有效 scope 贯穿检索/综合/恢复；生产 HTTP 取消/删除启动恢复；真实图的 API/SSE、进程重启及浏览器验收。
- PDF/MCP 的可验证来源链，以及阶段 D 生产路由切换，须后续具体设计与确认。不能因用户暂跳过 RAG 就删掉阶段 D 的原能力验收要求。

## 暂停条件

发现必须放宽来源/授权、清理真实旧数据、启用 RAG、多活动写进程、合并原脏工作区或迁移生产研究路由才能继续时，停止并更新计划；不以减少覆盖、改假测试或放松断言制造通过。
