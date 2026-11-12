"""Offline sandbox worker launcher with bounded lifetime and diagnostics."""
from dataclasses import asdict
from functools import wraps
import json
import math
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import sys
import time

from .trusted_index_candidate_models import BuildLimits,CandidateValidationError,CandidateWorkerError,CandidateResourceLimit
from .trusted_index_copy import _workspace, _recheck

_SANDBOX='/usr/bin/sandbox-exec'
_PROFILE='(version 1) (allow default) (deny network*)'
_CODE_ROOT=str(Path(__file__).absolute().parent.parent)


def _worker_command(kind,config):
    return [sys.executable,'-m','financial_report_fetcher.trusted_index_worker',str(config)]


def _rss_for_group(pid):
    try:
        result=subprocess.run(['/bin/ps','-axo','pgid=,rss='],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,timeout=2,check=True,env={'PATH':'/usr/bin:/bin'})
        total=0; found=False
        for line in result.stdout.splitlines():
            parts=line.split()
            if len(parts)!=2: raise ValueError('invalid ps output')
            pgid,rss=map(int,parts)
            if pgid==pid: found=True; total+=rss*1024
        return total if found else None
    except (OSError,subprocess.SubprocessError,ValueError) as exc:
        raise CandidateWorkerError('rss_unavailable') from exc


def _terminate(proc):
    try: os.killpg(proc.pid,signal.SIGTERM)
    except ProcessLookupError: pass
    try: proc.wait(timeout=1)
    except subprocess.TimeoutExpired: pass
    # The leader may exit before descendants; kill the group regardless.
    try: os.killpg(proc.pid,signal.SIGKILL)
    except ProcessLookupError: pass
    if proc.poll() is None: proc.wait(timeout=2)


def _safe_io(fn):
    @wraps(fn)
    def guarded(*args,**kwargs):
        try: return fn(*args,**kwargs)
        except OSError as exc: raise CandidateWorkerError('worker_io') from exc
    return guarded


@_safe_io
def run_worker(*,kind:str,workspace:Path,limits:BuildLimits,model_path:Path|None=None,deadline:float|None=None)->None:
    if kind not in ('parse','embed') or type(limits) is not BuildLimits or not isinstance(workspace,Path):
        raise CandidateValidationError('invalid_worker')
    if (kind=='parse' and model_path is not None) or (kind=='embed' and not isinstance(model_path,Path)):
        raise CandidateValidationError('invalid_worker')
    if sys.platform!='darwin' or not os.path.isfile(_SANDBOX):
        raise CandidateWorkerError('sandbox_unavailable')
    now=time.monotonic(); stage=limits.parse_seconds if kind=='parse' else limits.embed_seconds
    if deadline is None: deadline=now+stage
    if type(deadline) not in (int,float) or not math.isfinite(deadline): raise CandidateValidationError('invalid_deadline')
    end=min(deadline,now+stage)
    if end<=now: raise CandidateResourceLimit('deadline')
    with _workspace(workspace) as (fd,entries):
        _recheck(entries)
        config={'kind':kind,'limits':asdict(limits),'model_path':str(model_path) if model_path else None,'deadline':end}
        encoded=json.dumps(config,ensure_ascii=True,sort_keys=True,separators=(',', ':'),allow_nan=False).encode('ascii')
        if len(encoded)>16384: raise CandidateValidationError('worker_config')
        config_fd=os.open('worker-config.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
        try:
            view=memoryview(encoded)
            while view:
                n=os.write(config_fd,view)
                if n<=0: raise CandidateWorkerError('config_write')
                view=view[n:]
            os.fsync(config_fd)
        finally: os.close(config_fd)
        stdout_fd=os.open(f'{kind}-stdout.log',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
        stderr_fd=None; proc=None
        try:
            stderr_fd=os.open(f'{kind}-stderr.log',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
            env={'PATH':'/usr/bin:/bin','HOME':str(workspace),'TMPDIR':str(workspace),
                 'PYTHONPATH':_CODE_ROOT,'PYTHONDONTWRITEBYTECODE':'1','PYTHONNOUSERSITE':'1',
                 'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','HF_HUB_DISABLE_TELEMETRY':'1',
                 'LANGCHAIN_TRACING_V2':'false','LANGSMITH_TRACING':'false','DD_TRACE_ENABLED':'false',
                 'OTEL_SDK_DISABLED':'true','OMP_NUM_THREADS':'1','MKL_NUM_THREADS':'1'}
            command=[_SANDBOX,'-p',_PROFILE,*_worker_command(kind,workspace/'worker-config.json')]
            proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                  env=env,cwd=_CODE_ROOT,start_new_session=True,close_fds=True)
            cap=1073741824 if kind=='parse' else 6442450944
            diagnostic_bytes=0
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ,stdout_fd)
                selector.register(proc.stderr,selectors.EVENT_READ,stderr_fd)
                while selector.get_map() or proc.poll() is None:
                    if time.monotonic()>=end: raise CandidateResourceLimit('worker_deadline')
                    if proc.poll() is None:
                        rss=_rss_for_group(proc.pid)
                        if rss is None and proc.poll() is None: raise CandidateWorkerError('rss_unavailable')
                        if rss is not None and rss>cap: raise CandidateResourceLimit('worker_memory')
                    for key,_ in selector.select(timeout=.1):
                        data=os.read(key.fileobj.fileno(),65536)
                        if not data:
                            selector.unregister(key.fileobj); key.fileobj.close(); continue
                        remaining=1048576-diagnostic_bytes
                        view=memoryview(data[:remaining])
                        while view:
                            count=os.write(key.data,view)
                            if count<=0: raise CandidateWorkerError('diagnostic_write')
                            view=view[count:]
                        diagnostic_bytes+=min(len(data),remaining)
                        if len(data)>remaining: raise CandidateResourceLimit('worker_output')
            if proc.returncode!=0: raise CandidateWorkerError('worker_failed')
            output='pages.jsonl' if kind=='parse' else 'vectors.jsonl'
            output_stat=os.stat(output,dir_fd=fd,follow_symlinks=False)
            if not stat.S_ISREG(output_stat.st_mode) or output_stat.st_nlink!=1 or output_stat.st_uid!=os.geteuid() or stat.S_IMODE(output_stat.st_mode)!=0o600:
                raise CandidateWorkerError('worker_output')
            _recheck(entries)
            os.unlink('worker-config.json',dir_fd=fd)
        except BaseException:
            if proc is not None: _terminate(proc)
            raise
        finally:
            if proc is not None:
                if proc.stdout is not None: proc.stdout.close()
                if proc.stderr is not None: proc.stderr.close()
            os.close(stdout_fd)
            if stderr_fd is not None: os.close(stderr_fd)
