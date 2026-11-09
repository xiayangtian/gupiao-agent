# 可信报告元数据 D1/D2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 独立交付可审计的 SQLite 声明内核和显式单文件本机确认流程；不激活任何查询、摄取、下载或历史迁移。

**Architecture:** D1 分成模型/schema、声明事务、locator 三个独立审查单元。D2 分成安全文件读取与 TTY 两阶段确认；仅调用 D1，不导入 RAG 或 Web 应用。hash 冲突是独立 hash 级状态，不改写不可变 revision。

**Tech Stack:** Python 3.10+ 标准库（sqlite3/dataclasses/hashlib/os/argparse）和 pytest；POSIX 文件描述符能力；临时库与合成 PDF。

**Spec:** `docs/superpowers/specs/trusted-report-metadata-design.md`，完整阅读后执行。

## Global Constraints

- **状态：补全后的待审计划，不是执行授权，不登记为可直接执行。** 所有具体枚举、签名、SQL、CLI、权限/大小/根策略均为本计划提交审批的提案；须先完成独立 review 和下列决策门，再分别批准 D1、D2。
- 本次仅编辑本计划；`docs/metadata-plan.md` 是指向本文件的相对 symlink，标题乱码修复自动体现在短入口，不替换 symlink。不改源码、台账、README、配置、数据，不提交、合并、启动服务或运行真实文件确认。
- 实施验证只使用合成临时文件/库，不读真实 PDF、manifest、analysis、session、配置或索引，不联网安装，不调用 provider，不扫描目录。不导入/构造 `IngestionService`，其初始化存在季度迁移副作用。
- 文件 hash 不是内容真实性证明；用户确认是声明，不是 PDF 核验或财务审计。旧资料未确认，不自动补证；D1/D2 本身**不会**改变现有问答行为，不能声称已阻断在线旧库。
- 同 hash 身份冲突 fail closed；不同 hash 不以 report_id、文件名或目录自动关联。analysis 及父关系不在 D1/D2 内。
- 所有将来的提交命令只描述获批后的实施步骤，本次不执行。不得暂存主工作区其他改动。

## 0. 只读基线、审批门与运行环境

### 0.1 已核对的事实（未读用户数据）

- `git show main:webapp/server.py`：`BASE_DIR` 来自源码文件上两层，`REPORTS_DIR = os.path.join(BASE_DIR, "reports")`，`DATA_DIR = Path(BASE_DIR) / "data"`。不能从运行 cwd 定位生产根。
- `git show main:financial_report_fetcher/__init__.py` 仅初始化注释；新独立模块可避免导入现有 `__main__`、server、RAG。功能目录的下载与 RAG 条目说明旧 report_id/manifest 不是可信绑定。
- 当前真实 main worktree 为 `.worktrees/main-chat-clarification-options`（main `30573cd`）；只用 `ls -ld` 核对其 `reports` 和 `data`，**两者均为指回主目录的 symlink**。当前编辑目录的同名目录是实际目录；不能拿它冒充 main 部署事实。未列目录内容或打开数据。
- 前 worker `4069b479` 明确只交付缺项草案；本修订替换其未定义的 asset/locator/冲突接口，不把原草案或 import error 当实施证据。

### 0.2 必须批准的门

| 门 | 提交审批的具体方案 | 未批准时的行为 |
| --- | --- | --- |
| G1 D1 schema/API | 下文 v1、严格字段、operation 重放、独立 hash block、locator 版本模型 | 不编码/登记可执行；D1 三 task 可分别审查，但需整体契约一致 |
| G2 固定生产根 | 默认拒绝根及所有祖先 symlink；拒绝现有 main 的 symlink 部署。建议单独审查部署时受控根定位：由维护者确认实际 canonical reports/data，校验 owner/euid、非 group/world writable、所有祖先无 symlink，以固定部署常量而非用户参数绑定；**本计划不实现该例外** | D2 只支持合成非 symlink 根测试；production `main()` 报 `UnsafeRoot`，不得 `resolve()` 后放行。批准新部署策略需修改本计划并补测试，不擅自重定位/搬数据/允许用户 symlink |
| G3 本机权限与流程 | POSIX；stdin 和 stderr 同时 TTY；actor 固定 `local-uid:<geteuid()>`；source 固定 `user_declaration`；无 `--yes`；prepare/confirm 两阶段；max PDF 建议 100 MiB，64 KiB 流式块；固定 DB `data/report_metadata.sqlite3`，目录 0700/DB 0600，拒绝已有不安全权限 | 未批准不交付生产命令。真实单文件读取还需用户明确授权，不因实现已批准而获得历史读取授权 |
| G4 完成审查 | 本计划测试代码静态校验不等于功能验证；实施时各 task 的有效红、绿、审阅记录 | 不标 D1/D2 完成；不得因本文件写完开启 query |

可先仅批准 D1（G1 整体契约通过后，仅合成临时库验证，不操作真实文件或现有索引）；D2 须另行批准 G2/G3，且批准实施不等于授权实际运行或读取真实文件。G2 不通过不妨碍审查 D1，但 D2 生产可用性被阻断。固定根策略不是通过“兼容 main”降低边界的借口。同用户恶意进程、管理员、宿主文件系统篡改不在防御承诺内；本机 uid 是本地审计归属，不是多用户认证。

### 0.3 实施预检（只需 stdlib + pytest）

实施者在获批隔离 worktree 中先确认路径不存在；任何已有文件须停下审查，不覆盖。项目台账由父级按阶段更新，本子任务不改。命令统一使用选定的 `python3`，不依赖 langgraph/provider：

```bash
python3 -c 'import sys,sqlite3,pytest; assert sys.version_info >= (3,10); print(sys.version,sqlite3.sqlite_version,pytest.__version__)'
git status --short
git diff --cached --name-only
```

预检失败即停，用已有离线环境；不联网安装。pytest 命令全部带 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`、`--confcutdir=tests/unit`，隔离上级应用 conftest 及第三方插件。新测试不导入项目现有共享 fixture；若 unit 下已有 conftest 增加应用依赖，改用临时独立测试目录经 review 后执行，不为了跑这些测试安装业务依赖。

## 1. 文件图与稳定契约（所有 Task 共同输入）

| 新文件 | 唯一职责 |
| --- | --- |
| `financial_report_fetcher/trusted_metadata_models.py` | frozen 数据模型、校验、异常；无 IO |
| `financial_report_fetcher/trusted_metadata.py` | SQLite schema、唯一写事务、读取/审计；无文件 hash/CLI/RAG |
| `financial_report_fetcher/trusted_metadata_files.py` | basename、目录 fd、安全 open、同 fd 流式 hash/recheck；无 DB |
| `financial_report_fetcher/trusted_metadata_cli.py` | 固定部署路径验证、argparse、TTY prepare/confirm/revoke/rebind；无应用导入 |
| `tests/unit/test_trusted_metadata_models.py` | 严格模型 |
| `tests/unit/test_trusted_metadata_schema.py` | 临时 schema 与损坏/版本拒绝 |
| `tests/unit/test_trusted_metadata_transactions.py` | revision/幂等/hash block/并发/失败持久化 |
| `tests/unit/test_trusted_metadata_locators.py` | asset 创建/locator 版本及重绑审计 |
| `tests/unit/test_trusted_metadata_files.py` | 合成文件、FIFO、symlink、替换 |
| `tests/unit/test_trusted_metadata_cli.py` | TTY/身份/拒绝零写/两个阶段 |

### 1.1 数据类型（定义在 models 模块）

使用 `@dataclass(frozen=True)`，无隐式 str/int/date 转换；字段未知引发 `TypeError`，值不合法引发 `ValidationError`。`bool` 不作为 int，枚举必须精确匹配，不 trim 后默许空格。不创建 Pydantic/业务依赖。

```python
@dataclass(frozen=True)
class Claim:
    company_ref: str                  # 首期仅 cn-stock: + 6位数字（声明，不核验上市映射）
    report_type: str                  # annual|semi_annual|quarterly|custom
    period_start: str                 # 严格 YYYY-MM-DD，date.fromisoformat + isoformat相等
    period_end: str                   # 同上，start <= end
    period_kind: str                  # annual|semi_annual|single_quarter|year_to_date|custom
    disclosure_date: str | None = None

@dataclass(frozen=True)
class Declaration:
    asset_id: str
    revision: int
    status: str                      # confirmed|revoked；pending由尚无revision的asset表示
    pdf_hash: str                     # sha256: + 64个小写hex
    claim: Claim
    actor: str
    source: str                      # 本阶段仅 user_declaration
    reason: str
    confirmed_at: str                # 内核生成UTC，撤销沿用原确认时间
    supersedes_revision: int | None

@dataclass(frozen=True)
class Asset:
    asset_id: str                    # store生成 uuid4().hex，无report_id
    pdf_hash: str                    # 创建后不可变；换字节须新asset

@dataclass(frozen=True)
class Locator:
    basename: str
    version: int                    # 位置自己的单调版本
    asset_id: str
    pdf_hash: str
    available: bool

@dataclass(frozen=True)
class OperationResult:
    operation_id: str
    action: str                     # create_asset|confirm|revoke|rebind_locator|mark_unavailable
    asset: Asset
    declaration: Declaration | None
    locator: Locator | None

@dataclass(frozen=True)
class AuditEvent:
    event_id: int
    operation_id: str
    action: str
    outcome: str                    # success|rejected|operation_id_reuse
    error_code: str | None
    asset_id: str | None
    pdf_hash: str | None
    before_revision: int | None
    after_revision: int | None
    actor: str
    reason: str
    occurred_at: str
```

Claim 配对只允许 `(annual,annual)`、`(semi_annual,semi_annual)`、`(quarterly,single_quarter)`、`(quarterly,year_to_date)`、`(custom,custom)`；不按月份猜期间，不强制自然年度，也不实现选择语义。D1 没有“保存缺字段为 confirmed”的入口；不完整候选停在 CLI/未来来源层，asset 无 revision 即 pending。`reason` 非空、长度≤1000；operation_id 为 1–128 位 `[A-Za-z0-9_-]`；actor 只允许 `local-uid:` 后十进制非负 uid，本机 CLI 从 OS 生成，不提供 source/actor 用户选项。内核不是跨进程认证边界，能直接改库的同权限进程不受防伪承诺。

异常均继承 `MetadataError`：`ValidationError`、`SchemaError`、`StorageError`、`UnknownAsset`、`StaleRevision`、`HashMismatch`、`HashConflict`、`OperationIdReuse`、`LocatorMismatch`。文件层另有 `UnsafeRoot`、`UnsafeFile`、`FileChanged`、`FileTooLarge`（也继承 MetadataError）。存储错误不伪装成已审计业务失败。

### 1.2 MetadataStore 精确签名

所有写入返回 **OperationResult**，不混用 Declaration/None。`__enter__` 返回 self，`__exit__` 调用 close；每实例独占其连接，禁止跨线程共享实例。下面为签名合同，不是待粘贴运行的产品实现。

```python
class MetadataStore:
    def __init__(self, db_path: Path, *, timeout: float = 5.0) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> "MetadataStore": ...
    def __exit__(self, exc_type, exc, tb) -> None: ...
    def create_asset(self, *, pdf_hash: str, basename: str, expected_locator_version: int,
                     operation_id: str, actor: str, reason: str) -> OperationResult: ...
    def confirm(self, *, asset_id: str, claim: Claim, expected_revision: int,
                expected_hash: str, operation_id: str, actor: str, reason: str,
                expected_locator: tuple[str, int] | None = None) -> OperationResult: ...
    def revoke(self, *, asset_id: str, expected_revision: int, expected_hash: str,
               operation_id: str, actor: str, reason: str) -> OperationResult: ...
    def rebind_locator(self, *, asset_id: str, new_basename: str, expected_hash: str,
                       expected_revision: int, expected_locator_version: int,
                       operation_id: str, actor: str, reason: str) -> OperationResult: ...
    def mark_unavailable(self, *, basename: str, expected_locator_version: int,
                         operation_id: str, actor: str, reason: str) -> OperationResult: ...
    def get_asset(self, asset_id: str) -> Asset | None: ...
    def get(self, asset_id: str) -> Declaration | None: ...
    def list_revisions(self, asset_id: str) -> tuple[Declaration, ...]: ...
    def get_locator(self, basename: str) -> Locator | None: ...
    def list_locators(self, asset_id: str) -> tuple[Locator, ...]: ...
    def is_hash_blocked(self, pdf_hash: str) -> bool: ...
    def require_confirmed(self, asset_id: str) -> Declaration: ...
    def list_audit(self, *, operation_id: str | None = None) -> tuple[AuditEvent, ...]: ...
```

`confirm.expected_locator` 为可选的 `(basename, version)` 事务条件：None 供离线内核声明测试；D2 必须提供，事务中要求 locator available、version匹配且 asset/hash 相同，否则持久化 LocatorMismatch。不以只读预检代替这个条件。canonical request 总包含此键，None保持null，tuple转JSON数组。资产ID为32位小写hex（uuid4().hex）；外部非法ID在IO前抛 ValidationError；reason须 `reason.strip()` 非空但不改变原值。

`get` 返回不可变历史的当前最高 revision（可能 confirmed 但其 hash 已 blocked），**不是可信使用许可**。唯一内核活跃检查 `require_confirmed`：先未知抛 UnknownAsset，再检查 asset 的 hash blocked 抛 HashConflict，最后 pending/revoked 抛 ValidationError（blocked 的 pending asset 也先报 HashConflict）。D3/D4 仍须另行检查文件、授权和发布；禁止直接拿 `get.status` 激活 query。读取未知 asset 的 history/locator 为 `()`；get_locator 未知为 None。读取 IO/未知 schema 拒绝，不回退。

## Task 1（D1-A）：严格模型与 v1 schema

**Files:** Create models/store 和 `test_trusted_metadata_models.py`、`test_trusted_metadata_schema.py`（上述完整路径）。
**Consumes:** §1 模型合同。**Produces:** 模型/异常、MetadataStore 初始化/close/context manager；业务写方法在 Task 2/3 实现，不供其他入口使用。

- [ ] **1.1 写最小契约骨架以解除收集阻塞。** models 先声明合同中的类/异常和 dataclass 字段（不做校验）；store 声明构造/context/close，初始化先只 `sqlite3.connect`。这一步只是可导入骨架，不宣称业务红；不以 ModuleNotFoundError 为唯一 TDD 证据。模型骨架示例：

```python
from dataclasses import dataclass

class MetadataError(Exception):
    pass

class ValidationError(MetadataError):
    pass

@dataclass(frozen=True)
class Claim:
    company_ref: str
    report_type: str
    period_start: str
    period_end: str
    period_kind: str
    disclosure_date: str | None = None
```

其余模型字段/异常按 §1 逐一声明；此时不接应用、不引入实现外的预留 API。后续 task 所需未实现方法在进入其红阶段才加精确签名并 `raise NotImplementedError`，绿前必须消除该方法的占位。

- [ ] **1.2 将以下完整测试分别写入两文件。** schema 测试导入 models 中 SchemaError/StorageError。

```python
# tests/unit/test_trusted_metadata_models.py
from dataclasses import replace, FrozenInstanceError
import pytest
from financial_report_fetcher.trusted_metadata_models import Claim, Asset, ValidationError


def valid_claim():
    return Claim(company_ref="cn-stock:600519", report_type="annual",
                 period_start="2025-01-01", period_end="2025-12-31",
                 period_kind="annual", disclosure_date=None)


def test_valid_unknown_disclosure_and_immutable():
    c = valid_claim()
    assert c.disclosure_date is None
    with pytest.raises(FrozenInstanceError):
        c.company_ref = "cn-stock:000001"


@pytest.mark.parametrize("field,value", [
    ("company_ref", ""), ("company_ref", "600519"), ("company_ref", 600519),
    ("report_type", "Annual"), ("period_kind", "year_to_date"),
    ("period_start", "2025-02-30"), ("period_start", "20250101"),
    ("period_start", "2026-01-01"), ("period_end", None),
    ("disclosure_date", "2026-13-01"),
])
def test_invalid_claim(field, value):
    with pytest.raises(ValidationError):
        replace(valid_claim(), **{field: value})


def test_unknown_and_missing_fields():
    with pytest.raises(TypeError):
        Claim(company_ref="cn-stock:600519")
    with pytest.raises(TypeError):
        Claim(**{**valid_claim().__dict__, "report_id": "legacy"})


@pytest.mark.parametrize("h", ["", "sha1:"+"a"*40, "sha256:"+"A"*64, "sha256:"+"g"*64, None])
def test_asset_hash_strict(h):
    with pytest.raises(ValidationError):
        Asset(asset_id="a"*32, pdf_hash=h)


def test_quarterly_kinds_do_not_guess_months():
    c = Claim("cn-stock:600519", "quarterly", "2025-07-01", "2025-09-30", "single_quarter")
    cumulative = replace(c, period_start="2025-01-01", period_kind="year_to_date")
    assert c.period_kind != cumulative.period_kind
```

```python
# tests/unit/test_trusted_metadata_schema.py
import sqlite3
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import SchemaError, StorageError


def test_v1_constraints_and_no_implicit_legacy_tables(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db):
        pass
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA foreign_keys=ON")
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO locators VALUES ('x.pdf',1,'missing','sha256:'||?,1)", ("a"*64,))
        assert c.execute("SELECT count(*) FROM revisions").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM operations").fetchone()[0] == 0


def test_unknown_schema_preserved(tmp_path):
    db = tmp_path / "future.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA user_version=99")
        c.execute("CREATE TABLE keep_me(x)")
        c.execute("INSERT INTO keep_me VALUES (7)")
    before = db.read_bytes()
    with pytest.raises(SchemaError):
        MetadataStore(db)
    assert db.read_bytes() == before


def test_nonempty_unversioned_and_corrupt_rejected(tmp_path):
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE legacy(x)")
    with pytest.raises(SchemaError):
        MetadataStore(db)
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"not a database")
    with pytest.raises(StorageError):
        MetadataStore(bad)
    assert bad.read_bytes() == b"not a database"
```

- [ ] **1.3 运行有效红。** `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_models.py tests/unit/test_trusted_metadata_schema.py -q`。期望已收集，invalid_claim 的 `DID NOT RAISE`、schema version `0 != 1` 等断言失败。若 import error，先修骨架并重跑；记录收集失败与断言红两条不同证据。
- [ ] **1.4 实现模型校验，再实现 schema。** `__post_init__` 严格 type/hash/date/枚举验证；Claim 不推算任何缺失字段。store 初始化按此顺序：connect（isolation_level=None）、`PRAGMA foreign_keys=ON`/busy timeout；读取 user_version 和 sqlite_master；非空 v0/未知版本先拒绝并关闭；新空库才 `BEGIN IMMEDIATE` 建表、trigger、设置 user_version=1、COMMIT。v1 运行 `quick_check`、`foreign_key_check` 并验证必需表/列/trigger 定义与本模块 v1 定义一致，缺损抛 SchemaError；SQLite 数据库错误映射 StorageError，不删库、不自动恢复。初始化检查不得调用文件列表/RAG。关键 SQL 如下（日期业务合法性由 Python 严格验证，SQL 再保形状和关系）：

```sql
CREATE TABLE assets (
  asset_id TEXT PRIMARY KEY,
  pdf_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(asset_id,pdf_hash),
  CHECK(length(pdf_hash)=71 AND substr(pdf_hash,1,7)='sha256:'
        AND substr(pdf_hash,8) NOT GLOB '*[^0-9a-f]*')
);
CREATE TABLE revisions (
  asset_id TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK(revision>=1),
  schema_version INTEGER NOT NULL CHECK(schema_version=1),
  status TEXT NOT NULL CHECK(status IN ('confirmed','revoked')),
  pdf_hash TEXT NOT NULL,
  company_ref TEXT NOT NULL CHECK(company_ref GLOB 'cn-stock:[0-9][0-9][0-9][0-9][0-9][0-9]' AND length(company_ref)=15),
  report_type TEXT NOT NULL CHECK(report_type IN ('annual','semi_annual','quarterly','custom')),
  period_start TEXT NOT NULL CHECK(length(period_start)=10),
  period_end TEXT NOT NULL CHECK(length(period_end)=10 AND period_start<=period_end),
  period_kind TEXT NOT NULL,
  disclosure_date TEXT CHECK(disclosure_date IS NULL OR length(disclosure_date)=10),
  actor TEXT NOT NULL,
  source TEXT NOT NULL CHECK(source='user_declaration'),
  reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 1000),
  confirmed_at TEXT NOT NULL,
  supersedes_revision INTEGER,
  PRIMARY KEY(asset_id,revision),
  UNIQUE(asset_id,revision,pdf_hash),
  FOREIGN KEY(asset_id,pdf_hash) REFERENCES assets(asset_id,pdf_hash),
  FOREIGN KEY(asset_id,supersedes_revision) REFERENCES revisions(asset_id,revision),
  CHECK((revision=1 AND supersedes_revision IS NULL) OR
        (revision>1 AND supersedes_revision IS NOT NULL AND supersedes_revision=revision-1)),
  CHECK((report_type='annual' AND period_kind='annual') OR
        (report_type='semi_annual' AND period_kind='semi_annual') OR
        (report_type='quarterly' AND period_kind IN ('single_quarter','year_to_date')) OR
        (report_type='custom' AND period_kind='custom'))
);
-- 内容身份的首个已确认声明永久保留；撤销不释放该hash给另一身份。
CREATE TABLE hash_identities (
  pdf_hash TEXT PRIMARY KEY,
  identity_json TEXT NOT NULL,
  first_asset_id TEXT NOT NULL,
  first_revision INTEGER NOT NULL,
  FOREIGN KEY(first_asset_id,first_revision,pdf_hash) REFERENCES revisions(asset_id,revision,pdf_hash)
);
-- blocked只单向设为1，无本阶段解封入口。
CREATE TABLE hash_state (
  pdf_hash TEXT PRIMARY KEY REFERENCES hash_identities(pdf_hash),
  blocked INTEGER NOT NULL CHECK(blocked=1),
  first_conflict_operation_id TEXT NOT NULL UNIQUE
    REFERENCES operations(operation_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE locators (
  basename TEXT PRIMARY KEY,
  version INTEGER NOT NULL CHECK(version>=1),
  asset_id TEXT NOT NULL,
  pdf_hash TEXT NOT NULL,
  available INTEGER NOT NULL CHECK(available IN (0,1)),
  FOREIGN KEY(asset_id,pdf_hash) REFERENCES assets(asset_id,pdf_hash)
);
CREATE TABLE locator_history (
  basename TEXT NOT NULL,
  version INTEGER NOT NULL,
  asset_id TEXT NOT NULL,
  pdf_hash TEXT NOT NULL,
  available INTEGER NOT NULL CHECK(available IN (0,1)),
  operation_id TEXT NOT NULL UNIQUE
    REFERENCES operations(operation_id) DEFERRABLE INITIALLY DEFERRED,
  PRIMARY KEY(basename,version),
  FOREIGN KEY(asset_id,pdf_hash) REFERENCES assets(asset_id,pdf_hash)
);
CREATE TABLE operations (
  operation_id TEXT PRIMARY KEY,
  request_json TEXT NOT NULL,
  action TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected')),
  result_json TEXT,
  error_code TEXT,
  error_message TEXT,
  CHECK((outcome='success' AND result_json IS NOT NULL AND error_code IS NULL AND error_message IS NULL)
     OR (outcome='rejected' AND result_json IS NULL AND error_code IS NOT NULL AND error_message IS NOT NULL))
);
CREATE TABLE audit (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL REFERENCES operations(operation_id),
  action TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected','operation_id_reuse')),
  error_code TEXT,
  asset_id TEXT REFERENCES assets(asset_id),
  pdf_hash TEXT,
  before_revision INTEGER,
  after_revision INTEGER,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  FOREIGN KEY(asset_id,before_revision) REFERENCES revisions(asset_id,revision),
  FOREIGN KEY(asset_id,after_revision) REFERENCES revisions(asset_id,revision)
);
```

上述两个 deferred operation FK 确保 hash_state 和 locator_history 的状态与结果不可单独提交；SQLite 允许引用稍后创建的 operations 表。无跨 asset 的 revision FK。`assets/revisions/hash_identities/operations/audit/locator_history/hash_state` 均追加不可更新不可删除；为每张表生成两个 trigger，只有 locators 为当前投影可更新。示例及生成方式（写进 schema 初始化）：

```python
for table in ("assets", "revisions", "hash_identities", "operations", "audit",
              "locator_history", "hash_state"):
    for verb in ("UPDATE", "DELETE"):
        connection.execute(
            f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'immutable metadata'); END"
        )
```

表名来自固定字面量，不接 SQL 标识符输入。v1 不建索引发布、provider evidence、analysis、run 表；后阶段不能假装这些 API 已存在。history 的一版一行及 operation FK 由数据库保证；当前 locators 投影与 history 同事务。

- [ ] **1.5 重跑 1.3 命令为全 PASS。** 补 schema 强约束用例：直接 UPDATE revisions/DELETE audit 由 trigger 拒绝（Task 2 有实际 revision 后执行其测试）；不得把 `PRAGMA foreign_keys` 只开在测试连接。
- [ ] **1.6 独立审查后提交（未来步骤）。**

```bash
git diff --check
git add financial_report_fetcher/trusted_metadata_models.py financial_report_fetcher/trusted_metadata.py tests/unit/test_trusted_metadata_models.py tests/unit/test_trusted_metadata_schema.py
git diff --cached --name-only
git commit -m 'feat: define strict trusted metadata schema'
```

## Task 2（D1-B）：revision、幂等、hash 级冲突与持久审计

**Files:** Modify store/models；Create `tests/unit/test_trusted_metadata_transactions.py`。
**Consumes:** Task 1 schema/Claim/异常。**Produces:** create_asset/confirm/revoke/get/get_asset/list_revisions/require_confirmed/is_hash_blocked/list_audit；create_asset 包含初次 locator，后续重绑由 Task 3。无 report_id 参数。

### 确定事务顺序与失败定义

每个写方法只调用一个共同事务 runner，不能在 `with connection:` 中 raise 然后声称失败已提交。

内部 codec 固定签名（均在 store 模块，CLI 只复用编码/解码，不旁路事务）：`_canonical_request(action: str, parameters: dict[str, object]) -> str`（Claim 转 dataclasses.asdict）；`_encode_result(result: OperationResult) -> str`、`_decode_result(payload: str) -> OperationResult`（显式构造各 frozen 类型）；`_error_from_code(code: str, message: str) -> MetadataError`（仅允许上述业务异常，不反射执行字符串）。预检与 store 必须用同一 parameters 键集，包含所有签名关键字但不含 operation_id 自身；operation_id 是查表键。所有写 action 的参数都参与规范化；读取到坏 JSON/未知 error code 抛 StorageError，不放行。

1. **无 DB 预校验**：类型/日期/hash/basename/actor/operation_id 格式；无效抛 ValidationError，无 operation/audit（不把无法规范化的垃圾请求写库）。CLI 拒绝/未确认/文件不安全也不写库。
2. `BEGIN IMMEDIATE`。canonical request 为 action + 全部规范参数（包括 expected、claim、actor、reason），`json.dumps(sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)`，不含时间、随机 asset_id。存全文避免仅依赖摘要碰撞。
3. 已有 operation_id：request 全等则成功解码**原始 OperationResult**或重抛原 error_code（不重新检查当前 revision，不新增审计/冲突）；request 不同则追加 `operation_id_reuse` 审计，原 operations 行不变，COMMIT 后抛 OperationIdReuse。重复失败 operation_id 即使条件后来变好也仍失败，需新 id；只允许重试同一语义，绝不借失败 id 换 claim/asset/hash。
4. 未有 id：检查 asset/locator（包括 confirm.expected_locator）、expected revision（无 revision 为0）和 expected_hash（asset 不可变 hash）；失败存 operations(rejected)+audit，COMMIT 后抛对应 UnknownAsset/StaleRevision/HashMismatch/LocatorMismatch。UnknownAsset 审计 asset_id=NULL，避免 FK 指不存在行，安全原因记录在 error_message，不漏绝对路径。timeout/磁盘/损坏等 SQLite 异常 ROLLBACK 抛 StorageError，**不能保证失败审计**，调用方不得谎报已持久化。
5. confirm 检查 `hash_state`，再比较 `hash_identities.identity_json`。身份是 company_ref/report_type/period_start/period_end/period_kind，不含可独立更正的 disclosure_date。首次确认先插 revision 后插 identity（同事务）；同身份跨 asset 允许。若不同身份，`INSERT OR IGNORE hash_state(blocked=1, first_conflict_operation_id=当前id)`，不插本次 revision、不改任何已有 revision/identity，存 rejected HashConflict + audit，**同一事务 COMMIT 后才抛 HashConflict**。包括 revoked asset 的历史身份也不能换 asset 绕过。无本阶段解封接口。
6. confirm 成功追加最高 revision+1，source 固定 user_declaration；更正 disclosure_date 也追加，不覆盖。revoke 复制最后 claim/hash/confirmed_at，status=revoked 并追加；pending 不能 revoke，重复 revoke 用新 id 拒绝 ValidationError，hash blocked 时仍允许撤销且 block 保留。重新 confirm revoked 且身份一致可追加；身份变化仍 block。
7. 写 operations 成功结果（完整 JSON snapshot，含当时 locator/asset/declaration）、audit（真实 before/after）、COMMIT。然后返回 result。依赖新 operation 的 deferred FK 在 COMMIT 校验。统一 runner 中禁止把 commit 后的业务异常捕获成 rollback/storage error。commit 前非 SQLite 的意外异常也必须 finally/except 回滚并关闭事务，再原样抛出；不能留下持锁连接。所有预期业务失败必须转为 committed_error 分支，不在写了一半时直接 raise。

关键实现次序（非完整产品预写）：

```python
try:
    connection.execute("BEGIN IMMEDIATE")
    # 查operation；返回已存snapshot，或构造待抛异常；不在此处raise业务异常。
    # 校验expected；写revision/locator/hash_state；写operation和audit。
    connection.execute("COMMIT")
except sqlite3.Error as exc:
    if connection.in_transaction:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            connection.close()  # 不复用无法回滚的连接；不得声称回滚或审计成功
    raise StorageError("metadata transaction unavailable") from exc
except BaseException:
    if connection.in_transaction:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            connection.close()  # 回滚失败不得留下可复用的持锁连接
    raise
# committed_error由安全的error_code白名单映射，不eval类名。
if committed_error is not None:
    raise committed_error
return result
```

- [ ] **2.1 加合同签名骨架并写下列完整测试。** 未实现方法先显式 NotImplementedError；有效红至少包括在有正常 asset 的情况下 confirm/revoke 业务断言失败，不能只停在 create_asset 未实现。实现 create_asset 的最小合法写入后重跑，记录该业务红。

```python
# tests/unit/test_trusted_metadata_transactions.py
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import sqlite3
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import (
    Claim, HashConflict, HashMismatch, StaleRevision, OperationIdReuse,
    ValidationError, StorageError,
)

H = "sha256:" + "a" * 64
ACTOR = "local-uid:1000"


def claim():
    return Claim("cn-stock:600519", "annual", "2025-01-01", "2025-12-31", "annual")


def asset(s, name="one.pdf", op="create", h=H):
    return s.create_asset(pdf_hash=h, basename=name, expected_locator_version=0,
                          operation_id=op, actor=ACTOR, reason="synthetic").asset


def confirm(s, a, op="confirm", rev=0, c=None, h=H):
    return s.confirm(asset_id=a.asset_id, claim=c or claim(), expected_revision=rev,
                     expected_hash=h, operation_id=op, actor=ACTOR, reason="declared")


def test_revision_history_revoke_and_sql_immutability(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        assert s.get(a.asset_id) is None
        r1 = confirm(s, a).declaration
        r2 = confirm(s, a, op="correct", rev=1,
                     c=replace(claim(), disclosure_date="2026-03-01")).declaration
        r3 = s.revoke(asset_id=a.asset_id, expected_revision=2, expected_hash=H,
                      operation_id="revoke", actor=ACTOR, reason="withdraw").declaration
        assert [r.revision for r in s.list_revisions(a.asset_id)] == [1, 2, 3]
        assert (r1.supersedes_revision, r2.supersedes_revision, r3.status) == (None, 1, "revoked")
        assert r1.claim.disclosure_date is None
        assert r3.confirmed_at == r2.confirmed_at
        with pytest.raises(ValidationError):
            s.require_confirmed(a.asset_id)
    with sqlite3.connect(db) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE revisions SET status='revoked'")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("DELETE FROM audit")


def test_conflict_blocks_hash_across_assets_without_rewriting_history(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a, b = asset(s), asset(s, "two.pdf", "create2")
        original = confirm(s, a).declaration
        with pytest.raises(HashConflict):
            confirm(s, b, op="conflict", c=replace(claim(), company_ref="cn-stock:000001"))
    # 异常已被抛出，再重开仍必须看到阻断与失败审计。
    with MetadataStore(db) as s:
        assert s.get(a.asset_id) == original
        assert s.list_revisions(b.asset_id) == ()
        assert s.is_hash_blocked(H)
        for item in (a, b):
            with pytest.raises(HashConflict):
                # blocked优先于pending错误，避免b绕过
                s.require_confirmed(item.asset_id)
        events = s.list_audit(operation_id="conflict")
        assert len(events) == 1 and events[0].error_code == "HashConflict"
        with pytest.raises(HashConflict):
            confirm(s, b, op="conflict", c=replace(claim(), company_ref="cn-stock:000001"))
        assert len(s.list_audit(operation_id="conflict")) == 1


def test_success_and_failed_operation_replay_and_reuse(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        first = confirm(s, a)
        assert confirm(s, a) == first  # expected_revision=0已经陈旧，原结果仍重放
        with pytest.raises(StaleRevision):
            confirm(s, a, op="stale", rev=0)
        with pytest.raises(OperationIdReuse):
            confirm(s, a, op="confirm", rev=1)
        with pytest.raises(HashMismatch):
            confirm(s, a, op="bad-hash", rev=1, h="sha256:" + "b"*64)
    with MetadataStore(db) as s:
        with pytest.raises(StaleRevision):
            confirm(s, a, op="stale", rev=0)
        with pytest.raises(OperationIdReuse):
            confirm(s, a, op="stale", rev=1)
        assert len(s.list_revisions(a.asset_id)) == 1
        assert [e.outcome for e in s.list_audit(operation_id="stale")] == ["rejected", "operation_id_reuse"]
        assert s.list_audit(operation_id="bad-hash")[0].error_code == "HashMismatch"


def test_two_connections_compete_at_same_revision(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        confirm(s, a)
    ready = Barrier(2)

    def contender(n):
        # 每个线程内部建立独立SQLite连接；不共享连接，不用sleep猜时序。
        with MetadataStore(db, timeout=5.0) as s:
            ready.wait(timeout=5)
            try:
                confirm(s, a, op=f"race{n}", rev=1,
                        c=replace(claim(), disclosure_date=f"2026-03-0{n}"))
                return "success"
            except StaleRevision:
                return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(contender, (1, 2)))
    assert sorted(outcomes) == ["stale", "success"]
    with MetadataStore(db) as s:
        assert [r.revision for r in s.list_revisions(a.asset_id)] == [1, 2]
        events = [e for e in s.list_audit() if e.operation_id in ("race1", "race2")]
        assert sorted(e.outcome for e in events) == ["rejected", "success"]
        assert sum(e.error_code == "StaleRevision" for e in events) == 1


def test_different_hashes_never_auto_associate(tmp_path):
    with MetadataStore(tmp_path / "m.sqlite3") as s:
        a = asset(s)
        b = asset(s, "two.pdf", "create2", "sha256:" + "b"*64)
        confirm(s, a)
        assert a.asset_id != b.asset_id
        assert s.get(b.asset_id) is None
        assert s.list_revisions(b.asset_id) == ()


@pytest.mark.parametrize("changes", [
    {"expected_revision": True}, {"expected_revision": -1},
    {"expected_hash": "sha256:"+"A"*64}, {"actor": "provider:trusted"},
    {"reason": ""}, {"operation_id": "bad/id"},
])
def test_invalid_envelope_never_enters_audit(tmp_path, changes):
    with MetadataStore(tmp_path / "m.sqlite3") as s:
        a = asset(s)
        before = s.list_audit()
        kw = dict(asset_id=a.asset_id, claim=claim(), expected_revision=0, expected_hash=H,
                  operation_id="invalid", actor=ACTOR, reason="synthetic")
        with pytest.raises(ValidationError):
            s.confirm(**{**kw, **changes})
        assert s.list_revisions(a.asset_id) == ()
        assert s.list_audit() == before


def test_audit_storage_failure_rolls_back_revision_and_operation(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        with sqlite3.connect(db) as c:
            c.execute("CREATE TRIGGER inject_audit_failure BEFORE INSERT ON audit "
                      "WHEN NEW.operation_id='fault' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with pytest.raises(StorageError):
            confirm(s, a, op="fault")
    with MetadataStore(db) as s:
        assert s.get(a.asset_id) is None
        assert s.list_audit(operation_id="fault") == ()
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM operations WHERE operation_id='fault'").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM hash_identities").fetchone()[0] == 0


def test_begin_immediate_lock_timeout_is_storage_error_without_writes(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as setup:
        a = asset(setup)
    # 在持锁前初始化第二个独立连接，确保测试的是写事务 BEGIN 而非初始化。
    with MetadataStore(db, timeout=0.01) as writer:
        with sqlite3.connect(db, isolation_level=None) as locker:
            before = tuple(locker.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                           for table in ("operations", "audit", "revisions"))
            locker.execute("BEGIN IMMEDIATE")
            try:
                with pytest.raises(StorageError):
                    confirm(writer, a, op="locked")
            finally:
                locker.execute("ROLLBACK")
            after = tuple(locker.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                          for table in ("operations", "audit", "revisions"))
            assert after == before
        assert writer.list_audit(operation_id="locked") == ()
        assert writer.list_revisions(a.asset_id) == ()


def test_confirm_checks_locator_inside_transaction(tmp_path):
    from financial_report_fetcher.trusted_metadata_models import LocatorMismatch
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        with pytest.raises(LocatorMismatch):
            s.confirm(asset_id=a.asset_id, claim=claim(), expected_revision=0, expected_hash=H,
                      operation_id="stale-location", actor=ACTOR, reason="synthetic",
                      expected_locator=("one.pdf", 0))
        assert s.get(a.asset_id) is None
    with MetadataStore(db) as s:
        assert s.list_audit(operation_id="stale-location")[0].error_code == "LocatorMismatch"
```

- [ ] **2.2 运行红。** `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_transactions.py -q`。期望已收集、正常 asset 构造后业务失败（例如缺 audit/block/revision），保存断言输出。
- [ ] **2.3 按事务顺序逐步实现。** 先 canonical request/白名单 error codec/result codec；再 create_asset（uuid、不确认）、读取；再 confirm/revoke；再失败提交和 hash_state；最后并发。`require_confirmed` 先检查 asset 的 hash_state，再检查 revision/status。不提供解除冲突或跨 hash 的 correction。
- [ ] **2.4 重跑本 task，再累跑三个 D1 测试文件。** 同上命令增加 models/schema 文件，预期全 PASS。确认失败测试在连接关闭后重开，而非只看同一事务内对象。
- [ ] **2.5 审查提交。**

```bash
git diff --check
git add financial_report_fetcher/trusted_metadata_models.py financial_report_fetcher/trusted_metadata.py tests/unit/test_trusted_metadata_transactions.py
git diff --cached --name-only
git commit -m 'feat: persist metadata revisions conflicts and operation outcomes'
```

## Task 3（D1-C）：locator 生命周期、显式同 hash 重绑

**Files:** Modify store/models；Create `tests/unit/test_trusted_metadata_locators.py`。
**Consumes:** Task 2 runner/asset/history/audit。**Produces:** rebind_locator/mark_unavailable/get_locator/list_locators；不打开文件，hash 实测由 D2 保证。普通响应只有 basename，不绝对路径。

语义：create_asset 仅接受空位置(version0)或当前 unavailable 位置且 expected_locator_version 匹配；占用的 available 位置拒绝 LocatorMismatch。文件在原名变成新 hash 时先显式 mark_unavailable，再用新 operation_id create_asset，不能继承确认。mark_unavailable 追加位置版本、更新投影，不改 asset/revision；重复 unavailable 用新 id 拒绝 LocatorMismatch，同 id 重放。rebind_locator 将**同一 asset/hash**关联到新的/不可用 basename，检查 expected_revision/hash 与目标位置版本；原 locator 不自动删除，rename 后由显式 mark_unavailable 标记旧位置。同 hash 不代表自动知道哪个 asset，必须人工给 asset_id；只依据 report_id 自动匹配不存在。hash blocked 的 rebind 拒绝 HashConflict，mark_unavailable 仍可用。

- [ ] **3.1 加精确骨架并写完整测试。**

```python
# tests/unit/test_trusted_metadata_locators.py
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import Claim, LocatorMismatch, HashMismatch

H = "sha256:" + "a"*64
ACTOR = "local-uid:1000"


def test_explicit_rename_rebind_and_changed_bytes_new_asset(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        made = s.create_asset(pdf_hash=H, basename="old.pdf", expected_locator_version=0,
                              operation_id="create", actor=ACTOR, reason="synthetic")
        a = made.asset
        s.confirm(asset_id=a.asset_id,
                  claim=Claim("cn-stock:600519", "annual", "2025-01-01", "2025-12-31", "annual"),
                  expected_revision=0, expected_hash=H, operation_id="confirm", actor=ACTOR, reason="declare")
        args = dict(asset_id=a.asset_id, new_basename="new.pdf", expected_hash=H,
                    expected_revision=1, expected_locator_version=0,
                    operation_id="rename", actor=ACTOR, reason="explicit rename")
        r = s.rebind_locator(**args)
        assert r.locator.basename == "new.pdf" and r.locator.version == 1
        assert s.rebind_locator(**args) == r
        with pytest.raises(HashMismatch):
            s.rebind_locator(**{**args, "operation_id": "wrong", "expected_hash": "sha256:"+"b"*64})
        s.mark_unavailable(basename="old.pdf", expected_locator_version=1,
                           operation_id="missing", actor=ACTOR, reason="renamed")
        assert not s.get_locator("old.pdf").available
        new = s.create_asset(pdf_hash="sha256:"+"b"*64, basename="old.pdf", expected_locator_version=2,
                             operation_id="replacement", actor=ACTOR, reason="new bytes")
        assert new.locator.version == 3
        assert new.asset.asset_id != a.asset_id
        assert s.get(new.asset.asset_id) is None
        with pytest.raises(LocatorMismatch):
            s.create_asset(pdf_hash=H, basename="new.pdf", expected_locator_version=1,
                           operation_id="occupied", actor=ACTOR, reason="not allowed")
    with MetadataStore(db) as s:
        assert s.get_locator("new.pdf").asset_id == a.asset_id
        assert len(s.list_revisions(a.asset_id)) == 1
        assert s.list_audit(operation_id="rename")[0].action == "rebind_locator"
        assert s.list_audit(operation_id="occupied")[0].error_code == "LocatorMismatch"
```

- [ ] **3.2 红命令：** `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_locators.py -q`，期望已收集且在 rebind 业务上失败，不接受 import error。
- [ ] **3.3 实现最小投影更新代码与 SQL。** 共同 runner 中查目标版本→校验→写 locator_history→CAS 当前 locators→operations/audit→commit；history 每次变更一行，operation UNIQUE 禁重放重复写。以下 SQL 必须检查 rowcount=1，0 转已持久化的 LocatorMismatch，不悄悄 upsert 覆盖：

```sql
UPDATE locators SET version=:next_version, asset_id=:asset_id,
                    pdf_hash=:pdf_hash, available=:available
WHERE basename=:basename AND version=:expected_version;
```

新位置只有 expected_version=0 才 INSERT；先校验后写，业务失败无部分 history。mark_unavailable 的 OperationResult 包含该位置原 asset、当前 declaration（可 None）和新 locator。list_locators 只返回当前投影按 basename 排序，历史通过 audit/history SQL 审查；D2 不依赖未公开的“扫描所有 asset”接口。
- [ ] **3.4 全 D1 测试通过，执行 foreign_key_check，无旧表/索引写入。**

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_models.py tests/unit/test_trusted_metadata_schema.py tests/unit/test_trusted_metadata_transactions.py tests/unit/test_trusted_metadata_locators.py -q
git diff --check
git add financial_report_fetcher/trusted_metadata_models.py financial_report_fetcher/trusted_metadata.py tests/unit/test_trusted_metadata_locators.py
git diff --cached --name-only
git commit -m 'feat: audit explicit asset locator rebinding'
```

## Task 4（D2-A）：安全单文件 open/hash/recheck

**Files:** Create files 模块与 `tests/unit/test_trusted_metadata_files.py`；Modify models 增文件异常（如 Task 1 已有则不重定义）。
**Consumes:** basename/hash/异常合同，G2/G3 默认拒绝策略。**Produces:** 下列 API；不接 DB，不扫描，无 PDF parser/网络/RAG。

```python
@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

class OpenPDF:
    fd: int
    root_fd: int
    basename: str
    stamp: FileStamp
    max_bytes: int
    def close(self) -> None: ...
    def __enter__(self) -> "OpenPDF": ...
    def __exit__(self, exc_type, exc, tb) -> None: ...

def open_pdf(root: Path, basename: str, *, max_bytes: int = 104857600) -> OpenPDF: ...
def hash_open_pdf(pdf: OpenPDF) -> str: ...
def recheck_pdf(pdf: OpenPDF, *, expected_hash: str) -> None: ...
```

open_pdf 仅接受绝对固定/测试 root；逐组件从 `/` 用 `O_DIRECTORY|O_NOFOLLOW` 打开目录，不允许任一祖先 symlink（不能先 resolve）；保留最后 root fd。basename 仅一个 `.pdf`（大小写不敏感）名称，拒绝空/`.`/`..`/`/`/`\\`/NUL/URL。POSIX flags/dir_fd 能力缺失抛 UnsafeRoot。不接受用户 root/环境路径。

关键顺序：先安全目录 fd → `os.open(basename, O_RDONLY|O_NOFOLLOW|O_NONBLOCK, dir_fd=root_fd)` → **再 fstat 拒绝非 regular**，避免 FIFO 在 fstat 前阻塞 → 大小 1..max_bytes → 读前5字节必须 `%PDF-` 并 seek0（仅格式提示）→保存 FileStamp。失败关闭所有 fd。普通文件上的 O_NONBLOCK 不改变流式行为；不退回普通 open。

hash_open_pdf：seek0、64KiB循环读、累计字节也限额、SHA-256；同 fd 前后 fstat 与 initial stamp 完全一致，目录项 `os.stat(name,dir_fd=root_fd,follow_symlinks=False)` 也与 stamp 一致；不一致抛 FileChanged。recheck_pdf：同 fd **重新流式 hash**，必须等于 expected_hash，再复核目录项和 stamp，不重新以 path 打开文件。不能只比较 mtime 或只比较用户给 hash。确认写库前保持 fd 开着并 recheck；DB 提交仍不构成跨文件系统原子快照，最后检查后的恶意同 uid 改写不防，D3 发布/取证必须重新核验。

- [ ] **4.1 加签名骨架并写完整测试。** fixture 用 `tmp_path.resolve()` 只为消除测试平台 `/var` 等祖先 symlink；生产代码禁止 resolve 放宽根。

```python
# tests/unit/test_trusted_metadata_files.py
import hashlib
import multiprocessing
import os
import pytest
from financial_report_fetcher.trusted_metadata_files import open_pdf, hash_open_pdf, recheck_pdf
from financial_report_fetcher.trusted_metadata_models import (
    UnsafeRoot, UnsafeFile, FileChanged, FileTooLarge,
)

BYTES = b"%PDF-1.7\nsynthetic only\n"


def test_stream_hash_and_same_fd_recheck(tmp_path):
    root = tmp_path.resolve()
    (root / "one.pdf").write_bytes(BYTES)
    with open_pdf(root, "one.pdf") as pdf:
        fd = pdf.fd
        h = hash_open_pdf(pdf)
        assert h == "sha256:" + hashlib.sha256(BYTES).hexdigest()
        recheck_pdf(pdf, expected_hash=h)
        assert pdf.fd == fd
    with pytest.raises(OSError):
        os.fstat(fd)


@pytest.mark.parametrize("name", ["", ".", "..", "../one.pdf", "/one.pdf", "a/b.pdf", "a\\b.pdf", "x\x00.pdf", "https://x/a.pdf"])
def test_bad_basename(tmp_path, name):
    with pytest.raises(UnsafeFile):
        open_pdf(tmp_path.resolve(), name)


def test_symlink_directory_header_and_limits(tmp_path):
    root = tmp_path.resolve()
    (root / "one.pdf").write_bytes(BYTES)
    (root / "link.pdf").symlink_to(root / "one.pdf")
    (root / "rootlink").symlink_to(root, target_is_directory=True)
    (root / "dir.pdf").mkdir()
    (root / "bad.pdf").write_bytes(b"not pdf")
    for name in ("link.pdf", "dir.pdf", "bad.pdf"):
        with pytest.raises(UnsafeFile):
            open_pdf(root, name)
    with pytest.raises(UnsafeRoot):
        open_pdf(root / "rootlink", "one.pdf")
    with pytest.raises(FileTooLarge):
        open_pdf(root, "one.pdf", max_bytes=5)


def test_replacement_and_inplace_change_rejected(tmp_path):
    root = tmp_path.resolve()
    path = root / "one.pdf"
    path.write_bytes(BYTES)
    with open_pdf(root, "one.pdf") as pdf:
        h = hash_open_pdf(pdf)
        (root / "other.pdf").write_bytes(BYTES)
        os.replace(root / "other.pdf", path)
        with pytest.raises(FileChanged):
            recheck_pdf(pdf, expected_hash=h)
    with open_pdf(root, "one.pdf") as pdf:
        h = hash_open_pdf(pdf)
        path.write_bytes(BYTES + b"changed")
        with pytest.raises(FileChanged):
            recheck_pdf(pdf, expected_hash=h)


def fifo_attempt(root, queue):
    try:
        with open_pdf(root, "pipe.pdf"):
            queue.put("accepted")
    except UnsafeFile:
        queue.put("rejected")


def test_fifo_rejected_without_hanging(tmp_path):
    root = tmp_path.resolve()
    os.mkfifo(root / "pipe.pdf")
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    p = ctx.Process(target=fifo_attempt, args=(root, queue))
    p.start()
    p.join(3)
    try:
        assert not p.is_alive(), "opening FIFO blocked before fstat"
        assert p.exitcode == 0
        assert queue.get(timeout=1) == "rejected"
    finally:
        if p.is_alive():
            p.terminate()
            p.join()
        queue.close()


def test_mutation_during_stream_rejected(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    path = root / "one.pdf"
    path.write_bytes(BYTES)
    with open_pdf(root, "one.pdf") as pdf:
        real_read = os.read
        changed = False

        def mutating_read(fd, count):
            nonlocal changed
            data = real_read(fd, count)
            if fd == pdf.fd and data and not changed:
                changed = True
                path.write_bytes(BYTES + b"grown during stream")
            return data

        monkeypatch.setattr(os, "read", mutating_read)
        with pytest.raises(FileChanged):
            hash_open_pdf(pdf)
```

- [ ] **4.2 运行红。** `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_files.py -q`。必须已收集；实现合法 open 后观察 bad basename/FIFO/replacement 的业务失败，再补保护。FIFO 测试有超时/清理，不让测试无限阻塞。
- [ ] **4.3 按上述 open 顺序实现最小代码。** 安全 open 核心是以下表达式，不能遗漏 O_NONBLOCK 或改为先普通 open：

```python
fd = os.open(basename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
             dir_fd=root_fd)
st = os.fstat(fd)
if not stat.S_ISREG(st.st_mode):
    os.close(fd)
    raise UnsafeFile("regular PDF required")
```

所有错误分支包含 fd 生命周期；hash/read 异常映射 UnsafeFile 或 FileChanged，不把路径带进普通消息。每次读后再检查 byte_count<=max_bytes 防止增长突破初始限额。
- [ ] **4.4 绿、独立审查与提交。** 同 4.2 命令全 PASS；不运行真实目录 demo。

```bash
git diff --check
git add financial_report_fetcher/trusted_metadata_models.py financial_report_fetcher/trusted_metadata_files.py tests/unit/test_trusted_metadata_files.py
git diff --cached --name-only
git commit -m 'feat: safely hash one explicit local PDF'
```

## Task 5（D2-B）：固定根、TTY 两阶段声明与显式重绑

**Files:** Create CLI 模块与 `tests/unit/test_trusted_metadata_cli.py`。
**Consumes:** D1 全 API、D2-A；G2/G3 审批（默认策略拒绝真实 main symlink）。**Produces:** `main(argv: list[str] | None = None) -> int`，`run_cli` 内部依赖注入 seam（不暴露到命令参数/环境）：

```python
def validate_fixed_roots(project_root: Path) -> tuple[Path, Path]: ...
def run_cli(argv: list[str], *, reports_root: Path, db_path: Path,
            stdin: TextIO, stderr: TextIO, uid: int) -> int: ...
```

main 首先检查 `sys.stdin.isatty()` 和 `sys.stderr.isatty()`，任一不满足立即返回2，不调用根验证或进行任何业务文件/DB IO；之后才从 `Path(__file__).absolute().parent.parent` 定位源码项目根（不从 cwd/环境取），调用 validate_fixed_roots；该函数严格逐组件检查所有路径组件无 symlink，reports/data 两个根归 euid 且非 group/world writable，data 必须0700，拒绝 G2 现有部署；祖先只检查非symlink目录，部署祖先可信性由G2审查，不能声称对恶意可写祖先提供保障；data 目录不自动创建、不跟随，DB 已有则检查为普通非 symlink、owner/0600，创建使用安全排他创建0600后再交 sqlite；目录0700。SQLite 持久库所在目录只可信本机 owner，无不可信同 uid 对手；不声称 SQLite 路径重开抵御同用户恶意替换。失败 UnsafeRoot 返回2，不读取 PDF 或打开 DB。测试注入仅临时非 symlink 根，不能被 CLI 参数调用；run_cli 也执行临时根/data安全检查。

### 命令提案与返回值

所有子命令拒绝未知选项，无 `--root/--db/--actor/--source/--provider/--yes`；无 list/scanning、report_id、URL。stdin/stderr 先验证 `.isatty()`，再做任何文件/DB IO；提示/结果全部写 stderr，stdout 无敏感输出。退出码：0成功/prepare；1操作者明确取消；2参数、非TTY、安全根/文件、stale/hash冲突等拒绝；3 StorageError。拒绝详细原因不泄露绝对路径。

```text
prepare --basename one.pdf
confirm --basename one.pdf [--asset-id <opaque>] --company-ref cn-stock:600519
        --report-type annual --period-start 2025-01-01 --period-end 2025-12-31
        --period-kind annual [--disclosure-date 2026-03-01]
        --expected-hash sha256:<hex> --expected-revision 0
        --expected-locator-version 0 --operation-id op1 --reason '<非空>'
revoke --asset-id <opaque> --expected-hash sha256:<hex> --expected-revision 1
       --operation-id op2 --reason '<非空>'
rebind --asset-id <opaque> --basename renamed.pdf --expected-hash sha256:<hex>
       --expected-revision 1 --expected-locator-version 0 --operation-id op3 --reason '<非空>'
mark-unavailable --basename old.pdf --expected-locator-version 1
                 --operation-id op4 --reason '<非空>'
```

prepare 是第一阶段：只打开显式单文件并 hash；DB 若不存在不创建，已有则只读 URI `mode=ro` 读取该 basename 的 locator/最高 revision/hash block（不能调用写初始化）。展示 basename、实际 hash、asset_id（无则 none）、revision（无则0）、locator_version（无则0）以及声明免责声明；不生成确认、不保存 ticket、不写审计。受控只读 helper 在 CLI 内以 v1 schema校验读取，未知/损坏返回拒绝；它不是另一个写接口。精确内部接口为 `read_preflight(db_path: Path, basename: str | None, asset_id: str | None, operation_id: str | None) -> Preflight`，frozen `Preflight(locator: Locator | None, asset: Asset | None, declaration: Declaration | None, hash_blocked: bool, operation_request: str | None, operation_result: OperationResult | None, operation_error_code: str | None, operation_error_message: str | None)`。DB不存在返回全部None/hash_blocked=False，不建库；无operation行的相关字段均None。已有库在一个只读事务中取快照，action重放比较规范请求；禁止把该快照当最终写条件。复用 store 的 v1 schema检查与 codec，不自动运行建表。SQL查找只按单basename/显式asset_id/operation_id，不提供列全库接口。

confirm 第二阶段：语法/Claim/expected/文件 hash 与存在 DB 的 readonly locator/revision 预检（无 DB 视为空）→打印 hash、全部声明、expected、source/本机actor、免责声明→要求 stdin **精确输入 `CONFIRM <expected-hash>`**（仅去行尾换行）→同 fd recheck→才打开可写 store、写操作。陈旧 hash/revision/locator 的预检与拒绝/取消均零 DB 写（包括不创建空库）；预检之后的并发竞争属于 D1 事务拒绝，会有失败审计，必须向操作者区分“事务已拒绝并审计”与“尚未写库取消”。

新文件无 asset-id 时仅允许 expected revision=0 且目标 locator 无或 unavailable；先 create_asset operation_id=`<id>_asset`，再 confirm operation_id=`<id>_confirm`。CLI base id 最长120，为后缀保留空间。confirm 调 D1 时总带 expected_locator：新建用 create_asset 返回的 `(basename, locator.version)`（不是输入的0）；已有 asset 用CLI输入的 `(basename, expected_locator_version)`。该条件与 revision/hash 一起在事务重检。两步**不是**原子确认：崩溃可留下 pending asset，安全且可用相同原命令重试（create canonical request/result 重放→同 asset→confirm 重放）；禁止因 locator 已存在就随意复用已有 asset，只有 operation `<id>_asset` 精确重放成功才可越过该预检，其他 id 遇已占用位置必须显式 --asset-id。这个 replay 检查由 CLI 只读查 operation/request，复用 D1 canonical codec，不通过 get_locator 猜测。existing asset 必须显式 --asset-id，file hash 必须等于该 asset hash，locator 当前同 asset；更正/撤销不另建 asset。所有 action 的成功/失败精确 operation 重放在 readonly expected 检查之前识别；已有失败只返回原拒绝，不重新写审计；已有成功在操作语义相同且文件动作的实际 hash/recheck 通过后返回原结果。不同规范请求的 id 复用交给 D1 记 operation_id_reuse（操作者仍需确认），不能悄悄改成新 id。绝不因 report_id 相同关联。

revoke/mark-unavailable 不打开 PDF（可能文件已丢失），但做 readonly expected 预检、TTY 展示并分别要求 `REVOKE <asset-id>` / `UNAVAILABLE <basename>`，确认后才调用 D1。rebind 安全打开显式新 basename、同 fd hash/recheck、expected 核对，展示相同免责声明，输入 `REBIND <expected-hash>` 后调用 D1 rebind；rename 旧 locator 另一次 mark-unavailable，不自动扫描查旧文件。cancel/安全失败零库写；D1 内竞争失败保留 audit。

- [ ] **5.1 加 run_cli/main 签名骨架，写完整测试。** 以下无需 RAG/provider，所有路径合成；fake TTY 不绕过生产 `.isatty()` 检查。

```python
# tests/unit/test_trusted_metadata_cli.py
import builtins
import hashlib
import io
import os
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_cli import main, run_cli, validate_fixed_roots
from financial_report_fetcher.trusted_metadata_models import UnsafeRoot

BYTES = b"%PDF-1.7\nsynthetic declaration\n"
H = "sha256:" + hashlib.sha256(BYTES).hexdigest()


class TTY(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def env(tmp_path):
    root = tmp_path.resolve()
    reports, data = root / "reports", root / "data"
    reports.mkdir(mode=0o700)
    data.mkdir(mode=0o700)
    (reports / "one.pdf").write_bytes(BYTES)
    return reports, data / "report_metadata.sqlite3"


def args(op="op1"):
    return ["confirm", "--basename", "one.pdf", "--company-ref", "cn-stock:600519",
            "--report-type", "annual", "--period-start", "2025-01-01", "--period-end", "2025-12-31",
            "--period-kind", "annual", "--expected-hash", H, "--expected-revision", "0",
            "--expected-locator-version", "0", "--operation-id", op, "--reason", "synthetic"]


def invoke(env, argv, answer="", tty=True):
    reports, db = env
    inp = TTY(answer) if tty else io.StringIO(answer)
    err = TTY()
    code = run_cli(argv, reports_root=reports, db_path=db, stdin=inp, stderr=err, uid=os.geteuid())
    return code, err.getvalue()


@pytest.mark.parametrize("stdin_tty,stderr_tty", [(False, True), (True, False)])
def test_main_non_tty_never_validates_roots(monkeypatch, stdin_tty, stderr_tty):
    import sys
    import financial_report_fetcher.trusted_metadata_cli as cli

    calls = []
    def forbidden_roots(project_root):
        calls.append(project_root)
        raise AssertionError("root validation must not run")

    monkeypatch.setattr(cli, "validate_fixed_roots", forbidden_roots)
    monkeypatch.setattr(sys, "stdin", TTY() if stdin_tty else io.StringIO())
    monkeypatch.setattr(sys, "stderr", TTY() if stderr_tty else io.StringIO())
    assert main(["prepare", "--basename", "one.pdf"]) == 2
    assert calls == []


def test_prepare_cancel_and_non_tty_zero_database_writes(env):
    code, text = invoke(env, ["prepare", "--basename", "one.pdf"])
    assert code == 0 and H in text and "声明" in text
    assert not env[1].exists()
    assert invoke(env, args(), "no\n")[0] == 1
    assert not env[1].exists()
    assert invoke(env, args(), f"CONFIRM {H}\n", tty=False)[0] == 2
    assert not env[1].exists()


@pytest.mark.parametrize("option", ["--actor", "--source", "--provider", "--db", "--root", "--yes"])
def test_forged_options_rejected_without_db(env, option):
    assert invoke(env, args()+[option, "forged"])[0] == 2
    assert not env[1].exists()


def test_confirm_and_exact_replay_local_identity(env):
    answer = f"CONFIRM {H}\n"
    assert invoke(env, args(), answer)[0] == 0
    with MetadataStore(env[1]) as s:
        a = s.get_locator("one.pdf").asset_id
        d = s.get(a)
        assert d.actor == f"local-uid:{os.geteuid()}" and d.source == "user_declaration"
        assert d.pdf_hash == H and d.revision == 1
        before = s.list_audit()
    assert invoke(env, args(), answer)[0] == 0
    with MetadataStore(env[1]) as s:
        assert s.list_audit() == before
    assert invoke(env, args("different-id"), answer)[0] == 2
    with MetadataStore(env[1]) as s:
        assert s.list_audit() == before  # 预检拒绝，不触发store写事务


def test_pending_create_recovers_original_command(env, monkeypatch):
    original_confirm = MetadataStore.confirm
    def interrupted(self, **kwargs):
        raise RuntimeError("injected between create and confirm")
    monkeypatch.setattr(MetadataStore, "confirm", interrupted)
    with pytest.raises(RuntimeError, match="injected"):
        invoke(env, args(), f"CONFIRM {H}\n")
    with MetadataStore(env[1]) as s:
        locator = s.get_locator("one.pdf")
        assert locator.available and s.get(locator.asset_id) is None
        assert [e.outcome for e in s.list_audit(operation_id="op1_asset")] == ["success"]
        assert s.list_audit(operation_id="op1_confirm") == ()
    monkeypatch.setattr(MetadataStore, "confirm", original_confirm)
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 0
    with MetadataStore(env[1]) as s:
        assert s.get_locator("one.pdf").asset_id == locator.asset_id
        assert s.get(locator.asset_id).revision == 1
        assert len(s.list_audit(operation_id="op1_asset")) == 1
        assert len(s.list_audit(operation_id="op1_confirm")) == 1


def test_failed_confirm_replay_does_not_add_audit(env, monkeypatch):
    original_confirm = MetadataStore.confirm
    def compete(self, **kwargs):
        self.mark_unavailable(basename="one.pdf", expected_locator_version=1,
                              operation_id="compete", actor=f"local-uid:{os.geteuid()}",
                              reason="synthetic concurrent change")
        return original_confirm(self, **kwargs)
    monkeypatch.setattr(MetadataStore, "confirm", compete)
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 2
    monkeypatch.setattr(MetadataStore, "confirm", original_confirm)
    with MetadataStore(env[1]) as s:
        before = s.list_audit()
        events = s.list_audit(operation_id="op1_confirm")
        assert len(events) == 1 and events[0].error_code == "LocatorMismatch"
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 2
    with MetadataStore(env[1]) as s:
        assert s.list_audit() == before


def test_changed_claim_same_operation_id_records_reuse(env):
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 0
    changed = args()
    changed[changed.index("cn-stock:600519")] = "cn-stock:000001"
    assert invoke(env, changed, f"CONFIRM {H}\n")[0] == 2
    with MetadataStore(env[1]) as s:
        events = s.list_audit(operation_id="op1_confirm")
        assert [e.outcome for e in events] == ["success", "operation_id_reuse"]
        a = s.get_locator("one.pdf").asset_id
        assert len(s.list_revisions(a)) == 1
        assert s.get(a).claim.company_ref == "cn-stock:600519"


def test_stale_hash_and_change_during_prompt_zero_writes(env):
    wrong = args()
    wrong[wrong.index(H)] = "sha256:" + "b"*64
    assert invoke(env, wrong, "ignored\n")[0] == 2
    assert not env[1].exists()

    class MutatingTTY(TTY):
        def readline(self, *a, **kw):
            (env[0] / "one.pdf").write_bytes(BYTES + b"changed")
            return f"CONFIRM {H}\n"

    assert run_cli(args(), reports_root=env[0], db_path=env[1],
                   stdin=MutatingTTY(), stderr=TTY(), uid=os.geteuid()) == 2
    assert not env[1].exists()


def test_no_rag_import_or_directory_scan(env, monkeypatch):
    original_import = builtins.__import__

    def guarded(name, *a, **kw):
        assert not (name.startswith("financial_report_fetcher.rag") or name.startswith("webapp"))
        return original_import(name, *a, **kw)

    def forbidden(*a, **kw):
        raise AssertionError("directory scan forbidden")

    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.setattr(os, "listdir", forbidden)
    monkeypatch.setattr(os, "scandir", forbidden)
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 0


def test_fresh_cli_import_has_no_application_dependencies():
    import subprocess
    import sys
    script = '''
import builtins
original = builtins.__import__
def guard(name, *a, **kw):
    if name.startswith(("financial_report_fetcher.rag", "webapp", "langgraph")):
        raise AssertionError("forbidden application import: " + name)
    return original(name, *a, **kw)
builtins.__import__ = guard
import financial_report_fetcher.trusted_metadata_cli
'''
    completed = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=5)
    assert completed.returncode == 0, completed.stderr


def test_default_root_policy_rejects_main_style_symlink(env):
    project = env[0].parent / "project"
    project.mkdir(mode=0o700)
    (project / "reports").symlink_to(env[0], target_is_directory=True)
    (project / "data").symlink_to(env[1].parent, target_is_directory=True)
    with pytest.raises(UnsafeRoot):
        validate_fixed_roots(project)
    assert not env[1].exists()


def test_explicit_rebind_then_revoke(env):
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 0
    with MetadataStore(env[1]) as s:
        a = s.get_locator("one.pdf").asset_id
    os.rename(env[0] / "one.pdf", env[0] / "renamed.pdf")
    rebind = ["rebind", "--asset-id", a, "--basename", "renamed.pdf", "--expected-hash", H,
              "--expected-revision", "1", "--expected-locator-version", "0",
              "--operation-id", "rename", "--reason", "explicit rename"]
    assert invoke(env, rebind, f"REBIND {H}\n")[0] == 0
    unavailable = ["mark-unavailable", "--basename", "one.pdf", "--expected-locator-version", "1",
                   "--operation-id", "missing", "--reason", "renamed"]
    assert invoke(env, unavailable, "UNAVAILABLE one.pdf\n")[0] == 0
    revoke = ["revoke", "--asset-id", a, "--expected-hash", H, "--expected-revision", "1",
              "--operation-id", "withdraw", "--reason", "withdraw"]
    assert invoke(env, revoke, f"REVOKE {a}\n")[0] == 0
    with MetadataStore(env[1]) as s:
        assert s.get_locator("renamed.pdf").asset_id == a
        assert not s.get_locator("one.pdf").available
        assert s.get(a).status == "revoked"
        assert s.list_audit(operation_id="rename")[0].action == "rebind_locator"
```

- [ ] **5.2 运行有效红。** `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_cli.py -q`；要求解析/TTY/合法合成文件进入流程后断言失败，不将缺模块当业务证据。
- [ ] **5.3 实现顺序。** main 先 TTY 门、再固定根验证；run_cli 保留独立防御性 TTY 门，再 argparse（`exit_on_error=False` 并捕获 SystemExit 将参数错误转2）→固定根/data/DB权限（默认拒绝 symlink）→只读 prepare/expected 预检与 operation 原请求重放判定→展示/读取确认→同 fd recheck→D1 写调用和错误映射→revoke/rebind/mark-unavailable。`main` 仅调用本模块，模块顶层无 IO。核心先后不可调换：

```python
if not stdin.isatty() or not stderr.isatty():
    return 2
# 解析、只读预检、打印完整声明，禁止提前MetadataStore(create)
answer = stdin.readline().rstrip("\r\n")
if answer != f"CONFIRM {expected_hash}":
    return 1
recheck_pdf(pdf, expected_hash=expected_hash)
# 此后才打开MetadataStore并执行已批准声明；所有输出走stderr。
```

只读 helper 必须使用统一 request/result codec（Task 2 中内部函数）验证精确重放，不能通过捕获 StaleRevision 再盲目重试。存储方法本身仍重检，预检不替代事务。无 DB 时 prepare/取消绝不建 schema。
- [ ] **5.4 补充以下可复制拒绝测试，重跑 CLI 与全部六测试入口。**

```python
# append to tests/unit/test_trusted_metadata_cli.py

def test_stderr_must_be_tty_and_stale_revision_does_not_write(env):
    assert run_cli(args(), reports_root=env[0], db_path=env[1], stdin=TTY(),
                   stderr=io.StringIO(), uid=os.geteuid()) == 2
    assert not env[1].exists()
    assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 0
    with MetadataStore(env[1]) as s:
        a = s.get_locator("one.pdf").asset_id
        before = s.list_audit()
    stale = args("stale-cli") + ["--asset-id", a]
    stale[stale.index("--expected-locator-version")+1] = "1"
    assert invoke(env, stale, f"CONFIRM {H}\n")[0] == 2
    with MetadataStore(env[1]) as s:
        assert s.list_audit() == before
        assert len(s.list_revisions(a)) == 1


def test_insecure_data_permissions_rejected(env):
    env[1].parent.chmod(0o777)
    try:
        assert invoke(env, args(), f"CONFIRM {H}\n")[0] == 2
        assert not env[1].exists()
    finally:
        env[1].parent.chmod(0o700)
```

- [ ] **5.5 全回归、review，再提交。** 不能把测试合成目录成功写成生产 main 根已可用。

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest --confcutdir=tests/unit tests/unit/test_trusted_metadata_models.py tests/unit/test_trusted_metadata_schema.py tests/unit/test_trusted_metadata_transactions.py tests/unit/test_trusted_metadata_locators.py tests/unit/test_trusted_metadata_files.py tests/unit/test_trusted_metadata_cli.py -q
git diff --check
git add financial_report_fetcher/trusted_metadata_cli.py tests/unit/test_trusted_metadata_cli.py
git diff --cached --name-only
git commit -m 'feat: add tty-only two-phase metadata declaration'
```

## 2. 覆盖矩阵与明确的后阶段门禁

| 约束/设计章节 | 当前计划的可审查证据 | 后阶段不能隐含依赖 |
| --- | --- | --- |
| §1–2 独立、零历史动作 | Task 1 v1空库、Task 5无扫描/import guard；全部临时fixture | 没有应用启动接线，不声称旧资料已退出在线问答 |
| §3 初始化迁移风险 | 不导入RAG/构造器 | D3 接线前须先隔离自动季度迁移；不得在本计划“顺便修” |
| §4 identity/声明/schema | Task 1严格Claim/schema、Task 2 asset/revision/读接口 | 无 report_id/analysis父关系/字段来源/API，后阶段另建契约 |
| §4.2 审计/幂等/失败 | Task 2 重开库失败、成功/失败重放、operation id复用、双连接同步及持锁超时；Task 5 两事务恢复与 CLI 重放 | SQLite不可用不承诺持久审计；不伪造失败记录 |
| §5.1 本机确认 | Task 4 fd hash；Task 5 TTY、expected、source/actor、取消零写 | G2/G3需审批，真实main symlink当前拒绝；真实文件读取单独授权 |
| §5.2 自动来源 | 本阶段明确不接adapter/下载 | 独立D2-来源计划：字段允许清单/证明引用/下载字节关联/SKIPPED；当前CNINFO推断pending，不用ReportMeta非空升信 |
| §6 期间与选择 | Claim只保存明确起止/类型，不猜月份 | D4先决策季度累计、多期/custom语义；纯年份优先年报、精确半年/范围、focus冲突澄清 |
| §7 冲突/撤销/更正 | Task 2独立hash_state，旧revision不变；Task 3显式重绑；Task 4变化拒绝 | 不能解除block；版本优先、跨来源撤销权限未决；D4需运行中停止、旧run只读 |
| §8 跨存储发布 | 本计划无generation/chunk/publish接口 | D3另计划冻结快照、故障注入、指针发布；D4全部消费者同门完成前不在线写staging/激活query |
| §9 历史授权 | 无扫描/迁移/批量命令 | D5另批准盘点、bytes、analysis/PDF、确认、索引更新及digest，dry-run不等于读取授权 |
| §10 分阶段 | D1三task/D2两task，独立红绿和review | 台账按实际批准/实施/验证/合入证据更新，不能总体已实现掩盖缺阶段 |
| §11 Web/权限/落盘 | G1–G3提交具体提案；HTTP写零新增 | Web另审认证/授权、Origin/CSRF/重放/配额；localhost/CORS/session/provider key不构成认证 |

后阶段真实未决项：自动来源的公司映射/类型声明证明；跨来源冲突解决和解除 hash block 的授权/事务；非自然年语言解析、多期/单季累计/custom查询含义；不同 hash 更正版选择；generation、不可变字节保留/清理与引用不可用 UI；Web认证；历史digest授权载体。它们不阻止独立离线D1审查，但不能由本计划默认实现，也不能声称未来已有缺失API。

## 3. 本次文档自审与交付边界

- 已完整读取 writing-plans、正式设计、原计划、前 worker 输出；只读核对 main 包入口/路径和 reports/data symlink，未读取实际数据。
- 原草案缺项在本文落实为：Task 1模型/schema，Task 2事务/hash级阻断/失败持久化，Task 3 asset/locator/rebind/history，Task 4非阻塞fd读取，Task 5 TTY/两阶段/身份/拒绝零写。所有示例复用 Claim/OperationResult/expected及异常同一拼写；提供可复制测试而非要求“以后补测试”。SQL 与事务步骤是实施指导，不预写完整产品。
- 收集失败与有效断言红严格区分；本次未创建实施模块、未运行这些未来业务测试，不声称已红绿通过。文档验证只检查嵌入Python语法、SQL约束结构及路径/空白/编辑范围；结果在本次任务报告列出。
- 本轮按独立复审修订 Task 2 的 BEGIN/回滚与真实双连接锁测试、Task 5 的 main TTY 顺序与生产入口测试及两事务恢复/失败重放/复用测试；均为计划片段，未运行。仍须独立 reviewer 复核。
- **评审结论待独立 reviewer。** G1/G2/G3 尚需批准，特别是实际 main symlink 与拒绝策略冲突；未将 D1/D2 标记可直接执行。不是以“不完整草案”推迟补项，而是保留真正产品/部署审批门。
- 全局任务台账工具在本子代理不可用，未登记；按用户边界不改项目台账。未完成实施与适用功能验证链路，不进行知识沉淀。
