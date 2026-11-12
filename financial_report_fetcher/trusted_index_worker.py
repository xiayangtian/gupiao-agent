"""Private, bounded candidate worker. Never publishes an index."""
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import resource
import stat
import sys
import time

from .trusted_index_candidate_models import BuildLimits, CandidateWorkerError, CandidateResourceLimit, canonical_bytes
from .trusted_index_page_chunks import classify_page


def _limits(kind):
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    resource.setrlimit(resource.RLIMIT_FSIZE,(536870912,536870912))
    cpu=60 if kind=='parse' else 300
    resource.setrlimit(resource.RLIMIT_CPU,(cpu,cpu))


def parse_source(workspace:Path,limits:BuildLimits,*,deadline:float|None=None)->None:
    from pypdf import PdfReader
    if deadline is None: deadline=time.monotonic()+limits.parse_seconds
    src_fd=os.open(workspace/'source.pdf',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        s=os.fstat(src_fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_nlink!=1 or stat.S_IMODE(s.st_mode)!=0o600:
            raise CandidateWorkerError('source_invalid')
        out_fd=os.open(workspace/'pages.tmp',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(os.dup(src_fd),'rb') as source:
                reader=PdfReader(source)
                if reader.is_encrypted: raise CandidateWorkerError('pdf_encrypted')
                count=len(reader.pages)
                if count<1 or count>limits.max_pages: raise CandidateResourceLimit('pages_limit')
                total=written=0
                for number,page in enumerate(reader.pages,start=1):
                    if time.monotonic()>=deadline: raise CandidateResourceLimit('deadline')
                    text=page.extract_text() or ''
                    if type(text) is not str: raise CandidateWorkerError('page_invalid')
                    total+=len(text)
                    if len(text)>limits.max_page_chars or total>limits.max_total_chars:
                        raise CandidateResourceLimit('text_limit')
                    record=canonical_bytes(asdict(classify_page(number,text)))+b'\n'
                    if len(record)>8388608: raise CandidateResourceLimit('line_limit')
                    written+=len(record)
                    if written>limits.max_candidate_bytes: raise CandidateResourceLimit('file_limit')
                    view=memoryview(record)
                    while view:
                        n=os.write(out_fd,view)
                        if n<=0: raise CandidateWorkerError('write_failed')
                        view=view[n:]
            os.fsync(out_fd)
        finally: os.close(out_fd)
        os.link(workspace/'pages.tmp',workspace/'pages.jsonl',follow_symlinks=False)
        os.unlink(workspace/'pages.tmp')
    finally: os.close(src_fd)


def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result: raise ValueError('duplicate key')
        result[key]=value
    return result


def main():
    if len(sys.argv)!=2: return 2
    try:
        path=Path(sys.argv[1])
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size>16384 or st.st_nlink!=1 or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o600:
                return 2
            raw=os.read(fd,16385)
        finally: os.close(fd)
        value=json.loads(raw,object_pairs_hook=_unique)
        if type(value) is not dict or set(value)!={'kind','limits','model_path','deadline'} or canonical_bytes(value)!=raw: return 2
        kind=value['kind']; limits=BuildLimits(**value['limits']); deadline=value['deadline']
        if kind not in ('parse','embed') or type(deadline) not in (int,float) or not math.isfinite(deadline): return 2
        _limits(kind)
        workspace=path.parent
        if kind=='parse':
            if value['model_path'] is not None: return 2
            parse_source(workspace,limits,deadline=deadline)
        else:
            from .trusted_index_document_embed import embed_candidate
            if type(value['model_path']) is not str: return 2
            embed_candidate(workspace,Path(value['model_path']),limits,deadline=deadline)
        return 0
    except Exception:
        return 1


if __name__=='__main__':
    raise SystemExit(main())
