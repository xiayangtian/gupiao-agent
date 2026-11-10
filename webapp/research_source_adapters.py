"""Validation primitives for research web sources; not connected to research routes."""

from urllib.parse import urlsplit, urlunsplit
from dataclasses import dataclass
from types import MappingProxyType
import hashlib
import json
import os
import zlib
from contextlib import nullcontext, contextmanager

import requests
from requests.adapters import HTTPAdapter
from financial_report_fetcher.rag.web_search import TavilyWebSearch, normalize_search_query
from webapp.chat_models import EvidenceArtifact


def sanitize_research_web_url(url: str) -> str:
    """Keep only a credential-free HTTP(S) location, never query or fragment."""
    if not isinstance(url, str) or not url or len(url) > 2000 or url != url.strip():
        raise ValueError("invalid_url")
    if "\\" in url or any(ord(char) < 33 or ord(char) == 127 for char in url):
        raise ValueError("invalid_url")
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.netloc or not parts.hostname
                or "%" in parts.netloc or parts.username is not None or parts.password is not None):
            raise ValueError("invalid_url")
        # Accessing port also rejects malformed and out-of-range ports.
        parts.port
    except ValueError:
        raise ValueError("invalid_url") from None
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


@dataclass(frozen=True)
class DirectSourceProduct:
    evidence: tuple[EvidenceArtifact, ...]
    facts: tuple
    locators: tuple[tuple[int, str], ...]
    source_rows: tuple = ()


def _project_rows(rows, count):
    if not isinstance(rows, list) or len(rows) > count:
        raise ValueError("source_unknown")
    projected = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("source_unknown")
        values = {}
        for key, limit in (("url", 2000), ("title", 300), ("content", 1200), ("published_date", 80)):
            value = row.get(key, "")
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError("source_unknown")
            values[key] = value
        if not values["url"] or not values["title"].strip() or not values["content"].strip():
            raise ValueError("source_unknown")
        values["url"] = sanitize_research_web_url(values["url"])
        projected.append(values)
    return projected


def derive_tavily_product(rows, *, fetched_at):
    """Derive the v1 product from bounded source rows without performing I/O."""
    if not isinstance(fetched_at, str) or not fetched_at:
        raise ValueError("source_unknown")
    rows = _project_rows(rows, 5)
    evidence, locators = [], []
    for index, row in enumerate(rows):
        digest = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        locators.append((index, digest))
        evidence.append(EvidenceArtifact.web(row["url"], row["title"], row["content"], published_at=row["published_date"], fetched_at=fetched_at))
    return DirectSourceProduct(tuple(evidence), (), tuple(locators), tuple(rows))


_MAX_RESEARCH_RESPONSE_BYTES = 1024 * 1024


def _read_bounded_response(response):
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding not in {"identity", "gzip", "deflate"}:
        raise ValueError("source_unknown")
    decoder = zlib.decompressobj(31 if encoding == "gzip" else zlib.MAX_WBITS) if encoding != "identity" else None
    data = bytearray()
    wire_bytes = 0
    for chunk in response.raw.stream(16384, decode_content=False):
        wire_bytes += len(chunk)
        if wire_bytes > _MAX_RESEARCH_RESPONSE_BYTES:
            raise ValueError("source_unknown")
        if decoder is None:
            if len(chunk) > _MAX_RESEARCH_RESPONSE_BYTES - len(data):
                raise ValueError("source_unknown")
            data.extend(chunk)
            continue
        if decoder.eof:
            raise ValueError("source_unknown")
        while chunk:
            decoded = decoder.decompress(chunk, _MAX_RESEARCH_RESPONSE_BYTES - len(data) + 1)
            data.extend(decoded)
            if len(data) > _MAX_RESEARCH_RESPONSE_BYTES or decoder.unused_data:
                raise ValueError("source_unknown")
            chunk = decoder.unconsumed_tail
    if decoder is not None and not decoder.eof:
        raise ValueError("source_unknown")
    return data


class _DispatchRejected(ValueError):
    """Trusted broker rejection before transport entry."""


class _GuardedHTTPAdapter(HTTPAdapter):
    def __init__(self, send_boundary):
        super().__init__(max_retries=0)
        self._send_boundary = send_boundary

    def send(self, request, **kwargs):
        with self._send_boundary():
            return super().send(request, **kwargs)


def _tavily_rows(query, count, depth, send_boundary=nullcontext):
    api_key = os.getenv("TAVILY_API_KEY", "").strip()
    if not api_key:
        raise ValueError("source_unknown")
    session = requests.Session()
    # requests otherwise consumes redirect bodies while constructing response.next.
    session.get_redirect_target = lambda response: None
    session.mount("https://", _GuardedHTTPAdapter(send_boundary))
    response = None
    try:
        response = session.post(
            TavilyWebSearch.endpoint,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"query": query, "search_depth": depth, "max_results": count,
                  "topic": "general", "include_answer": False, "include_raw_content": False},
            timeout=15, allow_redirects=False, stream=True,
        )
        if not 200 <= response.status_code < 300:
            raise ValueError("source_unknown")
        data = _read_bounded_response(response)
        body = json.loads(data)
        if not isinstance(body, dict) or "error" in body or "results" not in body:
            raise ValueError("source_unknown")
        return _project_rows(body["results"], count)
    finally:
        try:
            if response is not None:
                response.close()
        finally:
            close = getattr(session, "close", None)
            if close is not None:
                close()


@dataclass(frozen=True)
class _TavilyAdapter:
    adapter_id: str = "web.tavily.search.v1"
    adapter_version: str = "1"
    normalizer_version: str = "1"
    provider: str = "tavily"
    category: str = "web"
    policy_tool: str = "web_search"

    def validate(self, arguments) -> None:
        """Check the closed schema without performing I/O."""
        if not isinstance(arguments, dict) or set(arguments) - {"query", "max_results", "search_depth"}:
            raise ValueError("invalid_arguments")
        query = arguments.get("query")
        count = arguments.get("max_results", 5)
        depth = arguments.get("search_depth", "basic")
        if (not isinstance(query, str) or not query.strip() or len(query) > 300
                or normalize_search_query(query) != query
                or type(count) is not int or not 1 <= count <= 5
                or not isinstance(depth, str) or depth not in {"basic", "advanced"}):
            raise ValueError("invalid_arguments")

    def execute(self, arguments, *, fetched_at, send_boundary=nullcontext):
        self.validate(arguments)
        query = arguments["query"]
        count = arguments.get("max_results", 5)
        depth = arguments.get("search_depth", "basic")
        if not isinstance(fetched_at, str) or not fetched_at:
            raise ValueError("invalid_arguments")
        try:
            rows = _tavily_rows(query, count, depth, send_boundary)
            return derive_tavily_product(rows, fetched_at=fetched_at)
        except _DispatchRejected:
            raise
        except Exception:
            raise ValueError("source_unknown") from None


def build_production_research_source_catalog():
    return MappingProxyType({"web.tavily.search.v1": _TavilyAdapter()})


@dataclass(frozen=True)
class _DeepSeekAdapter:
    adapter_id: str = "web.deepseek.search.v1"
    adapter_version: str = "1"
    normalizer_version: str = "1"
    provider: str = "deepseek"
    category: str = "web"
    policy_tool: str = "web_search"

    def validate(self, arguments):
        if not isinstance(arguments, dict) or set(arguments) - {"query", "count", "need_content"}:
            raise ValueError("invalid_arguments")
        query = arguments.get("query")
        count = arguments.get("count", 5)
        content = arguments.get("need_content", True)
        if (not isinstance(query, str) or not query.strip() or len(query) > 128
                or normalize_search_query(query) != query or type(count) is not int
                or not 1 <= count <= 5 or type(content) is not bool):
            raise ValueError("invalid_arguments")

    def execute(self, arguments, *, fetched_at, transaction, send_boundary=nullcontext):
        return _execute_deepseek(arguments, fetched_at=fetched_at, transaction=transaction, send_boundary=send_boundary)


def _execute_deepseek(arguments, *, fetched_at, transaction, send_boundary=nullcontext):
    """Private, unwired transport; the broker supplies its own transaction."""
    from webapp.research_deepseek_transaction import _ResearchDeepSeekTransaction
    if (type(transaction) is not _ResearchDeepSeekTransaction or not isinstance(arguments, dict)
            or set(arguments) - {"query", "count", "need_content"}):
        raise ValueError("invalid_arguments")
    query = arguments.get("query")
    count = arguments.get("count", 5)
    need_content = arguments.get("need_content", True)
    if (not isinstance(query, str) or not query.strip() or len(query) > 128
            or normalize_search_query(query) != query or type(count) is not int
            or not 1 <= count <= 5 or type(need_content) is not bool
            or not isinstance(fetched_at, str) or not fetched_at):
        raise ValueError("invalid_arguments")
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise ValueError("source_unknown")
    session = requests.Session()
    session.trust_env = False
    session.get_redirect_target = lambda response: None
    @contextmanager
    def dispatch_boundary():
        with send_boundary():
            transaction.dispatched()
            yield
    session.mount("https://", _GuardedHTTPAdapter(dispatch_boundary))
    response = None
    try:
        response = session.post(
            "https://api.deepseek.com/v1/tools/search",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"query": query, "count": count, "need_content": need_content},
            timeout=15, allow_redirects=False, stream=True,
        )
        if not 200 <= response.status_code < 300:
            raise ValueError("source_unknown")
        body = json.loads(_read_bounded_response(response))
        if not isinstance(body, dict):
            raise ValueError("source_unknown")
        rows = body.get("results")
        if type(rows) is not list or not rows:
            raise ValueError("source_unknown")
        transaction.observe_valid_results(rows)
        if "error" in body:
            raise ValueError("source_unknown")
        # DeepSeek's documented aliases are mapped before strict projection.
        mapped = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("source_unknown")
            mapped.append({"url": row.get("url", ""), "title": row.get("title", ""),
                           "content": row.get("content") or row.get("summary", ""),
                           "published_date": row.get("date") or row.get("published_date", "")})
        return derive_tavily_product(_project_rows(mapped, count), fetched_at=fetched_at)
    except _DispatchRejected:
        raise
    except Exception:
        raise ValueError("source_unknown") from None
    finally:
        cleanup_failed = False
        try:
            if response is not None:
                response.close()
        except Exception:
            cleanup_failed = True
        try:
            session.close()
        except Exception:
            cleanup_failed = True
        if cleanup_failed:
            raise ValueError("source_unknown") from None
