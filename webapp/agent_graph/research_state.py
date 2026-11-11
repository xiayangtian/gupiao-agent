"""Closed control-only checkpoint schema; not a source of authorization.

Callers must fresh-read server authority and restore each referenced binding before
using it. Structural validation here does not authenticate checkpoint contents.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from webapp.research_source_authority import ResearchSourceIdentity

_ID = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
_KEYS = frozenset({'version', 'session_id', 'research_run_id', 'graph_run_id', 'phase', 'step_id',
                   'completed_steps', 'source_call_ids', 'model_call_ids'})
_LIST_LIMITS = {'completed_steps': 8, 'source_call_ids': 64, 'model_call_ids': 64}
_PHASES = frozenset({'created', 'running', 'verifying', 'terminal'})


def validate_research_cursor(value: Mapping[str, Any], identity: ResearchSourceIdentity, *,
                             previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if type(identity) is not ResearchSourceIdentity or not isinstance(value, Mapping) or set(value) != _KEYS:
        raise ValueError('invalid research cursor')
    if type(value['version']) is not int or value['version'] != 1:
        raise ValueError('invalid research cursor version')
    for field in ('session_id', 'research_run_id', 'graph_run_id'):
        if not isinstance(value[field], str) or not _ID.fullmatch(value[field]) or value[field] != getattr(identity, field):
            raise ValueError('research cursor identity mismatch')
    if not isinstance(value['phase'], str) or value['phase'] not in _PHASES:
        raise ValueError('invalid research cursor phase')
    step = value['step_id']
    if step is not None and (not isinstance(step, str) or not _ID.fullmatch(step)):
        raise ValueError('invalid research step')
    result = dict(value)
    for field, limit in _LIST_LIMITS.items():
        items = value[field]
        if (not isinstance(items, list) or len(items) > limit or
                any(not isinstance(item, str) or not _ID.fullmatch(item) for item in items) or
                len(set(items)) != len(items)):
            raise ValueError('invalid research cursor references')
        result[field] = list(items)
    if previous is not None:
        before = validate_research_cursor(previous, identity)
        if before['phase'] == 'terminal' and result != before:
            raise ValueError('terminal cursor is immutable')
        for field in _LIST_LIMITS:
            if result[field][:len(before[field])] != before[field]:
                raise ValueError('research cursor references regressed')
    return result
