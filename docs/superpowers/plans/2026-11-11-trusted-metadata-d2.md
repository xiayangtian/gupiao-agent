# 可信报告元数据 D2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. 用户未授权子代理，由当前会话按任务执行。Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付受固定目录白名单约束、逐文件 TTY 二次确认的本机元数据命令，只操作独立登记库，不启用 PDF 检索。

**Architecture:** 复用已合入的 D1 事务内核；新模块分离安全文件 fd、固定部署、只读预检和 CLI。先只读核验并展示，再取得终端确认、同 fd 重算 hash，最后才进入受保护登记目录的写路径。跨文件系统/SQLite 不具原子性，依靠 D1 expected 条件与精确 operation 重放保守恢复。

**Tech Stack:** 现有 Python 3.12 环境，标准库 os/stat/hashlib/sqlite3/argparse/pty/subprocess，pytest；不加依赖、不联网安装。

**Spec:** `docs/superpowers/specs/trusted-metadata-d2.md`（用户已确认）；D1 不变量参考 `docs/superpowers/specs/trusted-report-metadata-design.md`。本计划替代旧 `2026-11-09-trusted-metadata-d1-d2.md` 的 D2 执行部分，不重写 D1。

## Global Constraints

- 本计划待用户确认，未获确认不创建实施分支或修改业务代码。确认后先更新项目设计台账为实施中，再基于包含本设计与计划的 main 建立隔离功能分支。
- 只操作临时合成 PDF/SQLite，禁网络；不得读取真实 PDF、配置、会话、索引或旧登记库，不扫描真实目录。
- 生产源码根固定 `/Users/xiayangtian/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options`；仅允许其 reports/data 两个链接分别精确指向 `/Users/xiayangtian/Desktop/code/gp-agent/reports`、`/Users/xiayangtian/Desktop/code/gp-agent/data`。命令行/环境/cwd 不能改变该映射。
- 私有目录为实际 data 下 `trusted-report-metadata`（0700），DB 为其下 `report_metadata.sqlite3`（0600）；现有 reports/data 0755 不 chmod、不搬移、不扫描、不迁移。
- 只交付 prepare、confirm、inspect、revoke；无 HTTP、UI、list、批量、自动确认、locator 维护或自定义 root/db/actor/source 参数。
- stdin/stderr 均为 TTY；确认前失败/取消不产生业务写入或新目录/DB；只读 SQLite 的锁/sidecar 行为不承诺磁盘物理零变化。
- 单文件 1–100 MiB，64 KiB 流式 SHA-256，普通非链接且单硬链接文件，同 fd 读前后与写前重检；只检 `%PDF-` 提示，不解析正文或证明真实性。
- 模型、RAG、服务模块不得被导入；不接生产研究路由，不建立 PDF/analysis 血缘，不扩大已授权来源。开发入口不等于获准执行真实登记。
- 无法证明安全即拒绝；不降级普通 open、不猜 asset、不自动迁移、不隐瞒部分创建或审计失败。只信本机 OS uid，不防恶意同 uid/管理员。
- 仅验证通过后本地合入 main，删除已合入本地功能分支；保留用户数据与脏工作区。远端推送须另获明确授权；本阶段无服务接线，若不安全重启须说明。

---

## 0. 文件图与执行环境

| 文件 | 职责 |
| --- | --- |
| `financial_report_fetcher/trusted_metadata_files.py`（新） | fd 安全打开、stamp、流式 hash 与 recheck |
| `financial_report_fetcher/trusted_metadata_deployment.py`（新） | 固定生产映射、目录 fd、权限及私有 DB 创建 |
| `financial_report_fetcher/trusted_metadata.py`（改） | 抽取 schema 校验、只读打开、单 operation 读取，写事务原语不变 |
| `financial_report_fetcher/trusted_metadata_models.py`（改） | 新增只读 StoredOperation；复用现有异常和 Claim |
| `financial_report_fetcher/trusted_metadata_preflight.py`（新） | 单对象只读预检、精确请求重放分类，无写入 |
| `financial_report_fetcher/trusted_metadata_cli.py`（新） | 参数、TTY、输出、确认及 D1 写调用 |
| `tests/unit/trusted_metadata_d2_helpers.py`（新） | 合成部署与终端 fixture 构造函数，不设置全局应用 fixture |
| `tests/unit/test_trusted_metadata_{files,deployment,readonly,preflight,cli,pty,recovery}.py`（新） | 与各任务对应的聚焦验证 |
| `README.md`、`docs/FEATURE-CATALOG.md`（交付时） | 命令能力、来源声明免责声明、后阶段未交付边界 |

执行环境只复用已有解释器，不创建应用实例：

```bash
PY=/Users/xiayangtian/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options/.venv/bin/python
D=$(mktemp -d "$HOME/.gp-metadata-d2-XXXXXX")  # /private/tmp 是 1777，不能作为受信祖先
mkdir "$D/home" "$D/tmp"
run_test() {
  sandbox-exec -p '(version 1) (allow default) (deny network*)' \
    env -i PATH=/usr/bin:/bin HOME="$D/home" TMPDIR="$D/tmp" \
    PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 \
    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 DD_TRACE_ENABLED=false OTEL_SDK_DISABLED=true \
    "$PY" -m pytest -p no:cacheprovider --confcutdir=tests/unit "$@"
}
```

`run_test` 在当前隔离项目根使用；每任务实际红绿命令和退出码记入计划末尾证据。先以五个既有 `test_trusted_metadata_{models,schema,transactions,locators,faults}.py` 运行基线。出现失败先复现与定位，不默认修成全绿或扩大测试范围。sandbox 禁网不是文件隔离，测试必须只触及临时目录。

## Task 1：单文件 fd 与 hash 重检

**Files:** 新建 `trusted_metadata_files.py`、`tests/unit/test_trusted_metadata_files.py`。

**Interfaces:**

```python
@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

@dataclass
class OpenPdf:
    root_fd: int  # duplicate-owned fd; caller's fd ownership不变
    file_fd: int
    basename: str
    stamp: FileStamp

# contextmanager，返回 OpenPdf，退出关闭自有 fd
open_pdf(root_fd: int, basename: str, *, max_bytes: int = 104857600)
hash_open_pdf(opened: OpenPdf, *, max_bytes: int = 104857600) -> str
recheck_pdf(opened: OpenPdf, expected_hash: str, *, max_bytes: int = 104857600) -> None
```

- [ ] **1.1 写红测**，包括以下代表用例；所有临时根先 `tmp_path.resolve()`，这仅用于消除 macOS 临时路径别名，不在产品中 resolve 放宽根。

```python
def test_replacement_rejected(tmp_path):
    import os
    import pytest
    from financial_report_fetcher.trusted_metadata_files import open_pdf, hash_open_pdf, recheck_pdf
    from financial_report_fetcher.trusted_metadata_models import FileChanged
    root = tmp_path.resolve()
    (root / 'one.pdf').write_bytes(b'%PDF-1.7\nsynthetic\n')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with open_pdf(fd, 'one.pdf') as opened:
            digest = hash_open_pdf(opened)
            (root / 'next.pdf').write_bytes(b'%PDF-1.7\nreplacement\n')
            os.replace(root / 'next.pdf', root / 'one.pdf')
            with pytest.raises(FileChanged):
                recheck_pdf(opened, digest)
    finally:
        os.close(fd)
```

同时参数化空文件、非 PDF 头、上下限、多硬链接、symlink、FIFO（子进程限时证明不阻塞）、目录、URL/分隔符/控制字符、读过程中增长、原 inode 改写和能力缺失。

- [ ] **1.2 跑红测**：`run_test tests/unit/test_trusted_metadata_files.py -q`。新增接口不存在应失败，不把环境/import 依赖异常当业务红测；补骨架后确认替换用例确实被拒绝断言驱动。
- [ ] **1.3 实现最小文件流程**，用 `_basename` 复用 D1 基本规则并额外拒绝控制字符；关键顺序：

```python
fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
s = os.fstat(fd)
if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
    raise UnsafeFile('unsafe_pdf')
if not 1 <= s.st_size <= max_bytes:
    raise FileTooLarge('pdf_size')
```

先 open 非阻塞再 fstat，避免 FIFO 等待；hash 前 seek0，循环块 65536 并检查累计大小。`stamp(fstat)`、原 stamp、`stat(name, dir_fd=root_fd, follow_symlinks=False)` 三者须一致；recheck 同 fd 重新完整 hash。所有异常路径关闭自有 fd；缺 flags、dir_fd 能力直接 UnsafeRoot。
- [ ] **1.4 跑绿测与 D1 models 回归**；确认失败时无新增文件或目录。
- [ ] **1.5 提交**：`feat: add safe single PDF descriptor hashing`。

## Task 2：固定部署映射与安全私有目录

**Files:** 新建 `trusted_metadata_deployment.py`、`tests/unit/test_trusted_metadata_deployment.py`、`tests/unit/trusted_metadata_d2_helpers.py`。

**Interfaces:**

```python
@dataclass(frozen=True)
class DeploymentSpec:
    source_root: Path
    reports_target: Path
    data_target: Path

@dataclass
class DeploymentHandles:
    spec: DeploymentSpec
    reports_fd: int
    data_fd: int
    database_path: Path
    # 持有祖先/源码目录fd与最初的目录项stamp；退出时统一关闭

production_spec(source_file: Path) -> DeploymentSpec
# contextmanager：只验证，绝不mkdir
open_deployment(spec: DeploymentSpec)
recheck_deployment(handles: DeploymentHandles) -> None
ensure_private_database(handles: DeploymentHandles) -> Path
```

`production_spec` 仅核对从本模块源码文件定位的根与获批固定路径；不接受 env/cwd 覆盖。`ensure_private_database` 只能在二次确认后调用，安全创建私有目录和 DB；不是初始化 schema。若已有对象不安全则拒绝，绝不 chmod。

测试 helper `synthetic_deployment(base: Path) -> DeploymentSpec` 在 `base.resolve()` 下创建 `code/`、`actual-reports/`、`actual-data/`，code 两个链接精确指向对应绝对目标；正常目录 0755。数据权限故障由用例单独设置。

- [ ] **2.1 写红测**：

```python
def test_readonly_validation_never_creates_private_dir(tmp_path):
    from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment
    from financial_report_fetcher.trusted_metadata_deployment import open_deployment
    spec = synthetic_deployment(tmp_path)
    with open_deployment(spec) as handles:
        assert handles.database_path == spec.data_target / 'trusted-report-metadata' / 'report_metadata.sqlite3'
        assert not handles.database_path.parent.exists()
    assert spec.data_target.stat().st_mode & 0o777 == 0o755
```

其他用例：reports/data 链接换到另一个目录（即使可读也拒绝）、链接字符串为未批准的相对目标、祖先 symlink/group/world 可写、目标不属 euid、源码根错误、权限中途变化、目录/DB symlink、多硬链接 DB、并发安全创建与失败 fd 回收。用 monkeypatch 模拟不属于当前 uid 的 stat，不用 root 或 chown。
- [ ] **2.2 跑红测**：`run_test tests/unit/test_trusted_metadata_deployment.py -q`。
- [ ] **2.3 实现逐层安全打开**：

```python
next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
s = os.fstat(next_fd)
if s.st_uid not in (0, os.geteuid()) or stat.S_IMODE(s.st_mode) & 0o022:
    raise UnsafeRoot('unsafe_ancestor')
```

仅源码根的 reports/data 目录项允许 readlink；用源码根 fd 的 `lstat`/`readlink` 精确比对，另行逐组件打开实际目标。目标属当前 uid，无 group/world write。私有目录必须精确0700；DB精确0600、regular、nlink=1。创建通过 dir_fd 的 mkdir(0700) 和 `O_CREAT|O_EXCL|O_NOFOLLOW`(0600)，竞态 EEXIST 后重验；保留安全空对象并报告，不清理用户文件。`recheck_deployment` 对持有fd和当前目录项/链接再次比对设备/inode/权限。
- [ ] **2.4 跑绿测**：文件与部署测试；确认无全局 umask 改动，无实际生产路径读取。
- [ ] **2.5 提交**：`feat: enforce fixed metadata deployment roots`。

## Task 3：D1 只读打开与单操作读取

**Files:** 修改 `trusted_metadata.py`、`trusted_metadata_models.py`；新建 `tests/unit/test_trusted_metadata_readonly.py`。

**Interfaces:**

```python
@dataclass(frozen=True)
class StoredOperation:
    request_json: str
    action: str
    result: OperationResult | None
    error: MetadataError | None

MetadataStore.open_readonly(db_path: Path, *, timeout: float = 5.0) -> MetadataStore
MetadataStore.open_existing(db_path: Path, *, timeout: float = 5.0) -> MetadataStore
MetadataStore.read_operation(operation_id: str) -> StoredOperation | None
```

`open_readonly` 返回沿用 `close/__enter__/__exit__` 的 store，调用 `get/get_locator/get_asset/require_confirmed/read_operation`，不迁移；所有写 API 在只读对象上拒绝 StorageError，防漏传。`read_operation` 使用 D1 codec 校验 outcome/result/error 与 request JSON，不暴露任意 SQL。

- [ ] **3.1 写红测**：

```python
def test_missing_readonly_database_is_not_created(tmp_path):
    import pytest
    from financial_report_fetcher.trusted_metadata import MetadataStore
    from financial_report_fetcher.trusted_metadata_models import StorageError
    path = tmp_path / 'missing.sqlite3'
    with pytest.raises(StorageError):
        MetadataStore.open_readonly(path)
    assert not path.exists()
```

加已有 D1 库读回一致、只读 create/confirm/revoke 拒绝、未知schema/缺触发器/损坏/格式非法operation拒绝；只读打开不调用 schema initialization，并验证关闭态 DB 内容摘要不变。
- [ ] **3.2 跑红测**：只读文件及五个既有 D1 测试，记录现有基线。
- [ ] **3.3 提取现有初始化后的 schema 验证为 `_validate_schema(connection)`**；保持原定义、触发器及 quick_check/foreign_key_check 语义不变，勿创建平行版本。只读连接：

```python
uri = db_path.as_uri() + '?mode=ro'
connection = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)
connection.execute('PRAGMA query_only=ON')
_validate_schema(connection)
```

不添加 `immutable=1`，避免忽略存在的 WAL。调用者先做部署/DB 权限检查；此API本身不获得路径信任。存储异常映射 StorageError，schema异常沿用 SchemaError。写方法统一入口拒绝只读状态，不能等 SQLite 写失败后再尝试记录拒绝审计。
- [ ] **3.4 跑绿测与 D1 全部五文件回归**，验证事务/审计/幂等行为未改变。
- [ ] **3.5 提交**：`feat: add non-mutating metadata store reads`。

## Task 4：单对象预检与精确重放

**Files:** 新建 `trusted_metadata_preflight.py`、`tests/unit/test_trusted_metadata_preflight.py`。

**Interfaces:**

```python
@dataclass(frozen=True)
class Preflight:
    locator: Locator | None
    asset: Asset | None
    declaration: Declaration | None
    hash_blocked: bool
    operations: tuple[tuple[str, StoredOperation | None], ...]

read_preflight(db_path: Path, *, basename: str | None,
               asset_id: str | None, operation_ids: tuple[str, ...],
               pdf_hash: str | None = None) -> Preflight
# None/空字段仅表示对应对象不存在，不吞掉存储错误
classify_operation(stored: StoredOperation | None, canonical_request: str) -> str
# 精确返回 absent / success / rejected / reuse
```

只查询一个 basename/显式 asset、可选实际 PDF hash 和至多两个操作键；不是列全库入口。即使当前 basename 尚无资产，也须检查实际 hash 是否已经阻断。无 DB 时返回空 Preflight，不建库；有 DB 则使用 Task3 只读store，在一个 read transaction 中读取对象。返回 asset来源只能为显式ID、该位置记录或经过确认的精确操作结果，不根据业务report_id猜测。canonical_request 沿用 D1 `_canonical_request`，不复制编码规则。

- [ ] **4.1 写红测**：

```python
def test_replay_does_not_guess_by_basename(tmp_path):
    from financial_report_fetcher.trusted_metadata_preflight import read_preflight, classify_operation
    missing = tmp_path / 'missing.sqlite3'
    result = read_preflight(missing, basename='one.pdf', asset_id=None, operation_ids=('op_asset', 'op_confirm'))
    assert result.locator is None and result.asset is None
    assert classify_operation(None, '{}') == 'absent'
    assert not missing.exists()
```

用真实 D1 合成库测试同basename不同 operation不得认领；exact success/rejected不重复审计；reuse不可被当成普通陈旧检查吞掉；snapshot读取中并发writer更新不混合revision；未知asset/hash block/locator unavailable均明确返回或业务拒绝。
- [ ] **4.2 跑红测**：`run_test tests/unit/test_trusted_metadata_preflight.py -q`。
- [ ] **4.3 实现只读快照与重放分类**：

```python
if stored is None:
    return 'absent'
if stored.request_json != canonical_request:
    return 'reuse'
return 'rejected' if stored.error is not None else 'success'
```

不调用写API模拟重放。已保存失败只返回原失败；成功不是当前文件证明，文件动作交给CLI再次hash。缺失DB只允许无副作用exists/lstat确认，不捕获未知数据库错误后假装空库。
- [ ] **4.4 跑绿测**：只读、preflight、D1事务/locator测试。
- [ ] **4.5 提交**：`feat: preflight metadata operations without writes`。

## Task 5：TTY 命令编排与明确写入门

**Files:** 新建 `trusted_metadata_cli.py`、`tests/unit/test_trusted_metadata_cli.py`；扩展测试 helper。

**Interfaces:**

```python
main(argv: list[str] | None = None) -> int
run_cli(argv: list[str], *, deployment: DeploymentSpec,
        stdin: TextIO, stderr: TextIO) -> int
```

`main` 先TTY、再严格参数校验，随后生产部署识别。`run_cli` 是私有测试装配边界，仍执行同样TTY/参数和部署验证；命令行不可传 deployment。模块底部 `raise SystemExit(main())`，禁止包导入即启动。

完整confirm参数（全为必需，asset/disclosure除外）：

```text
confirm --basename one.pdf --company-ref cn-stock:600519
  --report-type annual --period-start 2025-01-01 --period-end 2025-12-31
  --period-kind annual --expected-hash sha256:<64hex>
  --expected-revision 0 --expected-locator-version 0
  --operation-id op1 --reason 单文件声明 [--asset-id <32hex>]
  [--disclosure-date 2026-03-01]
```

prepare/inspect只接受basename；revoke必须给asset-id、expected-hash、expected-revision（>=1）、operation-id、reason。operation-id基串长度1–120，禁止source/actor/root/db/yes等未知选项。元数据不从文件名猜测。退出码与输出遵循设计§9。

- [ ] **5.1 写红测**，helper新增 `TtyBuffer(io.StringIO)` 的 `isatty()->True`，作为纯单元测试替身。以下代码本身定义所需fixture：

```python
def test_cancel_creates_no_private_storage(tmp_path):
    import hashlib
    import io
    from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment
    from financial_report_fetcher.trusted_metadata_cli import run_cli
    class TtyBuffer(io.StringIO):
        def isatty(self): return True
    spec = synthetic_deployment(tmp_path)
    content = b'%PDF-1.7\nsynthetic\n'
    (spec.reports_target / 'one.pdf').write_bytes(content)
    digest = 'sha256:' + hashlib.sha256(content).hexdigest()
    args = ['confirm', '--basename', 'one.pdf', '--company-ref', 'cn-stock:600519',
            '--report-type', 'annual', '--period-start', '2025-01-01',
            '--period-end', '2025-12-31', '--period-kind', 'annual',
            '--expected-hash', digest, '--expected-revision', '0',
            '--expected-locator-version', '0', '--operation-id', 'op1', '--reason', '合成声明']
    assert run_cli(args, deployment=spec, stdin=TtyBuffer('NO\n'), stderr=TtyBuffer()) == 1
    assert not (spec.data_target / 'trusted-report-metadata').exists()
```

再测非TTY的所有子命令在触根/DB前拒绝；prepare零创建、inspect不读PDF；合法确认和撤销、预检陈旧/哈希冲突/输入EOF/过长确认/错误hash/参数注入、终端控制字符转义、任何拒绝不输出绝对路径或raw异常。成功分支确认打印source/actor/字段/免责声明。

- [ ] **5.2 跑红测**：`run_test tests/unit/test_trusted_metadata_cli.py -q`。
- [ ] **5.3 实现展示与确认**：所有业务输出到stderr，用户文本 `json.dumps(..., ensure_ascii=True)` 或等价转义，固定错误映射。使用 `readline(256)` 有界读取，只去 `\n`/`\r\n` 行尾，不trim其他空白。确认只接受精确 `CONFIRM <hash>` 或 `REVOKE <asset> <revision>`；其他输入统一取消1，无写入。参数格式错误2，StorageError3，schema/业务安全拒绝2。
- [ ] **5.4 实现confirm顺序**：安全打开→hash→只读预检/重放分类→显示→终端确认→同fd recheck→部署重检→创建私有对象→D1。新建：

```python
created = store.create_asset(pdf_hash=actual_hash, basename=basename,
    expected_locator_version=expected_locator_version,
    operation_id=asset_intent_id, actor=actor, reason=reason)  # asset_ + SHA-256(完整确认意图)
result = store.confirm(asset_id=created.asset.asset_id, claim=claim,
    expected_revision=expected_revision, expected_hash=actual_hash,
    expected_locator=(basename, created.locator.version),
    operation_id=operation_id + '_confirm', actor=actor, reason=reason)
```

用户另行确认的安全修订：`asset_intent_id` 为 `asset_` 加版本化规范 JSON 的 SHA-256，绑定用户 operation ID、basename、expected hash/revision/locator version、actor、reason 和所有 Claim 字段；reason 原样写入 D1。预检仅允许相同完整意图恢复 pending，显式 asset-id 不得认领无声明资产，确认操作已存在而创建操作不匹配时拒绝。已有资产使用显式asset-id及输入的expected_locator_version；新建精确重放使用已保存create结果和原规范参数，不能把当前locator版本替换成原输入。精确失败只返回原失败，不重写；reuse经再次确认后调用对应原语使D1审计，不自动换operation-id。发生变化或竞态失败后保留pending资产，明确“事务已拒绝并审计”或“尚未写库取消”；不删除pending来重试。
- [ ] **5.5 实现其他命令**：prepare仅hash及只读预检；inspect仅库读取且输出“未核验当前文件字节”；revoke在明确展示/二次确认后D1事务，使用 `open_existing`（SQLite mode=rw）确保既有库消失时不创建替代库。只读事务关闭后再等交互，不能交互时长期占SQLite读锁。
- [ ] **5.6 跑绿测**：D2所有已实现文件及D1五文件，提交 `feat: add interactive local PDF metadata commands`。

## Task 6：真实终端、故障恢复及独立交付

**Files:** 新建 `test_trusted_metadata_pty.py`、`test_trusted_metadata_recovery.py`；更新README/功能目录/设计台账及本计划证据。

- [ ] **6.1 写PTY回归**：通过 `pty.openpty()` 和 `subprocess.Popen` 启动同解释器合成装配入口，stdin/stderr接slave，stdout单独PIPE；父进程select等待固定提示后发送确认，再限时wait。child的源码由测试写入tmp，仅显式构建DeploymentSpec并调用run_cli，不能调用production main绕过固定白名单。

```python
master, slave = pty.openpty()
child = subprocess.Popen([sys.executable, str(script), str(root)],
    stdin=slave, stderr=slave, stdout=subprocess.PIPE, env=os.environ.copy())
os.close(slave)
# select.select + os.read 在总deadline内等待 b'CONFIRM ' 提示；然后：
os.write(master, (f'CONFIRM {digest}\n').encode())
assert child.wait(timeout=10) == 0
assert child.stdout.read() == b''
```

测试中`script/root/digest`分别由临时合成部署、Task5同样的argv和hash构建；父进程自回显不计作child成功证据，最终直接查询D1库验证。另测EOF、非TTY production main零IO、环境/cwd无法改根、未知CLI参数拒绝和安全错误输出。禁用pytest第三方插件及遥测，PTY子进程继承同一禁网环境。

- [ ] **6.2 写崩溃回归**：child在D1 `create_asset`提交后、`confirm`调用前真实 `SIGKILL`，故障注入仅测试猴补丁，不增加生产参数；父进程验证pending，再运行原命令/相同operation并确认，断言单asset、单confirmed revision、每个成功operation单审计；另一个operation不得认领。再覆盖confirm提交后/输出前SIGKILL精确重放，以及只读预检后并发revision/locator变化、同hash身份冲突、锁超时、mkdir后DB初始化失败。
- [ ] **6.3 跑红绿并提交**：`run_test tests/unit/test_trusted_metadata_pty.py tests/unit/test_trusted_metadata_recovery.py -q`；无法可靠运行PTY/SIGKILL须报告阻塞，不静默skip算通过。提交 `test: verify metadata confirmation terminal and crash boundaries`。
- [ ] **6.4 导入/集成边界测试**：合成子进程安装import hook，若尝试导入server/RAG/ai_client即失败；导入新模块不得打开业务文件。检查git变更没有server/配置/索引修改。测试路径必须都是临时目录，不能读获批生产目录内容。
- [ ] **6.5 独立归档验收**：先提交实现，然后在 `mktemp` 目录 `git archive HEAD | tar -x`，新HOME/TMPDIR及禁网环境中运行：

```bash
run_test tests/unit/test_trusted_metadata_models.py \
 tests/unit/test_trusted_metadata_schema.py tests/unit/test_trusted_metadata_transactions.py \
 tests/unit/test_trusted_metadata_locators.py tests/unit/test_trusted_metadata_faults.py \
 tests/unit/test_trusted_metadata_files.py tests/unit/test_trusted_metadata_deployment.py \
 tests/unit/test_trusted_metadata_readonly.py tests/unit/test_trusted_metadata_preflight.py \
 tests/unit/test_trusted_metadata_cli.py tests/unit/test_trusted_metadata_pty.py \
 tests/unit/test_trusted_metadata_recovery.py -q
PYTHONPYCACHEPREFIX="$D/pycache" "$PY" -m compileall -q financial_report_fetcher
```

归档中重新定义第0节run_test，不复用旧cwd/PYTHONPATH。再运行 `git diff --check`，记录实际passed/skipped/失败与基线对比，不以文档检查替代运行验证。
- [ ] **6.6 文档与合入**：README列出模块入口、四子命令和真实登记需单独授权；功能目录更新D2路径/不变量/验证入口，仅合入时写已交付描述；登记D2已实现必须在main实际合入后填写真实SHA和命令结果。总体PDF来源任务仍未完成，D3/D4不升为已实现。合入前检查main脏/未跟踪项，不覆盖、清理或提交用户数据。
- [ ] **6.7 合入后复测与清理**：本地main独立归档跑同一聚焦套件；记录服务当前状态，D2无自动服务初始化且不运行真实CLI。可安全重启时按项目规则更新服务，否则说明未重启原因。删除已合入本地分支，含忽略数据worktree保留并detach；未获授权不push。全局任务台账在验证通过且合入后更新已完成。

## 7. 自审覆盖与实际证据

| 设计要求 | 任务 |
| --- | --- |
| 单文件流式hash、大小/对象类型、TOCTOU | 1、6 |
| 固定链接目标与权限、独立私有DB、不修改现有目录 | 2、6 |
| 只读/未知schema/零初始化 | 3、4 |
| 无猜测认领、精确重放和并发预检 | 4、5、6 |
| 四命令、TTY/有限确认、source/actor、输出安全 | 5、6 |
| pending崩溃、幂等审计、失败后保留 | 5、6 |
| 无真实读取、无RAG/模型/服务接线、独立归档 | 共同约束、6 |

当前证据：仅完成计划文件UTF-8、路径和空白静态检查；尚未编码、运行新增测试或交付命令。执行时将每个Task的真实红绿命令、退出码、提交和最终归档结果追加于此，不能提前勾选。
