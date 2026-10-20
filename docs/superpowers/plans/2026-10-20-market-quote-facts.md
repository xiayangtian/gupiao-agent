# 个股实时行情事实核验修复实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让当前运行获准的腾讯 quote 能生成可复核的 point-in-time Facts，并在模型草稿不合格时仅使用已核验事实安全降级。

**Architecture:** 先用原始 quote 行构造严格单测，复现当前没有 quote Facts 的缺口；扩展 `facts_from_market_result` 做身份、时间、字段、单位和来源绑定。再检查 `market_evidence_fallback`，仅在已有合法 Facts 时生成 quote 答案并复用 ClaimVerifier；以 SSE/API 回归验证全链路。

**Tech Stack:** Python、pytest、FastAPI TestClient、现有 Fact/SourceResult/ClaimVerifier。

**Spec:** `docs/superpowers/specs/2026-10-20-market-quote-fact-verification-design.md`

## Global Constraints

- Facts 必须绑定当前 call ID/source ID、已冻结证券代码和数据时间。
- 使用有限数值、确定字段映射和正确单位；不得根据模型输出倒推事实。
- fallback 只消费本 run 已验证 source Facts，并必须通过现有 ClaimVerifier。
- 数据不足、身份/口径冲突或验证失败时保持 partial/blocked，不输出猜测数字。

---

### Task 1: Tencent quote Facts 单测

**Files:**
- Modify: `tests/unit/test_chat_facts.py`
- Modify: `webapp/chat_facts.py`

- [x] 先为现有海尔智家 quote 行增加测试：价格、前收盘、涨跌额、涨跌幅映射到 point-in-time market Facts，验证来源指针与证券身份。
- [x] 运行该单测，确认当前代码因 quote operation 未映射而失败。
- [x] 仅添加允许字段的严格转换，并拒绝代码、as_of、call/source 身份不匹配与坏单位/数值。
- [x] 增加错误身份、错误日期、缺字段、非有限值等拒绝测试。
- [x] 运行 `python3 -m pytest tests/unit/test_chat_facts.py tests/unit/test_source_adapters.py -q`。

### Task 2: 单股 quote 安全兜底

**Files:**
- Modify: `financial_report_fetcher/rag/qa.py`
- Modify: `tests/unit/test_market_answer_evidence.py` 或对应 RagQA 单测

- [x] 先加只有当前 run quote Facts 时可生成简明现价/涨跌答案的失败测试。
- [x] 复用既有单位格式化逻辑和 ClaimVerifier；不要构造无来源的 claim。
- [x] 加入无 Facts、冲突 Facts、错误公司与单位场景，确认不产生 fallback。
- [x] 运行对应 market answer/RAG 单测。

### Task 3: API/SSE 复现回归

**Files:**
- Modify: `tests/unit/test_server_api.py`
- Modify: `webapp/server.py`（仅当链路测试证明需要调整）

- [x] 用本地 fixture 返回用户记录中的 Tencent quote 字段，固定 session、scope 和日期；模型 fixture 返回无效数值草稿。
- [x] 断言源 Facts 可见，合法 fallback 通过验证且不调用财报检索；若 quote 无法验证则保持 partial 且不泄漏未支持数字。
- [x] 运行行情/API 聚焦测试、JavaScript/Python syntax checks、compileall、git diff --check。

### Task 4: Review finding — 跨来源报价快照冲突 fail-closed

**Files:**
- Modify: `financial_report_fetcher/rag/qa.py`
- Modify: `tests/unit/test_rag_qa.py`
- Modify: `tests/unit/test_server_api.py`

- [x] 为三个不同证券添加同日同 as_of 跨来源互相矛盾的价格回归，确认修复前会错误生成 fallback。
- [x] 对同一证券/日期/as_of 汇总所有合格来源的价格及涨跌幅 Facts；相同指标有不同值时拒绝 fallback。
- [x] 明确不同 as_of 属于不同 point-in-time 快照，验证 fallback 选择较新的快照，而非错误报冲突。
- [x] 使用农业银行、海尔智家、贵州茅台、平安银行四组 API/SSE fixture 验证无效草稿安全回退及主体绑定。
- [x] 运行完整行情/RAG 与 API 聚焦回归、语法与差异检查，并在集成后做健康检查。
