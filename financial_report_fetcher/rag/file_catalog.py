"""List locally identifiable report files without opening PDFs or an index."""
import json
import os
from .chunking import parse_pdf_report_id
from financial_report_fetcher.report_identity import derive_analysis_report_id


def list_report_files(reports_dir, analysis_dir, manifest):
    result = []
    def entry(rid, source, filename):
        code, period, report_type = rid.split(':')
        info = manifest.get(rid) or {}
        prefix = 'pdf' if source == 'pdf' else 'analysis'
        return {'report_id': rid, 'source': source, 'type': report_type,
                'type_label': {'annual': '年报', 'semi_annual': '半年报', 'quarterly': '季报'}.get(report_type, report_type),
                'company': filename.split('_')[0], 'code': code, 'year': int(period[:4]),
                'filename': filename, 'added': bool(info.get(prefix + '_hash')),
                'chunk_count': int(info.get(prefix + '_chunks') or 0)}
    if os.path.isdir(reports_dir):
        for name in sorted(os.listdir(reports_dir)):
            if not name.endswith('.pdf'):
                continue
            rid = parse_pdf_report_id(os.path.join(reports_dir, name))
            if rid:
                result.append(entry(rid, 'pdf', name))
    if os.path.isdir(analysis_dir):
        for name in sorted(os.listdir(analysis_dir)):
            if not name.endswith('_分析报告.json'):
                continue
            path = os.path.join(analysis_dir, name)
            try:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
            except (OSError, UnicodeError, ValueError):
                data = {}
            meta = data.get('meta') if isinstance(data, dict) else None
            rid = derive_analysis_report_id(path, meta)
            if rid:
                result.append(entry(rid, 'analysis', name))
    return result
