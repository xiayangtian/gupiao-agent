import hashlib
import os
import subprocess
import sys

import pytest

from financial_report_fetcher.trusted_metadata_models import FileChanged, FileTooLarge, UnsafeFile, ValidationError


def test_replacement_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_files import open_pdf, hash_open_pdf, recheck_pdf
    root = tmp_path.resolve()
    (root / 'one.pdf').write_bytes(b'%PDF-1.7\nsynthetic\n')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with open_pdf(fd, 'one.pdf') as opened:
            digest = hash_open_pdf(opened)
            (root / 'next.pdf').write_bytes(b'%PDF-1.7\nreplacement\n')
            os.replace(root / 'next.pdf', root / 'one.pdf')
            with pytest.raises(FileChanged): recheck_pdf(opened, digest)
    finally: os.close(fd)


def test_hash_and_owned_fd(tmp_path):
    from financial_report_fetcher.trusted_metadata_files import open_pdf, hash_open_pdf, recheck_pdf
    data = b'%PDF-1.7\nsynthetic'
    (tmp_path / 'one.pdf').write_bytes(data)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with open_pdf(fd, 'one.pdf') as opened:
            digest = hash_open_pdf(opened)
            assert digest == 'sha256:' + hashlib.sha256(data).hexdigest()
            recheck_pdf(opened, digest)
        os.fstat(fd)
    finally: os.close(fd)


@pytest.mark.parametrize('name', ['', '../one.pdf', 'foo/one.pdf', 'http://a/b.pdf', 'bad\x1b.pdf', 'a\\b.pdf'])
def test_invalid_name_rejected(tmp_path, name):
    from financial_report_fetcher.trusted_metadata_files import open_pdf
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises((UnsafeFile, ValidationError)):
            with open_pdf(fd, name): pass
    finally: os.close(fd)


@pytest.mark.parametrize('content,limit,exc', [(b'', 100, FileTooLarge), (b'not a pdf', 100, UnsafeFile), (b'%PDF-' + b'a'*10, 8, FileTooLarge)])
def test_invalid_size_or_header(tmp_path, content, limit, exc):
    from financial_report_fetcher.trusted_metadata_files import open_pdf
    (tmp_path/'one.pdf').write_bytes(content)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(exc):
            with open_pdf(fd, 'one.pdf', max_bytes=limit): pass
    finally: os.close(fd)


def test_symlink_hardlink_and_directory_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_files import open_pdf
    (tmp_path/'one.pdf').write_bytes(b'%PDF-1.7')
    (tmp_path/'link.pdf').symlink_to('one.pdf')
    os.link(tmp_path/'one.pdf', tmp_path/'hard.pdf')
    (tmp_path/'folder.pdf').mkdir()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in ('one.pdf','link.pdf','folder.pdf'):
            with pytest.raises(UnsafeFile):
                with open_pdf(fd, name): pass
    finally: os.close(fd)


def test_fifo_rejected_without_blocking(tmp_path):
    os.mkfifo(tmp_path/'fifo.pdf')
    code = '''import os,sys\nfrom financial_report_fetcher.trusted_metadata_files import open_pdf\nfrom financial_report_fetcher.trusted_metadata_models import UnsafeFile\nf=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY)\ntry:\n with open_pdf(f,'fifo.pdf'): pass\nexcept UnsafeFile: sys.exit(0)\nsys.exit(1)'''
    assert subprocess.run([sys.executable, '-c', code, str(tmp_path)], timeout=5).returncode == 0


def test_missing_dir_fd_capability_fails_closed(tmp_path, monkeypatch):
    from financial_report_fetcher.trusted_metadata_files import open_pdf
    from financial_report_fetcher.trusted_metadata_models import UnsafeRoot
    monkeypatch.setattr(os, 'supports_dir_fd', set())
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(UnsafeRoot):
            with open_pdf(fd, 'one.pdf'): pass
    finally: os.close(fd)


def test_growth_during_hash_is_rejected(tmp_path, monkeypatch):
    from financial_report_fetcher.trusted_metadata_files import open_pdf, hash_open_pdf
    path = tmp_path/'one.pdf'; path.write_bytes(b'%PDF-1.7\nfirst')
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with open_pdf(fd, 'one.pdf') as opened:
            original_read = os.read
            changed_once = False
            def changed(file_fd, size):
                nonlocal changed_once
                block = original_read(file_fd, size)
                if file_fd == opened.file_fd and block and not changed_once:
                    changed_once = True
                    with path.open('ab') as f: f.write(b'growth')
                return block
            monkeypatch.setattr(os, 'read', changed)
            with pytest.raises(FileChanged): hash_open_pdf(opened)
    finally: os.close(fd)


def test_inplace_change_is_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_files import open_pdf, hash_open_pdf, recheck_pdf
    path = tmp_path/'one.pdf'; path.write_bytes(b'%PDF-1.7\nfirst')
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with open_pdf(fd, 'one.pdf') as opened:
            digest = hash_open_pdf(opened)
            path.write_bytes(b'%PDF-1.7\nother')
            with pytest.raises(FileChanged): recheck_pdf(opened, digest)
    finally: os.close(fd)
