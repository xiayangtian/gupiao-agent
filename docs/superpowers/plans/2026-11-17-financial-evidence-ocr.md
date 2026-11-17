# 财务分析：定向证据与 OCR 实施计划

目标：保留快速结果的响应速度，让可定位、主体和期间可核实的补充证据参与受影响主题；未知口径不得自动变成确定性财务事实。本计划对应 [阶段设计](../specs/2026-11-16-financial-evidence.md)，在现有 `main` 工作区执行，保留用户未跟踪的数据。

1. **OCR 定位与失败隔离。** 在 `evidence/ocr.py` 检查后端结果页码与请求一致；在 `analysis_pipeline.py` 的逐页失败路径验证错误页被记录、其他页和已有结论保留。先在 `test_ocr_enrichment.py` 和 `test_analysis_pipeline.py` 添加反例，执行聚焦测试。OCR 块不能仅凭默认报告期间或页面没有母公司标题就被认定为合并报表事实。
2. **可审计的补充证据。** 在 `evidence/ocr.py` 与证据契约中设计区分 OCR 块、重组后的表格行及其原始块坐标的来源；仅当表头、主体、报告期、数值列、单位及置信度均明确时形成可计算事实。先覆盖混合主体、跨页缺表头、低置信、列错位、单位与期间不明、无坐标等反例，并测试真实扫描样本；缺样本时不得声称识别质量已验收。
3. **主题级增量。** 在 `analysis_pipeline.py` 按同报告、同主体、同期间及明确来源映射受影响主题；重新评分并仅重算受影响主题，限制并发和重算次数。`section.updated` 和最终快照必须包含新证据目录；失败、冲突或取消时保留可证明有效的旧结果并标记降级。测试早到/晚到 OCR、无关联、重复、冲突、取消、失败、重连和历史恢复。未知主体或期间的 OCR 块不升级为事实。
4. **面向主题的检索与验证。** 对表格、正文和附注建立保留页码、边界、标题和位置的检索单元，避免只按关键词截断。用独立标注样本比较引用支持率、召回、快速结果和详细结果延迟；样本、模型或成本缺失时报告未评估，不预设通过率。
5. **交付与回归。** 执行 `tests/unit/test_ocr_enrichment.py`、`test_analysis_pipeline.py`、`test_analysis_ai.py`、`test_analysis_result.py`、`test_analysis_workflow_js.py`、`test_analysis_events.py`、`test_document_extraction.py`、`test_evidence_resolver.py`、`tests/quality` 和受影响前端测试；记录实际测试、局限和提交，更新功能目录与 README。只有全部设计目标和真实验证通过后，才把阶段台账标记为已实现。
