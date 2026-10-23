"""Independent personal-memory persistence; no application paths are connected.

Callers supply a private runtime directory outside Git. Model decisions must
still be semantically constrained by the memory prompt; span validation alone
is not proof of explicit intent. No message or support span is persisted.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import os
import stat
from pathlib import Path
import tempfile
from uuid import uuid4

from webapp.chat_memory import (
    CATEGORIES, MAX_ITEMS, MAX_VALUE_LENGTH, _object, _text,
    validate_memory_decision,
)

MAX_STORE_BYTES = 512_000


def _timestamp(value):
    _text(value, 40)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid memory timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("memory timestamp requires timezone")


def _unique_store_object(pairs):
    """Reject ambiguous persisted objects rather than silently dropping fields."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate stored memory field")
        result[key] = value
    return result


def _validate_store(data):
    _object(data, ("version", "items"))
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("invalid memory version")
    items = data["items"]
    if type(items) is not list or len(items) > MAX_ITEMS:
        raise ValueError("invalid memory count")
    seen = set()
    for item in items:
        _object(item, ("id", "category", "value", "source", "created_at",
                       "updated_at", "observed_at"))
        _text(item["id"], 128)
        if item["id"] in seen:
            raise ValueError("duplicate stored memory id")
        seen.add(item["id"])
        if not isinstance(item["category"], str) or item["category"] not in CATEGORIES:
            raise ValueError("invalid stored memory category")
        _text(item["value"], MAX_VALUE_LENGTH)
        if item["source"] != "user_statement":
            raise ValueError("invalid memory source")
        _timestamp(item["created_at"])
        _timestamp(item["updated_at"])
        # Reuse the strict ISO-date contract without retaining a source span.
        validate_memory_decision({"relevant_ids": [], "forget": [], "clear": None,
                                  "upserts": [{"id": None, "category": item["category"],
                                               "value": item["value"], "support": "x",
                                               "observed_at": item["observed_at"]}]},
                                 message="x", existing_ids=())
    return data


class ChatMemoryStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "personal_chat_memory.json"

    @contextmanager
    def _locked(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.directory / "personal_chat_memory.lock",
                     os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read(self):
        try:
            # Nonblocking open lets us reject a FIFO before it can stall chat.
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {"version": 1, "items": []}
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("memory store must be a regular file")
            # Enforce privacy even on recall/no-op turns, not only on replacement.
            # Use the no-follow descriptor so permission repair targets this file.
            os.fchmod(stream.fileno(), 0o600)
            raw = stream.read(MAX_STORE_BYTES + 1)
        if len(raw) > MAX_STORE_BYTES:
            raise ValueError("memory store too large")
        return _validate_store(json.loads(raw, object_pairs_hook=_unique_store_object))

    def snapshot(self):
        with self._locked():
            return deepcopy(self._read()["items"])

    def apply(self, payload, *, message):
        """Validate and apply against the latest snapshot under one stable lock.

        Stale IDs (including a concurrently forgotten target) reject the whole
        operation rather than resurrecting deleted data. Errors propagate for
        the future chat service to handle fail-open, without displaying them.
        """
        with self._locked():
            data = self._read()
            items = {item["id"]: item for item in data["items"]}
            decision = validate_memory_decision(payload, message=message, existing_ids=items)
            if decision["clear"] is not None:
                items.clear()
            else:
                for entry in decision["forget"]:
                    del items[entry["id"]]
                now = datetime.now(timezone.utc).isoformat()
                for entry in decision["upserts"]:
                    key = entry["id"] or uuid4().hex
                    previous = items.get(key)
                    items[key] = {"id": key, "category": entry["category"],
                                  "value": entry["value"], "source": "user_statement",
                                  "created_at": previous["created_at"] if previous else now,
                                  "updated_at": now, "observed_at": entry["observed_at"]}
            result = _validate_store({"version": 1, "items": list(items.values())})
            if result != data:
                self._write(result)
            return deepcopy(result["items"])

    def _write(self, data):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if len(raw) > MAX_STORE_BYTES:
            raise ValueError("memory store too large")
        fd, name = tempfile.mkstemp(prefix=".personal-memory-", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
