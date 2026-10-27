import asyncio
import json

import httpx
from pydantic import BaseModel, Field

import webapp.agent_graph.model_provider as model_provider


class LookupInput(BaseModel):
    symbol: str = Field(description="Synthetic identifier")


def test_factory_reuses_existing_ai_client_configuration(monkeypatch):
    class FakeAIClient:
        base_url = "https://provider.example/v1"
        api_key = "fake-key-for-unit-test"
        default_model = "unit-model"
        timeout = 17

    captured = {}
    sentinel = object()

    def fake_chat_openai(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(model_provider, "AIClient", FakeAIClient)
    monkeypatch.setattr(model_provider, "ChatOpenAI", fake_chat_openai)

    result = model_provider.create_chat_model()

    assert result is sentinel
    assert captured["base_url"] == "https://provider.example/v1"
    assert captured["api_key"] == "fake-key-for-unit-test"
    assert captured["model"] == "unit-model"
    assert captured["timeout"] == 17
    assert captured["max_retries"] == 0


def test_factory_can_take_an_existing_client_without_reloading_configuration(monkeypatch):
    class FakeChatOpenAI:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    client = type("ExistingClient", (), {
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "local-test-key",
        "default_model": "local-model",
        "timeout": 3,
    })()
    monkeypatch.setattr(model_provider, "ChatOpenAI", FakeChatOpenAI)
    monkeypatch.setattr(model_provider, "AIClient", lambda: (_ for _ in ()).throw(AssertionError("reloaded config")))

    model = model_provider.create_chat_model(client=client)

    assert model.kwargs["base_url"] == "http://127.0.0.1:9/v1"
    assert model.kwargs["model"] == "local-model"
    assert model.kwargs["api_key"] == "local-test-key"


def test_factory_never_enables_automatic_retries(monkeypatch):
    captured = {}
    monkeypatch.setattr(model_provider, "AIClient", lambda: type("C", (), {
        "base_url": "http://localhost/v1", "api_key": "", "default_model": "test", "timeout": 1,
    })())
    monkeypatch.setattr(model_provider, "ChatOpenAI", lambda **kwargs: captured.update(kwargs))

    model_provider.create_chat_model()

    assert captured["max_retries"] == 0
    assert captured["api_key"] == "not-configured"


def test_langchain_openai_adapter_supports_typed_tool_schemas_and_masks_secrets():
    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(
        base_url="https://provider.example/v1",
        api_key="synthetic-secret-never-send",
        model="unit-model",
        max_retries=0,
    )
    bound = model.bind_tools([LookupInput])

    assert bound is not None
    assert "synthetic-secret-never-send" not in repr(model)
    assert "synthetic-secret-never-send" not in repr(bound)


def test_langchain_openai_streaming_uses_only_the_injected_fake_transport():
    from langchain_openai import ChatOpenAI

    requests = []
    chunks = [
        {"id": "chatcmpl-synthetic", "object": "chat.completion.chunk", "created": 1,
         "model": "unit-model", "choices": [{"index": 0, "delta": {"content": "synthetic "}, "finish_reason": None}]},
        {"id": "chatcmpl-synthetic", "object": "chat.completion.chunk", "created": 1,
         "model": "unit-model", "choices": [{"index": 0, "delta": {"content": "stream"}, "finish_reason": None}]},
        {"id": "chatcmpl-synthetic", "object": "chat.completion.chunk", "created": 1,
         "model": "unit-model", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"

    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = ChatOpenAI(
                base_url="http://provider.invalid/v1", api_key="fake-key", model="unit-model",
                http_async_client=client, max_retries=0,
            )
            output = [chunk.content async for chunk in model.astream("SYNTHETIC: stream test") if chunk.content]
        assert output == ["synthetic ", "stream"]
        assert len(requests) == 1
        assert requests[0].url.host == "provider.invalid"

    asyncio.run(scenario())
