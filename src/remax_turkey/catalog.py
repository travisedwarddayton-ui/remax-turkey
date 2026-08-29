"""SQLite catalog — the queryable 'full data inventory' index over the raw zone.

Chosen over MongoDB for the PoC: zero external services, single file, fully
sufficient for the inventory + dedup + resume needs. The platform phase can
swap this for Mongo behind the same small interface.

Tables
  captures        one row per unique artifact (sha256), text or image
  listings        one row per RE/MAX listing code (P########)
  listing_images  many-to-many: which images a listing referenced
  runs            one row per crawl run (operational record)
  meta            global counters (e.g. bytes_used) for cross-run cap + resume
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    sha256        TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    kind          TEXT NOT NULL,            -- 'html' | 'image'
    content_type  TEXT,
    byte_len      INTEGER NOT NULL,
    http_status   INTEGER,
    blob_path     TEXT NOT NULL,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    seen_count    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ix_captures_url  ON captures(url);
CREATE INDEX IF NOT EXISTS ix_captures_kind ON captures(kind);

CREATE TABLE IF NOT EXISTS listings (
    code          TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    detail_sha256 TEXT,                      -- the listing's raw HTML artifact
    n_images      INTEGER DEFAULT 0,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_images (
    code          TEXT NOT NULL,
    image_sha256  TEXT NOT NULL,
    PRIMARY KEY (code, image_sha256)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    started       TEXT NOT NULL,
    ended         TEXT,
    mode          TEXT,
    cap_bytes     INTEGER,
    bytes_used    INTEGER,
    listings_seen INTEGER DEFAULT 0,
    html_stored   INTEGER DEFAULT 0,
    images_stored INTEGER DEFAULT 0,
    status        TEXT,
    notes         TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Catalog:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(self.db_path))
        self.con.execute("PRAGMA journal_mode=WAL;")
        self.con.execute("PRAGMA synchronous=NORMAL;")
        self.con.executescript(_SCHEMA)
        self.con.commit()

    # ----- resume / cap support -----
    def bytes_used(self) -> int:
        """Physically stored unique bytes = sum of distinct capture byte_len."""
        row = self.con.execute("SELECT COALESCE(SUM(byte_len),0) FROM captures").fetchone()
        return int(row[0])

    def seen_listing_codes(self) -> set[str]:
        return {r[0] for r in self.con.execute("SELECT code FROM listings")}

    def has_capture_url(self, url: str) -> bool:
        return self.con.execute(
            "SELECT 1 FROM captures WHERE url=? LIMIT 1", (url,)
        ).fetchone() is not None

    # ----- writes -----
    def record_capture(self, *, sha256, url, kind, content_type, byte_len,
                        http_status, blob_path, deduped: bool) -> None:
        now = _now()
        cur = self.con.execute("SELECT seen_count FROM captures WHERE sha256=?", (sha256,))
        if cur.fetchone() is None:
            self.con.execute(
                "INSERT INTO captures(sha256,url,kind,content_type,byte_len,"
                "http_status,blob_path,first_seen,last_seen,seen_count) "
                "VALUES(?,?,?,?,?,?,?,?,?,1)",
                (sha256, url, kind, content_type, byte_len, http_status,
                 blob_path, now, now),
            )
        else:
            self.con.execute(
                "UPDATE captures SET last_seen=?, seen_count=seen_count+1 WHERE sha256=?",
                (now, sha256),
            )

    def upsert_listing(self, *, code, url, detail_sha256, n_images) -> None:
        now = _now()
        exists = self.con.execute("SELECT 1 FROM listings WHERE code=?", (code,)).fetchone()
        if exists is None:
            self.con.execute(
                "INSERT INTO listings(code,url,detail_sha256,n_images,first_seen,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                (code, url, detail_sha256, n_images, now, now),
            )
        else:
            self.con.execute(
                "UPDATE listings SET detail_sha256=?, n_images=?, last_seen=? WHERE code=?",
                (detail_sha256, n_images, now, code),
            )

    def link_image(self, code: str, image_sha256: str) -> None:
        self.con.execute(
            "INSERT OR IGNORE INTO listing_images(code,image_sha256) VALUES(?,?)",
            (code, image_sha256),
        )

    # ----- run records -----
    def start_run(self, run_id, mode, cap_bytes) -> None:
        self.con.execute(
            "INSERT OR REPLACE INTO runs(run_id,started,mode,cap_bytes,status) "
            "VALUES(?,?,?,?, 'running')",
            (run_id, _now(), mode, cap_bytes),
        )
        self.con.commit()

    def finish_run(self, run_id, *, bytes_used, listings_seen, html_stored,
                   images_stored, status, notes="") -> None:
        self.con.execute(
            "UPDATE runs SET ended=?,bytes_used=?,listings_seen=?,html_stored=?,"
            "images_stored=?,status=?,notes=? WHERE run_id=?",
            (_now(), bytes_used, listings_seen, html_stored, images_stored,
             status, notes, run_id),
        )
        self.con.commit()

    def commit(self) -> None:
        self.con.commit()

    def close(self) -> None:
        self.con.commit()
        self.con.close()

    # ----- reporting -----
    def summary(self) -> dict:
        c = self.con
        def one(q):
            return c.execute(q).fetchone()[0]
        return {
            "listings": one("SELECT COUNT(*) FROM listings"),
            "html_artifacts": one("SELECT COUNT(*) FROM captures WHERE kind='html'"),
            "image_artifacts": one("SELECT COUNT(*) FROM captures WHERE kind='image'"),
            "bytes_used": self.bytes_used(),
            "html_bytes": one("SELECT COALESCE(SUM(byte_len),0) FROM captures WHERE kind='html'"),
            "image_bytes": one("SELECT COALESCE(SUM(byte_len),0) FROM captures WHERE kind='image'"),
            "image_links": one("SELECT COUNT(*) FROM listing_images"),
        }
