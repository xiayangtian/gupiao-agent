"""Build and fully revalidate unpublished, physical-page candidate artifacts."""
from dataclasses import asdict
import hashlib
from importlib.metadata import version, PackageNotFoundError
from functools import wraps
import json
import math
import os
from pathlib import Path
import stat
import time

from .trusted_index_candidate_models import (BuildBinding,BuildLimits,CandidateResult,PageText,
    CandidateValidationError,CandidateUnavailable,CandidateResourceLimit,canonical_bytes)
from .trusted_index_copy import copy_pdf,verify_workspace
from .trusted_index_page_chunks import classify_page,chunk_page
from .trusted_index_document_embed import embedding_identity
from . import trusted_index_process
from .trusted_metadata_files import OpenPdf, _check
from .trusted_metadata_models import FileChanged


def _safe_io(fn):
    @wraps(fn)
    def guarded(*args,**kwargs):
        try: return fn(*args,**kwargs)
        except OSError as exc: raise CandidateUnavailable('io_failure') from exc
    return guarded


def _deadline(deadline):
    if time.monotonic()>=deadline: raise CandidateResourceLimit('deadline')


def _parser_identity():
    try: value=version('pypdf')
    except PackageNotFoundError as exc: raise CandidateUnavailable('parser_unavailable') from exc
    return 'pypdf:'+value+':extract-default:lf-v1:quality-v1'


def _chunker_identity(limits):
    return f'page-window-v1:{limits.chunk_chars}:{limits.overlap_chars}'


def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result: raise CandidateValidationError('duplicate_key')
        result[key]=value
    return result


def _open_file(path,limits):
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        s=os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or
            stat.S_IMODE(s.st_mode)!=0o600 or s.st_size>limits.max_candidate_bytes):
            os.close(fd); raise CandidateUnavailable('invalid_file')
        return fd
    except OSError as exc: raise CandidateUnavailable('invalid_file') from exc


def _stamp(s): return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns)


def _hash_file(path,limits,deadline):
    fd=_open_file(path,limits)
    try:
        before=_stamp(os.fstat(fd)); digest=hashlib.sha256(); count=0
        while True:
            _deadline(deadline); data=os.read(fd,65536)
            if not data: break
            count+=len(data)
            if count>limits.max_candidate_bytes: raise CandidateResourceLimit('file_limit')
            digest.update(data)
        if _stamp(os.fstat(fd))!=before or _stamp(os.stat(path,follow_symlinks=False))!=before:
            raise CandidateUnavailable('file_changed')
        return 'sha256:'+digest.hexdigest()
    except OSError as exc: raise CandidateUnavailable('file_unavailable') from exc
    finally: os.close(fd)


def _lines(path,limits,deadline):
    fd=_open_file(path,limits)
    try:
        before=_stamp(os.fstat(fd))
        with os.fdopen(os.dup(fd),'rb') as f:
            while True:
                _deadline(deadline); line=f.readline(8388609)
                if not line: break
                if len(line)>8388608 or not line.endswith(b'\n'): raise CandidateResourceLimit('line_limit')
                try: obj=json.loads(line,object_pairs_hook=_unique)
                except (ValueError,UnicodeError) as exc: raise CandidateValidationError('invalid_json') from exc
                if type(obj) is not dict or canonical_bytes(obj)+b'\n'!=line:
                    raise CandidateValidationError('invalid_json')
                yield obj
        if _stamp(os.fstat(fd))!=before or _stamp(os.stat(path,follow_symlinks=False))!=before:
            raise CandidateUnavailable('file_changed')
    except OSError as exc: raise CandidateUnavailable('file_unavailable') from exc
    finally: os.close(fd)


def _pages(workspace,limits,deadline):
    result=[]; total=0
    for row in _lines(workspace/'pages.jsonl',limits,deadline):
        if set(row)!={'physical_page','text','text_digest','status'} or row['physical_page']!=len(result)+1:
            raise CandidateValidationError('page_invalid')
        try: page=PageText(**row)
        except (TypeError,ValueError) as exc: raise CandidateValidationError('page_invalid') from exc
        if page!=classify_page(page.physical_page,page.text): raise CandidateValidationError('page_invalid')
        total+=len(page.text)
        if len(result)+1>limits.max_pages or len(page.text)>limits.max_page_chars or total>limits.max_total_chars:
            raise CandidateResourceLimit('page_limit')
        result.append(page)
    if not result: raise CandidateValidationError('empty_pages')
    return result


def _expected_chunks(binding,pages,limits,parser):
    identity=_chunker_identity(limits)
    for page in pages:
        for chunk in chunk_page(binding,page,limits):
            yield {'binding':asdict(binding),'source':'pdf',**asdict(chunk),
                   'parser_identity':parser,'chunker_identity':identity}


def _validate_layout(workspace,limits,*,has_manifest):
    verify_workspace(workspace)
    required={'source.pdf','pages.jsonl','chunks.jsonl','vectors.jsonl'}
    if has_manifest: required.add('manifest.json')
    allowed=required|{'parse-stdout.log','parse-stderr.log','embed-stdout.log','embed-stderr.log'}
    try:
        found=set(os.listdir(workspace))
        if not required<=found or not found<=allowed: raise CandidateUnavailable('invalid_layout')
        size=0
        for name in found:
            fd=_open_file(workspace/name,limits)
            try: size+=os.fstat(fd).st_size
            finally: os.close(fd)
        if size>limits.max_candidate_bytes: raise CandidateResourceLimit('candidate_limit')
    except OSError as exc: raise CandidateUnavailable('invalid_layout') from exc


def _calculate(workspace,binding,limits,deadline,*,has_manifest):
    _validate_layout(workspace,limits,has_manifest=has_manifest)
    source_hash=_hash_file(workspace/'source.pdf',limits,deadline)
    if source_hash!=binding.pdf_hash: raise CandidateValidationError('source_hash')
    pages=_pages(workspace,limits,deadline); parser=_parser_identity(); expected=_expected_chunks(binding,pages,limits,parser)
    chunk_iter=_lines(workspace/'chunks.jsonl',limits,deadline)
    vector_iter=_lines(workspace/'vectors.jsonl',limits,deadline)
    record_hash=hashlib.sha256(); count=0
    sentinel=object()
    while True:
        _deadline(deadline)
        want=next(expected,sentinel); chunk=next(chunk_iter,sentinel); vec=next(vector_iter,sentinel)
        if want is sentinel and chunk is sentinel and vec is sentinel: break
        if want is sentinel or chunk is sentinel or vec is sentinel or chunk!=want:
            raise CandidateValidationError('chunk_mismatch')
        if set(vec)!={'chunk_id','vector'} or vec['chunk_id']!=chunk['chunk_id'] or type(vec['vector']) is not list or len(vec['vector'])!=1024:
            raise CandidateValidationError('vector_invalid')
        numbers=vec['vector']
        try:
            if any(type(x) not in (int,float) or not math.isfinite(x) for x in numbers):
                raise CandidateValidationError('vector_invalid')
            norm=math.sqrt(sum(x*x for x in numbers))
        except (OverflowError,ValueError) as exc: raise CandidateValidationError('vector_invalid') from exc
        if not math.isfinite(norm) or abs(norm-1)>1e-5: raise CandidateValidationError('vector_invalid')
        pair=canonical_bytes({'chunk':chunk,'vector':vec})
        record_hash.update(len(pair).to_bytes(8,'big')); record_hash.update(pair)
        count+=1
        if count>limits.max_chunks: raise CandidateResourceLimit('chunk_limit')
    if not count: raise CandidateValidationError('empty_chunks')
    coverage={status:sum(page.status==status for page in pages) for status in ('native','blank','low_quality')}
    manifest={'schema_version':1,'state':'candidate_only','binding':asdict(binding),
        'parser_identity':parser,'chunker_identity':_chunker_identity(limits),
        'embedding_identity':embedding_identity(),'embedding_dimension':1024,'page_count':len(pages),
        'native_pages':coverage['native'],'blank_pages':coverage['blank'],'low_quality_pages':coverage['low_quality'],
        'chunk_count':count,'source_blob_digest':source_hash,
        'pages_digest':_hash_file(workspace/'pages.jsonl',limits,deadline),
        'chunks_digest':_hash_file(workspace/'chunks.jsonl',limits,deadline),
        'vectors_digest':_hash_file(workspace/'vectors.jsonl',limits,deadline),
        'records_digest':'sha256:'+record_hash.hexdigest(),'limits':asdict(limits)}
    return manifest


@_safe_io
def verify_candidate(workspace:Path,*,binding:BuildBinding,limits:BuildLimits,deadline:float|None=None)->CandidateResult:
    if not isinstance(workspace,Path) or type(binding) is not BuildBinding or type(limits) is not BuildLimits:
        raise CandidateValidationError('invalid_argument')
    if deadline is None: deadline=time.monotonic()+limits.total_seconds
    if type(deadline) not in (int,float) or not math.isfinite(deadline): raise CandidateValidationError('invalid_deadline')
    expected=_calculate(workspace,binding,limits,deadline,has_manifest=True)
    fd=_open_file(workspace/'manifest.json',limits)
    try:
        if os.fstat(fd).st_size>65536: raise CandidateResourceLimit('manifest_limit')
        raw=os.read(fd,65537)
        if raw!=canonical_bytes(expected): raise CandidateValidationError('manifest_mismatch')
    finally: os.close(fd)
    digest='sha256:'+hashlib.sha256(raw).hexdigest()
    return CandidateResult(binding,workspace,digest,expected['page_count'],expected['chunk_count'])


def _write_exclusive(path,data):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        view=memoryview(data)
        while view:
            count=os.write(fd,view)
            if count<=0: raise CandidateUnavailable('write_failed')
            view=view[count:]
        os.fsync(fd)
    finally: os.close(fd)


def _source_still_matches(opened,binding,limits,deadline):
    try:
        _check(opened); os.lseek(opened.file_fd,0,os.SEEK_SET); digest=hashlib.sha256(); total=0
        while True:
            _deadline(deadline); data=os.read(opened.file_fd,65536)
            if not data: break
            total+=len(data)
            if total>limits.max_pdf_bytes: raise CandidateResourceLimit('pdf_limit')
            digest.update(data)
        _check(opened)
        if total!=opened.stamp.size or 'sha256:'+digest.hexdigest()!=binding.pdf_hash:
            raise CandidateUnavailable('source_changed')
    except (OSError,FileChanged) as exc: raise CandidateUnavailable('source_changed') from exc


@_safe_io
def build_candidate(opened:OpenPdf,*,binding:BuildBinding,workspace:Path,model_path:Path,limits:BuildLimits)->CandidateResult:
    if (type(opened) is not OpenPdf or type(binding) is not BuildBinding or type(limits) is not BuildLimits or
        not isinstance(workspace,Path) or not isinstance(model_path,Path)):
        raise CandidateValidationError('invalid_argument')
    deadline=time.monotonic()+limits.total_seconds
    copy_pdf(opened,workspace=workspace,binding=binding,limits=limits,deadline=deadline)
    trusted_index_process.run_worker(kind='parse',workspace=workspace,limits=limits,deadline=deadline)
    pages=_pages(workspace,limits,deadline); parser=_parser_identity()
    fd=os.open(workspace/'chunks.jsonl',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        count=written=0
        for chunk in _expected_chunks(binding,pages,limits,parser):
            _deadline(deadline); count+=1
            if count>limits.max_chunks: raise CandidateResourceLimit('chunk_limit')
            data=canonical_bytes(chunk)+b'\n'; written+=len(data)
            if written>limits.max_candidate_bytes: raise CandidateResourceLimit('candidate_limit')
            view=memoryview(data)
            while view:
                n=os.write(fd,view)
                if n<=0: raise CandidateUnavailable('write_failed')
                view=view[n:]
        if not count: raise CandidateValidationError('empty_chunks')
        os.fsync(fd)
    finally: os.close(fd)
    trusted_index_process.run_worker(kind='embed',workspace=workspace,limits=limits,model_path=model_path,deadline=deadline)
    manifest=_calculate(workspace,binding,limits,deadline,has_manifest=False)
    _source_still_matches(opened,binding,limits,deadline)
    verify_workspace(workspace)
    _write_exclusive(workspace/'manifest.tmp',canonical_bytes(manifest))
    os.link(workspace/'manifest.tmp',workspace/'manifest.json',follow_symlinks=False)
    os.unlink(workspace/'manifest.tmp')
    directory=os.open(workspace,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(directory)
    finally: os.close(directory)
    return verify_candidate(workspace,binding=binding,limits=limits,deadline=deadline)
