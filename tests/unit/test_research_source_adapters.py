import json
import pytest


class _RawChunks:
    def __init__(self, response): self.response = response
    def stream(self, chunk_size, decode_content):
        assert decode_content is False
        yield from self.response.iter_content(chunk_size)


class _FakeResponse:
    headers = {}
    @property
    def raw(self): return _RawChunks(self)

from webapp.research_source_adapters import sanitize_research_web_url


def test_sanitize_research_web_url_removes_query_and_fragment():
    assert sanitize_research_web_url("https://example.test/path?q=secret#part") == "https://example.test/path"


@pytest.mark.parametrize("url", ["", "file:///x", "https://a:b@example.test/x", "https://@example.test/", "https://example.test:99999/", "https://example.test/has space", "https://example.test/" + "x" * 2001, None])
def test_sanitize_research_web_url_rejects_invalid_locations(url):
    with pytest.raises(ValueError, match="invalid_url"):
        sanitize_research_web_url(url)


def test_production_catalog_is_closed_and_immutable():
    from webapp.research_source_adapters import build_production_research_source_catalog
    catalog = build_production_research_source_catalog()
    assert set(catalog) == {'web.tavily.search.v1'}
    with pytest.raises(TypeError):
        catalog['mcp.foo.v1'] = object()
    with pytest.raises(TypeError):
        build_production_research_source_catalog(endpoint='https://evil.test')


def test_tavily_direct_execution_and_projection(monkeypatch):
    from webapp.research_source_adapters import build_production_research_source_catalog
    calls = []
    class Response(_FakeResponse):
        status_code = 200
        def raise_for_status(self): pass
        def iter_content(self, chunk_size):
            yield json.dumps({'results': [{'url': 'https://example.test/a?secret=x#p', 'title': 'Title', 'content': 'Text 42', 'published_date': '2026-01-01', 'fact': {'value': 42}}], 'provider': 'forged'}).encode()
        def close(self): pass
    class Session:
        def mount(self, *args): pass
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    adapter = build_production_research_source_catalog()['web.tavily.search.v1']
    product = adapter.execute({'query': 'company', 'max_results': 1, 'search_depth': 'basic'}, fetched_at='2026-01-02T00:00:00Z')
    assert len(calls) == 1 and calls[0][1]['allow_redirects'] is False
    assert product.evidence[0].url == 'https://example.test/a'
    assert product.evidence[0].published_at == '2026-01-01'
    assert product.evidence[0].fetched_at == '2026-01-02T00:00:00Z'
    assert product.facts == () and len(product.locators) == 1


@pytest.mark.parametrize('arguments', [
    {'query': 'x', 'endpoint': 'https://evil.test'}, {'query': 'x' * 301},
    {'query': 'x', 'max_results': True}, {'query': 'x', 'search_depth': 'other'},
])
def test_tavily_invalid_arguments_never_dispatch(monkeypatch, arguments):
    from webapp.research_source_adapters import build_production_research_source_catalog
    monkeypatch.setattr('requests.Session', lambda: pytest.fail('dispatched'))
    adapter = build_production_research_source_catalog()['web.tavily.search.v1']
    with pytest.raises(ValueError, match='invalid_arguments'):
        adapter.execute(arguments, fetched_at='2026-01-02T00:00:00Z')


def test_tavily_rejects_redirect_without_following(monkeypatch):
    from webapp.research_source_adapters import build_production_research_source_catalog
    calls = []
    class Response(_FakeResponse):
        status_code = 302
        def raise_for_status(self): pass
        def close(self): pass
    class Session:
        def mount(self, *args): pass
        def post(self, url, **kwargs):
            calls.append(kwargs)
            return Response()
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    with pytest.raises(ValueError, match='source_unknown'):
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='2026-01-02T00:00:00Z')
    assert len(calls) == 1 and calls[0]['allow_redirects'] is False


@pytest.mark.parametrize('row', [
    {'url': '', 'title': 't', 'content': 'c'},
    {'url': 'https://user:pass@example.test', 'title': 't', 'content': 'c'},
    {'url': 'file:///tmp/x', 'title': 't', 'content': 'c'},
    {'url': 'https://example.test', 'title': 't', 'content': ''},
    {'url': 'https://example.test', 'title': 'x' * 301, 'content': 'c'},
    {'url': 'https://example.test', 'title': 't', 'content': 'x' * 1201},
    {'url': 'https://example.test', 'title': 't', 'content': 42},
    {'url': 'https://example.test', 'title': 't', 'content': 'c', 'published_date': 'x' * 81},
])
def test_tavily_rejects_invalid_provider_rows(monkeypatch, row):
    from webapp.research_source_adapters import build_production_research_source_catalog
    class Response(_FakeResponse):
        status_code = 200
        def raise_for_status(self): pass
        def iter_content(self, chunk_size): yield json.dumps({'results': [row]}).encode()
        def close(self): pass
    class Session:
        def mount(self, prefix, adapter):
            assert adapter.max_retries.total == 0
        def post(self, url, **kwargs): return Response()
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    with pytest.raises(ValueError, match='source_unknown'):
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='now')


@pytest.mark.parametrize('name', ['local_pdf.retrieve.v1', 'mcp.foo.v1', 'web.deepseek.search.v1', 'web.other.search.v1'])
def test_unsupported_operations_are_not_in_catalog(name):
    from webapp.research_source_adapters import build_production_research_source_catalog
    assert name not in build_production_research_source_catalog()


def test_tavily_rejects_too_many_provider_rows(monkeypatch):
    from webapp.research_source_adapters import build_production_research_source_catalog
    class Response(_FakeResponse):
        status_code = 200
        def raise_for_status(self): pass
        def iter_content(self, chunk_size): yield json.dumps({'results': [{'url': 'https://example.test', 'title': 't', 'content': 'c'}] * 6}).encode()
        def close(self): pass
    class Session:
        def mount(self, *args): pass
        def post(self, url, **kwargs): return Response()
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    with pytest.raises(ValueError, match='source_unknown'):
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='now')

@pytest.mark.parametrize('mode', ['missing_length', 'false_length', 'compressed', 'unused_field', 'huge_chunk'])
def test_tavily_bounds_decoded_response_and_closes(monkeypatch, mode):
    import gzip
    import io
    import json
    from urllib3.response import HTTPResponse
    import requests
    from webapp.research_source_adapters import build_production_research_source_catalog

    body = json.dumps({'results': [], 'unused': 'sensitive-body-' + 'x' * (1024 * 1024)}).encode()
    wire = gzip.compress(body) if mode == 'compressed' else body
    response = requests.Response()
    response.status_code = 200
    response.raw = HTTPResponse(body=io.BytesIO(wire), headers={'Content-Encoding': 'gzip'} if mode == 'compressed' else {}, preload_content=False)
    response.headers = {} if mode == 'missing_length' else {'Content-Length': '1'}
    if mode == 'compressed': response.headers['Content-Encoding'] = 'gzip'
    closed = []
    original_close = response.close
    def close():
        closed.append(True)
        original_close()
    response.close = close
    if mode == 'huge_chunk':
        response.raw.stream = lambda chunk_size, decode_content: iter([body])
    calls = []
    class Session:
        def mount(self, prefix, adapter): assert adapter.max_retries.total == 0
        def post(self, url, **kwargs):
            calls.append(kwargs)
            return response
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    with pytest.raises(ValueError) as exc:
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='now')
    assert str(exc.value) == 'source_unknown'
    assert closed == [True]
    assert len(calls) == 1 and calls[0]['stream'] is True and calls[0]['allow_redirects'] is False

@pytest.mark.parametrize('size,accepted', [(1024 * 1024, True), (1024 * 1024 + 1, False)])
def test_tavily_raw_response_byte_boundary(monkeypatch, size, accepted):
    from webapp.research_source_adapters import build_production_research_source_catalog
    prefix, suffix = b'{"results":[],"unused":"', b'"}'
    body = prefix + b'x' * (size - len(prefix) - len(suffix)) + suffix
    closed = []
    class Response(_FakeResponse):
        status_code = 200
        def iter_content(self, chunk_size):
            for start in range(0, len(body), chunk_size):
                yield body[start:start + chunk_size]
        def close(self): closed.append(True)
    class Session:
        def mount(self, *args): pass
        def post(self, *args, **kwargs): return Response()
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    adapter = build_production_research_source_catalog()['web.tavily.search.v1']
    if accepted:
        assert adapter.execute({'query': 'x'}, fetched_at='now').evidence == ()
    else:
        with pytest.raises(ValueError, match='^source_unknown$'):
            adapter.execute({'query': 'x'}, fetched_at='now')
    assert closed == [True]


def test_tavily_stream_error_is_redacted_and_closed(monkeypatch):
    from webapp.research_source_adapters import build_production_research_source_catalog
    closed = []
    class Response(_FakeResponse):
        status_code = 200
        def iter_content(self, chunk_size):
            raise RuntimeError('secret provider body')
            yield b''
        def close(self): closed.append(True)
    class Session:
        def mount(self, *args): pass
        def post(self, *args, **kwargs): return Response()
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    with pytest.raises(ValueError, match='^source_unknown$') as exc:
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='now')
    assert exc.value.__cause__ is None and closed == [True]


def test_tavily_redirect_does_not_implicitly_consume_body(monkeypatch):
    import io
    import requests
    from requests.adapters import BaseAdapter
    from urllib3.response import HTTPResponse
    from webapp.research_source_adapters import build_production_research_source_catalog
    calls, closed = [], []
    class Raw(HTTPResponse):
        def read(self, *args, **kwargs):
            pytest.fail('redirect body was consumed')
        def close(self):
            closed.append(True)
            super().close()
    class Transport(BaseAdapter):
        def send(self, request, **kwargs):
            calls.append(kwargs)
            response = requests.Response()
            response.status_code = 302
            response.headers['Location'] = 'https://redirect.invalid/'
            response.url = request.url
            response.request = request
            response.raw = Raw(body=io.BytesIO(b'secret'), preload_content=False)
            return response
        def close(self): pass
    real_session = requests.Session
    def session():
        instance = real_session()
        instance.trust_env = False
        instance.mount = lambda prefix, adapter: real_mount(prefix, Transport())
        real_mount = real_session.mount.__get__(instance)
        return instance
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', session)
    with pytest.raises(ValueError, match='^source_unknown$'):
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='now')
    assert len(calls) == 1 and calls[0]['stream'] is True and closed

@pytest.mark.parametrize('encoding,kind', [('gzip', 'valid'), ('deflate', 'valid'), ('gzip', 'truncated'), ('gzip', 'trailing'), ('gzip', 'invalid'), ('br', 'invalid'), ('gzip, deflate', 'invalid')])
def test_tavily_compressed_stream_validation(monkeypatch, encoding, kind):
    import gzip
    import io
    import zlib
    import requests
    from urllib3.response import HTTPResponse
    from webapp.research_source_adapters import build_production_research_source_catalog
    body = b'{"results":[]}'
    wire = zlib.compress(body) if encoding == 'deflate' else gzip.compress(body)
    if kind == 'truncated': wire = wire[:-2]
    if kind == 'trailing': wire += b'trailing'
    if kind == 'invalid': wire = b'invalid'
    response = requests.Response()
    response.status_code = 200
    response.headers['Content-Encoding'] = encoding
    response.raw = HTTPResponse(body=io.BytesIO(wire), preload_content=False)
    closed = []
    original_close = response.close
    def close():
        closed.append(True)
        original_close()
    response.close = close
    class Session:
        def mount(self, *args): pass
        def post(self, *args, **kwargs): return response
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    adapter = build_production_research_source_catalog()['web.tavily.search.v1']
    if kind == 'valid':
        assert adapter.execute({'query': 'x'}, fetched_at='now').evidence == ()
    else:
        with pytest.raises(ValueError, match='^source_unknown$'):
            adapter.execute({'query': 'x'}, fetched_at='now')
    assert closed == [True]


def test_tavily_closes_session_when_response_close_raises(monkeypatch):
    from webapp.research_source_adapters import build_production_research_source_catalog
    closed = []
    class Response(_FakeResponse):
        status_code = 200
        def iter_content(self, chunk_size): yield b'{"results":[]}'
        def close(self):
            closed.append('response')
            raise RuntimeError('private close error')
    class Session:
        def mount(self, *args): pass
        def post(self, *args, **kwargs): return Response()
        def close(self): closed.append('session')
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    with pytest.raises(ValueError, match='^source_unknown$'):
        build_production_research_source_catalog()['web.tavily.search.v1'].execute({'query': 'x'}, fetched_at='now')
    assert closed == ['response', 'session']


@pytest.mark.parametrize('encoding', ['gzip', 'deflate'])
@pytest.mark.parametrize('case', ['exact', 'over', 'wire_over', 'member', 'split_tail', 'truncated', 'invalid'])
def test_tavily_compressed_limits_use_bounded_zlib_and_close(monkeypatch, encoding, case):
    import gzip
    import zlib
    from webapp import research_source_adapters as adapters

    limit = 1024 * 1024
    prefix, suffix = b'{"results":[],"unused":"', b'"}'
    size = limit + (case == 'over') if case in ('exact', 'over') else 100
    body = prefix + b'x' * (size - len(prefix) - len(suffix)) + suffix
    compress = gzip.compress if encoding == 'gzip' else zlib.compress
    wire = compress(body)
    if case == 'wire_over':
        import random
        wire = compress(random.Random(7).randbytes(limit + 1024))
        assert len(wire) > limit
    if case == 'member': wire += compress(b'{}')
    if case == 'truncated': wire = wire[:-2]
    if case == 'invalid': wire = b'invalid'
    chunks = [wire, b'tail'] if case == 'split_tail' else [wire[i:i + 128] for i in range(0, len(wire), 128)]
    closed, calls, flushes = [], [], []
    original = zlib.decompressobj
    class Spy:
        def __init__(self, *args):
            self.real = original(*args)
            self.output = 0
        def decompress(self, data, *args, **kwargs):
            max_length = args[0] if args else kwargs.get('max_length', 0)
            calls.append((max_length, limit - self.output + 1))
            result = self.real.decompress(data, *args, **kwargs)
            self.output += len(result)
            return result
        def flush(self, *args, **kwargs):
            flushes.append(True)
            return self.real.flush(*args, **kwargs)
        def __getattr__(self, name): return getattr(self.real, name)
    class Response(_FakeResponse):
        status_code = 200
        headers = {'Content-Encoding': encoding}
        def iter_content(self, chunk_size): yield from chunks
        def close(self): closed.append('response')
    class Session:
        def mount(self, *args): pass
        def post(self, *args, **kwargs): return Response()
        def close(self): closed.append('session')
    monkeypatch.setenv('TAVILY_API_KEY', 'synthetic')
    monkeypatch.setattr('requests.Session', Session)
    monkeypatch.setattr(adapters.zlib, 'decompressobj', Spy)
    adapter = adapters.build_production_research_source_catalog()['web.tavily.search.v1']
    if case == 'exact':
        assert adapter.execute({'query': 'x'}, fetched_at='now').evidence == ()
    else:
        with pytest.raises(ValueError, match='^source_unknown$'):
            adapter.execute({'query': 'x'}, fetched_at='now')
    assert closed == ['response', 'session']
    assert not flushes
    assert all(0 < maximum <= remaining for maximum, remaining in calls)
    assert calls or case == 'wire_over'
