"""Offline fixed transport tests; not proof of broker authorization."""
import gzip
import io
import json
import traceback

import pytest
import requests
from urllib3.response import HTTPResponse

from tests.unit.research_deepseek_isolation import block_network
from tests.unit.test_research_deepseek_transaction import started
from webapp.research_deepseek_transaction import _ResearchDeepSeekTransaction
from webapp.search_usage_store import SearchUsageStore
import webapp.research_source_adapters as adapters


@pytest.fixture
def transport(monkeypatch):
    block_network(monkeypatch)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'synthetic')
    calls, closed = [], []
    state = {'status': 200, 'body': b'{"results":[]}', 'headers': {}, 'error': None}
    def send(self, request, **kwargs):
        calls.append((request, kwargs, self.max_retries.total))
        if state['error']:
            raise state['error']
        response = requests.Response()
        response.status_code = state['status']
        response.headers.update(state['headers'])
        response.raw = HTTPResponse(body=io.BytesIO(state['body']), preload_content=False)
        original = response.close
        def close():
            closed.append(True)
            original()
        response.close = close
        response.request = request
        return response
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)
    return state, calls, closed


def invoke(tmp_path, arguments=None):
    store = SearchUsageStore(str(tmp_path / 'usage'), 1)
    tx = _ResearchDeepSeekTransaction(started(tmp_path / 'ledger'), store)
    tx.reserve()
    # Fallback represents currently unsupported behavior, not an import error.
    execute = getattr(adapters, '_execute_deepseek', lambda *a, **k: (_ for _ in ()).throw(ValueError('source_unknown')))
    try:
        result = execute(arguments or {'query': 'company'}, fetched_at='now', transaction=tx)
        return store, result, None
    except Exception as exc:
        return store, None, exc


def test_fixed_transport_sends_once_and_projects(transport, tmp_path):
    state, calls, closed = transport
    state['body'] = json.dumps({'results': [{'url': 'https://example.test/a?q=secret', 'title': 'T', 'content': 'C'}], 'billable_success': False}).encode()
    store, product, error = invoke(tmp_path)
    assert error is None
    assert len(calls) == 1 and calls[0][2] == 0
    request, kwargs, _ = calls[0]
    assert request.url == 'https://api.deepseek.com/v1/tools/search'
    assert json.loads(request.body) == {'query': 'company', 'count': 5, 'need_content': True}
    assert kwargs['stream'] is True and closed
    assert product.evidence[0].url == 'https://example.test/a'
    assert store.usage_for_month()['successful'] == 1


@pytest.mark.parametrize('mode', ['redirect', 'timeout', 'empty', 'non2xx'])
def test_unknown_never_retries_or_releases(transport, tmp_path, mode):
    state, calls, closed = transport
    if mode == 'redirect': state.update(status=302, headers={'Location': 'https://other.test/'})
    if mode == 'timeout': state['error'] = requests.Timeout('private')
    if mode == 'non2xx': state.update(status=500, body=b'{"results":[1]}')
    store, _, error = invoke(tmp_path)
    assert str(error) == 'source_unknown'
    assert len(calls) == 1 and calls[0][2] == 0
    assert store.usage_for_month()['in_flight'] == 1
    assert bool(closed) == (mode != 'timeout')


@pytest.mark.parametrize('rows', [[{'url': 'file:///bad', 'title': 'T', 'content': 'C'}], [{'url': 'https://e.test', 'title': 'T', 'content': 'C'}] * 6])
def test_raw_nonempty_settles_before_invalid_projection(transport, tmp_path, rows):
    state, calls, closed = transport
    state['body'] = json.dumps({'results': rows}).encode()
    store, _, error = invoke(tmp_path)
    assert str(error) == 'source_unknown' and len(calls) == 1 and closed
    assert store.usage_for_month()['successful'] == 1


def test_compressed_output_limit_closes(transport, tmp_path):
    state, calls, closed = transport
    state.update(body=gzip.compress(b'x' * (1024 * 1024 + 1)), headers={'Content-Encoding': 'gzip'})
    store, _, error = invoke(tmp_path)
    assert str(error) == 'source_unknown' and len(calls) == 1 and closed
    assert store.usage_for_month()['in_flight'] == 1


@pytest.mark.parametrize('arguments', [
    {'query': 'x' * 129}, {'query': ' x'}, {'query': 'x', 'count': True},
    {'query': 'x', 'count': 0}, {'query': 'x', 'count': 6},
    {'query': 'x', 'need_content': 1}, {'query': 'x', 'endpoint': 'https://evil.test'},
    {'query': 'x', 'billable': True}, {'query': 'x', 'executor': 'fake'},
])
def test_closed_arguments_never_send(transport, tmp_path, arguments):
    _, calls, _ = transport
    store, _, error = invoke(tmp_path, arguments)
    assert str(error) == 'invalid_arguments' and calls == []
    assert store.usage_for_month()['in_flight'] == 1


@pytest.mark.parametrize('body,headers', [
    (b'x' * (1024 * 1024 + 1), {}),
    (b'not-gzip', {'Content-Encoding': 'gzip'}),
    (gzip.compress(b'{}')[:-2], {'Content-Encoding': 'gzip'}),
    (gzip.compress(b'{}') + b'extra', {'Content-Encoding': 'gzip'}),
    (b'{}', {'Content-Encoding': 'gzip, deflate'}),
])
def test_invalid_wire_or_compression_closes(transport, tmp_path, body, headers):
    state, calls, closed = transport
    state.update(body=body, headers=headers)
    store, _, error = invoke(tmp_path)
    assert str(error) == 'source_unknown' and len(calls) == 1 and closed
    assert store.usage_for_month()['in_flight'] == 1


def test_error_with_results_settles_but_rejects(transport, tmp_path):
    state, calls, _ = transport
    state['body'] = json.dumps({'error': 'failed', 'results': [{'url': 'https://e.test', 'title': 'T', 'content': 'C'}]}).encode()
    store, product, error = invoke(tmp_path)
    assert product is None and str(error) == 'source_unknown'
    assert len(calls) == 1 and store.usage_for_month()['successful'] == 1


@pytest.mark.parametrize('scenario', ['success', 'parse', 'settlement'])
@pytest.mark.parametrize('failed_close', ['response', 'session', 'both'])
def test_cleanup_failures_are_safe_and_attempt_both(transport, tmp_path, monkeypatch, scenario, failed_close):
    state, calls, closed = transport
    state['body'] = (b'{' if scenario == 'parse' else json.dumps({'results': [{'url': 'https://e.test', 'title': 'T', 'content': 'C'}]}).encode())
    finish_calls = []
    original_finish = SearchUsageStore.finish_deepseek_slot
    def finish(self, *args, **kwargs):
        finish_calls.append(True)
        if scenario == 'settlement':
            raise RuntimeError('sensitive-finish')
        return original_finish(self, *args, **kwargs)
    monkeypatch.setattr(SearchUsageStore, 'finish_deepseek_slot', finish)
    original_send = requests.adapters.HTTPAdapter.send
    def send(*args, **kwargs):
        response = original_send(*args, **kwargs)
        original_close = response.close
        def close():
            original_close()
            if failed_close in ('response', 'both'):
                raise RuntimeError('sensitive-response')
        response.close = close
        return response
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)
    session_closed = []
    original_session_close = requests.Session.close
    def session_close(self):
        session_closed.append(True)
        original_session_close(self)
        if failed_close in ('session', 'both'):
            raise RuntimeError('sensitive-session')
    monkeypatch.setattr(requests.Session, 'close', session_close)
    store, product, error = invoke(tmp_path)
    assert product is None and type(error) is ValueError and str(error) == 'source_unknown'
    assert 'sensitive-' not in ''.join(traceback.format_exception(error))
    assert len(calls) == len(closed) == len(session_closed) == 1
    assert len(finish_calls) == (0 if scenario == 'parse' else 1)
    usage = store.usage_for_month()
    assert usage['successful'] == (1 if scenario == 'success' else 0)
    assert usage['in_flight'] == (0 if scenario == 'success' else 1)


def test_deflate_valid(transport, tmp_path):
    import zlib
    state, _, _ = transport
    state.update(body=zlib.compress(b'{"results":[{"url":"https://e.test","title":"T","content":"C"}]}'), headers={'Content-Encoding': 'deflate'})
    store, product, error = invoke(tmp_path)
    assert error is None and len(product.evidence) == 1
    assert store.usage_for_month()['successful'] == 1


@pytest.mark.parametrize('encoding', ['identity', 'deflate'])
@pytest.mark.parametrize('size', [1024 * 1024, 1024 * 1024 + 1])
def test_decoded_size_boundary(transport, tmp_path, encoding, size):
    import zlib
    state, calls, _ = transport
    body = b'{"results":[{"url":"https://e.test","title":"T","content":"C"}],"pad":"' + b'"}'
    body = body[:-2] + b'x' * (size - len(body)) + body[-2:]
    state.update(body=zlib.compress(body) if encoding == 'deflate' else body, headers={'Content-Encoding': encoding})
    store, product, error = invoke(tmp_path)
    assert len(calls) == 1
    if size == 1024 * 1024:
        assert error is None and product and store.usage_for_month()['successful'] == 1
    else:
        assert str(error) == 'source_unknown' and store.usage_for_month()['in_flight'] == 1


@pytest.mark.parametrize('size', [1024 * 1024, 1024 * 1024 + 1])
def test_compressed_wire_size_boundary(transport, tmp_path, size):
    import zlib
    state, calls, _ = transport
    prefix = b'{"results":[{"url":"https://e.test","title":"T","content":"C"}],"pad":"'
    suffix = b'"}'
    # Level zero yields a predictable stored stream with wire size above decoded size.
    padding = size - len(prefix) - len(suffix) - 100
    while True:
        body = zlib.compress(prefix + b'x' * padding + suffix, level=0)
        delta = size - len(body)
        if not delta:
            break
        padding += delta
    assert len(body) == size and len(zlib.decompress(body)) <= 1024 * 1024
    state.update(body=body, headers={'Content-Encoding': 'deflate'})
    store, product, error = invoke(tmp_path)
    assert len(calls) == 1
    if size == 1024 * 1024:
        assert error is None and product and store.usage_for_month()['successful'] == 1
    else:
        assert str(error) == 'source_unknown' and store.usage_for_month()['in_flight'] == 1


def test_malformed_json(transport, tmp_path):
    state, calls, closed = transport
    state['body'] = b'{"results":['
    store, _, error = invoke(tmp_path)
    assert str(error) == 'source_unknown' and len(calls) == len(closed) == 1
    assert store.usage_for_month()['in_flight'] == 1


@pytest.mark.parametrize('mode', ['success', 'redirect', 'timeout'])
def test_real_adapter_and_urllib3_pool_offline(monkeypatch, tmp_path, mode):
    from urllib3.connectionpool import HTTPSConnectionPool
    block_network(monkeypatch)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'synthetic')
    monkeypatch.setenv('HTTPS_PROXY', 'http://host-proxy.invalid:3128')
    monkeypatch.setenv('NETRC', str(tmp_path / 'host-netrc'))
    (tmp_path / 'host-netrc').write_text('machine api.deepseek.com login host password secret\n')
    original_init = requests.Session.__init__
    sessions, environment_lookups = [], []
    def isolated_init(session, *args, **kwargs):
        original_init(session, *args, **kwargs)
        sessions.append(session)
    def proxy_lookup(*args, **kwargs):
        environment_lookups.append('proxy')
        return {}
    def netrc_lookup(*args, **kwargs):
        environment_lookups.append('netrc')
        return None
    monkeypatch.setattr(requests.Session, '__init__', isolated_init)
    monkeypatch.setattr(requests.sessions, 'get_environ_proxies', proxy_lookup)
    monkeypatch.setattr(requests.sessions, 'get_netrc_auth', netrc_lookup)
    monkeypatch.setattr(HTTPSConnectionPool, '_validate_conn', lambda self, conn: None)
    calls = []
    class Connection:
        is_closed = False
        proxy = None
        def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            if mode == 'timeout':
                raise TimeoutError('private')
        def getresponse(self):
            headers = {'Location': 'https://other.test/'} if mode == 'redirect' else {}
            body = b'{"results":[{"url":"https://e.test","title":"T","content":"C"}]}'
            return HTTPResponse(body=io.BytesIO(body), status=302 if mode == 'redirect' else 200, headers=headers, preload_content=False)
        def close(self):
            pass
    monkeypatch.setattr(HTTPSConnectionPool, '_get_conn', lambda self, timeout=None: Connection())
    store, product, error = invoke(tmp_path)
    assert environment_lookups == []
    assert len(sessions) == 1 and sessions[0].trust_env is False
    assert len(calls) == 1
    assert calls[0][0:2] == ('POST', '/v1/tools/search')
    if mode == 'success':
        assert error is None and product and store.usage_for_month()['successful'] == 1
    else:
        assert str(error) == 'source_unknown' and store.usage_for_month()['in_flight'] == 1
