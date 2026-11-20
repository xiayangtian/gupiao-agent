import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

import financial_report_fetcher.ai_client as ai_module
from financial_report_fetcher.ai_client import AIClient
from financial_report_fetcher.rag.web_search import TavilyWebSearch


@pytest.mark.parametrize('key', ['synthetic-secret\nend', 'synthetic-secret\rend', 'synthetic-secret\x00end', 'synthetic-secret-中'])
@pytest.mark.parametrize('stream', [False, True])
def test_ai_header_failures_hide_value(key, stream, monkeypatch, caplog):
    monkeypatch.setattr(ai_module, '_load_config_file', lambda: {})
    client = AIClient(api_key=key, base_url='https://example.invalid')
    class Adapter(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):
            request.headers['Authorization'].encode('latin-1')
            pytest.fail('unexpected send')
        def close(self): pass
    client._session.mount('https://', Adapter())
    if stream:
        output = list(client.chat_stream([{'role': 'user', 'content': 'hi'}]))
        assert output == [{'type': 'error', 'error': 'AI 请求头或编码无效'}]
    else:
        with pytest.raises(RuntimeError) as error:
            client.chat([{'role': 'user', 'content': 'hi'}])
        assert str(error.value) == 'AI 请求头或编码无效'
        assert error.value.__suppress_context__
    assert 'synthetic-secret' not in caplog.text


@pytest.mark.parametrize('where', ['post', 'response'])
def test_web_search_hides_exception_text(where):
    class Session:
        def post(self, *args, **kwargs):
            if where == 'post':
                raise RuntimeError('synthetic-secret')
            return SimpleNamespace(raise_for_status=lambda: (_ for _ in ()).throw(RuntimeError('synthetic-secret')))
    assert TavilyWebSearch('fake', session=Session()).search('query') == '工具调用失败：网页搜索请求失败'


def test_init_rag_binds_real_ingestion_to_service_directories(tmp_path, monkeypatch):
    import financial_report_fetcher.rag.ingest as ingest
    monkeypatch.setattr(ai_module, '_load_config_file', lambda: {})
    code = tmp_path / 'code'; run = tmp_path / 'run'; run.mkdir()
    reports = code / 'reports'; analysis = reports / 'analysis'; analysis.mkdir(parents=True)
    server_file = code / 'webapp' / 'server.py'; server_file.parent.mkdir()
    server_file.write_bytes((Path(__file__).resolve().parents[2] / 'webapp' / 'server.py').read_bytes())
    monkeypatch.chdir(run)
    logger = logging.getLogger('webapp'); handlers = list(logger.handlers)
    try:
        spec = importlib.util.spec_from_file_location('webapp.server', server_file)
        server = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, 'webapp.server', server)
        spec.loader.exec_module(server)
        pdf = reports / 'synthetic_600900_年报_2025.pdf'; pdf.write_bytes(b'%PDF-synthetic')
        report = analysis / 'synthetic_600900_2025_分析报告.json'
        report.write_text('{"meta":{"company":"synthetic（600900）","source_file":"synthetic_600900_年报_2025.pdf"}}')
        monkeypatch.setattr(server, 'REPORTS_DIR', str(reports)); monkeypatch.setattr(server, 'ANALYSIS_DIR', str(analysis))
        cfg = SimpleNamespace(enabled=True, embedding_model='fake', hf_endpoint='', store_path=str(run / 'rag'), chunk_size=800, chunk_overlap=100, auto_ingest=False, rerank=False, enhanced_analysis=False, top_k=8)
        monkeypatch.setattr(server.RagConfig, 'load', lambda: cfg)
        store = Mock(); store.list_report_ids.return_value = []; store.delete_reports.return_value = 0; store.count_chunks.return_value = 0
        monkeypatch.setattr(server, 'LocalEmbedder', lambda *a, **k: None)
        monkeypatch.setattr(server, 'RagStore', lambda *a, **k: store)
        monkeypatch.setattr(server, 'RagQA', lambda *a, **k: None)
        monkeypatch.setattr(server, '_build_chat_tool_executor', lambda *a: None)
        paths = []
        monkeypatch.setattr(ingest, 'chunk_pdf', lambda path, *a: paths.append(path) or [])
        monkeypatch.setattr(ingest, 'chunk_analysis_json', lambda path, *a: paths.append(path) or [])
        server._init_rag(); svc = server.rag_service
        assert isinstance(svc, ingest.IngestionService)
        rid = '600900:2025-12-31:annual'
        assert {(x['report_id'], x['source']) for x in svc.list_files()} == {(rid, 'pdf'), (rid, 'analysis')}
        svc.ingest_file(rid, 'pdf'); svc.ingest_file(rid, 'analysis')
        assert paths == [str(pdf), str(report)]
    finally:
        for handler in list(logger.handlers):
            if handler not in handlers:
                logger.removeHandler(handler); handler.close()


def test_header_failure_pipeline_and_sse_are_redacted(tmp_path, monkeypatch):
    import asyncio
    from threading import Event
    from tests.unit.test_analysis_pipeline import _pipeline, _request
    import webapp.server as server

    monkeypatch.setattr(ai_module, '_load_config_file', lambda: {})
    client = AIClient(api_key='synthetic-secret\nend', base_url='https://example.invalid')
    class Quick:
        def analyze(self, *args):
            client.chat([{'role': 'user', 'content': 'hi'}])
    pipeline, _ = _pipeline(tmp_path, quick_analyzer=Quick())
    events = []
    with pytest.raises(RuntimeError, match='AI 请求头或编码无效'):
        pipeline.run(_request(), lambda kind, data: events.append((kind, data)), Event())
    failure = next(data for kind, data in events if kind == 'job.failed')
    assert failure['error'] == 'AI 请求头或编码无效'
    event = SimpleNamespace(id=1, event_type='job.failed', payload=failure)
    manager = SimpleNamespace(wait_for_events=lambda *a: [event], list_events=lambda *a: [], get=lambda *a: {'status': 'failed'})
    monkeypatch.setattr(server, 'task_manager', manager)
    async def collect():
        return ''.join([item async for item in server._analysis_event_stream('synthetic', 0)])
    sse = asyncio.run(collect())
    assert 'job.failed' in sse and 'AI 请求头或编码无效' in sse
    assert 'synthetic-secret' not in sse
