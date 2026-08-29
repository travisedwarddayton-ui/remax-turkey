"""Read-only access to the raw zone + a small results table for idempotency.

Reads the crawler's catalog (listings/captures/listing_images) to yield clean
`ListingContent`. Writes ONLY to a separate `renewable_findings` table in the
same SQLite file — never mutates the crawler's tables. Presence of a row is the
idempotency key: a listing already scored (by content hash of its inputs) is
skipped on re-run, so the graph is resumable.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .extract import ListingContent, extract_content

_RESULTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS renewable_findings (
    code            TEXT PRIMARY KEY,
    input_hash      TEXT NOT NULL,      -- hash of (description + image set); re-run skips if unchanged
    provisional     TEXT,               -- screen's class hint
    final_class     TEXT,               -- graph verdict after grounding gate
    confidence      REAL,
    committed       INTEGER DEFAULT 0,  -- 1 = passed faithfulness gate
    text_evidence   TEXT,
    image_evidence  TEXT,
    energy_class    TEXT,
    reasoning       TEXT,
    installed       INTEGER DEFAULT 0,
    category        TEXT,
    raw_verdict     TEXT,               -- full VLM verdict JSON; enables offline re-gating
    scored_at       TEXT
);
"""


@dataclass
class ListingRow:
    code: str
    url: str
    blob_path: str
    n_images: int


class Store:
    def __init__(self, db_path: str | Path):
        self.con = sqlite3.connect(str(db_path))
        self.con.execute("PRAGMA journal_mode=WAL;")
        self.con.executescript(_RESULTS_SCHEMA)
        # migrate: add columns introduced after the table first existed
        have = {r[1] for r in self.con.execute("PRAGMA table_info(renewable_findings)")}
        for col, decl in (("installed", "INTEGER DEFAULT 0"),
                          ("category", "TEXT"), ("raw_verdict", "TEXT")):
            if col not in have:
                self.con.execute(f"ALTER TABLE renewable_findings ADD COLUMN {col} {decl}")
        self.con.commit()

    # ---- read the raw zone ----
    def iter_listings(self, limit: int | None = None):
        q = ("SELECT l.code, l.url, c.blob_path, l.n_images "
             "FROM listings l JOIN captures c ON l.detail_sha256 = c.sha256")
        if limit:
            q += f" LIMIT {int(limit)}"
        for code, url, bp, n in self.con.execute(q):
            yield ListingRow(code=code, url=url, blob_path=bp, n_images=n or 0)

    def image_paths(self, code: str, limit: int = 8) -> list[str]:
        return [r[0] for r in self.con.execute(
            "SELECT c.blob_path FROM listing_images li "
            "JOIN captures c ON li.image_sha256 = c.sha256 "
            "WHERE li.code = ? LIMIT ?", (code, limit))]

    def load_content(self, row: ListingRow, n_images: int = 4) -> ListingContent:
        html = Path(row.blob_path).read_text(encoding="utf-8", errors="ignore")
        imgs = self.image_paths(row.code, limit=n_images)
        return extract_content(row.code, row.url, html, imgs)

    # ---- idempotency ----
    # Bump when scoring LOGIC changes (prompt/gate/taxonomy) so re-runs re-score
    # unchanged inputs instead of skipping them.
    SCORER_VERSION = "v4-geothermal-uses-not-owns"

    @staticmethod
    def input_hash(content: ListingContent) -> str:
        h = hashlib.sha256()
        h.update(Store.SCORER_VERSION.encode())
        h.update(content.description_text.encode())
        h.update((content.category or "").encode())
        for p in content.image_paths:
            h.update(p.encode())
        return h.hexdigest()[:16]

    def already_scored(self, code: str, input_hash: str) -> bool:
        r = self.con.execute(
            "SELECT input_hash FROM renewable_findings WHERE code = ?", (code,)).fetchone()
        return r is not None and r[0] == input_hash

    def record(self, *, code, input_hash, provisional, final_class, confidence,
               committed, text_evidence, image_evidence, energy_class, reasoning, scored_at,
               installed=False, category=None, raw_verdict=None):
        self.con.execute(
            "INSERT OR REPLACE INTO renewable_findings(code,input_hash,provisional,"
            "final_class,confidence,committed,text_evidence,image_evidence,energy_class,"
            "reasoning,installed,category,raw_verdict,scored_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, input_hash, provisional, final_class, confidence, int(committed),
             json.dumps(text_evidence, ensure_ascii=False),
             json.dumps(image_evidence, ensure_ascii=False),
             energy_class, reasoning, int(installed), category,
             json.dumps(raw_verdict, ensure_ascii=False) if raw_verdict else None,
             scored_at))
        self.con.commit()

    def committed_findings(self, *, consensus: str | None = None):
        """Committed findings, optionally filtered by 2nd-model agreement.

        consensus=None  -> all committed
        consensus='both'-> only where the re-verify model also confirmed (agrees=1)
        consensus='disputed' -> committed but 2nd model disagreed (agrees=0)
        """
        cols = ("code,provisional,final_class,confidence,committed,text_evidence,"
                "image_evidence,energy_class,reasoning,category")
        # LEFT JOIN so it still works if the verify table is empty
        q = (f"SELECT {', '.join('f.'+c for c in cols.split(','))}, "
             "v.agrees, v.v_class "
             "FROM renewable_findings f LEFT JOIN verify v ON f.code=v.code "
             "WHERE f.committed=1")
        if consensus == "both":
            q += " AND v.agrees=1"
        elif consensus == "disputed":
            q += " AND v.agrees=0"
        q += " ORDER BY f.confidence DESC"
        for r in self.con.execute(q):
            d = dict(zip(cols.split(",") + ["agrees", "v_class"], r))
            d["text_evidence"] = json.loads(d["text_evidence"] or "[]")
            d["image_evidence"] = json.loads(d["image_evidence"] or "[]")
            yield d

    def close(self):
        self.con.commit()
        self.con.close()
