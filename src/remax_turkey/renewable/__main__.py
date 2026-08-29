"""CLI: run the renewable-energy finder over the raw zone.

    python -m remax_turkey.renewable run   [--limit N] [--workers 8] [--images 4]
    python -m remax_turkey.renewable emit

`run` is idempotent/resumable — safe to re-invoke; unchanged listings are skipped.
"""
from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timezone

from ..config import CrawlerConfig
from .emit import emit
from .pipeline import run


def main(argv=None):
    cfg = CrawlerConfig()
    db = str(cfg.catalog_db)
    out_dir = str(cfg.catalog_db.parent / "renewable")

    ap = argparse.ArgumentParser(prog="remax_turkey.renewable")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--workers", type=int, default=8)
    r.add_argument("--images", type=int, default=4)
    sub.add_parser("emit")
    m = sub.add_parser("map")
    m.add_argument("--min-n", type=int, default=100)
    s = sub.add_parser("seismic")
    s.add_argument("action", choices=["build", "emit", "map", "all"], default="all", nargs="?")
    sub.add_parser("decisionmap")
    args = ap.parse_args(argv)

    if args.cmd == "run":
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        stats = run(db, scored_at=now, limit=args.limit,
                    n_images=args.images, workers=args.workers)
        print(f"\nRUN: {stats}")
        scanned = sqlite3.connect(db).execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        print("EMIT:", emit(db, out_dir, scanned=scanned))
    elif args.cmd == "emit":
        scanned = sqlite3.connect(db).execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        print("EMIT:", emit(db, out_dir, scanned=scanned))
    elif args.cmd == "map":
        from .viz import emit_map
        geojson = str(cfg.catalog_db.parent / "geo" / "tr-provinces.json")
        print("MAP:", emit_map(db, geojson, out_dir, min_n=args.min_n))
    elif args.cmd == "seismic":
        from .seismic_run import build, emit, emit_map as smap
        geojson = str(cfg.catalog_db.parent / "geo" / "tr-provinces.json")
        if args.action in ("build", "all"):
            print("BUILD:", build(db))
        if args.action in ("emit", "all"):
            print("EMIT:", emit(db, out_dir))
        if args.action in ("map", "all"):
            print("MAP:", smap(db, geojson, out_dir))
    elif args.cmd == "decisionmap":
        from .viz import emit_combined_map
        geojson = str(cfg.catalog_db.parent / "geo" / "tr-provinces.json")
        print("DECISION MAP:", emit_combined_map(db, geojson, out_dir))


if __name__ == "__main__":
    main()
