#!/usr/bin/env python3
"""Synthetic benchmark for versioned RAG snapshots.

Never reads project config or real data: all vectors/text are generated from a
fixed seed inside a brand-new output directory (it refuses to reuse one).

    python scripts/benchmark_rag_snapshot.py --records 10000 --dimensions 768 \
        --output /tmp/bench-rag-$(date +%s)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import resource
import shutil
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from financial_report_fetcher.rag.chunking import Chunk  # noqa: E402
from financial_report_fetcher.rag.store import RagStore  # noqa: E402

TEXT_UNIT = "合成基准数据仅用于测量索引复制耗时，不代表任何真实财务信息。"


class _DeterministicEmbedder:
    """Model-free deterministic vectors so the benchmark needs no network or weights."""

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def embed(self, texts):
        vectors = []
        for text in texts:
            rng = random.Random(hashlib.sha256(text.encode("utf-8")).hexdigest())
            vectors.append([rng.uniform(-1.0, 1.0) for _ in range(self.dimensions)])
        return vectors


def _chunks(rng: random.Random, *, count: int, dimensions: int, tag: str,
            reports: int) -> list[Chunk]:
    chunks = []
    for index in range(count):
        report_index = index % reports
        rid = f"6009{report_index:02d}:2025-12-31:annual"
        text = f"{tag}-{index} " + TEXT_UNIT * (800 // len(TEXT_UNIT) + 1)
        chunks.append(Chunk(rid, "pdf", text[:800], "合成", 1, index))
    return chunks


def _tree_bytes(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def _prepare(store: RagStore, chunks: list[Chunk], *, manifest: dict) -> tuple:
    grouped = {}
    for chunk in chunks:
        grouped.setdefault(chunk.report_id, []).append(chunk)
    elapsed = 0.0
    for rid, values in grouped.items():
        prepared = store.prepare_replacement(values, report_id=rid, source="pdf")
        manifest[rid] = {"pdf_hash": rid, "pdf_chunks": len(values)}
        started = time.monotonic()
        store.replace(prepared, manifest=manifest)
        elapsed += time.monotonic() - started
    return elapsed


def main() -> int:
    parser = argparse.ArgumentParser(description="合成向量快照基准（不读项目数据）")
    parser.add_argument("--records", type=int, default=1000)
    parser.add_argument("--dimensions", type=int, default=768)
    parser.add_argument("--output", required=True)
    parser.add_argument("--seed", type=int, default=20261109)
    parser.add_argument("--update-records", type=int, default=1,
                        help="最后更新一份报告的记录数（默认 1）")
    parser.add_argument("--reports", type=int, default=2,
                        help="初始全集拆分到多少份报告（默认 2）")
    args = parser.parse_args()
    if args.records <= 0 or args.dimensions <= 0 or args.reports <= 0:
        print("records/dimensions 必须为正整数", file=sys.stderr)
        return 2

    output = Path(args.output)
    if output.exists():
        print(f"输出目录已存在，拒绝复用：{output}", file=sys.stderr)
        return 2
    output.mkdir(parents=True)

    rng = random.Random(args.seed)
    store_path = output / "store"
    store = RagStore(str(store_path), _DeterministicEmbedder(args.dimensions))
    store.initialize_snapshot(confirm_offline=True, embedding_model="synthetic-benchmark")
    manifest: dict = {}
    disk_before = shutil.disk_usage(output).free

    chunks = _chunks(rng, count=args.records, dimensions=args.dimensions,
                     tag="initial", reports=args.reports)
    initial_seconds = _prepare(store, chunks, manifest=manifest)
    payload_bytes = _tree_bytes(store_path)

    rng2 = random.Random(args.seed + 1)
    update_chunks = _chunks(rng2, count=args.update_records, dimensions=args.dimensions,
                            tag="update", reports=1)
    update_seconds = _prepare(store, update_chunks, manifest=manifest)
    payload_after = _tree_bytes(store_path)

    # A full-generation rewrite is the worst case: rewrite every record.
    rewrite_chunks = _chunks(random.Random(args.seed + 2), count=args.records,
                             dimensions=args.dimensions, tag="rewrite",
                             reports=args.reports)
    rewrite_seconds = _prepare(store, rewrite_chunks, manifest=manifest)
    disk_after = shutil.disk_usage(output).free
    store.collect_garbage()
    store.close()

    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_bytes = peak_rss if sys.platform == "darwin" else peak_rss * 1024
    report = {
        "records": args.records,
        "dimensions": args.dimensions,
        "reports": args.reports,
        "update_records": args.update_records,
        "initial_seconds": round(initial_seconds, 2),
        "single_report_update_seconds": round(update_seconds, 2),
        "full_rewrite_seconds": round(rewrite_seconds, 2),
        "peak_rss_bytes": int(peak_rss_bytes),
        "payload_bytes": payload_bytes,
        "payload_after_bytes": payload_after,
        "disk_free_delta_bytes": disk_before - disk_after,
        "remaining_collections": [c.name for c in
                                  store._client.list_collections()] if store._client else [],
        "median_update_seconds": statistics.median([update_seconds]),
        "text_chars_per_record": 800,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
