"""webapp.chat_store — 智能问答历史会话的 JSON 文件持久化。

会话以 {id, title, messages, created_at, updated_at} 结构落盘到
data/chat_sessions.json（已加入 .gitignore）。提供新建/列表/读取/追加接口，
供 /api/chat/stream 与 /api/chat/sessions 端点使用；线程安全、写盘原子。
"""

import json
import logging
import os
import re
import threading
import uuid
from contextlib import contextmanager
from functools import wraps
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from webapp.chat_models import AnswerRun, ChatMessage
from webapp.research_models import ResearchRun

logger = logging.getLogger(__name__)

DEFAULT_PATH = "data/chat_sessions.json"
_GRAPH_CONTEXT_SENSITIVE_KEY = re.compile(r'(?i)(?:api[_-]?key|authorization|password|secret|cookie|headers?|pdf_(?:bytes|text|data|content)|document|page_content|full_text|raw_text|source_html)')
_GRAPH_CONTEXT_SENSITIVE_VALUE = re.compile(r'(?i)(?:\bsk-[A-Za-z0-9_-]{16,}\b|\bbearer\s+[A-Za-z0-9._-]{12,}\b|\bdata:[^,]{0,120};base64,)')

# 会话标题取首条用户消息的最大字符数
TITLE_MAX_CHARS = 24
PENDING_CLARIFICATION_TTL = timedelta(minutes=15)
_PENDING_FIELDS = frozenset({"version", "created_at", "missing_field", "intent", "company_code", "market_window", "financial_period", "question"})
_PENDING_MISSING_FIELDS = frozenset({"subject", "window", "kind"})
_PENDING_INTENTS = frozenset({"market_quote", "market_trend", "market_recap", "report_fact", "financial_trend"})


@dataclass(frozen=True)
class ChatSessionRun:
    """Read-only metadata needed by the derived research-workspace index."""

    session_id: str
    title: str
    updated_at: str
    run: AnswerRun
    research_run: ResearchRun | None = None


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _message_now_iso() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


class ChatStoreReadOnlyError(RuntimeError):
    """会话数据不能安全写入。"""


class ChatStore:
    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or DEFAULT_PATH
        self._lock = threading.RLock()
        self._session_delete_hooks: List[Callable[[str], None]] = []
        self._read_only = False
        self._loaded_raw = None
        self._data = self._load()
        self._loaded_cache = json.dumps(self._data, sort_keys=True, ensure_ascii=False)

    # ── 持久化 ──────────────────────────────────────────────

    @staticmethod
    def _normalize_message(message: Mapping[str, Any] | ChatMessage) -> Dict[str, Any]:
        """Convert v1 role/content messages and v2 messages to the ChatMessage contract."""
        if isinstance(message, ChatMessage):
            return message.to_dict()
        return ChatMessage.from_dict(message).to_dict()

    @classmethod
    def _normalize_session(cls, session: Mapping[str, Any]) -> Dict[str, Any]:
        normalized = dict(session)
        messages = session.get("messages", [])
        if not isinstance(messages, list):
            raise ValueError("session messages must be a JSON array")
        normalized["messages"] = [cls._normalize_message(message) for message in messages]
        return normalized

    @staticmethod
    def _preserves_original(original: Any, normalized: Any) -> bool:
        if isinstance(original, dict):
            return isinstance(normalized, dict) and all(
                key in normalized and ChatStore._preserves_original(value, normalized[key])
                for key, value in original.items()
            )
        if isinstance(original, list):
            return isinstance(normalized, list) and len(original) == len(normalized) and all(
                ChatStore._preserves_original(a, b) for a, b in zip(original, normalized)
            )
        return type(original) is type(normalized) and original == normalized

    @staticmethod
    def _unique_object(pairs: list) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def _load(self) -> Dict[str, Any]:
        empty = {"schema_version": 2, "sessions": [], "supplements": {}, "research_runs": {}}
        try:
            # os.replace would replace a file symlink itself rather than its target.
            if os.path.islink(self.path):
                self._read_only = True
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f, object_pairs_hook=self._unique_object)
                self._loaded_raw = json.dumps(data, sort_keys=True, ensure_ascii=False)
        except FileNotFoundError:
            if os.path.lexists(self.path):
                self._read_only = True
                logger.error("会话存储路径不可用，已进入只读模式")
            return empty
        except (OSError, UnicodeError, ValueError):
            self._read_only = True
            logger.error("会话存储无法安全读取，已进入只读模式")
            return empty
        if not isinstance(data, dict) or not isinstance(data.get("sessions"), list):
            self._read_only = True
            return empty
        version = data.get("schema_version", 1)
        if type(version) is not int or version not in (1, 2):
            self._read_only = True
        result = dict(data)  # 保留未知顶层字段，避免正常写入时丢失。
        result["schema_version"] = 2
        result["sessions"] = []
        seen = set()
        for session in data["sessions"]:
            try:
                if not isinstance(session, Mapping) or not isinstance(session.get("id"), str) or not session["id"] or session["id"] in seen:
                    raise ValueError("invalid session identity")
                normalized = self._normalize_session(session)
                if not self._preserves_original(session, normalized):
                    self._read_only = True
                result["sessions"].append(normalized)
                seen.add(session["id"])
            except Exception:
                # A damaged historical record must not hide other sessions.
                self._read_only = True
        for key in ("supplements", "research_runs"):
            values = data.get(key, {})
            if not isinstance(values, Mapping):
                self._read_only = True
                result[key] = {}
                continue
            result[key] = {}
            for item_id, value in values.items():
                valid = isinstance(value, Mapping)
                if key == "research_runs" and valid:
                    valid = isinstance(value.get("session_id"), str) and isinstance(value.get("run"), Mapping)
                if not valid:
                    self._read_only = True
                    continue
                result[key][item_id] = dict(value)
        if self._read_only:
            logger.error("会话存储包含无法安全保存的数据，已进入只读模式")
        return result

    def require_writable(self) -> None:
        with self._lock:
            if self._read_only:
                raise ChatStoreReadOnlyError("会话历史无法安全写入，请先检查存储文件")

    @contextmanager
    def lifecycle_lock(self):
        """Coordinate trusted research operations with existing store writers."""
        with self._lock:
            yield

    def fresh_authority_data(self) -> Dict[str, Any]:
        """Read strict durable authority without replacing the in-memory snapshot."""
        with self._lock:
            self.require_writable()
            try:
                if os.path.islink(self.path):
                    raise ValueError('authority_invalid')
                fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
                with os.fdopen(fd, encoding='utf-8') as f:
                    data = json.load(f, object_pairs_hook=self._unique_object,
                                     parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite')))
                if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
                        or data['schema_version'] != 2 or not isinstance(data.get('sessions'), list)
                        or not isinstance(data.get('research_runs', {}), dict)
                        or not isinstance(data.get('supplements', {}), dict)):
                    raise ValueError('authority_invalid')
                return data
            except (OSError, UnicodeError, ValueError) as exc:
                raise ValueError('authority_invalid') from exc

    def _require_current_authority_document(self) -> None:
        """Refuse stale-cache writes if the durable document has changed."""
        try:
            self.require_writable()
            if os.path.islink(self.path):
                raise ValueError('chat store cannot safely delete or write')
            fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
            with os.fdopen(fd, encoding='utf-8') as f:
                durable = json.load(f, object_pairs_hook=self._unique_object,
                                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite')))
            raw = json.dumps(durable, sort_keys=True, ensure_ascii=False, allow_nan=False)
            cached = json.dumps(self._data, sort_keys=True, ensure_ascii=False, allow_nan=False)
            if raw != self._loaded_raw or cached != self._loaded_cache:
                raise ValueError('chat store cannot safely delete or write')
        except (OSError, ValueError, TypeError, RecursionError):
            self._read_only = True
            raise

    def save_graph_run_context(self, sid: str, run_id: str, context: Mapping[str, Any], *,
                               research_run_id: str) -> bool:
        """Store bounded immutable server-owned research context, never a client grant."""
        with self._lock:
            self.require_writable()
            if (not all(isinstance(value, str) and value and len(value) <= 128
                        for value in (sid, run_id, research_run_id)) or not isinstance(context, Mapping)):
                return False

            def safe(value: Any, depth: int = 0) -> bool:
                if depth > 8:
                    return False
                if value is None or isinstance(value, (bool, int, float)):
                    return True
                if isinstance(value, str):
                    return len(value) <= 16000 and not _GRAPH_CONTEXT_SENSITIVE_VALUE.search(value)
                if isinstance(value, dict):
                    return len(value) <= 100 and all(
                        isinstance(key, str) and key and len(key) <= 80
                        and not _GRAPH_CONTEXT_SENSITIVE_KEY.search(key) and safe(item, depth + 1)
                        for key, item in value.items())
                if isinstance(value, list):
                    return len(value) <= 200 and all(safe(item, depth + 1) for item in value)
                return False

            try:
                encoded = json.dumps(dict(context), ensure_ascii=False, allow_nan=False, separators=(',', ':'))
                if len(encoded.encode('utf-8')) > 32000:
                    return False
                normalized = json.loads(encoded)
                if not safe(normalized):
                    return False
            except (TypeError, ValueError, RecursionError):
                return False
            if not any(s.get('id') == sid for s in self._data['sessions']):
                return False
            self._require_current_authority_document()
            contexts = self._data.setdefault('graph_run_contexts', {})
            if not isinstance(contexts, dict):
                raise ChatStoreReadOnlyError('会话历史无法安全写入，请先检查存储文件')
            candidate = {'session_id': sid, 'research_run_id': research_run_id, 'context': normalized}
            if run_id in contexts:
                return contexts[run_id] == candidate
            contexts[run_id] = candidate
            try:
                self._save()
            except Exception:
                # Replace may have an unknown outcome; prevent later stale writes.
                self._read_only = True
                raise
            return True

    def cancel_research_graph(self, sid: str, research_run_id: str, graph_run_id: str,
                              stop_event: threading.Event) -> None:
        """Persist an irreversible cancellation before notifying the worker."""
        with self._lock:
            self.require_writable()
            record = self._data.get('graph_run_contexts', {}).get(graph_run_id)
            if (not isinstance(record, Mapping) or record.get('session_id') != sid
                    or record.get('research_run_id') != research_run_id):
                raise ValueError('invalid graph ownership')
            self._require_current_authority_document()
            markers = self._data.setdefault('research_cancellations', {})
            if not isinstance(markers, dict):
                raise ValueError('invalid cancellation store')
            marker = {'session_id': sid, 'research_run_id': research_run_id}
            if graph_run_id in markers:
                if markers[graph_run_id] != marker:
                    raise ValueError('invalid cancellation marker')
            else:
                markers[graph_run_id] = marker
                try:
                    self._save()
                except Exception:
                    # The disk outcome may be unknown; fail closed, including future writes.
                    self._read_only = True
                    raise
            stop_event.set()

    def _save(self) -> None:
        self.require_writable()
        self._data["schema_version"] = 2
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
        self._loaded_raw = json.dumps(self._data, sort_keys=True, ensure_ascii=False)
        self._loaded_cache = self._loaded_raw

    # ── 查询 ────────────────────────────────────────────────

    def list_sessions(self) -> List[Dict[str, Any]]:
        """按更新时间降序返回会话摘要（不含完整消息）"""
        with self._lock:
            sessions = sorted(
                self._data["sessions"],
                key=lambda s: s.get("updated_at", ""),
                reverse=True,
            )
            summaries = []
            for session in sessions:
                latest_run = next(
                    (
                        message.get("run")
                        for message in reversed(session.get("messages", []))
                        if message.get("role") == "assistant"
                        and isinstance(message.get("run"), Mapping)
                    ),
                    None,
                )
                scope = latest_run.get("scope") if latest_run else None
                companies = scope.get("companies", []) if isinstance(scope, Mapping) else []
                summaries.append({
                    "id": session["id"],
                    "title": session.get("title") or "新会话",
                    "message_count": len(session.get("messages", [])),
                    "created_at": session.get("created_at", ""),
                    "updated_at": session.get("updated_at", ""),
                    "status": latest_run.get("status") if latest_run else None,
                    "scope_mode": scope.get("mode") if isinstance(scope, Mapping) else None,
                    "company_codes": [
                        company.get("code") for company in companies
                        if isinstance(company, Mapping) and isinstance(company.get("code"), str)
                    ],
                })
            return summaries

    def get_session(self, sid: str) -> Optional[Dict[str, Any]]:
        """返回会话深拷贝（含完整消息）；不存在返回 None"""
        with self._lock:
            for s in self._data["sessions"]:
                if s["id"] == sid:
                    return json.loads(json.dumps(s, ensure_ascii=False))
            return None

    def get_messages(self, sid: str) -> List[Dict[str, str]]:
        """Return model-compatible role/content messages without persisted run metadata."""
        session = self.get_session(sid)
        if not session:
            return []
        messages = []
        for message in session.get("messages", []):
            run = message.get("run")
            if (
                message.get("role") == "assistant"
                and not message.get("content")
                and isinstance(run, Mapping)
                and run.get("status") == "failed"
            ):
                continue
            messages.append({
                "role": message.get("role", ""),
                "content": message.get("content", ""),
            })
        return messages

    def iter_session_runs(self) -> List[ChatSessionRun]:
        """Return immutable AnswerRun/ResearchRun metadata without message content.

        The workspace is a derived view, so callers receive parsed immutable run
        contracts rather than mutable session dictionaries or raw chat messages.
        Invalid historic records are ignored just as unavailable evidence is.
        """
        with self._lock:
            records: List[ChatSessionRun] = []
            for session in self._data["sessions"]:
                session_id = session.get("id")
                if not isinstance(session_id, str):
                    continue
                title = session.get("title") if isinstance(session.get("title"), str) else "新会话"
                updated_at = session.get("updated_at") if isinstance(session.get("updated_at"), str) else ""
                for message in session.get("messages", []):
                    if message.get("role") != "assistant" or not isinstance(message.get("run"), Mapping):
                        continue
                    try:
                        run = AnswerRun.from_dict(message["run"])
                    except ValueError:
                        continue
                    research_run = None
                    if run.research_run_id:
                        saved = self._data.get("research_runs", {}).get(run.research_run_id)
                        if isinstance(saved, Mapping) and saved.get("session_id") == session_id:
                            try:
                                research_run = ResearchRun.from_dict(saved.get("run", {}))
                            except ValueError:
                                pass
                    records.append(ChatSessionRun(
                        session_id=session_id,
                        title=title,
                        updated_at=updated_at,
                        run=run,
                        research_run=research_run,
                    ))
            return records

    # ── 写入 ────────────────────────────────────────────────

    @staticmethod
    def _write_guard(method: Callable) -> Callable:
        @wraps(method)
        def guarded(self, *args, **kwargs):
            self.require_writable()
            return method(self, *args, **kwargs)
        return guarded

    @_write_guard
    def create_session(self) -> Dict[str, Any]:
        with self._lock:
            now = _now_iso()
            session: Dict[str, Any] = {
                "id": uuid.uuid4().hex[:12],
                "title": "新会话",
                "messages": [],
                "created_at": now,
                "updated_at": now,
            }
            self._data["sessions"].append(session)
            self._save()
            return dict(session)

    @_write_guard
    def get_or_create_empty(self) -> Dict[str, Any]:
        """已有「未对话过的新会话」（空会话）则复用，否则新建。

        供「新会话」入口使用：保证历史列表最多保留一个待用的空会话，
        避免反复创建导致空会话堆积。
        """
        with self._lock:
            for s in self._data["sessions"]:
                if not s.get("messages"):
                    return dict(s)
            return self.create_session()

    @_write_guard
    def get_or_create(self, sid: Optional[str]) -> Dict[str, Any]:
        """按 id 取会话；不存在或未传 id 时创建独立新会话"""
        if sid:
            existing = self.get_session(sid)
            if existing:
                return existing
        return self.create_session()

    @_write_guard
    def rename_session(self, sid: str, title: str) -> Optional[Dict[str, Any]]:
        """重命名会话标题；不存在返回 None"""
        title = (title or "").strip()
        if not title:
            return None
        with self._lock:
            for s in self._data["sessions"]:
                if s["id"] != sid:
                    continue
                s["title"] = title[:TITLE_MAX_CHARS]
                s["updated_at"] = _now_iso()
                self._save()
                return dict(s)
            return None

    @staticmethod
    def _normalize_pending(pending: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(pending, Mapping) or set(pending) != _PENDING_FIELDS:
            raise ValueError("pending clarification has an invalid shape")
        record = dict(pending)
        if not isinstance(record["version"], str) or not record["version"].strip():
            raise ValueError("pending clarification version is required")
        if record["missing_field"] not in _PENDING_MISSING_FIELDS:
            raise ValueError("pending clarification field is unsupported")
        if record["intent"] not in _PENDING_INTENTS:
            raise ValueError("pending clarification intent is unsupported")
        code = record["company_code"]
        if code is not None and (not isinstance(code, str) or len(code) != 6 or not code.isdigit()):
            raise ValueError("pending clarification company code is invalid")
        window = record["market_window"]
        if window is not None and (
            not isinstance(window, Mapping)
            or set(window) - {"kind", "label", "start_date", "end_date", "trading_days", "timezone"}
            or window.get("kind") not in {"calendar_week", "rolling_trading_days", "explicit"}
            or not isinstance(window.get("label"), str)
        ):
            raise ValueError("pending clarification market window is invalid")
        period = record["financial_period"]
        if period is not None and not isinstance(period, str):
            raise ValueError("pending clarification financial period is invalid")
        if not isinstance(record["question"], str) or not record["question"].strip():
            raise ValueError("pending clarification question is required")
        try:
            created = datetime.fromisoformat(str(record["created_at"]))
        except (TypeError, ValueError) as exc:
            raise ValueError("pending clarification timestamp is invalid") from exc
        if created.tzinfo is None or created.utcoffset() is None:
            raise ValueError("pending clarification timestamp must include a timezone")
        record["created_at"] = created.astimezone(timezone.utc).isoformat()
        return json.loads(json.dumps(record, ensure_ascii=False))

    @staticmethod
    def _utc_now(now: datetime) -> datetime:
        if not isinstance(now, datetime):
            raise ValueError("now must be a datetime")
        if now.tzinfo is None or now.utcoffset() is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)

    @_write_guard
    def save_pending(self, sid: str, pending: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """Replace a session's single validated clarification slot."""
        record = self._normalize_pending(pending)
        with self._lock:
            for session in self._data["sessions"]:
                if session.get("id") != sid:
                    continue
                session["pending_clarification"] = record
                session["updated_at"] = _now_iso()
                self._save()
                return json.loads(json.dumps(record, ensure_ascii=False))
        return None

    @_write_guard
    def consume_pending(self, sid: str, *, now: datetime, expected_version: str) -> Optional[Dict[str, Any]]:
        """Atomically consume an unexpired slot once, bound to its session and version."""
        current = self._utc_now(now)
        if not isinstance(expected_version, str) or not expected_version:
            return None
        with self._lock:
            for session in self._data["sessions"]:
                if session.get("id") != sid:
                    continue
                raw = session.get("pending_clarification")
                if not isinstance(raw, Mapping):
                    return None
                try:
                    record = self._normalize_pending(raw)
                    created = datetime.fromisoformat(record["created_at"])
                except (TypeError, ValueError):
                    record = None
                    created = None
                if record is None or created is None:
                    session.pop("pending_clarification", None)
                    self._save()
                    return None
                if record["version"] != expected_version:
                    return None
                if current - created > PENDING_CLARIFICATION_TTL or current < created:
                    session.pop("pending_clarification", None)
                    self._save()
                    return None
                session.pop("pending_clarification", None)
                self._save()
                return json.loads(json.dumps(record, ensure_ascii=False))
        return None

    @_write_guard
    def clear_pending(self, sid: str) -> bool:
        with self._lock:
            for session in self._data["sessions"]:
                if session.get("id") != sid or "pending_clarification" not in session:
                    continue
                session.pop("pending_clarification", None)
                self._save()
                return True
        return False

    @_write_guard
    def append_clarification(
        self, sid: str, question: str, reply: str, pending: Mapping[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Persist the user turn, visible clarification, and trusted slot in one write."""
        record = self._normalize_pending(pending)
        created_at = _message_now_iso()
        messages = [
            self._normalize_message({"role": "user", "content": question, "created_at": created_at}),
            self._normalize_message({"role": "assistant", "content": reply, "created_at": created_at}),
        ]
        with self._lock:
            for session in self._data["sessions"]:
                if session.get("id") != sid:
                    continue
                session.setdefault("messages", []).extend(messages)
                if session.get("title") in (None, "", "新会话"):
                    title = question.strip().replace("\\n", " ")
                    session["title"] = title[:TITLE_MAX_CHARS] or "新会话"
                session["pending_clarification"] = record
                session["updated_at"] = _now_iso()
                self._save()
                return json.loads(json.dumps(session, ensure_ascii=False))
        return None

    # ── 补充授权请求 ────────────────────────────────────────

    @_write_guard
    def save_supplement(self, request: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """持久化补充授权请求；会话不存在返回 None，已绑定的会话不可更换。"""
        if not isinstance(request, Mapping):
            raise ValueError("supplement request must be a JSON object")
        record = json.loads(json.dumps(dict(request), ensure_ascii=False))
        supplement_id = record.get("id")
        session_id = record.get("session_id")
        if not isinstance(supplement_id, str) or not supplement_id.strip():
            raise ValueError("supplement request must include a non-empty id")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("supplement request must include a non-empty session_id")
        with self._lock:
            if not any(session["id"] == session_id for session in self._data["sessions"]):
                return None
            existing = self._data["supplements"].get(supplement_id)
            if existing is not None and existing.get("session_id") != session_id:
                raise ValueError("supplement session binding must not change")
            self._data["supplements"][supplement_id] = record
            self._save()
            return json.loads(json.dumps(record, ensure_ascii=False))

    def get_supplement(self, supplement_id: str) -> Optional[Dict[str, Any]]:
        """返回补充授权请求深拷贝；不存在返回 None"""
        with self._lock:
            record = self._data["supplements"].get(supplement_id)
            if record is None:
                return None
            return json.loads(json.dumps(record, ensure_ascii=False))

    @_write_guard
    def save_research_run(self, sid: str, run: ResearchRun) -> Optional[Dict[str, Any]]:
        """Persist a complete M3 run under its owner; no cross-session lookup exists."""
        if not isinstance(run, ResearchRun):
            raise ValueError("run must be a ResearchRun")
        with self._lock:
            if not any(session["id"] == sid for session in self._data["sessions"]):
                return None
            record = {"session_id": sid, "run": run.to_dict()}
            self._data.setdefault("research_runs", {})[run.id] = record
            self._save()
            return json.loads(json.dumps(record, ensure_ascii=False))

    def get_research_run(self, sid: str, run_id: str) -> Optional[ResearchRun]:
        """Return only a run owned by sid; unknown or foreign records are invisible."""
        with self._lock:
            record = self._data.get("research_runs", {}).get(run_id)
            if not isinstance(record, Mapping) or record.get("session_id") != sid:
                return None
            try:
                return ResearchRun.from_dict(record.get("run", {}))
            except ValueError:
                return None

    def add_session_delete_hook(self, hook: Callable[[str], None]) -> None:
        """Register a best-effort callback after a persisted session deletion."""
        if not callable(hook):
            raise ValueError("session delete hook must be callable")
        with self._lock:
            self._session_delete_hooks.append(hook)

    @_write_guard
    def delete_research_session_projection(self, sid: str) -> None:
        """Delete the durable projection after the ledger deletion marker is committed."""
        if not isinstance(sid, str) or not sid or len(sid) > 128:
            raise ValueError('invalid session identity')
        with self._lock:
            self.require_writable()
            self._require_current_authority_document()
            names = ('supplements', 'research_runs', 'graph_run_contexts',
                     'graph_run_leases', 'research_cancellations')
            if set(self._data) - {'schema_version', 'sessions', *names}:
                raise ValueError('chat store cannot safely delete unknown projections')
            for name in names:
                values = self._data.get(name, {})
                if (not isinstance(values, dict) or any(
                        not isinstance(item, Mapping) or not isinstance(item.get('session_id'), str)
                        or not item.get('session_id') for item in values.values())):
                    raise ValueError('invalid research projection')
            self._data['sessions'] = [item for item in self._data['sessions'] if item['id'] != sid]
            for name in names:
                if name in self._data:
                    self._data[name] = {key: value for key, value in self._data[name].items()
                                        if value.get('session_id') != sid}
            try:
                self._save()
            except Exception:
                self._read_only = True
                raise
            hooks = tuple(self._session_delete_hooks)
        for hook in hooks:
            try:
                hook(sid)
            except Exception:
                logger.exception('session delete hook failed')

    def delete_session(self, sid: str) -> bool:
        """删除单个会话，与批量删除共用持久化和通知逻辑。"""
        return bool(self.delete_sessions([sid])["deleted_session_ids"])

    @_write_guard
    def delete_sessions(self, session_ids: Sequence[str]) -> Dict[str, List[str]]:
        """每批只保存一次；失败时不向内存读者或派生索引报告删除。"""
        if (isinstance(session_ids, (str, bytes)) or not isinstance(session_ids, Sequence)
                or any(not isinstance(sid, str) for sid in session_ids)):
            raise ValueError("invalid session identities")
        ids = list(dict.fromkeys(session_ids))
        with self._lock:
            original = self._data
            existing = {item["id"] for item in original["sessions"]}
            deleted = [sid for sid in ids if sid in existing]
            missing = [sid for sid in ids if sid not in existing]
            if not deleted:
                return {"deleted_session_ids": [], "missing_session_ids": missing}
            removed = set(deleted)
            candidate = {**original, "sessions": [
                item for item in original["sessions"] if item["id"] not in removed]}
            for name in ("supplements", "research_runs"):
                candidate[name] = {key: value for key, value in original.get(name, {}).items()
                                   if value.get("session_id") not in removed}
            self._data = candidate
            try:
                self._save()
            except Exception:
                self._data = original
                self._read_only = True
                raise
            hooks = tuple(self._session_delete_hooks)
        for sid in deleted:
            for hook in hooks:
                try:
                    hook(sid)
                except Exception:  # hooks must not undo a persisted deletion
                    logger.exception("session delete hook failed")
        return {"deleted_session_ids": deleted, "missing_session_ids": missing}

    def _append_normalized_messages(
        self,
        sid: str,
        messages: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        for session in self._data["sessions"]:
            if session["id"] != sid:
                continue
            session.setdefault("messages", []).extend(messages)
            if session.get("title") in (None, "", "新会话"):
                first_user = next(
                    (message.get("content", "") for message in session["messages"]
                     if message.get("role") == "user"),
                    "",
                )
                title = first_user.strip().replace("\n", " ")
                session["title"] = title[:TITLE_MAX_CHARS] or "新会话"
            session["updated_at"] = _now_iso()
            self._save()
            return dict(session)
        return None

    @_write_guard
    def append_turn(
        self,
        sid: str,
        *,
        question: str,
        run: AnswerRun,
    ) -> Optional[Dict[str, Any]]:
        """Atomically persist a user question and its complete or incomplete answer run."""
        if not isinstance(run, AnswerRun):
            raise ValueError("run must be an AnswerRun")
        created_at = _message_now_iso()
        messages = [
            ChatMessage(role="user", content=question, created_at=created_at).to_dict(),
            ChatMessage(role="assistant", content=run.content, run=run, created_at=created_at).to_dict(),
        ]
        with self._lock:
            return self._append_normalized_messages(sid, messages)

    @_write_guard
    def append_messages(
        self,
        sid: str,
        messages: List[Dict[str, Any] | ChatMessage],
    ) -> Optional[Dict[str, Any]]:
        """Compatibility entry point that writes every message in schema-v2 form."""
        created_at = _message_now_iso()
        normalized = []
        for message in messages:
            if isinstance(message, ChatMessage):
                item = message
                if not item.created_at:
                    item = ChatMessage(item.role, item.content, item.run, created_at)
                normalized.append(self._normalize_message(item))
            else:
                payload = dict(message)
                payload.setdefault("created_at", created_at)
                normalized.append(self._normalize_message(payload))
        with self._lock:
            return self._append_normalized_messages(sid, normalized)
