"""Test-only helper seeds real v2 snapshots without exposing production upsert."""
from collections import defaultdict
from financial_report_fetcher.rag.store import RagStore


class SeededSnapshotStore(RagStore):
    def __init__(self, path, embedder, *args, **kwargs):
        super().__init__(path, embedder, *args, **kwargs)
        if self._coordinator is not None:
            self._fixture_chunks = defaultdict(dict)
            return
        self.initialize_snapshot(confirm_offline=True, embedding_model='test-model')
        self._fixture_chunks = defaultdict(dict)

    def upsert(self, chunks):
        grouped = defaultdict(list)
        for chunk in chunks:
            grouped[(chunk.report_id, chunk.source)].append(chunk)
        for (report_id, source), values in grouped.items():
            entries = self._fixture_chunks[(report_id, source)]
            entries.update((chunk.id, chunk) for chunk in values)
            prepared = self.prepare_replacement(list(entries.values()), report_id=report_id, source=source)
            manifest = self.read_manifest()
            info = manifest.setdefault(report_id, {})
            info[source + '_chunks'] = len(entries)
            self.replace(prepared, manifest=manifest)
        return len(chunks)
