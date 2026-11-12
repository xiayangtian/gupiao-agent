# D3a：Schema v2 与发布权威 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans 逐项执行。用户未授权子代理，仅当前会话执行。Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付可独立测试的同库发布登记内核与显式 schema 升级，D1/D2 保持兼容；不构建或开放可查询索引。

**Architecture:** D1 元数据库追加命名隔离的不可变 D3 发布、操作及审计表。D3 成功登记在同一写事务中重检声明、hash block、locator 和 parent CAS；它只证明数据库发布条件，不证明文件已经封存。D3c 才连接封存验证与文件重检。

**Tech Stack:** Python 现有版本、标准库 sqlite3/dataclasses/json/hashlib、pytest；不新增依赖。

**Spec:** `docs/superpowers/specs/trusted-metadata-d3.md`（设计已确认，实施计划待确认）。

## Global Constraints

- D3a、D3b、D3c 独立交付；D3a 完成不得将总体 D3 标为已实现。
- 不读取真实配置、PDF、登记库或索引；所有数据库及故障注入仅临时合成数据，OS sandbox 禁网。
- 不扫描 data/reports，不初始化任何现有 RAG 路径；不修改 Web、研究路由、embedding 或旧分块。
- 不运行真实迁移，不暴露生产迁移命令或 HTTP；真实库升级及备份恢复需要独立授权。
- 普通打开不迁移；空库仍按既有 D1 建 v1。用户选择兼容策略 A：D1 v1 写构造器保留既有兼容语义（允许无关 schema 对象，但关键定义必须匹配）；D2 只读/已有库入口、显式迁移及全部 v2 入口严格校验，拒绝额外对象、异常定义和未知版本。不得放宽严格入口以容纳新增表。
- 保持 D1 表定义、触发器、结果 codec、不可变历史和失败审计语义。D3 命名空间与 D1 操作完全分开。
- 子代理不启用；测试聚焦 D1/D2/D3a，独立归档复测。远端 push 另行授权。

## 交付与文件图

| 文件 | 职责 |
| --- | --- |
| `financial_report_fetcher/trusted_index_models.py`（新） | 请求、结果、错误及规范 codec；无 IO |
| `financial_report_fetcher/trusted_index_schema.py`（新） | v2 新增 SQL、参考 schema 定义与迁移内核 |
| `financial_report_fetcher/trusted_metadata.py`（修改） | 严格识别 v1/v2，既有 D1 API 不变 |
| `financial_report_fetcher/trusted_index_authority.py`（新） | 同连接 fresh 权威守卫、事务及审计；无文件索引 IO |
| `tests/unit/trusted_index_fixtures.py`（新） | 合成确认资产、完整请求与临时迁移 fixture |
| `tests/unit/test_trusted_index_models.py`（新） | 类型、规范化与完整身份绑定 |
| `tests/unit/test_trusted_index_schema.py`（新） | 显式迁移、备份、兼容与未知 schema |
| `tests/unit/test_trusted_index_authority.py`（新） | 成功、CAS、重放、拒绝和不可变 |
| `tests/unit/test_trusted_index_recovery.py`（新） | 多进程竞争、锁超时及 SIGKILL |
| `tests/unit/test_trusted_index_isolation.py`（新） | 零业务 IO 导入、v1 零迁移、D2 兼容 |

新模块不导入 server、rag、ai_client 或启动脚本。生产目录校验不在 D3a 重新实现；内部函数的 Path 参数是应用内部受信任装配接口，不是新增客户端可选根路径。

## 1. 固定接口与记录契约

全部 dataclass 为 frozen，字段必须精确，无默认吞字段；使用标准 Python 类型，不接受 bool 当 int。

```python
@dataclass(frozen=True)
class PublishRequest:
    asset_id: str
    basename: str
    pdf_hash: str
    metadata_revision: int
    locator_version: int
    generation: str
    expected_parent_generation: str | None
    descriptor_digest: str
    source_blob_digest: str
    parser_identity: str
    chunker_identity: str
    embedding_identity: str
    embedding_dimension: int
    chunk_count: int
    actor: str
    reason: str

@dataclass(frozen=True)
class Publication:
    sequence: int
    operation_id: str
    request: PublishRequest
    occurred_at: str

@dataclass(frozen=True)
class PublishOperation:
    request: PublishRequest
    publication: Publication | None
    error_code: str | None
```

校验规则：asset/generation/parent 为 32 位小写 hex；PDF/source digest 为 `sha256:` 加 64 位小写 hex 且两者相等；descriptor digest 同格式。revision/locator_version/chunk_count 均正整数且不超过 2^31−1；embedding_dimension 为 1–65536。parser/chunker/embedding identity 为非空 UTF-8 字符串、最多 4096 字符、拒绝控制字符；是完整版本身份或规范配置摘要，不允许仅显示名；D3a 仅做 `非空前缀:非空版本或摘要` 的格式下限检查，不能证明其内容真实完整，D3b/c 须核验实际 parser、权重和配置。actor/reason/basename 沿用 D1 校验，basename 额外拒绝控制字符。generation 不得等于 parent。

规范 JSON：`schema_version=1` 包裹所有请求字段，ASCII 转义、排序键、紧凑分隔、allow_nan=False，拒绝重复 JSON key/额外字段/未知版本。操作 ID 为 `[A-Za-z0-9_-]{1,128}`；不与 D2 自动添加后缀混用。格式非法请求在事务前拒绝，零审计；合法请求的业务拒绝必须持久化操作和审计。

错误类在 models 中定义：`IndexValidationError`、`IndexSchemaError`、`IndexStorageError`；业务类 `NotConfirmed`、`RevisionMismatch`、`HashMismatch`、`LocatorMismatch`、`ParentMismatch`、`GenerationExists` 和 `OperationIdReuse` 均为独立 IndexValidationError 子类，其持久化码与类名一致。D1 同名错误用模块限定引用，不混用 codec。持久化仅固定错误码，不存原始 SQL、路径或异常消息。权威不可读抛 StorageError，不映射成“未发现操作”。

## Task 1：请求 codec 和合成夹具

**Files:** 新建 `financial_report_fetcher/trusted_index_models.py`、`tests/unit/trusted_index_fixtures.py`、`tests/unit/test_trusted_index_models.py`。测试模块通过显式 import 或 `pytest_plugins = ('tests.unit.trusted_index_fixtures',)` 加载夹具，不修改全局 conftest。

**Interfaces:** `PublishRequest`、`Publication`、`PublishOperation`；`encode_request(request)->str`、`decode_request(text)->PublishRequest`；fixture `make_confirmed(store, *, basename='one.pdf')->Declaration` 通过 D1 API 创建资产和声明，不直写 D1 表；`make_request(declaration, *, generation='1'*32, parent=None)->PublishRequest` 生成上述全部字段。pytest 夹具提供 `publish_request`（make_request 的结果；不得覆盖 pytest 内置 request）、`v1_db`（关闭的合成 v1）、`authority`（已升级临时 v2 上的 IndexAuthority）和 `revoke_asset(asset_id)`（以 fresh revision/hash 调用同一临时库 D1 revoke，唯一合成操作 ID）；夹具只由本地临时文件构成。

- [ ] **1.1 写红测**：覆盖每个字段改变均改变规范请求、roundtrip、空/控制身份、bool/负数/额外字段、重复 key。代表代码：

```python
def test_canonical_request_changes_for_each_field(publish_request):
    from dataclasses import replace
    original = encode_request(publish_request)
    assert decode_request(original) == publish_request
    assert encode_request(replace(publish_request, chunker_identity='chunker-v2')) != original
    assert encode_request(replace(publish_request, metadata_revision=2)) != original


def test_bool_revision_is_not_an_integer(publish_request):
    from dataclasses import replace
    with pytest.raises(IndexValidationError):
        replace(publish_request, metadata_revision=True)
```

- [ ] **1.2 跑红测**：`run_test tests/unit/test_trusted_index_models.py -q`；接口不存在后补最小骨架，确认非法请求断言实际失败，不用 import 错误充当全部红测。
- [ ] **1.3 实现**：复用 D1 基础字段校验，不修改 D1 数据模型；codec 显式字段集合、重复 key hook、dataclass 验证。编解码只处理内存对象。
- [ ] **1.4 绿测与提交**：models 和 D1 models 回归；`feat: define trusted index publication contracts`。

## Task 2：严格 v1/v2 schema 与显式升级

**Files:** schema、metadata、schema tests。

**Interfaces:**

```python
def validate_v2(connection: sqlite3.Connection) -> None: ...
def upgrade_v1_to_v2(db_path: Path, *, backup_path: Path, timeout: float = 5.0) -> None: ...
```

v2 新增表定义固定为以下关系；所有字段类型及约束按本节实现并在内存参考库生成精确 schema，不能仅比列名。

```sql
CREATE TABLE d3_operations (
  operation_id TEXT PRIMARY KEY,
  request_json TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected')),
  error_code TEXT,
  CHECK((outcome='success' AND error_code IS NULL)
     OR (outcome='rejected' AND error_code IS NOT NULL AND error_code IN
       ('NotConfirmed','RevisionMismatch','HashMismatch','LocatorMismatch',
        'ParentMismatch','GenerationExists')))
);
CREATE TABLE d3_publications (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE REFERENCES d3_operations(operation_id)
    DEFERRABLE INITIALLY DEFERRED,
  asset_id TEXT NOT NULL,
  pdf_hash TEXT NOT NULL,
  metadata_revision INTEGER NOT NULL CHECK(metadata_revision>=1),
  generation TEXT NOT NULL UNIQUE,
  parent_generation TEXT REFERENCES d3_publications(generation),
  descriptor_digest TEXT NOT NULL,
  source_blob_digest TEXT NOT NULL CHECK(source_blob_digest=pdf_hash),
  request_json TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  FOREIGN KEY(asset_id,metadata_revision,pdf_hash)
    REFERENCES revisions(asset_id,revision,pdf_hash)
);
CREATE INDEX d3_publications_asset_sequence ON d3_publications(asset_id,sequence);
CREATE TABLE d3_audit (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL REFERENCES d3_operations(operation_id),
  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected','operation_id_reuse')),
  error_code TEXT,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  occurred_at TEXT NOT NULL
);
```

SQLite 的 CHECK 对 NULL 结果视为通过，故拒绝分支必须显式 `error_code IS NOT NULL`；该实施期修正避免原 SQL 未约束 NULL 的缺陷。对三个新表均创建 BEFORE UPDATE/DELETE 触发器拒绝修改；不触碰 D1 locators 的既有可变语义。读取成功操作必须验证恰有一条关联 publication、两份 request 一致且结构字段全部对应；拒绝操作不得有关联 publication，破坏时 StorageError。所有 D3 属性都在 request_json 中保留；schema 中重复身份列用于 FK/索引且必须与规范请求严格核对。

- [ ] **2.1 写红测**：v1 普通读写不升级；显式升级后 D1/D2 兼容；额外表、缺 trigger、定义替换、外键损坏拒绝；v2 普通打开不调用迁移；重复升级拒绝且不覆盖 backup。

```python
def test_normal_open_never_upgrades(v1_db):
    before = v1_db.read_bytes()
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone() == (1,)
    assert v1_db.read_bytes() == before


def test_explicit_upgrade_preserves_declarations(v1_db, tmp_path):
    backup = tmp_path/'backup.sqlite3'
    upgrade_v1_to_v2(v1_db, backup_path=backup)
    with MetadataStore.open_readonly(v1_db) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone() == (2,)
    with MetadataStore.open_readonly(backup) as store:
        assert store.connection.execute('PRAGMA user_version').fetchone() == (1,)
```

- [ ] **2.2 跑红测**：schema tests 与 readonly tests；确认 v2 因未知版本而拒绝的既有保护被新测试精确触发。
- [ ] **2.3 实现版本校验**：保留 v1 SQL 和 schema_version=1 的 D1 revision；user_version=2 只是库结构版本。按用户确认的策略 A 保留 v1 写构造器的非 strict 兼容，显式维护升级、D2 只读/已有库打开及全部 v2 打开均 strict。v2 的参考定义由 v1 参考库追加新表生成。避免 metadata/schema 循环导入，schema 模块仅含追加 SQL，v1 初始化仍由原模块负责；迁移验证函数内部局部导入 MetadataStore。
- [ ] **2.4 实现安全备份及迁移**：仅既有普通文件、uid 所有、0600、非链接且单硬链接；backup 位于受保护目录且不存在，以 EXCL/no-follow 创建 0600。受信任内部目标均先验证祖先无链接和非 group/world 可写；不接受与源相同 inode/path。

维护前置要求是停止该目标的所有其他写进程（本轮仅合成库）。先用 SQLite backup API 复制一致 v1 至新 backup，按 64 页一批，progress 回调以 monotonic 强制 5 秒截止；繁忙/超时拒绝而非无界等待。关闭、fsync 文件与父目录后重开检查严格 v1、quick_check/FK；备份失败绝不迁移，不自动删掉部分备份，明确其不可用于恢复。随后源连接 `BEGIN EXCLUSIVE`，重验 v1 与备份全部业务内容摘要一致（表有序行及 schema，不比较 SQLite 文件物理布局），不一致回滚并拒绝。逐条 `execute` 添加 SQL，禁止事务内部 `executescript` 的隐式提交；添加 trigger、设置 user_version=2、严格 v2 验证，COMMIT。错误 rollback，不自动重试、不删备份。备份完成后迁移前故障只留合法 v1 与备份。
- [ ] **2.5 绿测与提交**：schema、既有全部 metadata tests；`feat: support explicit trusted metadata schema upgrade`。

**恢复约束**：本期只文档化维护恢复，不提供自动 rollback：停止所有相关进程；确认备份 v1 和源 v1/v2 状态，保留故障源及 WAL/SHM，禁止覆盖仍有新写入的库。仅在另获明确授权且能证明升级后没有任何新业务写入时，才可离线恢复备份；否则保持现状人工处理。不能把“有备份”视为可无损丢弃新增记录。

## Task 3：同库事务发布登记

**Files:** authority、authority tests。

**Interfaces:**

```python
class IndexAuthority:
    def __init__(self, store: MetadataStore): ...  # 借用连接，不接管关闭
    def record_publication(self, request: PublishRequest, *, operation_id: str) -> Publication: ...
    def read_operation(self, operation_id: str) -> PublishOperation | None: ...
    def latest_publication(self, asset_id: str) -> Publication | None: ...
    def require_current(self, asset_id: str, *, generation: str) -> Publication: ...
```

仅接受 v2；只读 store 可调用读方法，写入口拒绝 StorageError；不得在已有事务中再次 BEGIN、隐式提交或调用 D1 自带写事务 API。

`record_publication` 为内部数据库登记原语，不检查 PDF、descriptor 文件或封存状态，不是可供客户端调用的可信索引发布器。D3c 必须在受控封存校验后调用它；D3a 不暴露 CLI/API。docstring 和测试明确这个边界。

- [ ] **3.1 写红测**：成功出版、parent CAS、不存在/撤销资产、陈旧 revision/hash/locator、hash blocked、generation 全局占用；数据库拒绝后必须有固定失败操作和审计。

```python
def test_failed_parent_is_durable(authority, publish_request):
    from dataclasses import replace
    bad = replace(publish_request, expected_parent_generation='2'*32)
    with pytest.raises(ParentMismatch):
        authority.record_publication(bad, operation_id='bad_parent')
    assert authority.read_operation('bad_parent').error_code == 'ParentMismatch'
    assert authority.latest_publication(publish_request.asset_id) is None
```

- [ ] **3.2 红测**：authority tests；加入不匹配请求在无实现时必须失败的断言。
- [ ] **3.3 实现事务**：格式校验后 BEGIN IMMEDIATE；先查 d3_operations。同参已有结果返回原成功/拒绝，成功不追加审计；异参追加 operation_id_reuse 审计（actor/reason 使用本次请求），提交后抛错。新操作先 `require_confirmed`，按固定顺序映射 NotConfirmed/HashMismatch/RevisionMismatch/LocatorMismatch/ParentMismatch/GenerationExists；hash block 映射 NotConfirmed，不泄露底层异常。

在同一连接事务内核对 available locator 的 basename/asset/hash/version；以该资产最新 sequence 的 generation 比 expected parent，不允许跨资产 parent。新 generation 已存在一律拒绝，不“认领”其他操作。成功写 publications + operations + audit 一次提交；拒绝写 operations + audit 一次提交后再抛异常。SQLite 锁、IO、schema 故障 rollback 并抛 StorageError，不能伪造持久化失败审计。时间使用 UTC ISO，所有 SQL 参数绑定。
- [ ] **3.4 绿测及提交**：metadata transactions/locators + authority；`feat: record index publication under metadata authority`。

## Task 4：历史重放与当前资格分离

**Files:** authority、authority tests。

**Interfaces:** 沿用 Task 3；`latest_publication` 只返回最新历史成功记录，不能当作使用许可；`require_current` 是数据库资格门，不证明当前磁盘文件有效。

- [ ] **4.1 写红测**：精确失败重放返回原错误、operation reuse 审计、同 ID 跨 D1/D3 隔离；成功后 revoke/更正/hash block/locator 失效，历史 read_operation 仍可读，require_current 必须失败。

```python
def test_history_does_not_authorize_revoked_asset(authority, publish_request, revoke_asset):
    pub = authority.record_publication(publish_request, operation_id='published')
    revoke_asset(publish_request.asset_id)
    assert authority.read_operation('published').publication == pub
    with pytest.raises(NotConfirmed):
        authority.require_current(publish_request.asset_id, generation=pub.request.generation)
```

- [ ] **4.2 跑红测**：authority tests 的 replay/current 子集。
- [ ] **4.3 实现**：require_current 在短只读事务中读取最新发布和 fresh require_confirmed，核对 revision/hash 与保存 locator、指定 generation 必须等于当前资产最新发布；读完 COMMIT，不长期持锁。拒绝不回退前代。record_publication 重放永远不调用 require_current 来改写原结果，调用方须明确区分两者。
- [ ] **4.4 绿测提交**：`test: enforce historical publication is not current permission`。

## Task 5：迁移、提交与竞争故障验收

**Files:** recovery tests；不添加生产故障参数。

- [ ] **5.1 写真实 SIGKILL 测试**：子进程通过测试 monkeypatch 包装 SQL execute 在新增表后/user_version 后/COMMIT 前杀死；父进程 strict 打开只能看到 v1，备份保持可读；COMMIT 后输出前杀死只能看到完整 v2。publication INSERT 后 COMMIT 前杀死不得留下任何 operation/publication/audit；提交后杀死后精确重放只有一条成功事件。
- [ ] **5.2 跑红测**：故障测试先确保挂点确实执行（父进程验证 marker 和 returncode=-SIGKILL）；不能只用抛异常代替崩溃，也不能 skip 算通过。
- [ ] **5.3 竞争测试**：两个独立连接 barrier 同 parent 发布不同 generation，只能一个成功、另一个 ParentMismatch；revoke 先提交必拒绝新发布；发布先提交后 revoke，历史仍在而 current 拒绝；锁超时无假成功，无自动重试。
- [ ] **5.4 验证备份竞争**：backup 后源新增 D1 revision，迁移必须因内容摘要变化拒绝，源仍 v1，绝不自动覆盖源或旧备份。
- [ ] **5.5 绿测提交**：`test: verify index authority crash and race boundaries`。

## Task 6：隔离回归、独立归档及交付

**Files:** isolation tests；README、FEATURE-CATALOG、DESIGN-REGISTRY 在合入时同步。

- [ ] **6.1 写隔离测试**：import hook 拒绝 server/rag/ai_client；导入新模块不打开业务文件；非迁移 D1/D2 流程不访问 upgrade 函数。D2 合成 prepare/confirm/inspect/revoke 分别在 v1/v2 上验证，不迁移；读回 schema、D1 表有序行及关闭态 hash 不变。
- [ ] **6.2 跑所有 D1/D2/D3a 禁网测试**，无真实模型/文件/DB。检查新增代码没有生产路径 IO、HTTP 接口、模型下载或旧 RAG 初始化。
- [ ] **6.3 提交后独立 git archive**：新 HOME/TMPDIR 与禁网环境重复 suite；compileall 输出移到临时目录，git diff --check。任何新增失败必须修复或阻塞，不以 deselect 掩盖。
- [ ] **6.4 本地集成**：核对主工作区脏文件和未跟踪 data/reports，保存不动；聚焦验证通过后合入 main，再从合入 HEAD 归档复测。目录登记只标 D3a 已实现，D3b/c、总体 D3 和 D4 保持未完成。记录 SHA、命令、数量与边界。仅内核不需启动迁移或真实发布；服务无法安全重启则说明原因，不擅自中断真实任务。
- [ ] **6.5 清理与台账**：干净实施 worktree 删除并删本地分支；有数据则 detach 保留。远端不 push；仅适用验证通过且合入后登记完成。D3b 实施前另补计划和确认。

## 执行命令模板

在隔离实施 worktree 中配置，不扫描真实业务目录。源于本计划的 schema/path 安全测试使用 HOME 下临时根，避免 macOS `/private/tmp` 的 1777 祖先被正确拒绝。

```bash
PY=/Users/xiayangtian/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options/.venv/bin/python
D=$(mktemp -d "$HOME/.gp-d3a-test-XXXXXX")
mkdir "$D/home" "$D/tmp"
run_test() {
  sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    env -i PATH=/usr/bin:/bin HOME="$D/home" TMPDIR="$D/tmp" \
    PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 \
    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 DD_TRACE_ENABLED=false OTEL_SDK_DISABLED=true \
    "$PY" -m pytest -p no:cacheprovider --confcutdir=tests/unit "$@"
}
run_test tests/unit/test_trusted_metadata_*.py tests/unit/test_trusted_index_*.py -q
```

独立归档：提交后 `git archive HEAD | tar -x -C "$D/src"`（先 mkdir src），进入 src，重新定义 PYTHONPATH 为该目录并执行同一 run_test；不得引用原工作区未提交模块。D3a 验收数量由实际输出记录，不预写通过数量。

## 设计覆盖及后续

| 设计范围 | 本计划覆盖 | 后续独立计划 |
| --- | --- | --- |
| 同库 v2、显式迁移与 D2 兼容 | Tasks 1–2、5–6 | 无真实迁移授权 |
| fresh 权威、CAS、重放、失败审计 | Tasks 3–5 | D3c 添加封存物理校验 |
| PDF 稳定副本、页号/切片、解析资源隔离、本地 embedding | 不在 D3a | D3b 先补计划 |
| 私有根、进程 owner、封存/fsync/恢复、显式绑定读取 | 不在 D3a | D3c 依赖 D3a/b 先补计划 |
| 全消费门、研究绑定、精确引用交付 | 不在 D3 | D4 先补计划 |

本计划批准仅授权开发 D3a 内核和合成测试，不授权迁移真实元数据库，也不意味着完整 D3 可以上线。
