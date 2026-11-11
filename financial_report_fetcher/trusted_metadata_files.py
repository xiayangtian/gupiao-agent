"""Single, descriptor-bound PDF identity; no discovery or application I/O."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
import stat

from .trusted_metadata_models import FileChanged, FileTooLarge, UnsafeFile, UnsafeRoot, _basename


@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int


@dataclass
class OpenPdf:
    root_fd: int
    file_fd: int
    basename: str
    stamp: FileStamp


def _stamp(s):
    return FileStamp(s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _check(opened):
    try:
        fd_stat = os.fstat(opened.file_fd)
        entry = os.stat(opened.basename, dir_fd=opened.root_fd, follow_symlinks=False)
        if (not stat.S_ISREG(fd_stat.st_mode) or fd_stat.st_nlink != 1
                or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                or _stamp(fd_stat) != opened.stamp or _stamp(entry) != opened.stamp):
            raise FileChanged('pdf_changed')
    except OSError:
        raise FileChanged('pdf_changed') from None


@contextmanager
def open_pdf(root_fd, basename, *, max_bytes=104857600):
    _basename(basename)
    if any(ord(c) < 32 or ord(c) == 127 for c in basename):
        raise UnsafeFile('unsafe_name')
    if (type(max_bytes) is not int or max_bytes < 1 or not all(hasattr(os, k) for k in ('O_NOFOLLOW', 'O_NONBLOCK', 'O_DIRECTORY'))
            or os.open not in os.supports_dir_fd or os.stat not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks):
        raise UnsafeRoot('unsupported_platform')
    owned_root = None
    file_fd = None
    try:
        try:
            owned_root = os.dup(root_fd)
            if not stat.S_ISDIR(os.fstat(owned_root).st_mode):
                raise UnsafeRoot('unsafe_root')
            file_fd = os.open(basename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=owned_root)
            s = os.fstat(file_fd)
            if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
                raise UnsafeFile('unsafe_pdf')
            if not 1 <= s.st_size <= max_bytes:
                raise FileTooLarge('pdf_size')
            if os.read(file_fd, 5) != b'%PDF-':
                raise UnsafeFile('pdf_header')
            os.lseek(file_fd, 0, os.SEEK_SET)
            opened = OpenPdf(owned_root, file_fd, basename, _stamp(s))
            _check(opened)
        except OSError:
            raise UnsafeFile('unsafe_pdf') from None
        yield opened
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if owned_root is not None:
            os.close(owned_root)


def hash_open_pdf(opened, *, max_bytes=104857600):
    if type(opened) is not OpenPdf or type(max_bytes) is not int or max_bytes < 1:
        raise UnsafeFile('unsafe_pdf')
    _check(opened)
    digest = hashlib.sha256()
    total = 0
    try:
        os.lseek(opened.file_fd, 0, os.SEEK_SET)
        while True:
            block = os.read(opened.file_fd, 65536)
            if not block:
                break
            total += len(block)
            if total > max_bytes:
                raise FileTooLarge('pdf_size')
            digest.update(block)
        if total != opened.stamp.size or total < 1:
            raise FileChanged('pdf_changed')
        _check(opened)
        return 'sha256:' + digest.hexdigest()
    except OSError:
        raise FileChanged('pdf_changed') from None


def recheck_pdf(opened, expected_hash, *, max_bytes=104857600):
    if hash_open_pdf(opened, max_bytes=max_bytes) != expected_hash:
        raise FileChanged('pdf_changed')
