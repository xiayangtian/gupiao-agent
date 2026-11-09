# B2 索引安全快照发布 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. 默认当前会话执行，不授权子代理。各任务提交只是内部检查点，不是可单独部署的功能。

**Goal:** 摄取失败不丢旧索引，查询、状态及重启只使用同一完整已发布版本。

**Architecture:** 保留既有 RagStore 门面，将新 Chroma 数据隔离到 `<store_path>/.snapshots-v2/chroma`，在该目录的兄弟文件 `active.json` 中一次发布集合名及完整 manifest。版本不可变，查询固定版本租约，写入跨进程互斥；旧数据仅显式离线导入，服务启动不迁移或删除真实索引。

**Tech Stack:** Python 3.12、ChromaDB 1.5.9、pytest、标准库文件锁/JSON/fsync；不新增模型或第三方依赖。

**Spec:** `../specs/2026-11-09-index-safety.md`；原总设计 `../specs/2026-11-09-core-reliability.md` 的 B2 部分。

**状态：** 用户已确认本计划，并确认保留 `/api/health` 的股票索引语义及使用隔离副本导入 legacy。实施中不得修改真实配置或索引，服务更新须遵循任务6的安全条件。

## Global Constraints

- 不读取或重建真实向量库；故障、迁移及性能样本均为临时合成数据，模型/来源调用禁网。
- 不将 Chroma 多次公开 API 调用视为一个事务；不宣称硬件断电强一致。
- 不自动选 orphan 或 fallback 至不匹配的旧 manifest；异常和 API 响应不泄露路径、文档内容或凭据。
- 不代替 D1–D5；范围过滤、source=pdf 补报证据契约不变。
- 不操作 8012、52005，不让两个服务并行写真实数据，不 push。
- 不用版本替换证明 PDF 完整性；PDF 下载及任务队列仍由阶段 C 处理。

## 固定协议与产品取舍（随本计划确认）

### 磁盘和版本

- v2 数据根：`<store_path>/.snapshots-v2/`。其中 `chroma/` 放所有 v2 集合，`active.json` 为唯一权威发布记录，`writer.lock` 为 OS 锁文件，`owned/` 保存本协议生成的集合登记记录。legacy 的 `chroma.sqlite3`、`manifest.json` 及集合不变。
- 空快照 `embedding_dimension=null` 且 `record_count=0`；第一次非空写入必须设置并冻结维度，不能为了初始化下载模型。非空快照维度必须为正整数。
- 描述文件 schema 1 必须包含 `generation`（UUID hex）、`parent_generation`、`collection`、`created_at`、`manifest`、`embedding_model`、`embedding_dimension`、`record_count`、`records_sha256`、`descriptor_sha256`。集合名仅允许 `gpv2_` + UUID hex；摘要使用 UTF-8 canonical JSON（sort_keys、紧凑分隔符、allow_nan=False）；descriptor 摘要不包含自身字段。记录摘要覆盖 ID、正文、规范化元数据和存储读回的向量，按 ID 排序，不用候选输入向量替代读回验证。
- `active.json` 内 manifest 是唯一权威，旧 `manifest.json` 不更新、不作为 v2 的第二个提交点。暂不导出新 manifest，以免旧程序误认为可写同一版本。
- 更新按报告/来源替换；所有未变记录分页拷贝已有 embedding。整个批次只发布一次；输入为空、重复 ID、错误 report_id/source、维度不符、非有限值全部拒绝，旧版不变。显式删除是独立操作，可发布零记录集合，不能与空提取混同。
- `ingest_all` 对每份报告各发布一次，维持原来逐报告结果与失败计数；不能把一次循环的多报告成功虚称跨报告事务。

### 默认资源限制

- 新配置 `rag.snapshot_batch_size=256`、`rag.snapshot_max_payload_bytes=2147483648`（2 GiB）、`rag.snapshot_min_free_bytes=1073741824`（1 GiB）、`rag.snapshot_copy_timeout_seconds=120`。整数须为正，batch_size 上限 1000；非法配置拒绝，不静默截断。
- payload 上限统计候选 documents UTF-8 + canonical metadata + embeddings float32 字节总和；这不是 Chroma 实际磁盘上限。构建前需可用空间不少于 `min_free + 3 * estimated_payload`，构建每批重新检查 min_free；预估不充分仍需捕获 ENOSPC 并保留旧版本。
- copy timeout 检查在每批前后，不能声称可中断一个阻塞中的 Chroma 调用。候选失败不影响旧查询；磁盘不足或清理失败不得靠删除 legacy/活动版本腾空间。
- 每次写入前回收可证明安全的协议集合，仅保留 active、其上一成功版及有读租约的退役版；存在本进程活跃旧读租约且无法满足上限时拒绝本次更新。上一成功版保留不用于自动回退。未知/未登记集合不自动删；登记已 fsync 的未发布候选可在持锁重启时验证归属后清理。
- 每个 owned 登记在创建集合之前落盘，候选校验完成后同样以原子替换持久化完整 descriptor，active 的 parent_generation 因而可定位上一成功版本。登记缺失、歧义或摘要不符则拒绝 GC；不能仅按集合名前缀推断拥有权。
- GC 不与发布成功语义混淆；发布后回收失败只报维护警告，下一次写入若仍不满足资源限制则拒绝。

### 单进程读与跨进程写

- 按规范化 v2 路径共享进程内 registry、RLock 和版本租约。持有该路径的 OS 独占 owner 锁直到显式 close；第二个进程启动相同 v2 路径拒绝打开，不能在 CLI status 中绕过。这样可证明本进程租约覆盖全部读者，避免另一个进程仍读旧集合而被 GC。
- Web 持有存储时，CLI ingest/status/chat 对同一路径明确提示“索引正被其他进程使用”；用户应通过 Web API 操作，或停服务后使用 CLI。不增加跨进程只读特例。
- macOS/Linux 使用 flock；Windows 用 msvcrt 非阻塞独占锁并提供独立单测；不支持的环境安全拒绝，不以 PID 文本代替 OS 锁。锁文件不 unlink 以免 inode 替换；拒绝文件本身符号链接，用已解析父目录定位，已有项目 data 目录链接不因此一律拒绝。
- 所有读取固定一次 descriptor，释放租约前不得跨 generation 合并结果。单次 query/count/list/status 固定版本，不承诺连续两个独立 API 请求不跨版本。

### legacy 与部署

- 服务启动不得 create 空 legacy 集合或调用破坏性 `_migrate_identity_version`。Chroma PersistentClient 没有在当前探针中被证明完全只读，因此无 v2 发布记录时不打开 legacy Chroma，仅返回 `legacy_readonly` 状态，拒绝查询和写入，保留原始文件；identity_version 不是 2 时也不自动删旧季度。缺失/坏 manifest 不当空库。仅显式离线 snapshot-init 允许打开隔离副本中的 legacy 客户端，绝不对原路径启动 Chroma 客户端。副本可以发生 Chroma 内部元数据变更；原目录始终不得修改。
- 所有 legacy 写操作返回安全的“需离线启用快照存储”；auto_ingest 返回失败，不能返回成功或把旧 PDF 索引冒充本次新摄取证据。`legacy_readonly` 仅表示文件保留且禁止变更，不承诺可检索；RAG 独立状态端点仅在真正 active 且完成校验时报告就绪。`/api/health` 的 `index_ready` 维持原有 `stock_index.is_ready` 语义，不由 RAG 状态控制。
- 新 CLI `rag snapshot-init --confirm-offline` 为唯一 legacy 导入/空库初始化入口，必须在服务关闭、用户另行明确授权后执行。本任务不在真实数据上运行该命令。导入前后核对原 legacy 文件树摘要一致；确认源目录不存在活动写入者后制作完整隔离副本，仅对副本调用 Chroma。若无法证明源一致或获取足够空间则拒绝导入；旧配置无法证明 embedding 身份，须显式 `--embedding-model <id>` 与配置相同，提示这是操作员声明而非来源验证。未知维度或无法证明一致时拒绝。
- v2 Chroma 路径与旧程序的 root Chroma 路径隔离：旧程序即使再次写 legacy，也不能直接污染活动 v2；不得自动把 legacy 的后来变化合回 v2。旧程序降级启动只会看见陈旧 legacy，README 必须警告不支持直接代码回滚。
- 新路径/空库也须显式 snapshot-init，不在 import/startup 隐式初始化；无 v2 时不创建 owner 锁目录或 Chroma 文件。已有 v2 才按 owner 锁协议打开，关闭后保留锁文件。旧生产索引仅保留，不修复、不迁移；本次上线后若仍需 snapshot-init，应如实报告尚未启用。

## 文件职责与接口

新增文件：
- `financial_report_fetcher/rag/snapshot.py`：描述文件校验、锁、路径、发布及 GC，不能调用模型或 PDF 解析器。
- `financial_report_fetcher/rag/snapshot_models.py`：不可变版本记录、资源限制和异常。
- `tests/unit/test_rag_snapshot.py`：协议/故障注入/并发/子进程。
- `tests/unit/test_rag_snapshot_init.py`：legacy 初始化和拒绝自动迁移。
- `tests/unit/test_rag_config.py`：新增资源限制配置测试（当前项目尚无此文件）。
- `scripts/benchmark_rag_snapshot.py`：仅合成向量性能探针，禁止默认读取项目数据。

修改文件：
- `rag/store.py`：版本租约、按版本检索、准备 embedding 和批量复制；既有 query 返回结构不变。
- `rag/ingest.py`：每个写入口构造完整新 manifest，再与向量一起发布；消除 delete-before-build 与 `_save_manifest` 的第二提交。
- `rag/config.py`、`financial_report_fetcher/__main__.py`：资源配置、离线 snapshot-init、CLI 错误及 close。
- `webapp/server.py`：安全错误及生命周期 close，索引状态真实反映未启用/不可用。
- `tests/unit/test_rag_store.py`、`test_rag_ingest.py`、`test_rag_cli.py`、`test_server_api.py`：适配临时初始化夹具，旧安全契约不改弱。
- `README.md`、`docs/startup.md`、`docs/FEATURE-CATALOG.md`、`docs/superpowers/DESIGN-REGISTRY.md`：兼容性、运行方式与实际证据。

接口先固定如下，避免多个层各自写一份 manifest：

```python
@dataclass(frozen=True)
class SnapshotLimits:
    batch_size: int = 256
    max_payload_bytes: int = 2147483648
    min_free_bytes: int = 1073741824
    copy_timeout_seconds: int = 120

class SnapshotUnavailableError(RuntimeError): pass
class SnapshotBusyError(SnapshotUnavailableError): pass
class SnapshotWriteError(SnapshotUnavailableError): pass

# snapshot.py
class SnapshotCoordinator:
    def __init__(self, root: str, *, limits: SnapshotLimits): ...
    def read(self) -> ContextManager[SnapshotDescriptor]: ...
    def publish(self, descriptor: SnapshotDescriptor) -> None: ...
    def close(self) -> None: ...

# store.py；PreparedReplacement 是本次冻结的新 chunk/embedding 记录，不写磁盘。
class RagStore:
    def prepare_replacement(self, chunks: list[Chunk], *, report_id: str,
                            source: str | None) -> PreparedReplacement: ...
    def replace(self, prepared: PreparedReplacement, *, manifest: dict) -> None: ...
    def remove(self, report_ids: list[str], *, source: str | None,
               manifest: dict) -> None: ...
    def read_manifest(self) -> dict: ...
    def initialize_snapshot(self, *, confirm_offline: bool, embedding_model: str) -> None: ...
    def close(self) -> None: ...
```

`SnapshotDescriptor` 在 snapshot_models.py 定义为上文磁盘 schema 字段的不可变 dataclass，manifest 对外返回深拷贝；`PreparedReplacement` 包含 report_id、source、records、embedding_model、embedding_dimension、input_digest。类型均不暴露真实路径到 API。原 `upsert/delete_*` 仅作为内部测试/兼容门面，不允许无 manifest 发布；产品所有调用改用 replace/remove，绕过则抛 SnapshotWriteError。

## 执行环境与聚焦命令

确认计划后基于最新 main 创建独立 `fix/rag-snapshot-publish` 分支。先核对 main 是否偏离 `46c643c`；若核心接口或设计发生冲突暂停更新计划。使用现有已验证解释器，不重新安装依赖、不启动真实数据服务。

```bash
RUNTIME="$HOME/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options/.venv/bin/python"
SANDBOX_HOME=$(mktemp -d /tmp/gp-snapshot-home-XXXXXX)
mkdir -p "$SANDBOX_HOME/tmp"
sandbox-exec -p '(version 1) (allow default) (deny network*)' \
  env HOME="$SANDBOX_HOME" TMPDIR="$SANDBOX_HOME/tmp" \
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD" \
  INVESTMENT_NEWS_SCHEDULER_ENABLED=0 \
  "$RUNTIME" -m pytest -p no:cacheprovider tests/unit/test_rag_snapshot.py -q
```

后续每个 Run 均复用此命令的禁网前缀及独立源码 cwd，只替换 pytest 节点。macOS 不支持的 Windows 分支使用 mocked OS 锁单测，真实 Windows 尚未验证必须披露。

## Task 1：发布协议、所有权及读租约

**Files:** snapshot_models.py、snapshot.py、test_rag_snapshot.py。

- [ ] 先写红灯测试：owner 锁第二进程拒绝、相同进程 registry 复用；active 描述含非法字段/摘要/集合名/重复 key/NaN/符号链接时拒绝；不能生成新空集合掩盖坏记录。

```python
def test_corrupt_descriptor_never_falls_back(tmp_path):
    root = tmp_path / '.snapshots-v2'
    root.mkdir()
    (root / 'active.json').write_text('{broken', encoding='utf-8')
    with pytest.raises(SnapshotUnavailableError):
        with SnapshotCoordinator(str(root), limits=SnapshotLimits()).read():
            pass
```

- [ ] Run `test_rag_snapshot.py -k 'descriptor or owner or lease'`，确认失败来自未实现协议，不是夹具错误。
- [ ] 实现不可变模型和字段白名单、canonical JSON 摘要、锁 registry/refcount/close；租约上下文退出可靠释放。发布顺序固定为候选验证完成→写同目录临时 active→flush/fsync→replace→目录 fsync→读回确认→进程内指针同步。
- [ ] 故障插入文件写、fsync、replace、目录 fsync：replace 前失败保留旧 active；replace 后失败重新判定 commit，确认新记录则报告已发布并提示耐久性未知，不能抛普通未提交错误导致上层重复写；无法判定时 coordinator poisoned，所有写拒绝、不能读混合状态。
- [ ] Run 同节点全部通过并 `git diff --check` 后提交 `feat: add snapshot publication protocol`。不得单独合入部署。

## Task 2：构建、复制、校验与有界回收

**Files:** store.py、snapshot.py、test_rag_snapshot.py、test_rag_store.py。

- [ ] 红灯：旧库 A+B，更新 A 新内容；新 embedding 失败、中途复制批次失败、校验失败都保持旧 A+B 和其状态，B 的 embedding 从未重新计算。

```python
def test_embedding_failure_keeps_published_version(initialized_store):
    store, embedder, old_generation, chunks = initialized_store
    embedder.fail = True
    with pytest.raises(RuntimeError):
        store.prepare_replacement(chunks, report_id=chunks[0].report_id, source='pdf')
    assert store.read_manifest()['__generation__'] == old_generation
    assert store.count_source_chunks(chunks[0].report_id, 'pdf') > 0
```

夹具 initialized_store 必须用 tmp_path、固定三维 embedding，先 snapshot-init，再通过 replace 提交旧版；测试读取的 manifest 保留只读派生 `__generation__`，磁盘业务 manifest 不重复写此字段。

- [ ] Run `test_rag_snapshot.py -k 'replacement or embedding or copying or validation or gc'` 先确认红灯。
- [ ] 实现 prepare 输入验证、已有 embedding 分页读取与候选分批 upsert、候选内容完整读回摘要、错误类型；不通过查询 top_k 验证全库。新内容准备失败前不创建候选；创建前持久 owned 记录，允许安全识别部分候选。
- [ ] 实现 read lease 固定版本的 query/count/list/source_count 及 manifest 读取；继承所有 where/report_id 条件。查询产生输出前完成固定集合读取；禁止复制期间切到半成品。
- [ ] GC 只在 owner 锁持有时依据 owned 记录及 lease 回收；受控 previous 版本至少保留一版；未知集合、legacy 永不删。测试持旧租约可读、不持旧租约才回收、GC 失败不能改 active。
- [ ] Run `test_rag_snapshot.py test_rag_store.py` 全通过，提交 `feat: stage immutable vector snapshots`。

## Task 3：摄取、删除、manifest 和 legacy 初始化闭合

**Files:** ingest.py、__main__.py、test_rag_ingest.py、test_rag_snapshot_init.py、test_rag_cli.py。

- [ ] 为 ingest_one/ingest_file 的解析、embedding、manifest 发布失败各写红灯；新增“直接 ingest_one 必须持久化，重开后同内容跳过”。当前 CLI 只调用 ingest_one，必须修正不能只修 ingest_pdf。
- [ ] 测试单来源替换保留另一来源、删除仅删对应来源、全部删除仍是有效空快照；空提取不等于删除。auto_ingest_pdf 失败必须 False，不能用旧索引为本次摄取背书。
- [ ] Run `test_rag_ingest.py test_rag_snapshot_init.py test_rag_cli.py`，记录失败证据。
- [ ] 用 store.read_manifest 获取本次基线，prepare 完成后构造深拷贝 manifest，replace/remove 原子发布；只有 commit 确认后刷新服务内状态；`_save_manifest` 不再写旧文件；ingest_all 每报告发布，任一失败不影响其他已成功报告。
- [ ] 移除启动时季度物理删除。版本 1 legacy 只读时拒绝提供不能证明身份安全的索引；snapshot-init 在候选内滤除旧 quarterly，描述文件加入既有 migration warning，不删除 legacy 向量/PDF。
- [ ] CLI 新增 snapshot-init 参数；未 confirm-offline 不启动 Chroma 写入、不创建 v2 目录；有 legacy 时校验前后摘要及操作员 embedding 声明。新格式活动记录存在时命令幂等拒绝再次初始化，不覆盖现有 generation。
- [ ] 测试目录未初始化/坏 manifest/旧版本/legacy 同时被修改/第二 owner 均拒绝；对隔离副本以外的原文件计算摘要，导入前后必须一致；副本允许 Chroma 元数据变更。v2 导入结果使用复制 embedding，不触发模型下载。
- [ ] Run 上述三个文件及 snapshot/store 全通过，提交 `fix: publish ingestion and manifest together`。

## Task 4：Web/CLI 配置、生命周期与安全错误

**Files:** config.py、server.py、__main__.py、test_rag_config.py、test_server_api.py、test_rag_cli.py。

- [ ] 为资源默认值/非法值、Web 未启用/锁冲突/损坏活动版本/空间不足编写 red 测试；报告查询不能暴露 legacy 路径或内部异常正文；API 以固定503说明索引不可用，不返回假成功。
- [ ] Run `test_rag_config.py test_rag_cli.py` 及 server 中 snapshot/ingest/supplement 节点，确认红灯。
- [ ] Web/CLI 构造传 SnapshotLimits 与 embedding_model；startup 只打开合法活动版本或安全 legacy 只读，关闭/异常初始化时释放 RagStore owner 锁；协调在途摄取退出后才 close。不能仅设置 rag_store=None 遗漏已创建 owner。
- [ ] Web 修改路由在调任务前校验 writable；启动不能触发 snapshot-init；同步/后台错误不回显敏感信息，任务状态为失败而非完成。RAG 状态新增 `snapshot_mode`（legacy_readonly/active/uninitialized/unavailable）、`generation`、`writable`、`ready`；`/api/health` 的 `index_ready` 仍完全由 `stock_index.is_ready` 决定，不混入 RAG 状态。
- [ ] Run 配置、CLI、摄取、补报、RAG 分析/QA 直接影响范围测试；原失败逐项与本次 main 基线核对，新增失败不得排除。
- [ ] 全通过后提交 `feat: wire safe snapshot lifecycle into rag entrypoints`。

## Task 5：崩溃、并发、容量与平台门禁

**Files:** test_rag_snapshot.py、test_rag_snapshot_init.py、scripts/benchmark_rag_snapshot.py。

- [ ] 新增子进程进度钩子（测试注入 callable，不增加生产环境变量后门）：候选创建、部分写入、replace前、replace后四个点父进程 SIGKILL，重新打开检查只选择已发布版本，无模型/网络。
- [ ] 并发线程持续 query/status，在写入屏障两侧验证每次调用属于一个完整 generation；任何旧租约未释放时其集合不可删除。
- [ ] 空间不足、payload 超限、复制超时、GC异常在确定性 fake clock/disk_usage 下拒绝；描述文件不变，旧数据可读。Windows 锁 mock 异常/释放与 macOS真实子进程竞争分别覆盖。
- [ ] Run `test_rag_snapshot.py test_rag_snapshot_init.py`，不得用 sleep 代替阶段屏障或把零命中采样当成功。
- [ ] 性能脚本只接受新建输出目录，固定种子合成 1000/10000 条 768维、每条约800个中文字符；旧库写入准备不计入更新耗时；记录更新1份报告的复制耗时、峰值RSS、payload与磁盘前后差异（macOS报告 ru_maxrss 字节，Linux换算）。命令：`python scripts/benchmark_rag_snapshot.py --records 10000 --dimensions 768 --output /tmp/<新建目录>`；不允许从 config 读取数据路径。
- [ ] 记录全量10k更新不得超默认120秒，GC后最多 active+previous 两个无租约成功版本；空闲回收前每个更旧generation都必须满足安全条件。资源测量超默认上限或超过预期时暂停，不通过擅改门槛制造通过；真实百万级容量未验证必须披露。
- [ ] 验证崩溃发生在发布后且 Chroma 无法打开时只能 unavailable，不自动回滚；描述中完整性摘要可检测合成篡改，但不宣称能够覆盖硬盘断电。
- [ ] 提交 `test: verify snapshot failure and recovery boundaries`。

## Task 6：交付检查、文档、合入与安全服务更新

**Files:** README.md、docs/startup.md、FEATURE-CATALOG.md、DESIGN-REGISTRY.md。

- [ ] 明确记录 legacy只读、离线启用、同路径CLI/服务互斥、2GiB payload与1GiB余量、120秒批次边界超时、回滚不支持及额外空间成本。不得把未执行真实初始化写成生产已启用。
- [ ] 使用分支代码提交短SHA更新功能目录；设计台账在验证合入前保持实施中；检查产品写入无 direct `_collection`/delete-before-build/独立 manifest 保存旁路。
- [ ] 聚焦全文件回归：snapshot、snapshot-init、store、ingest、config、CLI、QA、analysis、reranker；服务器指定摄取和补报节点及已受影响生命周期节点。先记录main基线失败，不默认全项目测试或宽泛浏览器矩阵。
- [ ] `git diff --check`，在临时 archive `python -m compileall -q financial_report_fetcher webapp`；检查主工作区用户文件不与合入冲突，不纳入任何真实配置/数据/报告/产物。
- [ ] 仅上述验证通过后合入本地main；合入后独立归档重跑同节点，记录准确passed/failed/deselected，不用旧工作区结果代替。
- [ ] 安全更新8000前核验PID、在途任务、配置及数据目录；无法无副作用启动（例如资源限制不兼容）时停止并说明。新版本不得自动迁移或建立真实快照。服务健康200但legacy未启用时分别明确股票 `index_ready` 和 RAG `ready`/`writable` 实际值；禁止真实snapshot-init。
- [ ] 阶段B2标已实现仅表示代码及合成门禁完成，生产迁移未执行作为独立事项；记录合入SHA和所有适用验证，再完成TASK-20261109-006。B/C总体任务不因此标完成；阶段C尚未实现。
- [ ] 删除已合入本地功能分支；worktree有用户文件或未跟踪/忽略产物则detach保留并说明，不push。

## 暂停条件

- Chroma读回向量与摘要不稳定、不能固定版本租约、跨进程锁无法保证、无法可靠防止旧代码污染v2、无法同时发布manifest与集合、GC无法证明安全，任一发生都先停止，不降级为先删后写。
- 需要修改真实配置、初始化/重建真实索引、清除旧数据或改变资源/兼容门槛时单独说明并确认，不把本计划当作生产迁移授权。
- 发现超出本任务的scope/evidence回归、用户数据问题或main冲突，不通过忽略测试或清理文件绕开。

## 计划自查：设计覆盖

| 设计要求 | 对应任务 |
| --- | --- |
| 构建失败不删旧版、集合与manifest单一提交 | 1–3 |
| 发布后异常辨别、读租约、重启不猜版本 | 1、2、5 |
| 全部写入口与source/report_id契约 | 2–4 |
| Web/CLI互斥、legacy隔离、启动无迁移 | 1、3、4 |
| 空间限制、未知集合不删、有界GC | 2、5 |
| 合成规模、平台与断电验证边界 | 5、6 |
| 保护真实数据、集成证据、B2不替代D1–D5 | 3、6 |

自查已发现并修正：`test_rag_config.py` 当前不存在，列入新增；空快照维度允许 null；Chroma原生客户端未证明只读，无v2时不打开legacy、只报告不可用状态；previous descriptor须随owned登记持久化，不能仅靠集合名前缀回收。用户已确认本计划及两项修正；当前无产品测试通过声明。
