"""Descriptor-bound copying into an explicitly supplied private candidate directory."""
from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import stat
import time
from .trusted_metadata_files import OpenPdf, _check
from .trusted_metadata_models import FileChanged, FileTooLarge, UnsafeFile
from .trusted_index_candidate_models import (BuildBinding,BuildLimits,CandidateUnsafePath,
    CandidateValidationError,CandidateSourceChanged,CandidateResourceLimit)


def _ident(s):
    return (s.st_dev,s.st_ino,s.st_mode,s.st_uid)


@contextmanager
def _workspace(workspace):
    if (not isinstance(workspace,Path) or not workspace.is_absolute() or '..' in workspace.parts or
        not all(hasattr(os,name) for name in ('O_NOFOLLOW','O_DIRECTORY','O_NONBLOCK'))):
        raise CandidateUnsafePath('workspace_invalid')
    fds=[]; entries=[]
    try:
        root=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW); fds.append(root)
        s=os.fstat(root)
        if s.st_uid not in (0,os.geteuid()) or stat.S_IMODE(s.st_mode)&0o022:
            raise CandidateUnsafePath('unsafe_ancestor')
        parent=root
        for name in workspace.parts[1:]:
            entry=os.stat(name,dir_fd=parent,follow_symlinks=False)
            fd=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent); fds.append(fd)
            current=os.fstat(fd)
            if (_ident(entry)!=_ident(current) or current.st_uid not in (0,os.geteuid()) or
                    stat.S_IMODE(current.st_mode)&0o022):
                raise CandidateUnsafePath('unsafe_ancestor')
            entries.append((parent,name,fd,_ident(current))); parent=fd
        final=os.fstat(parent)
        if final.st_uid!=os.geteuid() or stat.S_IMODE(final.st_mode)!=0o700:
            raise CandidateUnsafePath('unsafe_workspace')
        yield parent, entries
    except OSError as exc:
        raise CandidateUnsafePath('unsafe_workspace') from exc
    finally:
        for fd in reversed(fds): os.close(fd)


def _recheck(entries):
    for parent,name,fd,identity in entries:
        if _ident(os.fstat(fd)) != identity or _ident(os.stat(name,dir_fd=parent,follow_symlinks=False)) != identity:
            raise CandidateUnsafePath('workspace_changed')


def verify_workspace(workspace:Path)->None:
    with _workspace(workspace) as (_fd,entries): _recheck(entries)


def copy_pdf(opened:OpenPdf,*,workspace:Path,binding:BuildBinding,limits:BuildLimits,deadline:float|None=None)->Path:
    if type(opened) is not OpenPdf or type(binding) is not BuildBinding or type(limits) is not BuildLimits:
        raise CandidateValidationError('invalid_argument')
    if opened.basename != binding.basename: raise CandidateSourceChanged('source_changed')
    if deadline is None: deadline=time.monotonic()+limits.total_seconds
    if type(deadline) not in (int,float) or not math.isfinite(deadline): raise CandidateValidationError('invalid_deadline')
    def check_deadline():
        if time.monotonic()>=deadline: raise CandidateResourceLimit('deadline')
    def timed_source_hash():
        _check(opened); os.lseek(opened.file_fd,0,os.SEEK_SET)
        digest=hashlib.sha256(); size=0
        while True:
            check_deadline(); data=os.read(opened.file_fd,65536)
            if not data: break
            size+=len(data)
            if size>limits.max_pdf_bytes: raise CandidateResourceLimit('pdf_size')
            digest.update(data)
        _check(opened)
        if size!=opened.stamp.size or size<1: raise CandidateSourceChanged('source_changed')
        return 'sha256:'+digest.hexdigest()
    try:
        with _workspace(workspace) as (dir_fd,entries):
            _recheck(entries); check_deadline()
            if os.listdir(dir_fd): raise CandidateUnsafePath('workspace_not_empty')
            info=os.fstatvfs(dir_fd)
            if info.f_bavail*info.f_frsize < limits.min_free_bytes+opened.stamp.size:
                raise CandidateResourceLimit('disk_space')
            if opened.stamp.size>limits.max_pdf_bytes: raise CandidateResourceLimit('pdf_size')
            if timed_source_hash()!=binding.pdf_hash:
                raise CandidateSourceChanged('source_changed')
            dest=os.open('source.pdf',os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dir_fd)
            try:
                st=os.fstat(dest)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o600:
                    raise CandidateUnsafePath('unsafe_copy')
                os.lseek(opened.file_fd,0,os.SEEK_SET); digest=hashlib.sha256(); total=0
                while True:
                    check_deadline(); data=os.read(opened.file_fd,65536)
                    if not data: break
                    total+=len(data)
                    if total>limits.max_pdf_bytes: raise CandidateResourceLimit('pdf_size')
                    digest.update(data); view=memoryview(data)
                    while view:
                        count=os.write(dest,view)
                        if count<=0: raise CandidateUnsafePath('copy_failed')
                        view=view[count:]
                if total!=opened.stamp.size or 'sha256:'+digest.hexdigest()!=binding.pdf_hash:
                    raise CandidateSourceChanged('source_changed')
                if timed_source_hash()!=binding.pdf_hash:
                    raise CandidateSourceChanged('source_changed')
                os.fsync(dest); os.lseek(dest,0,os.SEEK_SET); copied=hashlib.sha256()
                while True:
                    check_deadline(); data=os.read(dest,65536)
                    if not data: break
                    copied.update(data)
                if 'sha256:'+copied.hexdigest()!=binding.pdf_hash: raise CandidateSourceChanged('copy_changed')
                entry=os.stat('source.pdf',dir_fd=dir_fd,follow_symlinks=False)
                if (entry.st_nlink!=1 or os.fstat(dest).st_nlink!=1 or
                        _ident(entry)!=_ident(os.fstat(dest))):
                    raise CandidateUnsafePath('copy_changed')
                _recheck(entries); os.fsync(dir_fd)
            finally: os.close(dest)
            return workspace/'source.pdf'
    except (FileChanged,FileTooLarge,UnsafeFile) as exc:
        raise CandidateSourceChanged('source_changed') from exc
