from collections import Counter
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "docs/superpowers/DESIGN-REGISTRY.md"
FEATURE_CATALOG = ROOT / "docs/FEATURE-CATALOG.md"
SPECS = ROOT / "docs/superpowers/specs"
STATUSES = {"待实现", "实施中", "已实现", "待核实"}
EXECUTABILITY = {"可直接执行", "先补计划", "—"}
UNFINISHED_STATUS_RANK = {"待实现": 0, "实施中": 1, "待核实": 2}
ANCHOR_RE = re.compile(r'<a id="([a-z0-9-]+)"></a>')
LINK_RE = re.compile(r"\]\(([^)]+)\)")


def _table_rows(section: str):
    return [line for line in section.splitlines() if line.startswith("|") and "---" not in line]


def _cells(row: str):
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _sections():
    text = REGISTRY.read_text(encoding="utf-8")
    unfinished, all_designs = text.split("## 全部设计", 1)
    return unfinished.split("## 未完成项目", 1)[1], all_designs


def _main_records():
    _, all_designs = _sections()
    records = []
    for row in _table_rows(all_designs):
        cells = _cells(row)
        assert len(cells) == 7, row
        anchor = ANCHOR_RE.match(cells[0])
        assert anchor and cells[0][anchor.end():], row
        records.append({
            "anchor": anchor.group(1),
            "title": cells[0][anchor.end():],
            "spec": cells[1],
            "plan": cells[2],
            "status": cells[3],
            "executability": cells[4],
            "evidence": cells[5],
        })
    return records


def _targets(cell: str, prefix: str):
    return [target for target in LINK_RE.findall(cell) if target.startswith(prefix)]


def _completion_evidence_valid(evidence: str) -> bool:
    historical = "用户确认 2026-09-14：历史需求已完成" in evidence and "原合并记录缺失" in evidence
    merged = bool(re.search(r"(?:main|合并|合入|快进)", evidence)) and bool(re.search(r"\b[0-9a-f]{7,40}\b", evidence))
    verified = bool(re.search(r"(?<!\d)\d+\s*passed\b", evidence))
    return historical or (merged and verified)


def _shared_design_plans_valid(plans):
    present = [plan for plan in plans if plan is not None]
    return len(present) == len(set(present))


def test_completion_evidence_accepts_traceable_formats_and_rejects_empty_claims():
    assert _completion_evidence_valid("main `65ce1bb`；聚焦146 passed")
    assert _completion_evidence_valid("本地 main 合并 3a52df1；`python3 -m pytest tests/unit/test_example.py -q`：124 passed")
    assert not _completion_evidence_valid("已实现，测试通过")
    assert not _completion_evidence_valid("main `65ce1bb`；未经验证")
    assert not _completion_evidence_valid("测试 12 passed，尚未合入")


def test_shared_design_plan_validation_allows_unplanned_stages_but_rejects_reused_plans():
    assert _shared_design_plans_valid(["plans/a.md", None, "plans/b.md"])
    assert not _shared_design_plans_valid(["plans/a.md", "plans/a.md"])


def test_every_design_spec_has_a_registry_row_and_readable_links():
    records = _main_records()
    anchors = [record["anchor"] for record in records]
    assert len(anchors) == len(set(anchors))

    recorded_specs = [target for record in records for target in _targets(record["spec"], "specs/")]
    expected_specs = sorted(path.relative_to(REGISTRY.parent).as_posix() for path in SPECS.glob("*.md"))
    assert sorted(set(recorded_specs)) == expected_specs

    # A single overall design may be split into independently tracked implementation stages.
    spec_counts = Counter(recorded_specs)
    for spec, count in spec_counts.items():
        if count > 1:
            staged_records = [record for record in records if spec in _targets(record["spec"], "specs/")]
            staged_plans = [_targets(record["plan"], "plans/") for record in staged_records]
            assert all(len(plans) <= 1 for plans in staged_plans)
            assert _shared_design_plans_valid([plans[0] if plans else None for plans in staged_plans])
            assert all(plans or record["status"] in {"待实现", "待核实"} for record, plans in zip(staged_records, staged_plans))
            assert len({record["title"] for record in staged_records}) == count

    for record in records:
        for target in _targets(record["spec"], "specs/") + _targets(record["plan"], "plans/"):
            path = REGISTRY.parent / target
            assert path.is_file() and path.stat().st_size > 0, target
            assert path.open(encoding="utf-8").read(1), target


def test_unfinished_index_is_exact_projection_of_non_completed_main_records():
    unfinished, _ = _sections()
    index_records = []
    for row in _table_rows(unfinished):
        cells = _cells(row)
        assert len(cells) == 4, row
        match = re.fullmatch(r"\[主记录\]\(#([a-z0-9-]+)\)", cells[3])
        assert match, row
        index_records.append((cells[0], cells[1], cells[2], match.group(1)))

    main_records = _main_records()
    expected = [
        (record["title"], record["status"], record["executability"], record["anchor"])
        for record in main_records
        if record["status"] != "已实现"
    ]
    assert index_records == sorted(expected, key=lambda record: UNFINISHED_STATUS_RANK[record[1]])
    assert len(index_records) == len(set(index_records))
    assert all(anchor in {record["anchor"] for record in main_records} for *_, anchor in index_records)


def test_registry_enforces_status_executability_and_completion_evidence_contracts():
    for record in _main_records():
        assert record["status"] in STATUSES
        assert record["executability"] in EXECUTABILITY
        plan_targets = _targets(record["plan"], "plans/")

        if record["status"] == "待实现":
            assert record["executability"] == ("可直接执行" if plan_targets else "先补计划")
        else:
            assert record["executability"] == "—"

        if record["status"] == "已实现":
            assert _completion_evidence_valid(record["evidence"]), record["title"]


def test_user_confirmed_historical_designs_are_completed_with_traceable_override():
    historical_titles = {
        "财报分析前端界面",
        "分析历史与图表",
        "财报分析智能体架构优化",
        "RAG 知识库与通用问答",
        "RAG 增强多维度分析",
        "RAG 查询重排序（rerank）",
        "问答接入 MCP 工具",
        "功能修复与 Git 隐私清理",
        "P0 可靠性修复",
        "动态证据化财报分析",
        "多轮问答与网页搜索",
        "渐进式财报报告阅读体验",
    }
    records = {record["title"]: record for record in _main_records()}
    assert {title for title in historical_titles if records[title]["status"] == "已实现"} == historical_titles
    for title in historical_titles:
        assert "用户确认 2026-09-14：历史需求已完成" in records[title]["evidence"]
        assert "原合并记录缺失" in records[title]["evidence"]


def test_trusted_chat_stages_are_tracked_independently():
    records = {record["title"]: record for record in _main_records()}
    expected = {
        "智能问答可信 Agent M1：可信回答底座": "已实现",
        "智能问答可信 Agent M2：受控检索与事实核验": "已实现",
        "智能问答可信 Agent M3：研究型 Agent": "已实现",
        "智能问答可信 Agent M4：研究工作台与质量运营": "已实现",
    }
    assert {title: records[title]["status"] for title in expected} == expected
    assert all(records[title]["executability"] == "可直接执行" for title, status in expected.items() if status == "待实现")


def test_project_workflow_defines_registry_updates_and_direct_execution():
    policy = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for requirement in (
        "DESIGN-REGISTRY.md",
        "执行方案：<方案名称>",
        "实施中",
        "已实现",
        "验证",
    ):
        assert requirement in policy


def test_pi_improvement_stages_remain_separate_and_manual_review_is_documented():
    records = {record["title"]: record for record in _main_records()}
    stage_one = records["Pi CLI 有界代码改进闭环（阶段 1）"]
    stage_two = records["智能问答个人记忆首次迭代（阶段 2）"]

    assert stage_one["status"] == "已实现"
    assert stage_one["executability"] == "—"
    assert "合并 3a52df1" in stage_one["evidence"]
    assert "add1345" in stage_one["evidence"]
    assert "a7a3c1c" in stage_one["evidence"]
    assert "a4519cc" in stage_one["evidence"]
    assert "f5df4a9" in stage_one["evidence"]
    assert "max_lines" in stage_one["evidence"]
    assert "320 KiB" in stage_one["evidence"]
    assert "124 passed" in stage_one["evidence"]
    assert "34 passed" in stage_one["evidence"]
    assert "plans/2026-10-22-pi-improvement-loop.md" in stage_one["plan"]
    assert stage_two["status"] == "已实现"
    assert "合并 e202467" in stage_two["evidence"]
    assert "256 passed" in stage_two["evidence"]
    assert stage_two["executability"] == "—"
    assert "agent/pi-improvement-chat-memory-first-20261022" in stage_two["evidence"]
    assert ".worktrees/pi-improvement-chat-memory-first-20261022" in stage_two["evidence"]
    assert "pi_error" in stage_two["evidence"]
    assert "usage unknown" in stage_two["evidence"]
    assert "用户已批准新run-id" in stage_two["evidence"]
    assert "chat-memory-first-retry-20261023" in stage_two["evidence"]
    assert "agent/pi-improvement-chat-memory-first-retry-20261023" in stage_two["evidence"]
    assert ".worktrees/pi-improvement-chat-memory-first-retry-20261023" in stage_two["evidence"]
    assert "三次真实Pi尝试" in stage_two["evidence"]
    assert "原始错误文本未保留" in stage_two["evidence"]
    assert "自主排障" in stage_two["evidence"]
    assert "chat-memory-first-loop-20261023" in stage_two["evidence"]
    assert "chat-memory-first-resume-20261023" in stage_two["evidence"]
    assert "chat-memory-first-continue-20261023" in stage_two["evidence"]
    assert "244989" in stage_two["evidence"]
    assert "用户于2026-10-23回复“继续”" in stage_two["evidence"]
    assert "额外1个Pi改进轮次" in stage_two["evidence"]
    assert "chat-memory-first-edit-20261023" in stage_two["evidence"]
    assert "agent/pi-improvement-chat-memory-edit-base-20261023" in stage_two["evidence"]
    assert "f0071bc" in stage_two["evidence"]
    assert "c4c86e2" in stage_two["evidence"]
    assert "143 passed" in stage_two["evidence"]
    assert "30秒硬上限" in stage_two["evidence"]
    assert "chat-memory-first-complete-20261023" in stage_two["evidence"]
    assert "agent/pi-improvement-chat-memory-complete-base-20261023" in stage_two["evidence"]
    assert "最多5轮" in stage_two["evidence"]
    assert "max_rounds" in stage_two["evidence"]
    assert "aa34b67" in stage_two["evidence"]
    assert "34602a4" in stage_two["evidence"]
    assert "175 passed" in stage_two["evidence"]
    assert "0.79615" in stage_two["evidence"]
    assert "19/20" in stage_two["evidence"]
    assert "deepseek-flash" in stage_two["evidence"]
    assert "chat-memory-recall-fix-20261023" in stage_two["evidence"]
    assert "agent/pi-improvement-chat-memory-recall-base-20261023" in stage_two["evidence"]
    assert "agent/pi-improvement-chat-memory-recall-fix-20261023" in stage_two["evidence"]
    assert "153c7d0" in stage_two["evidence"]
    assert "no_issue" in stage_two["evidence"]
    assert "256 passed" in stage_two["evidence"]
    assert "4/4通过" in stage_two["evidence"]
    assert "docs/memory-recall-eval.md" in stage_two["evidence"]
    assert "全局简洁回答偏好" in stage_two["evidence"]
    assert "plans/2026-10-22-personal-chat-memory-first-run.md" in stage_two["plan"]

    guide = (ROOT / "docs/pi-improvement-loop.md").read_text(encoding="utf-8")
    for requirement in ("--preflight", "模型 API 调用与费用", "不会自动合并", "恶意代码", "阶段 2", "start_line", "max_lines", "24 KiB", "320 KiB"):
        assert requirement in guide
    assert "personal-chat-memory-first-run.md" not in guide


def _catalog_backtick_paths(text: str):
    """提取目录中形如 `a/b.py` 的可验证仓库路径。"""
    candidates = re.findall(r"`([A-Za-z0-9_./-]+\.(?:py|js|css|md))`", text)
    return sorted({candidate for candidate in candidates if "/" in candidate})


def _catalog_relative_links(text: str):
    """提取目录中的相对 Markdown 链接目标（不含纯锚点）。"""
    targets = re.findall(r"\]\(([^)]+)\)", text)
    return sorted({target for target in targets if not target.startswith("#") and "://" not in target})


def test_feature_catalog_maps_current_capabilities_to_implementation_and_tests():
    text = FEATURE_CATALOG.read_text(encoding="utf-8")
    for requirement in (
        "功能总览",
        "实现入口",
        "关键不变量",
        "验证",
        "最近变更",
        "可信智能问答",
        "证据化财报分析",
        "RAG 知识库与检索",
        "行情与 MCP 基本面",
        "任务与运行可靠性",
        "本机 Pi 代码改进闭环",
    ):
        assert requirement in text

    for path in (
        "webapp/chat_scope.py",
        "webapp/chat_evidence.py",
        "financial_report_fetcher/rag/qa.py",
        "tests/browser/test_chat_trust_flow.py",
        "scripts/pi_improvement/cli.py",
        "scripts/pi_improvement/controller.py",
        "tests/unit/test_pi_improvement_cli.py",
    ):
        assert path in text


def test_feature_catalog_paths_and_relative_links_resolve():
    """目录中列出的实现/测试路径与相对链接必须真实存在。"""
    text = FEATURE_CATALOG.read_text(encoding="utf-8")

    paths = _catalog_backtick_paths(text)
    assert paths, "目录至少应列出可校验的实现或测试路径"
    for path in paths:
        assert (ROOT / path).is_file(), f"功能目录引用了不存在的路径：{path}"

    links = _catalog_relative_links(text)
    assert links, "目录至少应链接到设计文档或台账"
    for target in links:
        path = target.split("#", 1)[0]
        resolved = FEATURE_CATALOG.parent / path
        assert resolved.is_file() and resolved.stat().st_size > 0, f"功能目录存在不可用链接：{target}"


def test_project_workflow_requires_automatic_feature_documentation_updates():
    policy = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for requirement in (
        "FEATURE-CATALOG.md",
        "必须自动更新",
        "README.md",
        "未合入分支",
        "合入本地 `main` 后",
        "必须自动重启服务",
        "HTTP 200",
        "用户明确要求不重启",
    ):
        assert requirement in policy
