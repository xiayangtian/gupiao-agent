"""Fixed offline Qwen document vectors for unpublished candidates."""
from contextlib import contextmanager
import hashlib
from importlib.metadata import version, PackageNotFoundError
import json
import math
import os
from pathlib import Path
import re
import stat
import time

from .trusted_index_candidate_models import (BuildLimits,CandidateValidationError,CandidateResourceLimit,
    CandidateUnsafePath,CandidateSourceChanged,canonical_bytes)
from .trusted_index_copy import verify_workspace


def _embedder_class():
    from .rag.qwen_embedding import QwenEmbedder
    return QwenEmbedder


def embedding_identity()->str:
    from .rag import model_assets as a
    from .rag.qwen_embedding import MODEL_ID,MODEL_REVISION,DIMENSION
    try:
        libraries={name:version(name) for name in ('torch','transformers','sentence-transformers','tokenizers')}
    except PackageNotFoundError as exc:
        raise CandidateValidationError('embedding_unavailable') from exc
    config={'adapter':'qwen-document-v1','model_id':MODEL_ID,'revision':MODEL_REVISION,
            'weight_sha256':a.WEIGHT_SHA256,'weight_size':a.WEIGHT_SIZE,'tokenizer_sha256':a.TOKENIZER_SHA256,
            'git_blobs':a.FILE_GIT_BLOBS,'max_length':2048,'batch_size':4,'prefix':'',
            'normalize':True,'dimension':DIMENSION,'device':'cpu','libraries':libraries}
    return 'sha256:'+hashlib.sha256(canonical_bytes(config)).hexdigest()


def _stamp(s): return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns)


def _digest(fd,algo,*,prefix=b'',deadline):
    digest=hashlib.new(algo); digest.update(prefix); os.lseek(fd,0,os.SEEK_SET)
    while True:
        if time.monotonic()>=deadline: raise CandidateResourceLimit('deadline')
        block=os.read(fd,65536)
        if not block: break
        digest.update(block)
    return digest.hexdigest()


@contextmanager
def _verified_assets(path:Path,*,deadline:float):
    from .rag import model_assets as a
    if not isinstance(path,Path) or not path.is_absolute() or '..' in path.parts:
        raise CandidateUnsafePath('model_path')
    fds=[]; entries=[]; assets=[]
    try:
        parent=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW); fds.append(parent)
        root=os.fstat(parent)
        if root.st_uid not in (0,os.geteuid()) or stat.S_IMODE(root.st_mode)&0o022:
            raise CandidateUnsafePath('model_ancestor')
        for name in path.parts[1:]:
            entry=os.stat(name,dir_fd=parent,follow_symlinks=False)
            fd=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent); fds.append(fd)
            current=os.fstat(fd)
            if ((entry.st_dev,entry.st_ino,entry.st_mode,entry.st_uid)!=(current.st_dev,current.st_ino,current.st_mode,current.st_uid) or
                current.st_uid not in (0,os.geteuid()) or stat.S_IMODE(current.st_mode)&0o022):
                raise CandidateUnsafePath('model_ancestor')
            entries.append((parent,name,fd,(current.st_dev,current.st_ino,current.st_mode,current.st_uid)))
            parent=fd
        if os.fstat(parent).st_uid!=os.geteuid(): raise CandidateUnsafePath('model_owner')
        model_fd=parent
        for name in a.REQUIRED_FILES:
            parts=name.split('/')
            directory=model_fd
            if len(parts)==2:
                entry=os.stat(parts[0],dir_fd=directory,follow_symlinks=False)
                sub=os.open(parts[0],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=directory); fds.append(sub)
                current=os.fstat(sub)
                if ((entry.st_dev,entry.st_ino,entry.st_mode,entry.st_uid)!=(current.st_dev,current.st_ino,current.st_mode,current.st_uid) or
                    current.st_uid!=os.geteuid() or stat.S_IMODE(current.st_mode)&0o022):
                    raise CandidateUnsafePath('model_directory')
                entries.append((directory,parts[0],sub,(current.st_dev,current.st_ino,current.st_mode,current.st_uid)))
                directory=sub
            elif len(parts)!=1: raise CandidateUnsafePath('model_file')
            file=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory); fds.append(file)
            s=os.fstat(file)
            if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or
                    stat.S_IMODE(s.st_mode)&0o022): raise CandidateUnsafePath('model_file')
            if name=='model.safetensors':
                if s.st_size!=a.WEIGHT_SIZE: raise CandidateValidationError('model_assets')
                algo='sha256'; prefix=b''; expected=a.WEIGHT_SHA256
            elif name=='tokenizer.json':
                if s.st_size>134217728: raise CandidateResourceLimit('model_assets')
                algo='sha256'; prefix=b''; expected=a.TOKENIZER_SHA256
            else:
                if s.st_size>134217728 or name not in a.FILE_GIT_BLOBS: raise CandidateResourceLimit('model_assets')
                algo='sha1'; prefix=b'blob '+str(s.st_size).encode()+b'\0'; expected=a.FILE_GIT_BLOBS[name]
            if _digest(file,algo,prefix=prefix,deadline=deadline)!=expected: raise CandidateValidationError('model_assets')
            assets.append((directory,parts[-1],file,_stamp(s),algo,prefix,expected))
        def recheck():
            for parent,name,fd,identity in entries:
                entry=os.stat(name,dir_fd=parent,follow_symlinks=False); current=os.fstat(fd)
                if ((entry.st_dev,entry.st_ino,entry.st_mode,entry.st_uid)!=identity or
                    (current.st_dev,current.st_ino,current.st_mode,current.st_uid)!=identity):
                    raise CandidateSourceChanged('model_changed')
            for directory,name,fd,stamp,algo,prefix,expected in assets:
                if (_stamp(os.fstat(fd))!=stamp or _stamp(os.stat(name,dir_fd=directory,follow_symlinks=False))!=stamp or
                    _digest(fd,algo,prefix=prefix,deadline=deadline)!=expected):
                    raise CandidateSourceChanged('model_changed')
        recheck()
        yield recheck
    except OSError as exc:
        raise CandidateUnsafePath('model_assets') from exc
    finally:
        for fd in reversed(fds): os.close(fd)


def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result: raise CandidateValidationError('chunk_invalid')
        result[key]=value
    return result


def _read_lines(path,limits):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or stat.S_IMODE(s.st_mode)!=0o600 or s.st_size>limits.max_candidate_bytes:
            raise CandidateUnsafePath('chunks_invalid')
        with os.fdopen(os.dup(fd),'rb') as f:
            count=0
            while True:
                line=f.readline(8388609)
                if not line: break
                if len(line)>8388608 or not line.endswith(b'\n'): raise CandidateResourceLimit('line_limit')
                count+=1
                if count>limits.max_chunks: raise CandidateResourceLimit('chunk_limit')
                try: row=json.loads(line,object_pairs_hook=_unique)
                except (ValueError,UnicodeError) as exc: raise CandidateValidationError('chunk_invalid') from exc
                if type(row) is not dict or canonical_bytes(row)+b'\n'!=line:
                    raise CandidateValidationError('chunk_invalid')
                if (type(row.get('text')) is not str or not row['text'].strip() or
                    type(row.get('chunk_id')) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}',row['chunk_id'])):
                    raise CandidateValidationError('chunk_invalid')
                yield row
    finally: os.close(fd)


def embed_candidate(workspace:Path,model_path:Path,limits:BuildLimits,*,deadline:float|None=None)->None:
    if not isinstance(workspace,Path) or not isinstance(model_path,Path) or type(limits) is not BuildLimits:
        raise CandidateValidationError('invalid_embedding')
    if deadline is None: deadline=time.monotonic()+limits.embed_seconds
    if type(deadline) not in (int,float) or not math.isfinite(deadline): raise CandidateValidationError('invalid_deadline')
    verify_workspace(workspace)
    with _verified_assets(model_path,deadline=deadline) as recheck:
        embedder=_embedder_class()(str(model_path),device='cpu',batch_size=4,max_length=2048)
        tokenizer=embedder._load().tokenizer
        out_fd=os.open(workspace/'vectors.tmp',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            total=0; pending=[]; written=0
            def emit(batch):
                nonlocal total,written
                if time.monotonic()>=deadline: raise CandidateResourceLimit('deadline')
                for row in batch:
                    tokens=tokenizer(row['text'],add_special_tokens=True,truncation=False,return_attention_mask=False)
                    ids=tokens['input_ids']
                    if not isinstance(ids,(list,tuple)) or len(ids)>2048:
                        raise CandidateResourceLimit('token_limit')
                vectors=embedder.embed_documents([row['text'] for row in batch])
                if len(vectors)!=len(batch): raise CandidateValidationError('vector_count')
                for row,vector in zip(batch,vectors):
                    if len(vector)!=1024 or any(type(x) is bool or not isinstance(x,(float,int)) or not math.isfinite(x) for x in vector):
                        raise CandidateValidationError('vector_invalid')
                    norm=math.sqrt(sum(float(x)**2 for x in vector))
                    if not math.isfinite(norm) or abs(norm-1.0)>1e-5: raise CandidateValidationError('vector_invalid')
                    data=canonical_bytes({'chunk_id':row['chunk_id'],'vector':[float(x) for x in vector]})+b'\n'
                    written+=len(data)
                    if written>limits.max_candidate_bytes: raise CandidateResourceLimit('candidate_limit')
                    view=memoryview(data)
                    while view:
                        n=os.write(out_fd,view)
                        if n<=0: raise CandidateUnsafePath('write_failed')
                        view=view[n:]
                    total+=1
            for row in _read_lines(workspace/'chunks.jsonl',limits):
                pending.append(row)
                if len(pending)==limits.batch_size: emit(pending); pending=[]
            if pending: emit(pending)
            if not total: raise CandidateValidationError('empty_chunks')
            recheck(); os.fsync(out_fd)
            entry=os.stat(workspace/'vectors.tmp',follow_symlinks=False); current=os.fstat(out_fd)
            if _stamp(entry)!=_stamp(current) or current.st_nlink!=1 or current.st_uid!=os.geteuid() or stat.S_IMODE(current.st_mode)!=0o600:
                raise CandidateUnsafePath('vectors_changed')
            verify_workspace(workspace)
        finally: os.close(out_fd)
        os.link(workspace/'vectors.tmp',workspace/'vectors.jsonl',follow_symlinks=False)
        os.unlink(workspace/'vectors.tmp')
