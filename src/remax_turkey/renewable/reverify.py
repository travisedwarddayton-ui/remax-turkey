"""Second-opinion re-verification of the committed shortlist with a stronger model.

Runs TEXT-ONLY (the 32B-VL multimodal path doesn't fit the 24 GB card, and the
commit gate already de-risks vision) over every committed home, asking the same
grounded classification. Records the second model's verdict alongside the first
so we can report an agreement rate and surface disputed homes for review.

Writes a `verify` table (code, v_class, v_installed, v_confidence, agrees) and
never mutates renewable_findings. A home is 'confirmed' when the second model
also calls it an installed, committable renewable system.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import sqlite3
import threading

from .faithfulness import COMMITTABLE
from .screen import screen_content
from .store import Store
from .vlm import classify

_VERIFY_SCHEMA = """
CREATE TABLE IF NOT EXISTS verify (
    code          TEXT PRIMARY KEY,
    orig_class    TEXT,
    v_class       TEXT,
    v_installed   INTEGER,
    v_confidence  REAL,
    agrees        INTEGER,
    v_reasoning   TEXT,
    v_error       TEXT
);
"""

_tls = threading.local()


def _reader(db_path):
    if not hasattr(_tls, "store"):
        _tls.store = Store(db_path)
        _tls.rows = {r.code: r for r in _tls.store.iter_listings()}
    return _tls.store, _tls.rows


def _verify_one(db_path, code, orig_class):
    store, rows = _reader(db_path)
    c = store.load_content(rows[code], n_images=0)          # TEXT ONLY
    s = screen_content(c)
    v = classify(c.description_text, c.energy_class, [],    # no images
                 flagged_snippets=s.citation_snippets())
    agrees = (not v.error) and v.klass in COMMITTABLE and v.installed
    return dict(code=code, orig_class=orig_class, v_class=v.klass,
                v_installed=int(v.installed), v_confidence=v.confidence,
                agrees=int(agrees), v_reasoning=v.reasoning[:300], v_error=v.error)


def run(db_path: str, *, workers: int = 4, log=print) -> dict:
    con = sqlite3.connect(db_path)
    con.executescript(_VERIFY_SCHEMA)
    con.commit()
    committed = con.execute(
        "SELECT code, final_class FROM renewable_findings WHERE committed=1").fetchall()
    log(f"re-verifying {len(committed)} committed homes (text-only 2nd model)")
    results = []
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_verify_one, db_path, code, fc) for code, fc in committed]
        for i, f in enumerate(cf.as_completed(futs), 1):
            results.append(f.result())
            if i % 20 == 0:
                log(f"  verified {i}/{len(committed)}")
    for r in results:
        con.execute(
            "INSERT OR REPLACE INTO verify(code,orig_class,v_class,v_installed,"
            "v_confidence,agrees,v_reasoning,v_error) VALUES(?,?,?,?,?,?,?,?)",
            (r["code"], r["orig_class"], r["v_class"], r["v_installed"],
             r["v_confidence"], r["agrees"], r["v_reasoning"], r["v_error"]))
    con.commit()
    confirmed = sum(r["agrees"] for r in results)
    errors = sum(1 for r in results if r["v_error"])
    disputed = [r for r in results if not r["agrees"] and not r["v_error"]]
    con.close()
    return {"total": len(results), "confirmed": confirmed,
            "disputed": len(disputed), "errors": errors,
            "disputed_sample": [(d["code"], d["orig_class"], d["v_class"],
                                 d["v_installed"]) for d in disputed[:15]]}
