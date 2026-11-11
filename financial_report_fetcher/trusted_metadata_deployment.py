"""Fixed deployment roots and private storage; no implicit user-data discovery."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import os
import stat

from .trusted_metadata_models import UnsafeRoot

_SOURCE = Path('/Users/xiayangtian/Desktop/code/gp-agent/.worktrees/main-chat-clarification-options')
_REPORTS = Path('/Users/xiayangtian/Desktop/code/gp-agent/reports')
_DATA = Path('/Users/xiayangtian/Desktop/code/gp-agent/data')
_PRIVATE = 'trusted-report-metadata'
_DB = 'report_metadata.sqlite3'


@dataclass(frozen=True)
class DeploymentSpec:
    source_root: Path
    reports_target: Path
    data_target: Path


@dataclass
class DeploymentHandles:
    spec: DeploymentSpec
    reports_fd: int
    data_fd: int
    database_path: Path
    _fds: list[int] = field(default_factory=list)
    _entries: list[tuple] = field(default_factory=list)
    _links: list[tuple] = field(default_factory=list)


def production_spec(source_file: Path) -> DeploymentSpec:
    if not isinstance(source_file, Path) or source_file != _SOURCE/'financial_report_fetcher'/'trusted_metadata_deployment.py':
        raise UnsafeRoot('invalid_source_root')
    return DeploymentSpec(_SOURCE, _REPORTS, _DATA)


def _identity(s):
    return s.st_dev, s.st_ino, s.st_mode, s.st_uid


def _safe_dir(s, *, current_owner=False):
    mode = stat.S_IMODE(s.st_mode)
    return (stat.S_ISDIR(s.st_mode)
            and s.st_uid in ((os.geteuid(),) if current_owner else (0, os.geteuid()))
            and not mode & 0o022)


def _private_dir_ok(s):
    return stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == 0o700


def _db_ok(s):
    return (stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid()
            and s.st_nlink == 1 and stat.S_IMODE(s.st_mode) == 0o600)


def _absolute_path(path):
    if not isinstance(path, Path) or not path.is_absolute() or any(part in ('.', '..') for part in path.parts):
        raise UnsafeRoot('invalid_root')
    return path


def _open_tree(path, handles):
    path = _absolute_path(path)
    parent = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    handles._fds.append(parent)
    root_stat = os.fstat(parent)
    if not _safe_dir(root_stat):
        raise UnsafeRoot('unsafe_ancestor')
    for name in path.parts[1:]:
        entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        handles._fds.append(child)
        actual = os.fstat(child)
        if not _safe_dir(actual) or _identity(entry) != _identity(actual):
            raise UnsafeRoot('unsafe_ancestor')
        handles._entries.append((parent, name, child, _identity(actual)))
        parent = child
    return parent


def _check_link(source_fd, name, target, handles):
    s = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
    if not stat.S_ISLNK(s.st_mode) or os.readlink(name, dir_fd=source_fd) != str(target):
        raise UnsafeRoot('unexpected_link')
    handles._links.append((source_fd, name, str(target), _identity(s)))


def _check_private(handles, *, create):
    fd = None
    try:
        try:
            entry = os.stat(_PRIVATE, dir_fd=handles.data_fd, follow_symlinks=False)
        except FileNotFoundError:
            if not create:
                return None
            try:
                os.mkdir(_PRIVATE, 0o700, dir_fd=handles.data_fd)
            except FileExistsError:
                pass
            entry = os.stat(_PRIVATE, dir_fd=handles.data_fd, follow_symlinks=False)
        fd = os.open(_PRIVATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handles.data_fd)
        if not _private_dir_ok(os.fstat(fd)) or _identity(entry) != _identity(os.fstat(fd)):
            raise UnsafeRoot('unsafe_private_dir')
        try:
            db_entry = os.stat(_DB, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            if not create:
                return None
            try:
                created = os.open(_DB, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            except FileExistsError:
                pass
            else:
                os.close(created)
            db_entry = os.stat(_DB, dir_fd=fd, follow_symlinks=False)
        db_fd = os.open(_DB, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            actual = os.fstat(db_fd)
            if not _db_ok(actual) or _identity(db_entry) != _identity(actual):
                raise UnsafeRoot('unsafe_database')
        finally:
            os.close(db_fd)
        return handles.database_path
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def open_deployment(spec):
    if (type(spec) is not DeploymentSpec or not all(hasattr(os, n) for n in ('O_NOFOLLOW', 'O_NONBLOCK', 'O_DIRECTORY'))
            or os.open not in os.supports_dir_fd or os.stat not in os.supports_dir_fd
            or os.readlink not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks):
        raise UnsafeRoot('unsupported_platform')
    handles = DeploymentHandles(spec, -1, -1, spec.data_target/_PRIVATE/_DB)
    try:
        try:
            source = _open_tree(spec.source_root, handles)
            _check_link(source, 'reports', spec.reports_target, handles)
            _check_link(source, 'data', spec.data_target, handles)
            handles.reports_fd = _open_tree(spec.reports_target, handles)
            handles.data_fd = _open_tree(spec.data_target, handles)
            if not _safe_dir(os.fstat(handles.reports_fd), current_owner=True) or not _safe_dir(os.fstat(handles.data_fd), current_owner=True):
                raise UnsafeRoot('unsafe_target')
            _check_private(handles, create=False)
            recheck_deployment(handles)
        except OSError:
            raise UnsafeRoot('unsafe_root') from None
        yield handles
    finally:
        for fd in reversed(handles._fds):
            os.close(fd)


def recheck_deployment(handles):
    try:
        for parent, name, fd, identity in handles._entries:
            if (_identity(os.fstat(fd)) != identity or
                    _identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) != identity):
                raise UnsafeRoot('root_changed')
        for parent, name, target, identity in handles._links:
            if (_identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) != identity or
                    os.readlink(name, dir_fd=parent) != target):
                raise UnsafeRoot('root_changed')
        _check_private(handles, create=False)
    except OSError:
        raise UnsafeRoot('unsafe_root') from None


def ensure_private_database(handles):
    try:
        recheck_deployment(handles)
        return _check_private(handles, create=True)
    except OSError:
        raise UnsafeRoot('unsafe_storage') from None
