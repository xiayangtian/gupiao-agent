"""Owner lock, read leases and atomic descriptor publication for RAG snapshots.

This module provides a protocol primitive only; it is not wired to production RAG.
"""
import contextlib
import copy
import json
import logging
import os
from pathlib import Path
import tempfile
import threading

from .snapshot_models import (SnapshotBusyError, SnapshotDescriptor, SnapshotLimits,
                              SnapshotUnavailableError, SnapshotWriteError, canonical)


logger = logging.getLogger(__name__)
_registry_lock = threading.RLock()
_registry = {}


def _reset_after_fork():
    """Drop inherited owner descriptors without unlocking the parent's locks."""
    global _registry_lock, _registry
    for owner in _registry.values():
        try:
            os.close(owner.fd)
        except OSError:
            pass
    _registry = {}
    _registry_lock = threading.RLock()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _lock(fd):
    if os.name == 'posix':
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SnapshotBusyError('snapshot is owned by another process') from exc
    elif os.name == 'nt':
        import msvcrt
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SnapshotBusyError('snapshot is owned by another process') from exc
    else:
        raise SnapshotUnavailableError('unsupported snapshot locking platform')


def _unlock(fd):
    if os.name == 'posix':
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif os.name == 'nt':
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


class _Owner:
    def __init__(self, fd):
        self.fd = fd
        self.pid = os.getpid()
        self.refs = 1
        self.mutex = threading.RLock()
        self.writer = threading.RLock()
        self.leases = {}
        self.poisoned = False


class SnapshotCoordinator:
    def __init__(self, root: str, *, limits: SnapshotLimits):
        if not isinstance(limits, SnapshotLimits):
            raise ValueError('invalid snapshot limits')
        self.root = Path(os.path.realpath(root))
        self.limits = limits
        self._closed = False
        if not self.root.is_dir():
            raise SnapshotUnavailableError('snapshot directory does not exist')
        with _registry_lock:
            owner = _registry.get(str(self.root))
            if owner is not None:
                owner.refs += 1
            else:
                flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
                try:
                    path = self.root / 'writer.lock'
                    if path.is_symlink():
                        raise SnapshotUnavailableError('invalid snapshot lock')
                    fd = os.open(path, flags, 0o600)
                    try:
                        _lock(fd)
                    except BaseException:
                        os.close(fd)
                        raise
                except OSError as exc:
                    raise SnapshotUnavailableError('cannot open snapshot lock') from exc
                owner = _Owner(fd)
                _registry[str(self.root)] = owner
            self._owner = owner

    def _ensure_open(self):
        if self._closed or self._owner.poisoned or self._owner.pid != os.getpid():
            raise SnapshotUnavailableError('snapshot is unavailable')

    def _load(self):
        self._ensure_open()
        path = self.root / 'active.json'
        try:
            if path.is_symlink():
                raise SnapshotUnavailableError('invalid snapshot descriptor')
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
            fd = os.open(path, flags)
            with os.fdopen(fd, encoding='utf-8') as file:
                data = json.load(file, object_pairs_hook=_unique_object,
                                 parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))
            return SnapshotDescriptor.parse(data)
        except SnapshotUnavailableError:
            raise
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            raise SnapshotUnavailableError('cannot read snapshot descriptor') from exc

    @contextlib.contextmanager
    def write(self):
        self._ensure_open()
        with self._owner.writer:
            self._ensure_open()
            yield

    @contextlib.contextmanager
    def read(self):
        self._ensure_open()
        with self._owner.mutex:
            descriptor = self._load()
            generation = descriptor.generation
            self._owner.leases[generation] = self._owner.leases.get(generation, 0) + 1
        try:
            yield copy.deepcopy(descriptor)
        finally:
            with self._owner.mutex:
                self._owner.leases[generation] -= 1
                if not self._owner.leases[generation]:
                    del self._owner.leases[generation]

    def publish(self, descriptor: SnapshotDescriptor) -> None:
        self._ensure_open()
        with self._owner.mutex:
            self._ensure_open()
            try:
                validated = SnapshotDescriptor.parse(descriptor.payload())
                payload = canonical(validated.payload())
            except (TypeError, ValueError, AttributeError) as exc:
                raise SnapshotWriteError('invalid candidate descriptor') from exc
            path = self.root / 'active.json'
            if path.is_symlink():
                raise SnapshotWriteError('invalid snapshot descriptor')
            tmp = None
            replaced = False
            try:
                with tempfile.NamedTemporaryFile(dir=self.root, prefix='.active-', suffix='.tmp', delete=False) as file:
                    tmp = file.name
                    file.write(payload)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(tmp, path)
                replaced = True
                tmp = None
                if os.name == 'posix':
                    fd = os.open(self.root, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                if self._load().payload() != validated.payload():
                    self._owner.poisoned = True
                    raise SnapshotUnavailableError('cannot confirm published snapshot')
            except Exception as exc:
                if replaced:
                    try:
                        observed = self._load()
                        if observed.payload() == validated.payload():
                            logger.warning('snapshot published but directory durability could not be confirmed')
                            return
                    except Exception:
                        pass
                    self._owner.poisoned = True
                    raise SnapshotUnavailableError('cannot confirm published snapshot') from exc
                raise SnapshotWriteError('snapshot publication failed') from exc
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp)
                    except FileNotFoundError:
                        pass

    def close(self) -> None:
        with _registry_lock:
            if self._closed:
                return
            if self._owner.pid != os.getpid():
                self._closed = True
                return
            with self._owner.mutex:
                if self._owner.refs == 1 and self._owner.leases:
                    raise SnapshotUnavailableError('snapshot has active readers')
                self._closed = True
                self._owner.refs -= 1
                if self._owner.refs == 0:
                    _unlock(self._owner.fd)
                    os.close(self._owner.fd)
                    del _registry[str(self.root)]
