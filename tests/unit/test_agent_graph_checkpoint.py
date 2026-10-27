from concurrent.futures import ThreadPoolExecutor
import sqlite3
from typing import TypedDict

import pytest
from langgraph.graph import END, START, StateGraph

from webapp.agent_graph.checkpoint_store import GraphCheckpointStore


class CounterState(TypedDict):
    count: int


def _counter_graph(checkpointer):
    builder = StateGraph(CounterState)
    builder.add_node("increment", lambda state: {"count": state["count"] + 1})
    builder.add_edge(START, "increment")
    builder.add_conditional_edges(
        "increment",
        lambda state: "again" if state["count"] < 20 else "done",
        {"again": "increment", "done": END},
    )
    return builder.compile(checkpointer=checkpointer)


def test_checkpoint_is_restored_after_closing_and_reopening_sqlite(tmp_path):
    db_path = tmp_path / "checkpoints.sqlite3"
    first = GraphCheckpointStore.open(db_path)
    graph = _counter_graph(first.checkpointer)
    config = {"configurable": {"thread_id": "run-synthetic-a"}}
    result = graph.invoke({"count": 0}, config, durability="sync")
    assert result["count"] == 20
    snapshot_before = graph.get_state(config)
    first.close()

    second = GraphCheckpointStore.open(db_path)
    restored_graph = _counter_graph(second.checkpointer)
    snapshot_after = restored_graph.get_state(config)
    assert snapshot_after.values == snapshot_before.values
    assert snapshot_after.values["count"] == 20
    second.close()


def test_checkpoint_threads_are_isolated_and_concurrent_writes_survive_reopen(tmp_path):
    db_path = tmp_path / "concurrent.sqlite3"
    store = GraphCheckpointStore.open(db_path)
    graph = _counter_graph(store.checkpointer)

    def execute(index):
        thread_id = f"run-synthetic-{index}"
        return graph.invoke(
            {"count": 0},
            {"configurable": {"thread_id": thread_id}},
            durability="sync",
        )

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(execute, range(4)))
    assert [result["count"] for result in results] == [20, 20, 20, 20]
    for index in range(4):
        snapshot = graph.get_state({"configurable": {"thread_id": f"run-synthetic-{index}"}})
        assert snapshot.values["count"] == 20
    store.close()

    reopened = GraphCheckpointStore.open(db_path)
    restored = _counter_graph(reopened.checkpointer)
    snapshots = [
        restored.get_state({"configurable": {"thread_id": f"run-synthetic-{index}"}})
        for index in range(4)
    ]
    assert [snapshot.values["count"] for snapshot in snapshots] == [20, 20, 20, 20]
    reopened.close()


def test_checkpoint_store_setup_is_idempotent_and_close_closes_connection(tmp_path):
    store = GraphCheckpointStore.open(tmp_path / "lifecycle.sqlite3")
    store.setup()
    store.setup()
    connection = store.checkpointer.conn
    store.close()
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_invalid_checkpoint_path_fails_without_memory_fallback(tmp_path):
    parent = tmp_path / "not-a-directory"
    parent.write_text("synthetic blocker", encoding="utf-8")

    with pytest.raises((OSError, ValueError)):
        GraphCheckpointStore.open(parent / "checkpoints.sqlite3")


def test_store_rejects_empty_or_in_memory_database_path():
    with pytest.raises(ValueError, match="path"):
        GraphCheckpointStore.open("")
    with pytest.raises(ValueError, match="persistent"):
        GraphCheckpointStore.open(":memory:")
