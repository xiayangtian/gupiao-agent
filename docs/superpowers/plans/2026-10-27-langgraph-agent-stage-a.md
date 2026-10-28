# LangGraph Agent 迁移阶段 A：基线与持久运行底座

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立可回放的现有 Agent 契约、经过当前 provider 验证的模型适配层、受限 graph state、持久 SQLite checkpointer 及旧 SSE 事件投影；阶段 A 不切换用户默认 Agent 路径。

**Architecture:** 新增 `webapp/agent_graph/` 作为单一图运行入口。LangGraph 负责 graph state/step/stream/checkpoint；FastAPI worker 和 `ChatStore` 仍负责外部运行准入及业务记录。先以确定性测试节点验证底座，不把部分示范图暴露为生产问答。

**Tech Stack:** Python 3.12、LangGraph、langchain-openai（仅模型适配）、langgraph-checkpoint-sqlite、Pydantic、pytest、现有 FastAPI/SSE。

**Spec:** `docs/superpowers/specs/2026-10-27-chat-agent-langgraph-migration-design.md` §3–5、§7、§9、阶段 A。

## Global Constraints

- LangGraph 是唯一 Agent orchestration runtime；阶段 A 继续由现有执行器处理用户问答。
- LangGraph `thread_id` 由服务端映射至 `run_id`，不得由模型或用户输入控制。
- graph state 必须为版本化 JSON 兼容字段白名单，不得持久化 Request、Response、Future、锁、API key 或原始完整 PDF。
- SQLite checkpointer 仅在本项目单机本地服务范围评估；阶段 A 必须验证并发、重启、关闭和清理行为，禁止以 InMemorySaver 作为持久化实现。
- `ChatStore` 仍是用户会话/AnswerRun/ResearchRun 的业务历史来源；不得用 checkpoint 替换历史 schema。
- 本阶段不调用真实金融数据源、不发真实 LLM 请求、不改变线上默认路由。
- 每个行为遵循 TDD：先写会失败的断言，运行确认失败，再加最小实现，重跑聚焦测试。

---

## 文件结构

- Create `webapp/agent_graph/__init__.py`：公开构建/运行入口。
- Create `webapp/agent_graph/state.py`：TypedDict graph state、字段白名单和版本化序列化校验。
- Create `webapp/agent_graph/model_provider.py`：基于当前配置创建 `ChatOpenAI` adapter，不读回显密钥。
- Create `webapp/agent_graph/checkpoint_store.py`：SQLite connection/checkpointer 创建、setup、线程安全访问和关闭。
- Create `webapp/agent_graph/events.py`：内部 graph chunk 到现有 SSE contract 的白名单投影。
- Create `webapp/agent_graph/runtime.py`：编译/运行确定性 graph、stream 与 resume 的薄 runtime。
- Create `tests/unit/test_agent_graph_state.py`、`test_agent_graph_model_provider.py`、`test_agent_graph_checkpoint.py`、`test_agent_graph_events.py`、`test_agent_graph_runtime.py`。
- Create `tests/fixtures/chat_agent_contract_cases.json`：脱敏、固定输入和既有终态/权限/事件期望。
- Modify `requirements.txt`：初始精确锁定 `langgraph==1.2.18`、`langgraph-checkpoint-sqlite==3.1.2`、`langchain-openai==1.0.3`、`openai==1.109.1`。组合采用 LangGraph 1.x 与仍兼容 OpenAI SDK 1.x 的 provider adapter；不依赖 `langchain` 顶层 package。
- Modify `webapp/server.py`：仅在 app lifespan 建立/关闭 graph infra，不接管 `/api/chat/stream` 默认执行。
- Modify `tests/unit/test_server_api.py`：验证 lifespan 正确创建/关闭 runtime，原 endpoints 行为不变。

## Task 1：锁定 Agent 契约与现有路径回放基线

**Files:**
- Create: `tests/fixtures/chat_agent_contract_cases.json`
- Create: `tests/unit/test_chat_agent_contract_baseline.py`
- Test: `tests/unit/test_chat_runtime_eval_cases.py`
- Test: `tests/unit/test_chat_refresh_recovery.py`
- Test: `tests/unit/test_chat_runs.py`
- Test: `tests/unit/test_chat_policy.py`

**Interfaces:** fixture schema 使用 `version: 1`、`cases[]`；每例含 `case_id`、脱敏 `question`、冻结 `scope`、`intent`、`allowed_tools`、预期 `terminal_status`、预期 `required_events` 和禁止的 `forbidden_events`。fixture 不得包含任何真实会话 ID、私人文本、财报全文或 API secret。

- [ ] **Step 1: 写基线契约测试**，覆盖：通用 RAG success、行情来源不可用为 partial、scope clarification 为 awaiting input、run 显式 cancel 为 stopped、断开 SSE 后 run 继续且答案仅持久化一次。
- [ ] **Step 2: 运行红测**：`python3 -m pytest tests/unit/test_chat_agent_contract_baseline.py -q`；期望失败于 fixture loader/契约校验尚不存在。
- [ ] **Step 3: 实现 fixture loader 和断言器**；校验固定字段、禁止未知 fixture keys、禁止敏感 ID pattern；只验证现有事件/终态，不新增生产逻辑。
- [ ] **Step 4: 验证基线**：运行 `python3 -m pytest tests/unit/test_chat_agent_contract_baseline.py tests/unit/test_chat_runtime_eval_cases.py tests/unit/test_chat_refresh_recovery.py tests/unit/test_chat_runs.py tests/unit/test_chat_policy.py -q`；保存测试数和实际观测的旧链路 contract，不用模型文本主观打分。
- [ ] **Step 5: 检查 fixture 和改动**：`git diff --check`，扫描 fixture 的密钥/真实 ID/文档正文；确认无外网请求。
- [ ] **Step 6: 提交**：`test: capture chat agent migration contracts`。

## Task 2：建立模型 adapter 与依赖兼容门禁

**Files:**
- Modify: `requirements.txt`
- Create: `webapp/agent_graph/model_provider.py`
- Create: `tests/unit/test_agent_graph_model_provider.py`
- Test: `tests/unit/test_ai_client.py`

**Interfaces:** `create_chat_model(config: AgentModelConfig | None = None) -> BaseChatModel`；`AgentModelConfig` 只包含 `base_url`、`api_key`、`model`、timeout；异常必须剥离授权头/API key。默认配置复用现有 AI config loader，不添加第二份 dotenv/config 解析。

- [ ] **Step 1: 先写 adapter contract tests**：验证 base URL/key/model/timeout 只读自已有 config；敏感 key 不会出现在 repr/error/log；绑定 Pydantic tool schema 后模型对象能建立结构化 tool definition；异步 token stream 把 text chunk 映射为正文增量。
- [ ] **Step 2: 确认红测**：`python3 -m pytest tests/unit/test_agent_graph_model_provider.py -q`；期望模块/函数缺失。
- [ ] **Step 3: 在安装前记录测试环境 Python 与现有 Pydantic/httpx/OpenAI SDK 版本**；精确 pin LangGraph、SQLite saver、`langchain-openai`、OpenAI SDK，先使用 `PIP_INDEX_URL=https://pypi.org/simple python3 -m pip install --dry-run` 验证依赖解算，再在隔离验证环境安装并运行 `pip check`。当前机器配置的 Tsinghua mirror 对 Simple API 返回 HTTP 403，不能安装这些包；只为本次包安装显式指定官方 PyPI，不改全局 pip 配置。保持 `openai` SDK 1.x，防止 provider adapter 升级改变既有 AIClient 主 SDK。不要新增无调用方的 `langchain` 顶层依赖。
- [ ] **Step 4: 实现最小 provider factory**，模型 adapter 仅用于新 Agent graph；`AIClient` 仍保留给现有一次性分析和摘要路径。
- [ ] **Step 5: 运行聚焦测试**：`python3 -m pytest tests/unit/test_agent_graph_model_provider.py tests/unit/test_ai_client.py -q`；所有 provider 测试用 fake transport，不配置或调用真实 provider。
- [ ] **Step 6: 检查依赖树**：保存 `python3 -m pip check` 输出；执行 `git diff --check` 和 adapter 输出敏感信息测试。
- [ ] **Step 7: 提交**：`feat: add LangGraph model adapter`。

## Task 3：定义版本化、安全的 graph state

**Files:**
- Create: `webapp/agent_graph/state.py`
- Create: `tests/unit/test_agent_graph_state.py`
- Reuse: `webapp/chat_models.py` 的 `Scope`、`IntentDecision`、`ToolPolicy` 序列化 API。

**Interfaces:** `AgentGraphState` 采用 `TypedDict`，字段：`state_version:int`、`session_id:str`、`run_id:str`、`question:str`、`scope:dict`、`intent_decision:dict|None`、`tool_policy:dict|None`、`budget:dict`、`stage:str`、`events:list[dict]`、`answer_run:dict|None`。`validate_graph_input(raw: Mapping[str, Any]) -> AgentGraphState` 只接受入口字段白名单；`checkpoint_projection(state) -> dict[str, Any]` 再次过滤内部字段并拒绝 secret/data-url/full-document payload。

- [ ] **Step 1: 写红测**：拒绝缺 run_id/session_id、未知 state_version、错误 scope/policy shape、负预算、未知字段、auth/header 字段、含完整 PDF 的 evidence payload；确认合法最小状态保留全部冻结权限。
- [ ] **Step 2: 验红**：`python3 -m pytest tests/unit/test_agent_graph_state.py -q`；预期 `AgentGraphState` 校验接口缺失。
- [ ] **Step 3: 实现 schema 与序列化白名单**；复用现有领域 model `to_dict()/from_dict()`，不重新定义权限语义。
- [ ] **Step 4: 运行 `python3 -m pytest tests/unit/test_agent_graph_state.py tests/unit/test_chat_models.py tests/unit/test_chat_policy.py tests/unit/test_chat_scope.py -q`**。
- [ ] **Step 5: 执行安全字段扫描和 `git diff --check`**；确认测试只保留合成数据。
- [ ] **Step 6: 提交**：`feat: add bounded LangGraph state contract`。

## Task 4：实现本机 SQLite 持久 checkpointer 生命周期

**Files:**
- Create: `webapp/agent_graph/checkpoint_store.py`
- Create: `tests/unit/test_agent_graph_checkpoint.py`
- Modify: `webapp/server.py` app lifespan wiring
- Modify: `tests/unit/test_server_api.py`

**Interfaces:** `GraphCheckpointStore(db_path: str)` 为上下文管理器，提供 `setup()`, `checkpointer` 和 `close()`；connection 使用单独 `data/chat_agent_checkpoints.sqlite3`，SQLite saver 仅保存经过 `checkpoint_projection` 的 graph state。数据库 path 可通过 `CHAT_AGENT_CHECKPOINT_DB_PATH` 覆盖；空值使用默认 path。server lifespan 同进程只创建一个 store，shutdown 统一 close。

- [ ] **Step 1: 写红测**：通过 graph 同一 `thread_id` 执行两步，重建 saver/store 后 `get_state()` 读回完整状态；两个线程不同 run_id 完全隔离；setup 重复安全；shutdown 关闭连接；非法 path/损坏文件返回明确失败，不降级到内存 saver。
- [ ] **Step 2: 验红**：`python3 -m pytest tests/unit/test_agent_graph_checkpoint.py tests/unit/test_server_api.py -k graph_checkpoint -q`；期望 store/ lifespan 集成尚不存在。
- [ ] **Step 3: 选 SQLite saver 实际同步/异步接口**：本应用为本机单机服务；SQLite saver 被 LangGraph 文档定位为本地 workflow，故必须以 FastAPI 当前 worker 并发和线程模型实测，不宣称适用于公网多实例生产。若 checkpointer 不能通过 4 个 worker 并发/重启测试，停止阶段 A 并切到具备明确生命周期与维护文档的 PostgreSQL saver，另写本地部署/备份方案后再继续。
- [ ] **Step 4: 实现 store factory/lifespan**，将 DB connection 单独拥有，不复用 investment-news、chat sessions 或 RAG sqlite 连接；开启 WAL/合理 busy timeout，部署同一进程共享一个 saver 实例并保护 setup/close。
- [ ] **Step 5: 运行**：`python3 -m pytest tests/unit/test_agent_graph_checkpoint.py tests/unit/test_server_api.py -k 'graph_checkpoint or lifespan' -q`，另运行 `python3 -m pytest tests/unit/test_chat_store.py tests/unit/test_server_api.py -k 'chat_session or chat_run_refresh' -q`。
- [ ] **Step 6: 测试并发和重启**：启动两个并发 graph thread 写入至少 20 个 state transition；close store、重新打开后确认两者无交叉且最新 checkpoint 可读；记录 wall time 与 SQLite lock errors。
- [ ] **Step 7: 执行 `git diff --check` 与敏感字段扫描**；提交 `feat: add persistent LangGraph checkpoint store`。

## Task 5：构建 runtime 与现有 SSE event projection

**Files:**
- Create: `webapp/agent_graph/events.py`
- Create: `webapp/agent_graph/builder.py`
- Create: `webapp/agent_graph/runtime.py`
- Create: `tests/unit/test_agent_graph_events.py`
- Create: `tests/unit/test_agent_graph_runtime.py`
- Modify: `webapp/server.py` 仅注册 runtime，不改 chat endpoint 默认 executor。

**Interfaces:** `build_agent_graph(*, checkpointer, model, services, nodes=None) -> CompiledStateGraph`；`AgentGraphRuntime.stream(state, *, run_id, resume=None) -> Iterator[dict[str, Any]]`；`project_graph_event(event: Mapping[str, Any]) -> dict[str, Any] | None`。本阶段默认 graph 只含 deterministic `capture_input`→`finish_smoke` 节点；所有输出通过 `state_version` 和 `run_id` 校验。

- [ ] **Step 1: 写红测**：图输出 token/custom/status 事件只投影为允许的 SSE types；内部 checkpoint、state、exception、tool raw args 不出现在投影；阶段 A 忽略 graph interrupt（阶段 D 才实现 supplement resume projection）；未知内部 event 丢弃，不包含原始 payload。
- [ ] **Step 2: 验红**：`python3 -m pytest tests/unit/test_agent_graph_events.py tests/unit/test_agent_graph_runtime.py -q`；期望 builder/runtime 未定义。
- [ ] **Step 3: 实现 deterministic graph and runtime**，支持新 run、同 run checkpoint read 和 user-supplied resume value；外部 `run_id` 与内部 `thread_id` 一一对应且由 runtime 构造。
- [ ] **Step 4: 用 fake model/tool 测 streaming、持久化恢复、两个 run 隔离、未知 event redaction 与 max state size**；不接生产 LLM/金融源。
- [ ] **Step 5: 运行 `python3 -m pytest tests/unit/test_agent_graph_*.py tests/unit/test_chat_agent_contract_baseline.py -q`，`python3 -m pytest tests/unit/test_server_api.py -k lifespan -q`，`python3 -m pip check`，`git diff --check`**。
- [ ] **Step 6: 确认现有 `/api/chat/stream` default worker 和前端请求未改变**：执行 `python3 -m pytest tests/unit/test_server_api.py tests/unit/test_chat_refresh_recovery.py tests/unit/test_chat_refresh_recovery_ui.py -q`。
- [ ] **Step 7: 提交**：`feat: add bounded LangGraph runtime and event adapter`。

## Task 6：阶段 A 集成验收与计划状态

**Files:**
- Modify: `docs/FEATURE-CATALOG.md` 仅在本阶段可见能力改变时；阶段 A 不宣称用户能力已迁移。
- Modify: `docs/superpowers/DESIGN-REGISTRY.md`：记录阶段 A 的实现状态与后续阶段关系。

- [x] 执行阶段 A 新增单测与 agent contract/运行恢复/scope/policy/RAG 聚焦回归；阶段 A focused suite 133 passed。
- [x] 执行 Python compile、isolated dependency `pip check`、`git diff --check`；测试仅用 fake provider、不发起真实来源/模型请求。
- [x] runtime 由 app lifespan 创建/关闭；阶段 A 时 `/api/chat/stream` 仍用原实现，旧 endpoint/SSE contract 保持。
- [x] 记录 LangGraph 1.2.18、SQLite saver 3.1.2、langchain-openai 1.0.3/OpenAI SDK 1.109.1；4 并发线程各执行 20 次 transition，关闭重开后可读且隔离。SQLite 仅验证单机本地，不宣称多进程/托管适用。
- [x] 阶段 A focused checks 无存储并发、provider schema 或安全字段失败；未启用用户流量，阶段 B 通过后再单独切换所覆盖路由。
- [x] 阶段 A 基础设施提交 `e47471d`，与阶段 B 一并于 `10e0b7c` 快进合入本地 `main`；阶段 B 已开始并完成，不代表全 Agent 迁移。
