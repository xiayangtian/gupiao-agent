# 网页智能问答 Agent 整体迁移至 LangGraph：设计方案

**日期：** 2026-10-27  
**状态：** 待用户审阅  
**范围确认：** 网页智能问答中的全部用户侧 Agent 执行路径；排除本机 `scripts/pi_improvement/` 开发者工具。

## 1. 背景与问题

当前项目的智能问答不是由某一个框架统一运行，而是逐步形成了多套自建的流程控制：

- `financial_report_fetcher/rag/qa.py` 实现 RAG 检索、模型流式请求、工具调用循环和结果拼接。
- `webapp/server.py` 同时处理意图/范围解析、模型规划、来源执行、研究路径、答案生成、SSE 事件、停止与恢复接线。
- `webapp/execution_planner.py` / `execution_plan.py` 实现一般问答计划和服务端计划校验。
- `webapp/research_planner.py` / `research_agent.py` / `research_executor.py` 实现研究计划、步骤执行、补证、结构化综合和恢复。
- `webapp/chat_runs.py` 实现并发准入、后台 worker、SSE 事件通道、协作取消和断线后继续运行。
- `webapp/chat_store.py` 以 JSON 持久化会话、运行及研究记录；端点和前端依赖既有 `/api/chat/*` 与 SSE 契约。

项目在权限、证据、数据时点、事实核验方面已有重要领域约束。迁移的目的不是删除这些代码或把责任交给模型，而是将 Agent 生命周期、节点状态、分支、工具循环、人工中断、检查点与恢复统一交给成熟的图运行框架，并使现有领域规则成为不可绕过的节点/工具边界。

本设计选择 **LangGraph 作为唯一 Agent 编排 runtime**。OpenAI Agents SDK、PydanticAI 不与 LangGraph 叠加为第二套 runtime；模型供应商可继续使用现有 OpenAI-compatible 端点。LangSmith 不作为开源依赖；可观测平台作为独立可选层评估。

## 2. 用户目标与设计结果

用户要求整体迁移 Agent 逻辑，再在迁移后结合实际使用感受提出针对性效果改进。本项目的迁移验收因此分为两个不同判断：

1. **迁移完成：** 所有网页用户侧 Agent 路径走 LangGraph；旧手写 Agent 流程控制不再是生产执行路径；现有功能、权限、错误状态、历史和交互契约保持；无关键安全回归。
2. **质量效果：** 迁移后按实际问题观察回答效果、引用、完整性、延迟及成本。不能仅凭迁移成功或测试通过宣称回答效果已经改善。

### 目标

- 统一问答路由、澄清、多轮上下文、工具执行、研究步骤、生成、核验、暂停、取消和恢复到一套图运行模型。
- 保持模型和数据源可替换；初期保留既有配置、数据服务及用户侧 API。
- 使用 LangGraph 持久化检查点恢复新运行；为节点事件建立稳定的内部事件契约，再投影为当前 API/SSE 事件。
- 逐阶段将完整网页 Agent 能力迁入，而不是停在一条演示性试验链路或长期维护新旧双栈。

### 非目标

- 不迁移/重写财报抓取、PDF/OCR、市场数据、资讯采集、向量索引、数据库或前端 UI 本身。
- 不将整个 FastAPI 服务迁到 LangGraph Platform/Agent Server；不引入多用户账户、云端托管或新的服务部署模型。
- 不把本机 Pi 代码改进闭环迁入网页 Agent 图。
- 不默认引入 LangSmith 或强制部署 Langfuse。
- 不以重写框架为由放松 Scope、来源授权、调用预算、人工批准或金融证据规则。
- 不把迁移视为回答质量改善的充分条件，也不保证模型/provider 能力改变。

## 3. 技术选型与依据

### 主编排框架：LangGraph

LangGraph 是 MIT 许可的有状态 Agent/workflow 编排库，提供节点/边、持久化 checkpointer、interrupt/resume 和 stream API。它与本项目长任务、按条件选择受限来源、分阶段研究、可暂停恢复的运行模型匹配，且可作为 standalone 图 runtime 使用，不要求将现有所有功能改写成 LangChain Agent。

- 官方项目与许可说明：<https://github.com/langchain-ai/langgraph>
- Persistence/checkpointer：<https://docs.langchain.com/oss/python/langgraph/persistence>
- Interrupt 与恢复：<https://docs.langchain.com/oss/python/langgraph/interrupts>
- Streaming：<https://docs.langchain.com/oss/python/langgraph/streaming>

实施前须在独立环境锁定兼容版本，并针对 Python 3.12、当前 SSE/异步服务、SQLite 运行方式做 smoke test。不得使用内存 checkpointer 作为持久化生产实现。

### 模型与工具适配

LangGraph 负责流程，不负责选定模型。新 Agent 路径使用可替换的 LangChain-compatible chat model adapter 接入当前 OpenAI-compatible `AI_BASE_URL` / `AI_API_KEY` / `AI_MODEL` 配置；优先验证 `langchain-openai` 的 Chat Completions 路径与当前 provider 的工具调用、JSON/结构化输出、流式 token、reasoning 字段和错误语义是否兼容。

- 新 LangGraph Agent 路径不得继续调用 `RagQA` 自己的 tool loop，否则会形成“图外仍有一套 Agent runtime”。
- 现有 `AIClient` 可以保留给非 Agent 的单次 PDF 分析、资讯综述等调用方；是否抽出统一传输层在实施设计中决定，但所有网页智能问答/研究图节点须经过新 adapter。
- 若 `langchain-openai` 对当前 endpoint 的必需行为不兼容，可实现一个边界清晰、受契约测试保护的模型适配器；不得因此把工具循环重新搬回业务代码。
- 不依赖 OpenAI Responses-only 特性；当前部署仍可使用 Chat Completions-compatible provider。

### 持久化与可观测性

- 使用持久化 checkpointer；第一阶段优先评估本机 SQLite saver，以匹配单机 FastAPI/SQLite 部署。验证其并发、锁、连接生命周期、备份、清理和重启恢复后再确定依赖与文件位置。
- `ChatStore` 继续承载用户可见会话、AnswerRun、研究产物及历史兼容；图 checkpoint 用于新 run 的执行状态。两者通过 `session_id` / `run_id` 关联，不把 checkpoint 原始 state 当成新的会话 UI 格式。
- 可选用 OpenTelemetry SDK 接入自托管 Langfuse 或其他兼容 backend。Trace 默认脱敏，不发送 API key、原始完整 PDF、非必要个人记忆、整个会话内容或完整 provider 响应；平台集成不成为 Agent runtime 的硬依赖。

## 4. 目标运行架构

```text
现有 FastAPI 端点 / 前端
        │ 保持请求、响应、会话 ID、SSE 事件协议
        ▼
Chat API Adapter（鉴权/会话检查/运行准入/事件投影）
        │ run_id ↔ LangGraph thread/checkpoint 配置
        ▼
统一 LangGraph 主图
  intake/context → 冻结 Scope/时间/ToolPolicy → 意图路由
        ├─ clarification / awaiting input
        ├─ direct knowledge
        ├─ local RAG / financial analysis
        ├─ market quote / trend / recap
        ├─ general web
        └─ bounded research subgraph
              ↓
       受控计划与来源节点 → 规范化证据 → 结构化综合 → 事实/主张核验
              ├─ authorized supplement interrupt → 用户确认 → 恢复
              ├─ partial / blocked / stopped / failed
              └─ final AnswerRun
        │
        ├── 持久化 LangGraph checkpointer（运行态）
        ├── 现有 ChatStore（会话及业务结果）
        └── 现有受控 RAG / PDF / 行情 / Web / MCP adapters
```

### 图的职责

- 对每个 request 建立一份不可变执行身份，并把可信的 server-derived `Scope`、时区/时间窗口、`IntentDecision`、`ToolPolicy` 和来源预算写入经白名单过滤的 typed graph state。
- 先运行现有确定性范围/意图解析与澄清逻辑；图节点负责组织它们的顺序和条件分支。模型不得通过 state update 改写冻结的授权字段。
- 单轮普通 Agent 只走被允许的路径；研究子图可有界 fan-out/fan-in，但每个来源仍由同一 source runtime 授权、预算、去重、计数、归一与审计。
- 统一要求最终答案以现有结构化 AnswerRun/研究产物形态输出，经现有证据和主张核验后才允许发布终态。
- 检查点中只保留恢复必要字段和合规的有界 payload；大体积/敏感材料以已有业务存储的受控 ID 引用，不把完整 PDF、API key 或任意 provider 原始响应塞进 checkpoint。

### 运行准入和 API Adapter 保留职责

LangGraph 不取代 Web 服务的并发准入及 HTTP 生命周期。API Adapter 继续负责 session 所有权校验、worker 容量、SSE 连接、断线处理、`run_id` 映射、用户取消端点和安全错误映射。LangGraph 拥有图内节点/状态转移、interrupt 与 checkpoint；两者使用一个明确的 RunControl/RunContext 合约，避免再建立并行的状态真相。

## 5. 图状态、持久化及副作用安全

### 状态契约

图状态应采用 typed、版本化、JSON 可持久化 schema，并在入口过滤未知字段。建议按责任拆分：

- **不可变请求上下文：** session_id、run_id、问题/安全的对话上下文引用、冻结 Scope、权威意图/窗口、ToolPolicy、预算上限、schema_version。
- **执行状态：** 当前阶段、受限 plan、已完成 node/tool IDs、attempt ledger、剩余预算、等待中的 interrupt、取消/deadline 状态。
- **证据与答案：** EvidenceArtifact/Fact/Conflict 的可序列化记录或业务存储 ID、ResearchRun 兼容投影、核验结果、最终 AnswerRun。
- **传输状态不入图：** FastAPI Request/Response、SSE writer、thread lock、future 等非可序列化对象必须由 adapter 管理，并以安全的依赖注入传给节点，不写入 checkpoint。

迁移过程中需制定 checkpoint 数据分类、字段上限与保留/清理策略；读取既有聊天历史时不要求加载 checkpoint。检查点 schema 升级要显式版本化；未知/坏版本失败关闭并回到可解释的错误/恢复路径，不静默拿空 state 重跑真实来源。

### 重放与副作用

LangGraph 节点可能在 interrupt/resume、进程崩溃或恢复过程中重新执行。所有有外部副作用或有成本的步骤必须遵守：

1. 在执行前构造服务端 run/node/call ID，校验当前用户授权、原始冻结 scope、剩余时间与物理来源预算。
2. 对下载、MCP、WebSearch、行情 provider 和收费模型调用记录调用意图/结果状态；按稳定幂等键重试时复用已成功结果，不重复发出已成功副作用。
3. 对“请求可能已发出但结果未知”的恢复，不盲目重发；记录 `interrupted_unknown_outcome` 并做明确核实/失败降级。
4. 预算按实际物理 provider 请求扣减，恢复不能重置/补发额度；低层 provider 隐式重试必须明确计数或关闭。
5. 人工授权必须绑定用户、session、目标报告集合、原始问题/Scope 和有效期；恢复时重新验证授权，checkpoint 中的 `approved=true` 本身不构成权限证明。
6. 外部来源返回的文本和工具结果作为不可信数据，不能被拼成系统指令，也不能获得工具权限。

## 6. 业务规则和模型行为边界

以下既有能力迁入图节点/工具，但不因框架迁移而重写或放松：

- `Scope` 冻结、报告 ID/公司范围、时间窗口、澄清等待与多轮继承规则。
- `ToolPolicy`、工具白名单、全局/分类型调用预算、source runtime 的授权与去重。
- RAG 查询与证据身份、PDF 页面链接验证、来源归一、因果证据要求。
- Fact/FactConflict、期间/单位/主体验证，市场 claim 的数值/lineage 校验及最终核验状态。
- `completed`、`partial`、`blocked/awaiting_input`、`stopped`、`failed` 等终态语义及诚实失败文案。
- 研究产物、补证预算、完成步骤不重复运行、工作台及历史导出契约。

图路由和模型输出只提供候选。安全节点必须重新从可信服务端状态建立权限与预算，节点不能接受由模型提供的有效范围/工具授权。

## 7. 外部 API、SSE 与兼容策略

以下用户侧端点保持路径和既有 JSON 形态；实现内部逐步转为图运行：

- `POST /api/chat/stream`
- `POST /api/chat/runs/{run_id}/cancel`
- `GET /api/chat/research/{run_id}` 与 `POST /api/chat/research/{run_id}/resume`
- 补充授权、sessions、research workspace、export、quality 等相关端点

API adapter 将 LangGraph messages/custom/update/interrupt/checkpoint events 白名单投影为当前 SSE 事件类型。不得把原始图状态、provider debug、checkpoint 内容、内部错误详情发给前端。断开只 detach SSE consumer，不自动取消已准入 worker；用户取消需触发协作式停止并阻止新外部调用。重连/刷新按用户 session 发现已有运行，仅返回已有事件/持久化答案，不重新执行整条图。

兼容要求：

- 不更换现有 `session_id`、`run_id` 或前端已依赖的事件语义。
- `chat_sessions.json` 及历史 AnswerRun/ResearchRun schema 可读取；新字段有默认值/版本迁移，旧历史没有 checkpoint 也不影响查看。
- 旧的 incomplete run 不自动转换为 graph checkpoint；安全恢复策略由兼容 handler 明确区分。
- 阶段切换期间，可在服务端用配置选择旧/新执行器用于受控回归；切换完成后删除长期双运行入口，避免用户一次请求双重付费/双次取数。

## 8. 分阶段迁移范围与独立验收

总体迁移拆成可单独审查、测试和交付的阶段；每个阶段须在设计文档获批后各有独立实施计划和设计台账条目。

### 阶段 A：基线、运行契约和 LangGraph 底座

**范围：** 固定现有 Agent 路由/事件/终态/安全契约；增加旧链路回放 harness；选择并锁定 LangGraph、model adapter、SQLite checkpointer 版本；定义 graph state schema、run identity、checkpointer 生命周期和 API event projection。暂不切换所有用户流量。

**验收：** Python 3.12 环境安装可复现；新 adapter 调当前 provider 的纯模型/工具调用及流式 smoke 通过；checkpoint 跨进程重启读回；状态序列化、字段过滤、敏感信息扫描、SSE adapter 和故障恢复单测通过；旧路径行为基线可重放。不能把内存 checkpointer 当作通过。

### 阶段 B：普通 Agent 与 RAG/通用工具流迁移

**范围：** intake、上下文、澄清/路由、direct answer、RAG、Web/MCP/受控工具循环迁到主图；一次问答不得在 graph 外再运行 `RagQA` 的工具 loop；现有回答/证据结构继续由 adapter 投影。

**验收：** 普通/财报/常识/网页问答路径覆盖；工具白名单与权限门禁 fail-closed；RAG 引用与旧历史可读；SSE token 和业务事件无泄漏；API contract、模拟模型离线回放与浏览器交互通过；旧、新在冻结用例上请求数及外部调用均受限。

### 阶段 C：行情与金融领域约束接入

**范围：** 行情报价、走势、大盘复盘、多轮行情补槽/上下文与市场来源降级迁入图；来源权限/预算、Market Facts、因果归因和数值核验保持服务端权威。

**验收：** 行情意图不能被图路由改成无权限的泛搜索/财报；主体、时间、单位和 quote/trend/recap 主张验证保持；断源/部分覆盖诚实降级；复用来源预算、不因图重放多发真实调用；固定行情合成评测与受限 live/隔离验证证据齐备。真实 provider 不可用时标记限制，不把 fake fixture 结果作为真实质量证据。

### 阶段 D：研究、人工中断和恢复迁移

**范围：** 研究 plan/step DAG、bounded evidence loop、证据综合、引用核验、补充报告授权 interrupt/resume、研究查询、停止及断线恢复迁到图；ResearchRun/AnswerRun 维持历史和工作台兼容投影。

**验收：** 步骤依赖、预算、已完成步骤不重跑；跨进程恢复安全；用户授权绑定且过期/错用户/越界拒绝；取消后不产生后续外部调用；未知调用结果不盲目重试；工作台、历史、导出可打开旧/新记录；server restart/SSE disconnect/resume/cancel integration regression 通过。

### 阶段 E：默认切换、清理与迁移关闭

**范围：** 所有用户侧 Agent 入口默认进入 LangGraph；清理被替代的自建模型工具循环和计划/研究调度；保留非 Agent AIClient 使用点与兼容历史读取；完成依赖锁定、安全审查、运行文档及可选可观测接入决策。

**验收：** 静态核对确认无用户侧路径绕过图执行；完整指定范围聚焦测试/API/SSE/浏览器通过；所有失败/断线/重启/历史兼容契约满足；关旧路径后没有双重运行和副作用；状态/日志有可定位的 run/node ID 且默认脱敏；合入 main 并验证本地服务使用新代码后才标记阶段完成。

## 9. 测试与迁移质量判据

测试须分层，不用通过的 mock 工具测试替代真实图编排验证：

1. **节点/模型 adapter 单测：** schema、结构化响应、tool calls、失败/超时、模型兼容和事件规范化。
2. **图状态单测：** 每条边、条件路由、Scope/ToolPolicy 不变、budget、interrupt、resume、dedupe、终态。
3. **真实 ASGI/API/SSE 测试：** 用确定性 stub provider 驱动真实 LangGraph 与 FastAPI endpoint，验证 SSE 顺序、取消、断线后原 run 续跑、session 隔离、历史持久化。
4. **重启持久化测试：** 运行暂停/完成部分节点，重建应用和 checkpointer 后从同一 run_id 恢复；确认已成功来源不重复调用。
5. **旧新 contract replay：** 使用固定、不含私人财报/会话的 benchmark 对照意图、Scope、来源选择、调用次数、证据 IDs、终态和 SSE contract。
6. **浏览器测试：** 保留前端可见路径、澄清/授权、研究事件、错误提示、刷新恢复功能；只使用专用假来源/假 AI fixture。
7. **有限真实 endpoint smoke：** 单独授权、限定请求额度、合成或公开问题；隔离非生产配置，不自动重放私聊或读取真实个人记忆。记实测 usage/成本，未执行就明示。

**迁移门禁：** 所有硬安全契约零回归；SSE/API 兼容；旧历史可读；provider/tool 的重复调用和额度无超限；性能、调用数量、failure rate 与基线相比无不可接受回归。生成内容“质量更好”不作为框架迁移门禁，必须后续按实际反馈另行评估。

## 10. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 图的通用状态字段被模型/节点意外扩权 | 将权限字段作为服务端不可变上下文；执行工具前重新授权；图节点只提交候选。 |
| Interrupt/resume 重放导致重复收费/副作用 | 稳定 idempotency keys、物理请求账本、未知结果保守策略；按故障注入覆盖。 |
| Checkpoint 持久化包含敏感数据或不断增大 | allowlist schema、payload size limit、敏感字段扫描、保留/清理策略；不存完整原文。 |
| LangChain-compatible adapter 与 DeepSeek/OpenAI-compatible endpoint 差异 | 阶段 A 用现有 endpoint 做受限 smoke；验证工具调用、JSON、streaming、错误和 usage；失败则加适配层/暂停选型。 |
| LangGraph checkpoint 与 ChatStore 两套持久层不一致 | 明确图执行态与业务历史的职责和事务顺序；run_id 关联；重放修复/孤儿检查；ChatStore 仍是 UI history source。 |
| 图重建造成历史格式不兼容 | 仅新 run 使用图 checkpoint；历史 records 以既有序列化契约读取，不做破坏性批量迁移。 |
| 迁移增加延迟、token 或第三方依赖面 | 固定依赖范围；记录旧新运行延迟与物理调用数；避免多 Agent handoffs；只引入一套 orchestrator。 |
| 迁移完成但答案体感仍差 | 将成功标准限定为架构迁移/契约对等；保留追踪与反馈入口，之后按用户真实反馈针对效果迭代。 |
| 可观测平台泄露问题、记忆或金融材料 | Langfuse/OTel 仅可选、自托管优先、脱敏与字段白名单；trace 不默认携带原始 prompt/文档。 |

## 11. 数据与部署迁移

- 初期继续使用当前单机 FastAPI 和 `data/` 目录；不引入 Redis、Postgres 或 LangGraph server 作为强制设施。
- 为 LangGraph checkpoint 单独选文件/表和维护生命周期，不能和投资资讯 SQLite 或用户会话 JSON 混为同一数据结构。
- 原始会话、研究记录和 workspace 继续按旧 schema 读取。新图状态/检查点不需回填旧历史。
- 发布前执行数据备份；回滚切回旧代码不删除或改写新 checkpoint；回滚后的旧程序不应尝试错误地读取未知 graph state。
- 如 SQLite checkpoint 并发/保留验证不合格，先评估更适合本机的持久化后端并明确备份/恢复方案；不静默改为内存存储。

## 12. 设计决定、待确认事项与依据边界

**本版决定：**

- 主 Agent orchestration: LangGraph only。
- OpenAI-compatible chat endpoint is kept initially; framework/provider adapters are tested in Stage A.
- Existing domain services and financial safety checks remain authoritative outside model output.
- SQLite persistent checkpointer is the first candidate, contingent on Stage A compatibility and concurrency tests.
- Langfuse is optional and separate; initial migration must not require a hosted observability platform.
- No full Pi agent migration and no non-Agent app/business service rewrite.

**实施前验证项：**

- Exact pinned versions of `langgraph`, checkpointer package and `langchain-openai` against Python 3.12 and current dependency tree.
- Whether current OpenAI-compatible endpoint preserves the required tool calling, JSON-schema, streaming/reasoning, and token usage behavior through the model adapter.
- SQLite saver concurrency, multi-thread lifecycle, restart, checkpoint cleanup and app shutdown semantics under actual FastAPI worker topology.
- Mapping current `run_id` cancellation/deadline guarantees to graph task interruption without affecting worker admission and disconnected-client behavior.

没有检查任何真实用户会话回答来评判当前模型效果；仓库代码与测试只能证明当前实现结构和编码契约，不能证明用户感知回答质量。各 provider 的 live behavior 需在独立、受限的阶段验证。
