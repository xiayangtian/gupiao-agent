# 研究图执行内核（Stage D 切片 2）实施计划

> **For agentic workers:** 使用 `superpowers:executing-plans` 逐项实施；用户未授权子代理。各项先写红测、确认失败、实现、禁网复测并提交。

**Goal:** 提供不接生产路由的研究图，独立管理受信步骤与模型/来源调用，并能安全地处理已完成和未知结果。

**Architecture:** 图的 checkpoint 只记录控制游标和引用，业务权威由 fresh `ResearchSourceAuthority`、可信版本化来源 binding 和单独的持久模型调用记录提供。用单个活动应用写进程作为明确边界，任何跨存储间隙遇到未知结果均 fail-closed。

**Tech Stack:** Python、LangGraph、SQLite checkpointer、`ChatStore`、`SQLiteSourceCallLedger`、Pytest、OS sandbox。

**Spec:** `docs/superpowers/specs/research-graph-slice2.md`。

## 共同约束

- 不修改研究生产路由；不操作真实数据、不访问真实 provider；不支持 PDF/MCP、补报或伪造 legacy checkpoint。
- 保持原权限、预算、超时、取消与完成状态验证；不能以检查点当权威。外部发送未知则不可自动重发。
- 用户同意每研究运行服务端暂定最多 4 次模型调用，规划和综合均计入，未来经验证后调整；禁止从客户端或 checkpoint 扩大此上限。
- 每次真实副作用前 fresh 校验 scope/policy/owner、取消和绝对期限。不得假称 JSON 与 SQLite 跨存储原子。

## Task 1：建模并验证只读图控制状态

**文件：** 新建 `webapp/agent_graph/research_state.py`、`tests/unit/test_agent_graph_research_state.py`。

- [x] 先测非法身份、额外字段、敏感内容、篡改引用、预算倒退、非法计划与 deadline，确认失败。
- [x] 实现最小、版本化、严格封闭的图状态和验证：仅控制游标、稳定运行标识、有限状态、调用引用；从 fresh authority 取得业务数据，并使用现有 `validate_plan` 校验 DAG。
- [x] 禁网运行上述单测及 `test_research_models.py`、`test_research_planner.py`；提交。

## Task 2：模型调用单次发送与恢复边界

**文件：** 新建 `webapp/research_model_ledger.py`、`tests/unit/test_research_model_ledger.py`，修改 `webapp/source_call_ledger.py` 与 `webapp/research_source_deletion.py`。

**接口与数据：** 在现有受保护 SQLite 新建独立版本化模型预约表及结果表；主键绑定 `graph_run_id` 和服务端生成调用键，保存 session/research run、操作版本、输入及 authority 摘要、状态、耗用预算与最小校验后结果。通过 `ResearchSourceAssembly.shared` 共享 lifecycle lock、会话删除标记和 per-run 发送门，不另建独立锁或文件。发送预约与预算扣减在同一个 `BEGIN IMMEDIATE` 中完成；结果与成功标记在同一事务完成。公开方法分别负责 `reserve`（只返回服务端生成的 claim）、`complete`（原 claim 和摘要匹配时仅写一次）、`restore`（fresh authority 且绑定完整时读取）。内部封装确定具体 typed 签名；调用端不可传任意执行器或自行指定成功结果。恢复阶段若 started 或结果/摘要不完整，返回 unknown，不自动发送。删除协调器在写删除标记后，同事务删除会话模型结果与预约，重启重新执行；完成写入在同一生命周期锁内检查标记，不能复活数据。

- [x] 红测稳定调用身份、绑定输入指纹、持久预扣、并发唯一、预算上限、取消/过期、错误及未知结果、破损/无有效绑定，证明不得重复发送。
- [ ] 实现与固定模型操作及版本绑定的持久预约与完成记录：模型输出须为白名单结构、限制 64 KiB/深度 12、拒绝重复 key、非有限数值、密钥和全文字段；禁止保存提示词及任意 provider 参数。固定模型发送适配器禁用 provider 重试；测试替身只能由测试装配，不能让图状态提供任意可执行对象。完成与结果引用一致才允许恢复；跨存储间隙保守终止，不补发。

  **待决风险：** 当前结构化结果的自由文本可能原样复述输入的提示词、密钥或正文。字段白名单、长度限制和常见密钥模式过滤无法可靠识别所有此类内容，因此尚不能保证该条的“禁止保存”语义；在用户决定持久化策略前不得宣称验收完成或合入。
- [x] 完整会话删除与崩溃恢复：reservation/成功结果删除后不得恢复；删除与在途发送按共享 gate 决定顺序；生产接线未交付，不承诺 SQLite WAL/备份物理擦除。
- [x] 使用临时 SQLite 和合成模型测试发送前、发送后/提交前、完成后及重复恢复；子进程 SIGKILL 覆盖关键窗口。若无法做到安全的持久模型调用，停止并报告，勿接入生产模型。

## Task 3：受控研究图与来源调用

**文件：** 新建 `webapp/agent_graph/nodes/research.py`、`webapp/agent_graph/research_graph.py`、`tests/unit/test_agent_graph_research.py`、`tests/unit/test_agent_graph_research_recovery.py`。

- [x] 验证 LangGraph checkpoint：合法 DAG 执行顺序、依赖失败、最大步骤、budget/deadline、图控制状态篡改、上下文错配和取消；普通用例使用内存 saver，SIGKILL 恢复用例使用 SQLite saver。
- [x] 新图按单步循环管理计划、模型、来源、结果与核验；模型通过 Task 2，来源仅经切片 1 broker 并恢复可信 binding，图状态只存引用。未复用旧 `ResearchExecutor.execute` 或任意来源 handler。
- [x] 测每次边界 fresh 权威检查、无有效 binding 不进入下游、未知来源/模型不重发、失败依赖不继续、已完成步骤不重复、最终 claim 核验与 honest partial。
- [x] 子进程崩溃前后验证 checkpoint/模型记录/来源 binding 三者间隙；与旧研究执行器、阶段 A–C、来源基础运行受影响禁网回归。

实际实现为单个 LangGraph 控制节点逐步循环，支持既有冻结计划里的 Web 搜索、verify 与 answer；其他步骤失败并记录 partial，模型规划、PDF/MCP 与补报未支持。答案经核验后仍标 partial，不投影生产结果；未验证真实 provider。

## Task 4：独立验收与合入

- [ ] 独立 `git archive` 禁网、合成材料重跑所有新增测试及受影响来源、研究、阶段 A–C 回归；检查 `compileall`、`git diff --check`，如有基线失败逐一复核并报告。
- [ ] 明确实际支持的内部图与未支持能力；仅适用验证通过后更新 `docs/FEATURE-CATALOG.md`、设计登记与全局台账，合入本地 main；不推远端。未接生产路由，不以此宣称 Stage D 完成。
