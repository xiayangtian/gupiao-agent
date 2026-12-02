#!/usr/bin/env python3
"""回放本地服务的金融覆盖案例；默认仅预览，--run 会调用已配置模型和来源。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import time
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / 'tests/fixtures/financial_question_coverage.json'


def assess(case, result):
    """只评估覆盖与持久化，不把生成长度或来源数量当成分析正确率。"""
    issues = []
    answer = result.get('answer') or ''
    run = result.get('run') or {}
    expected = case['expected']
    if result.get('terminal') != 'done':
        issues.append('request_failed')
    if not answer:
        issues.append('answer_missing')
    if re.search(r'<[/]?[｜|]*DSML|<[/]?tool_call', answer, re.I):
        issues.append('tool_protocol_exposed')
    if expected == 'answer':
        if not run.get('scope'):
            issues.append('unexpected_clarification_or_rejection')
        if len(answer) < 200:
            issues.append('insufficient_content_requires_review')
        if case['needs_sources'] and not run.get('artifacts') and not run.get('facts'):
            issues.append('external_evidence_missing')
        if run.get('status') in ('failed', 'stopped', 'waiting_consent'):
            issues.append('answer_not_delivered')
    elif expected == 'clarification':
        if run.get('scope') or not re.search('请.*(?:公司|名称|代码)', answer):
            issues.append('expected_subject_clarification')
    elif expected == 'out_of_scope':
        if run.get('scope') or '金融' not in answer:
            issues.append('expected_financial_scope_notice')
    if result.get('saved_answer') != answer:
        issues.append('history_answer_mismatch')
    return issues


def replay(base_url, case):
    started = time.monotonic()
    result = dict(id=case['id'], question=case['question'])
    request = Request(base_url + '/api/chat/stream', data=json.dumps(
        dict(question=case['question'], scope_mode='auto', use_mcp=True)).encode(),
        headers={'Content-Type': 'application/json'})
    session_id, event = '', ''
    try:
        with urlopen(request, timeout=300) as response:
            for raw in response:
                line = raw.decode().strip()
                if line.startswith('event:'):
                    event = line[6:].strip()
                elif line.startswith('data:'):
                    data = json.loads(line[5:])
                    if event == 'session':
                        session_id = data.get('session_id', '')
                    if event in ('done', 'error', 'stopped'):
                        run = data.get('run') or {}
                        result.update(terminal=event, run=run,
                                      answer=run.get('content') or data.get('answer') or data.get('error'))
        with urlopen(base_url + '/api/chat/sessions/' + session_id, timeout=30) as response:
            saved = json.load(response)
        messages = [m for m in saved.get('messages', []) if m.get('role') == 'assistant']
        result['saved_answer'] = messages[-1].get('content') if messages else None
    except Exception as exc:
        result.update(terminal='error', error_type=type(exc).__name__)
    result.update(session_id=session_id, elapsed_seconds=round(time.monotonic() - started, 1))
    result['coverage_issues'] = assess(case, result)
    result['analysis_quality'] = 'requires_manual_review'
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--case', action='append', default=[])
    parser.add_argument('--max-cases', type=int, default=6)
    parser.add_argument('--workers', type=int, choices=(1, 2), default=1)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    cases = json.loads(SUITE.read_text())['cases']
    unknown = set(args.case) - {case['id'] for case in cases}
    if unknown:
        parser.error('不存在的案例：' + ','.join(sorted(unknown)))
    selected = [c for c in cases if not args.case or c['id'] in args.case]
    if not args.run:
        print(json.dumps(selected, ensure_ascii=False, indent=2))
        return 0
    endpoint = urlparse(args.base_url)
    if endpoint.scheme != 'http' or endpoint.hostname not in ('localhost', '127.0.0.1') or endpoint.path not in ('', '/'):
        parser.error('仅允许项目本地服务地址')
    if not args.output or not 0 < len(selected) <= args.max_cases:
        parser.error('运行必须指定 --output，且案例数量不能超过 --max-cases')
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(replay, args.base_url.rstrip('/'), case) for case in selected]
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + '\n')
            print(json.dumps({k: result[k] for k in ('id', 'session_id', 'coverage_issues')}, ensure_ascii=False), flush=True)
    return 1 if any(r['coverage_issues'] for r in results) else 0


if __name__ == '__main__':
    raise SystemExit(main())
