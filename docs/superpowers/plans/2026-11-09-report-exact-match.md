# 财报身份精确匹配与来源失败 Implementation Plan

> **执行：** 按任务顺序执行、先红后绿；计划完成不是交付。

**Goal:** 禁止跨报告期返回及来源失败伪装为空结果。
**Architecture:** CNINFO 公告标题以严格规则输出候选期并过滤范围；查询失败抛受控异常；Web 单报告只接受精确匹配，源不可用返回 503。
**Tech Stack:** Python 3.12、FastAPI、pytest、requests。
**Spec:** `docs/superpowers/specs/2026-11-09-core-reliability.md` 阶段 A。

## 全局约束

- 本地临时或 mock 数据；不读写真实财报、会话和索引；不向真实提供方发请求。
- 标题识别不是 PDF 真实性或可信元数据确认，不改变 D1–D5 状态。
- 上游任一查询分类失败即报不可用，禁止悄然输出完整结果；不得把异常正文回显客户端。

## Task 1：明确标题声明、范围与来源错误

**Files:** `financial_report_fetcher/datasource.py`、`financial_report_fetcher/exceptions.py`、`tests/unit/test_datasource.py`。

- [ ] 构造 `_AnnouncementEntry` 假公告：2024年报在2025披露、2025年报不应匹配2024范围；分类为季度时第一季度与第三季度分别对应3月31/9月30。
- [ ] 加入无年份、含不同年份、报告类型不明确、季度分类中年报/半年报等错配负例；要求跳过且不借用公告时间或分类猜测。对同年重复年份需保持唯一值；闰年 `end_date=2024-02-29` 不得因扩展公告截止日抛错。
- [ ] fake `_query_announcements` 抛 `requests.Timeout`；含季度两个分类时一个成功一个失败，均要求抛 `ReportSourceError`；所有分类正常无结果仍返回空列表。运行 `python -m pytest tests/unit/test_datasource.py -q`，先记录断言红灯。
- [ ] 新增 `ReportSourceError`；只按严格标题提取唯一年度与类型、验证匹配类型及期末日期在闭区间；查询异常保留原异常链，但异常消息为固定安全文本；将扩展截止日的闰年日期裁至目标年2月28日。重新运行同一命令，全部通过。

## Task 2：Web 精确单报及不可用语义

**Files:** `webapp/server.py`、`tests/unit/test_server_api.py` 或新建 `tests/unit/test_report_identity_api.py`。

- [ ] 使用 fake datasource 构造请求 `2024-12-31` 而只返回 `2025-12-31`、错误公司和错误类型，均应404，禁止调用下载/分析；不支持的报告期日期应400；上游 `ReportSourceError` 在报告列表和单报查询均为安全503；无匹配仍为404。
- [ ] 运行上述新测试确认行为红灯；修改 `_report_type_for_period` / `_find_report_meta` 和列表入口，精确匹配并捕获 `ReportSourceError`，不在响应返回原始异常。
- [ ] 补充财报 SSE 流需区分来源失败与无候选：在 `TestChatSupplementApi` 注入 `ReportSourceError`，断言 `partial` 明确提示数据源暂不可用、不下载、不泄露异常；先红后绿，正常无候选行为不变。
- [ ] 重新运行新测试，并运行 datasource、downloader、报告 server API 的直接回归。出现失败先与 main 基线比较，不掩盖新增失败。

## Task 3：交付

- [ ] 将功能目录与 README 中对应契约和兼容行为更新；记录代码提交短 SHA、验证命令与实际结果。
- [ ] `git diff --check`、`python -m compileall -q financial_report_fetcher webapp`（只对隔离源码）。检查 main 未跟踪用户数据不会与合入路径冲突。
- [ ] 适用验证通过后合并到 main，使用临时源码复测；安全重启单进程 8000 并确认健康与代码，保留现有 data/reports；不推送。登记阶段 A 已实现及证据；阶段 B/C 保持未实现。
