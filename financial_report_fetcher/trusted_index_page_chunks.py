"""Deterministic slices that never join text across physical PDF pages."""
from dataclasses import asdict
import hashlib
import unicodedata
from .trusted_index_candidate_models import (BuildBinding,BuildLimits,PageText,PageChunk,
    CandidateValidationError,CandidateResourceLimit,canonical_bytes)


def _digest(data):
    return 'sha256:'+hashlib.sha256(data).hexdigest()


def classify_page(physical_page:int,text:str)->PageText:
    if type(physical_page) is not int or physical_page<1 or type(text) is not str:
        raise CandidateValidationError('invalid_page')
    text=text.replace('\r\n','\n').replace('\r','\n')
    try: encoded=text.encode('utf-8',errors='strict')
    except UnicodeError as exc: raise CandidateValidationError('invalid_page') from exc
    nonwhite=sum(not c.isspace() for c in text)
    abnormal=sum(c=='\ufffd' or (unicodedata.category(c)=='Cc' and c not in '\n\t') for c in text)
    status='blank' if nonwhite==0 else ('low_quality' if nonwhite<32 or abnormal/len(text)>.05 else 'native')
    return PageText(physical_page,text,_digest(encoded),status)


def chunk_page(binding:BuildBinding,page:PageText,limits:BuildLimits)->tuple[PageChunk,...]:
    if type(binding) is not BuildBinding or type(page) is not PageText or type(limits) is not BuildLimits:
        raise CandidateValidationError('invalid_page')
    if len(page.text)>limits.max_page_chars: raise CandidateResourceLimit('page_limit')
    if page!=classify_page(page.physical_page,page.text): raise CandidateValidationError('invalid_page')
    if page.status!='native': return ()
    chunks=[]; start=0; text=page.text
    identity=f'page-window-v1:{limits.chunk_chars}:{limits.overlap_chars}'
    while start<len(text):
        end=min(start+limits.chunk_chars,len(text))
        part=text[start:end]
        if part.strip():
            text_digest=_digest(part.encode('utf-8'))
            ident=_digest(canonical_bytes({'binding':asdict(binding),'physical_page':page.physical_page,
                'start':start,'end':end,'page_text_digest':page.text_digest,'text_digest':text_digest,
                'chunker_identity':identity}))
            chunks.append(PageChunk(ident,page.physical_page,start,end,part,text_digest,page.text_digest))
            if len(chunks)>limits.max_chunks: raise CandidateResourceLimit('chunk_limit')
        if end==len(text): break
        start=end-limits.overlap_chars
    return tuple(chunks)
