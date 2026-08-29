"""Corpus runner — drives the per-listing graph over the raw zone.

Two-phase for scale (generalises to 10k+ listings):
  Phase 1 (single thread, ~fast): extract+screen every listing. Screen-negatives
      are recorded as `none` in bulk — they never touch the GPU.
  Phase 2 (concurrent): run the FULL LangGraph on the ~1% candidates only, so the
      VLM is spent exactly where a renewable cue exists. vLLM batches the
      concurrent calls on the 4090.

Both phases honour idempotency (skip already-scored, unchanged inputs) so the run
is resumable after interruption. Non-candidate bulk-recording is deliberately a
screen-negative fast path, not a GPU call — logged honestly in the summary.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .extract import extract_content
from .graph import build_graph
from .screen import screen_content
from .store import ListingRow, Store

_tls = threading.local()


@dataclass
class RunStats:
    listings: int = 0
    skipped_idempotent: int = 0
    screened_out: int = 0
    candidates: int = 0
    committed: int = 0
    downgraded: int = 0
    errors: int = 0


def _phase1(store: Store, rows, stats: RunStats, scored_at: str):
    """Extract+screen all; bulk-record non-candidates; return candidate rows."""
    candidates: list[ListingRow] = []
    for row in rows:
        stats.listings += 1
        try:
            content = extract_content(
                row.code, row.url,
                open(row.blob_path, encoding="utf-8", errors="ignore").read(), [])
            ih = Store.input_hash(content)
            if store.already_scored(row.code, ih):
                stats.skipped_idempotent += 1
                continue
            s = screen_content(content)
        except Exception:  # noqa: BLE001
            stats.errors += 1
            continue
        if not s.is_candidate:
            stats.screened_out += 1
            store.record(code=row.code, input_hash=ih, provisional=s.provisional_class,
                         final_class="none", confidence=0.0, committed=False,
                         text_evidence=[], image_evidence=[],
                         energy_class=content.energy_class,
                         reasoning="screened out (no cue)", scored_at=scored_at)
        else:
            candidates.append(row)
    stats.candidates = len(candidates)
    return candidates


def _init_worker(db_path, n_images, scored_at):
    _tls.store = Store(db_path)
    _tls.graph = build_graph(_tls.store, n_images=n_images, scored_at=scored_at)


def _classify_row(row: ListingRow):
    return _tls.graph.invoke({"row": row})["finding"]


def run(db_path: str, *, scored_at: str, limit: int | None = None,
        n_images: int = 4, workers: int = 8, log=print) -> RunStats:
    store = Store(db_path)
    stats = RunStats()
    rows = list(store.iter_listings(limit=limit))
    log(f"phase 1: extract+screen {len(rows)} listings")
    candidates = _phase1(store, rows, stats, scored_at)
    log(f"phase 1 done: {stats.screened_out} screened-out, "
        f"{stats.skipped_idempotent} skipped, {stats.candidates} candidates")

    log(f"phase 2: VLM classify {len(candidates)} candidates ({workers} workers)")
    findings = []
    with ThreadPoolExecutor(max_workers=workers, initializer=_init_worker,
                            initargs=(db_path, n_images, scored_at)) as ex:
        for i, f in enumerate(ex.map(_classify_row, candidates), 1):
            findings.append(f)
            if i % 25 == 0:
                log(f"  classified {i}/{len(candidates)}")
    # single-writer persist (avoids sqlite cross-thread writes)
    for f in findings:
        store.record(**f)
        if f["committed"]:
            stats.committed += 1
        else:
            stats.downgraded += 1
    store.close()
    log(f"phase 2 done: {stats.committed} committed, {stats.downgraded} downgraded")
    return stats
