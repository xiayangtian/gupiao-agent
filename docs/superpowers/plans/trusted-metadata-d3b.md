# D3b：页级候选构建 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans 逐项执行。仅当前会话，不使用子代理。Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 从显式传入的安全 PDF fd 生成有界、可独立验证的单物理页候选 chunk 与本地文档向量；不发布、注册或查询索引。

**Architecture:** 稳定副本 → 受限原生 PDF 解析 → 单页切片 → 受限本地 Qwen 文档编码 → 候选内容校验。候选目录只是 staging，不是可信发布凭证；D3c 才校验其物理封存并连接 D3a 权威。新内核不初始化旧 RAG、不自动迁移 schema、不提供生产入口。

**Tech Stack:** Python 标准库、已安装 pypdf、现有本地 Qwen/SentenceTransformer 编码器；pytest。无新增依赖、无模型下载、无 OCR 或网络调用。

**Spec:** `docs/superpowers/specs/trusted-metadata-d3.md`。D3a 已合入 `2db1332`，本计划独立待确认。

## Global Constraints

- 不读取真实 PDF、模型权重、配置、索引或登记库；实施与验收仅临时合成 PDF/模型替身。用户确认方案 1：pytest 主进程不套外层 sandbox；worker 仍由 OS sandbox 强制禁网并实际负向验证。pytest 主进程自身没有 OS 网络隔离，必须使用合成替身、阻断相关网络 API 并如实披露，不能声称整体进程 OS 禁网。真实模型质量与吞吐不在本次验收中证明。
- 不修改现有 RAG 的 active.json、collection、manifest、分块、Qwen 查询指令或服务配置；不接 CLI、HTTP、Web、研究图、D3a record_publication 或 D4 运行。
- 候选包含 PDF 原文、页文本及向量，是私有数据；目录 0700、文件 0600，不写普通日志、测试失败消息或仓库，不上传外部。
- 输入沿用 D2 单文件 no-follow fd 与 100 MiB 上限；不接受文件名推导出的 report_id 作为身份。不能将 DocumentExtractor 的业务路径重开当作稳定字节读取。
- 只做原生文本、一个 chunk 一个物理页；没有确切页来源即不输出。页号从 1 起，不使用印刷页号替换物理页。
- 不自动重试解析/embedding，不自动清理未知或失败 staging，不恢复半成品、不自动向量复用；失败不得生成合格候选凭证。
- 权限、资源限制或离线保障不满足则拒绝，不能悄悄回退外部服务或无界同进程执行。
- 无子代理、无真实迁移、不 push。计划确认后再创建独立实施分支，以 TDD 执行。

## 0. 已核验接口与可复用边界

- `trusted_metadata_files.py`：`OpenPdf(root_fd,file_fd,basename,stamp)`、`open_pdf`、`hash_open_pdf`、`recheck_pdf`。保持原 fd 到候选完成，最后重检；D3c 负责在权威提交前再次检查源路径/声明。
- `rag/qwen_embedding.py:QwenEmbedder`：`embed_documents(texts)` 无查询前缀，固定 revision、1024 维，离线加载并归一化；`_encode` 另有一次合成 probe。不能将 `_probe_complete`、state 或实例字段当作实际权重校验凭证。
- `rag/model_assets.py:verify_qwen_model` 校验权重、tokenizer 与配置；`prepare_qwen_model` 会联网，D3b 禁止调用。现有验证允许缓存链接，因此只复用其内容校验，不把它当作目录安全门。
- `evidence/document.py` 的逐页抽取保留理念可复用，但会按路径重开并另算 hash，不直接调用；旧章节 chunk 的 start_page 标签不能升信。
- D3a PublishRequest 的 descriptor_digest 只能由 D3c 封存校验后填写。本阶段 BuildBinding 不包含 descriptor_digest，避免先构造虚假的已验证发布请求。

## 1. 文件与契约

| 路径 | 职责 |
| --- | --- |
| `financial_report_fetcher/trusted_index_candidate_models.py`（新） | binding、limits、page/chunk/manifest、错误及规范 JSON |
| `financial_report_fetcher/trusted_index_copy.py`（新） | 同 fd 有界复制与副本摘要，私有 workspace 验证 |
| `financial_report_fetcher/trusted_index_worker.py`（新） | 内部 parser/embedding 子进程入口及受限文件协议，无生产命令 |
| `financial_report_fetcher/trusted_index_process.py`（新） | 子进程 deadline、资源约束、离线执行和进程组终止 |
| `financial_report_fetcher/trusted_index_page_chunks.py`（新） | 原生页质量和同页字符切片，纯函数 |
| `financial_report_fetcher/trusted_index_document_embed.py`（新） | 固定本地资产校验和 Qwen 文档编码 adapter，惰性 import |
| `financial_report_fetcher/trusted_index_candidate.py`（新） | 编排、JSONL/向量校验、输出 candidate manifest |
| `tests/unit/trusted_candidate_fixtures.py`（新） | 合成 PDF、安全 fd/workspace、fake worker/embedder |
| `tests/unit/test_trusted_candidate_{models,copy,process,pages,embed,build}.py`（新） | 各职责聚焦测试 |

不重构既有代码；仅在必须共享常量时导入现有 qwen/model_assets 模块。外部资源不得在 import 或构造器中读取。

### 1.1 类型与函数签名

以下 dataclass 均 frozen，所有数值拒绝 bool，解码拒绝额外/重复字段和非规范值。JSON 使用排序键、ASCII 转义、紧凑分隔、allow_nan=False；digest 均为 `sha256:` 加小写 hex。

```python
@dataclass(frozen=True)
class BuildBinding:
    asset_id: str
    pdf_hash: str
    metadata_revision: int
    basename: str
    locator_version: int
    generation: str

@dataclass(frozen=True)
class BuildLimits:
    max_pdf_bytes: int = 104857600
    max_pages: int = 2000
    max_page_chars: int = 200000
    max_total_chars: int = 10000000
    max_chunks: int = 20000
    max_candidate_bytes: int = 536870912
    min_free_bytes: int = 1073741824
    chunk_chars: int = 800
    overlap_chars: int = 100
    batch_size: int = 4
    parse_seconds: int = 60
    embed_seconds: int = 300
    total_seconds: int = 420

@dataclass(frozen=True)
class PageText:
    physical_page: int
    text: str
    text_digest: str
    status: str  # native / blank / low_quality

@dataclass(frozen=True)
class PageChunk:
    chunk_id: str
    physical_page: int
    start: int
    end: int
    text: str
    text_digest: str
    page_text_digest: str

@dataclass(frozen=True)
class CandidateResult:
    binding: BuildBinding
    workspace: Path
    manifest_digest: str
    page_count: int
    chunk_count: int
```

BuildBinding asset/generation 为 32 小写 hex，revision/locator 为正整数，basename 沿用 D2 拒绝控制字符；pdf_hash 必须匹配副本。BuildLimits 不允许超过上述硬上限（min_free_bytes 不得低于 1 GiB），只允许测试/调用者调小；总时间须大于阶段时间且 overlap < chunk_chars，batch_size 1–4。参数都是受信任内部装配，不新增生产自定义根目录。

CandidateManifest（规范 dict，不新增任意可扩展字段）包含 schema_version=1、state=`candidate_only`、binding、parser_identity、chunker_identity、embedding_identity、embedding_dimension=1024、page_count、native/blank/low_quality 页数量、chunk_count、source_blob_digest、pages_digest、chunks_digest、vectors_digest、records_digest、limits。manifest 自身 digest 通过规范 bytes 计算，不内嵌自身摘要。无时间戳参与 chunk ID；相同 generation/binding/内容可复验，新的 generation 产生不同 chunk ID。

错误类 `CandidateValidationError`、`CandidateUnsafePath`、`CandidateSourceChanged`、`CandidateResourceLimit`、`CandidateWorkerError`、`CandidateUnavailable` 均定义于 candidate_models；错误消息仅固定码，不包含 PDF、路径、stdout/stderr 原文。

除 build_candidate 外，所有有 IO 的 `copy_pdf`、`run_worker`、`embed_candidate`、`verify_candidate` 接口额外接受 keyword-only `deadline: float | None = None`。None 仅用于独立步骤测试/调用时建立本阶段上限；build_candidate 必须传入同一个 monotonic 总截止，run_worker 取阶段上限与剩余总预算的较小值。不得用延长 deadline 的方式恢复或重试。

### 1.2 单页与记录格式

- pages.jsonl：按 physical_page 升序，每行 page/text/digest/status。文本仅将 CRLF/CR 转 LF，其他字符不 NFC、不 strip、不重排；offset 指向该精确字符串的 Unicode 字符位置。parser identity 绑定 pypdf 精确版本、extract_text 默认参数、换行规范版本和质量规则版本。
- quality-v1：空或全空白页为 blank；少于 32 个非空白字符，或替换字符 U+FFFD 与不允许控制字符占比 >5% 为 low_quality；允许 LF/TAB。其他 native。该规则只是覆盖标记，不宣称语义可靠；不自动解析表格。
- 每 native 页按 800 字符滑窗、100 字符重叠独立切片；空白窗口不输出。`chunk.text == page.text[start:end]`、`0 <= start < end <= len(page.text)` 必须逐条验证。chunk ID 为规范 JSON 对完整 binding/page/start/end/page_digest/text_digest/chunker_identity 计算的 SHA-256（无路径身份）。
- chunks.jsonl：每行完整 binding、source=pdf、chunk 字段、parser/chunker identity；按物理页与 start 稳定排序，不接受跨页拼接。
- vectors.jsonl：每行 chunk_id 与 1024 维归一化向量，JSON 有限 float，顺序与 chunks 一致。严禁 NaN/Inf/bool、数量不匹配、零向量；余弦归一化容差 1e-5。所有 JSONL reader 先以有界 readline(8 MiB + 1) 检查单行长度，再解码；文件及累计 bytes 受 max_candidate_bytes 约束，不使用无界 read_text/readlines 处理候选。
- records_digest：按顺序对每个规范化 `(chunk_record, vector_record)` length-prefix bytes 累积 SHA-256；文件 digest 同时计算实际完整文件 bytes，空文件不得伪造合格索引。

## Task 1：类型、页规则与同页切片（纯函数）

**Files:** candidate_models、page_chunks、models/pages tests、fixtures。

**Interfaces:** `classify_page(physical_page:int,text:str)->PageText`；`chunk_page(binding:BuildBinding,page:PageText,limits:BuildLimits)->tuple[PageChunk,...]`；`canonical_bytes(value:dict)->bytes`。

- [ ] **1.1 写红测**：跨页章节、页标签不同于真实页、重复页眉、空白页、短文本、U+FFFD、超限字符、尾部覆盖、同页 overlap 及 ID 绑定。fixture 的 synthetic_binding 为临时合成标识，不依赖真实登记库。

```python
def test_chunks_are_exact_single_page_slices(synthetic_binding):
    limits = BuildLimits(chunk_chars=80, overlap_chars=10)
    one = classify_page(1, 'FIRST PAGE ONLY. ' * 20)
    two = classify_page(2, 'SECOND PAGE ONLY. ' * 20)
    for page in (one, two):
        chunks = chunk_page(synthetic_binding, page, limits)
        assert chunks
        assert chunks[-1].end == len(page.text)
        for chunk in chunks:
            assert chunk.physical_page == page.physical_page
            assert chunk.text == page.text[chunk.start:chunk.end]
            assert chunk.page_text_digest == page.text_digest
```

- [ ] **1.2 跑红测**：`run_test tests/unit/test_trusted_candidate_models.py tests/unit/test_trusted_candidate_pages.py -q`。补最小接口后确认跨页/偏移断言实际失败，而不是停留在 import 错误。
- [ ] **1.3 实现**：页规则和区间纯函数，不调用现有章节分块。页超限整体拒绝；generation/hash/revision 等变更必须改变 chunk ID。blank/low_quality 页不产生 chunk，但保留 PageText 与覆盖状态。
- [ ] **1.4 绿测、D3a models 回归及提交**：`feat: define exact page candidate contracts`。

## Task 2：固定字节与私有候选 workspace

**Files:** copy、copy tests。

**Interfaces:** `copy_pdf(opened:OpenPdf,*,workspace:Path,binding:BuildBinding,limits:BuildLimits)->Path`，返回 `workspace/source.pdf`；`verify_workspace(workspace:Path)->None`。workspace 必须由调用方显式建立、空、0700、uid 所有，祖先无链接且非 group/world 可写；不创建生产目录。

- [ ] **2.1 写红测**：源链接/硬链接由 D2 拒绝；复制期间 append/替换、hash 不匹配、workspace 链接/0755/已有文件、空间不足/大小超限必须失败；拒绝时无 manifest。copy 结束之后替换源，最终编排也必须拒绝。

```python
def test_copy_uses_opened_bytes(opened_pdf, workspace, synthetic_binding):
    target = copy_pdf(opened_pdf, workspace=workspace,
                      binding=synthetic_binding, limits=BuildLimits())
    assert target.name == 'source.pdf'
    assert target.stat().st_mode & 0o777 == 0o600
    assert 'sha256:' + hashlib.sha256(target.read_bytes()).hexdigest() == synthetic_binding.pdf_hash
```

- [ ] **2.2 跑红测**：copy tests；大小测试调小 limits，不生成巨大或真实 PDF。
- [ ] **2.3 实现**：固定 dir_fd，以 O_EXCL/O_NOFOLLOW 创建 source.pdf；65536 字节分块从 OpenPdf.file_fd 读取，逐块预算/时间/hash 检查，复制完成校验 byte count、源 fd stamp/hash 与绑定；fsync 并同 fd 重读副本摘要。workspace/source 单硬链接与 uid/mode 检查。无自动删除失败文件，失败目录不会带成功 manifest。其他步骤只读取 source.pdf，不重开业务路径。
- [ ] **2.4 绿测与提交**：加 D2 files/deployment 回归；`feat: copy explicit PDF bytes into private candidate workspace`。

## Task 3：受限子进程与逐页原生解析

**Files:** process、worker、process tests。

**Interfaces:** `run_worker(*,kind:str,workspace:Path,limits:BuildLimits,model_path:Path|None=None)->None`（kind 仅 parse/embed）；worker 内 `parse_source(workspace:Path,limits:BuildLimits)->None`；`run_worker` 是受信任内部接口，不向用户暴露任意脚本/参数。parse 生成 pages.jsonl，不产 manifest。worker 从最多 16 KiB 的严格参数 JSON 读取 kind/limits/model_path；固定输入/输出文件名，拒绝额外键，不接受任意 module/callable/命令路径。配置文件是临时内部协议，成功后移除，不包含报告正文或凭证；生产不提供 fake worker 参数。

- [ ] **3.1 写红测**：真实合成多页 PDF 的页数与阅读器一致，不能信任 PDF PageLabels；损坏/加密 PDF 拒绝；空/全低质量 PDF 无 native chunk。慢 worker、过量 stdout/stderr、超限输出、超 RSS、父级取消、worker SIGKILL 必须停止子进程且无 manifest。
- [ ] **3.2 子进程协议与约束**：固定同解释器、固定模块，无 shell，start_new_session=True。stdin=DEVNULL，stdout/stderr 由父级通过非阻塞有界管道写入 workspace 内 0600 诊断文件，合计严格不超过 1 MiB；超限截断并终止进程组。父级只保留固定失败分类，不解析或对外转存原文；诊断文件不属于成功内容且返回前关闭，失败可保留私有目录。worker RLIMIT_CORE=0、RLIMIT_NOFILE=64、RLIMIT_FSIZE=512 MiB；parse RLIMIT_CPU=60 秒、embed RLIMIT_CPU=300 秒。parse RSS watchdog 上限 1 GiB，embed 上限 6 GiB；阶段壁钟分别 60/300 秒，总壁钟 420 秒。

Linux 用 `/proc`、macOS 用系统 `ps` 读取工作进程组 RSS，100 ms 轮询；不得调用 agent 轮询来替代产品内 watchdog。RSS 检测是采样后 kill 而非严格预分配内存保证，可能瞬时超过阈值；不能声称具备 cgroup 硬内存隔离。不支持计量或无法设置必要 RLIMIT/禁网时拒绝。macOS sandbox 本期仅保证禁网，不声称完全文件系统沙箱；worker 不接受不受信任脚本或远程代码，受控解析仍不等于可安全执行恶意本机程序。对子进程组 TERM 后 1 秒 KILL，wait 回收，EOF/非零退出/缺协议文件均失败。管道不无限积攒；输出超预算也终止。

macOS worker 通过 sandbox-exec 禁网络；Linux 仅在有可验证的禁网执行器时运行，未配置则拒绝，绝不默认为“离线环境变量足够”。本项目首次验收固定 macOS；不为实现 Linux 支持引入容器依赖。
- [ ] **3.3 实现 parse**：child 使用 pypdf PdfReader 打开 source.pdf 一次，从 1 枚举所有页；确认结构可读取，拒绝 encrypted；逐页 default extract_text、换行规范、质量标记；逐页检查 max_pages/chars/bytes/deadline，超限拒绝全部候选。不抽 OCR、不调用 DocumentExtractor、无模型。写临时 pages 文件验证完成后原子 rename 到 pages.jsonl。
- [ ] **3.4 测试示例**：fixture `make_pdf(workspace, texts, labels=None)` 用 pypdf PdfWriter 创建临时页及标准内容流、内嵌测试字体，仅测试数据；不读取字体或真实文件。`fake_sleep_worker` 通过测试 monkeypatch 替换固定 launch builder，不能在产品加 fake/fault 命令选项。

```python
def test_physical_pages_not_labels(native_pdf_workspace):
    run_worker(kind='parse', workspace=native_pdf_workspace, limits=BuildLimits())
    pages = [json.loads(line) for line in
             (native_pdf_workspace / 'pages.jsonl').read_text().splitlines()]
    assert [page['physical_page'] for page in pages] == [1, 2]
    assert 'PAGE ONE' in pages[0]['text']
    assert 'PAGE TWO' in pages[1]['text']
```

- [ ] **3.5 绿测提交**：必须真的执行 parse 子进程与超时终止测试，不 skip；`feat: bound native page extraction in offline worker`。

## Task 4：离线文档 embedding 与完整身份

**Files:** document_embed、worker embed 分支、embed tests。

**Interfaces:** `embedding_identity()->str`（固定规范配置的 SHA-256 前缀身份）；`embed_candidate(workspace:Path,model_path:Path,limits:BuildLimits)->None` 写 vectors.jsonl。production adapter 只能创建固定 QwenEmbedder，tests 用 monkeypatch model_factory，不允许客户端选择任意 provider。合成资产 fixture 通过 monkeypatch 资产摘要常量或内容验证器模拟已验证状态，不能修改生产固定权重摘要或增加 skip_verify 配置；资产安全路径/链接检查仍使用真实临时文件并独立测试。

身份配置绑定：Qwen/Qwen3-Embedding-0.6B、revision `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`、model_assets 中全部权重/tokenizer/config 摘要、max_length=2048、batch_size=4、document 无 prefix、normalize=true、dimension=1024、device=cpu、适配器版本及实际 torch/transformers/sentence-transformers/tokenizers 版本。chunker identity 固定 page-window-v1、800/100（测试调小也纳入身份）。

- [ ] **4.1 写红测**：缺文件/错误权重或 tokenizer、身份不符、模型路径链接逃逸、token overflow、NaN/Inf/零/错维向量、返回数量错误、批次异常无重发；断言从未调用 prepare_qwen_model、snapshot_download 或 embed_query。测试不访问真实缓存或真正加载 torch 大模型。
- [ ] **4.2 资产边界**：内部显式 model_path 必须是 uid 所有、不可被其他 uid 写的无链接快照，父目录无不受信任可写祖先；所有所需文件仅普通文件、单链接、边界内 no-follow 打开。若现有 HF 缓存采用符号链接，直接拒绝，不自动 resolve 放宽或复制下载；真实部署模型快照适配留给另行授权。哈希由安全 fd 验证，内容规则沿用现有 model_assets；加载前后 recheck 同一批文件 identity/hash，变化即废弃候选，不声称抵御同 uid 恶意替换攻击。
- [ ] **4.3 实现编码**：child 清空代理/外部凭证环境，HF_HUB_OFFLINE=1、TRANSFORMERS_OFFLINE=1、HF_HUB_DISABLE_TELEMETRY=1，禁 LangSmith/OTEL/DD tracing、禁 remote code，local_files_only=True、CPU、单线程；仍需 Task 3 OS 禁网。只用 embed_documents，合成 probe 成本计入 deadline；禁止 retry loop。对每批先用同一已验证 tokenizer 检查 token 数（含 special tokens），任何 chunk 超 2048 则整体拒绝，不允许编码器静默截断原文而仍称全部文字已编码。vectors 逐批验证/流式写，不把全部向量无界存内存。
- [ ] **4.4 测试代表**：fixture `fake_model` 实现 encode/get tokenizer 长度；返回固定有限 1024 维向量，可记录参数；`embedding_workspace` 为已验证临时 chunks 文件，不依赖真实解析/model。

```python
def test_document_encoding_has_no_query_prefix(embedding_workspace, fake_model):
    embed_candidate(embedding_workspace.workspace,
                    embedding_workspace.model_path, BuildLimits())
    calls = [texts for texts in fake_model.calls
             if texts != ['Synthetic embedding validation.']]
    assert calls == embedding_workspace.expected_document_batches
    assert all(not text.startswith('Instruct:') for batch in calls for text in batch)
```

- [ ] **4.5 绿测提交**：fake 模型和现有 Qwen unit 回归，不运行真实模型；`feat: validate offline document embedding for page candidates`。

## Task 5：完整候选编排与拒绝污染

**Files:** `financial_report_fetcher/trusted_index_candidate.py`、`tests/unit/test_trusted_candidate_build.py`；总 deadline 在编排入口创建后贯穿复制、两次 worker 和最终校验，子步骤只能取剩余预算，不能每次重置为完整上限。

**Interfaces:** `build_candidate(opened:OpenPdf,*,binding:BuildBinding,workspace:Path,model_path:Path,limits:BuildLimits)->CandidateResult`；`verify_candidate(workspace:Path,*,binding:BuildBinding,limits:BuildLimits)->CandidateResult`。不调用 D3a、无需 DB 参数。

- [ ] **5.1 写红测**：合成 PDF→页→chunk→fake 向量完整构建，binding/hash/页/offset/vector/摘要一处改变均拒绝；未知文件、行号乱序、重复 chunk、跨页文本、generation/hash/revision 混合、额外 manifest 字段、截断 JSONL/无穷浮点拒绝；零 chunk 不产合格结果。
- [ ] **5.2 实现顺序**：空私有 workspace→固定副本→parse worker→重读 pages+单页 chunks→写 chunks.jsonl→embed worker→逐行验证 records 和覆盖→再次校验副本 hash 和原 OpenPdf→fsync 内容文件/目录→最后原子写 manifest.json。仅 manifest 完整且所有文件重新验证才返回 CandidateResult。任何异常不生成 manifest；若 manifest 最后校验失败则不得返回，保留目录供显式检查。不得删除已存在文件后重试。

verify_candidate 只读显式目录，逐行限定 JSONL 单行/文件/总预算与字段集合；只允许 source.pdf/pages.jsonl/chunks.jsonl/vectors.jsonl/manifest.json 及 Task 3 明确诊断文件名，拒绝链接、未知条目及非普通文件。重新验证每个页切片、完整 binding、维度和计数，不能仅相信 manifest 摘要。D3b 的 candidate_only manifest 永不作为当前索引指针，D3c 必须自行封存并复核。
- [ ] **5.3 示例**：`native_pdf_opened` 含真实合成 PDF fd 与匹配 synthetic binding，`candidate_env` 装配 Task 4 fake model 及临时 workspace，未替换 copy/页校验。

```python
def test_candidate_only_is_not_publication(native_pdf_opened, candidate_env):
    result = build_candidate(native_pdf_opened.opened,
        binding=native_pdf_opened.binding, workspace=candidate_env.workspace,
        model_path=candidate_env.model_path, limits=BuildLimits())
    manifest = json.loads((result.workspace / 'manifest.json').read_text())
    assert manifest['state'] == 'candidate_only'
    assert result.chunk_count > 0
    assert verify_candidate(result.workspace, binding=result.binding,
                            limits=BuildLimits()) == result
    assert not (result.workspace / 'active.json').exists()
```

- [ ] **5.4 绿测与提交**：完整 build 回归、SIGKILL parse/embed 中途无 manifest、损坏候选拒绝；`feat: assemble verifiable page candidate without publishing`。

## Task 6：独立验收、文档与合入

- [ ] **6.1 导入/边界测试**：导入新模块不读文件、不启动 child、不加载 torch/SentenceTransformer；import hook 禁止 server 和旧 store/ingest。worker OS 禁网的完整路径、源变化以及 worker 遗留进程检查；测试主进程仅以替身与网络 API 阻断控制，不声称 OS 禁网。不得以“没有连接生产”替代边界断言。
- [ ] **6.2 聚焦回归**：全部 trusted_metadata、trusted_index、trusted_candidate tests，以及现有 `test_qwen_embedding.py`、`test_rag_model_assets.py`；测试主进程不套外层 sandbox，使用 env -i、隔离 HOME/TMPDIR、合成模型替身和 pytest 级别 socket 禁用（仅允许专门的 loopback 禁网负向测试）；先核验确切测试文件存在，不存在时明确调整到对应既有入口，不静默 deselect。
- [ ] **6.3 实现提交后 git archive 独立验收**：临时 HOME/TMPDIR、pytest 主进程不套外层 sandbox（网络 API 按 6.2 阻断，非 OS 安全边界）、无缓存 pytest、compileall 输出在临时 pycache。worker 单独 OS sandbox 禁网，测试必须验证其真实生效。报告真实 passed/failed/skip，不把 mock 验证称为真实 Qwen 性能/召回或精确财务事实验收。
- [ ] **6.4 交付**：适用验证通过后才合入本地 main，并合入后归档复测。更新 FEATURE-CATALOG、README 与设计台账，仅 D3b 标已实现，D3c/D4 仍未实现；记录没有生产入口或真实构建授权。检查并保留主工作区 data/reports 和其他用户脏文件，不 push。服务未安全确认可重启时保持原进程并说明。
- [ ] **6.5 清理与台账**：清理已合入干净分支/worktree；有忽略数据则 detach 保留。更新全局阶段任务，不将 D3 总体升为完成。D3c 先补独立计划并确认，不沿用本阶段授权直接实施。

## 命令模板

在实施工作区定义，模板中的 `tests/unit/test_trusted_candidate_*.py` 只匹配测试源代码，不代表扫描业务资料。

```bash
PY=/Users/xiayangtian/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options/.venv/bin/python
D=$(mktemp -d "$HOME/.gp-d3b-test-XXXXXX")
mkdir "$D/home" "$D/tmp"
run_test() {
  env -i PATH=/usr/bin:/bin HOME="$D/home" TMPDIR="$D/tmp" \
    PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 \
    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    DD_TRACE_ENABLED=false OTEL_SDK_DISABLED=true \
    "$PY" -m pytest -p no:cacheprovider --confcutdir=tests/unit "$@"
}
run_test tests/unit/test_trusted_candidate_*.py -q
```

归档在提交后 `mkdir "$D/src"; git archive HEAD | tar -x -C "$D/src"`，cd 到 src 后运行同一函数，PYTHONPATH 必须是归档目录；不得引用未提交模块。用户确认不再运行嵌套 sandbox；Task 3 必须在无外层 sandbox 的测试进程启动真实 worker sandbox，并用受控本机 loopback 负向测试证明 worker 连接被 OS 拒绝，而同一目标在测试主进程可连接。若 worker sandbox 无法启动或禁网未证实，停止报告，不得回退无 sandbox。测试主进程没有 OS 级网络隔离，成果不得描述为整体禁网测试。

## 设计覆盖与未交付边界

| 设计要求 | 实施任务 |
| --- | --- |
| 固定字节、同 fd 检查、私有 staging | Task 2、5 |
| 物理页、单页切片、覆盖缺口、确定性 chunk ID | Task 1、3、5 |
| 解析 CPU/壁钟/输出/RSS、离线子进程 | Task 3 |
| 本地固定模型、完整身份、无静默截断与重发 | Task 4 |
| 向量/记录摘要、候选重读与零发布 | Task 5 |
| 合成故障、worker OS 禁网、主进程网络 API 阻断、归档兼容回归 | Task 6 |
| 生产目录 owner/不可变 generation、D3a fresh 提交、恢复/绑定查询 | 不属于 D3b，D3c 先补计划 |
| 真实模型/真实报告构建与线上证据交付 | 不在本次授权内，D4 与真实数据动作另行确认 |

本计划批准只授权 D3b 开发和合成测试，不授权读取实际财报或模型缓存、不产生真实索引，不意味着 D3 可以上线。
