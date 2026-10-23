"""Offline regression: optional memory calls must not log echoed private inputs."""
import json
import traceback
from types import SimpleNamespace

import pytest
import requests

from financial_report_fetcher.ai_client import AIClient
import webapp.server as server
from webapp.chat_memory_store import ChatMemoryStore


PRIVATE = "synthetic-private-holding-937"


def failing_client(*, json_error):
    # Bypass configuration and replace the entire transport; no network is used.
    client = AIClient.__new__(AIClient)
    client.default_model = "offline-model"
    client.base_url = "https://offline.invalid"
    client.timeout = 10
    response = requests.Response()
    response.status_code = 400
    response.url = "https://offline.invalid/" + PRIVATE
    response._content = (json.dumps({"error": {"message": PRIVATE}}).encode()
                         if json_error else PRIVATE.encode())
    calls = []

    def post(*args, **kwargs):
        calls.append(kwargs)
        return response

    client._session = SimpleNamespace(post=post)
    return client, calls


@pytest.mark.parametrize("json_error", [True, False])
def test_sensitive_chat_redacts_http_error_details(caplog, json_error):
    client, calls = failing_client(json_error=json_error)
    with pytest.raises(RuntimeError) as caught:
        client.chat([{"role": "user", "content": PRIVATE}], sensitive=True)
    assert len(calls) == 1
    assert "400" in str(caught.value)
    assert PRIVATE not in caplog.text
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("json_error", [True, False])
def test_memory_http_error_is_private_and_fail_open(monkeypatch, tmp_path, caplog, json_error):
    client, calls = failing_client(json_error=json_error)
    monkeypatch.setattr(server, "ai_client", client)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    assert server._prepare_chat_memory(PRIVATE, "financial_knowledge") == ""
    assert len(calls) == 1
    assert PRIVATE not in caplog.text
    assert ChatMemoryStore(tmp_path).snapshot() == []
