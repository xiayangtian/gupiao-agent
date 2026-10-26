import os
from dataclasses import replace
from pathlib import Path

from webapp.chat_runtime_eval_cases import RuntimeSuite
from webapp.chat_runtime_eval_runner import OfflineChatHarness


def test_offline_harness_isolates_task_store_to_its_workspace(tmp_path, monkeypatch):
    from webapp import server

    suite_path = Path(__file__).resolve().parents[1] / "fixtures" / "chat_runtime_eval_cases.json"
    suite = RuntimeSuite.load(suite_path)
    case = next(case for case in suite.cases if case.id == "general-knowledge")
    # The offline route uses three frozen model requests; keep this focused test's
    # budget aligned with the separately versioned suite contract.
    case = replace(case, max_calls={"model": 3})

    configured_path = tmp_path / "unexpected-task-store.sqlite3"
    monkeypatch.setenv("TASK_DB_PATH", str(configured_path))
    workspace = tmp_path / "isolated-workspace"

    observation = OfflineChatHarness(case, workspace=workspace).run(server.app)

    assert observation.persisted_status == "completed"
    assert (workspace / "tasks.sqlite3").is_file()
    assert not configured_path.exists()
    assert os.environ["TASK_DB_PATH"] == str(configured_path)
