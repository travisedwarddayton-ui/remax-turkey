"""Content-addressed raw zone (bronze layer).

Every artifact is stored once, keyed by sha256 of its bytes, under a 2x2 hex
shard:  data/raw/sha256/<aa>/<bb>/<full-hash>.<ext>

Guarantees:
  - idempotent: identical bytes -> same path, written at most once.
  - dedup: re-fetching unchanged content costs zero new disk.
  - hard byte cap: a global budget across all artifacts (text + images).
    A reserve()/commit model prevents concurrent writers from overshooting.

Storage-agnostic by design: the local FS layout maps 1:1 onto an S3/GCS key
(`raw/sha256/aa/bb/<hash>.<ext>`), so a future `gsutil rsync` mirror is a
no-op on the code.
"""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path

_EXT_BY_CT = {
    "text/html": "html",
    "image/webp": "webp",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "application/json": "json",
}


def ext_for(content_type: str, url: str = "") -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _EXT_BY_CT:
        return _EXT_BY_CT[ct]
    # fall back to URL suffix
    suf = url.rsplit(".", 1)[-1].lower()
    if suf in {"webp", "jpg", "jpeg", "png", "html", "json"}:
        return "jpg" if suf == "jpeg" else suf
    return "bin"


@dataclass
class PutResult:
    sha256: str
    blob_path: str
    byte_len: int
    deduped: bool          # True => bytes already existed, no new disk used
    capped: bool = False   # True => rejected because cap would be exceeded


class CapExceeded(Exception):
    pass


class RawZone:
    """Local content-addressed store with a shared, lock-guarded byte budget."""

    def __init__(self, raw_dir: Path, cap_bytes: int, bytes_used: int = 0):
        self.raw_dir = Path(raw_dir)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.cap_bytes = cap_bytes
        self._used = bytes_used        # physically stored unique bytes so far
        self._lock = asyncio.Lock()

    @property
    def bytes_used(self) -> int:
        return self._used

    @property
    def remaining(self) -> int:
        return max(0, self.cap_bytes - self._used)

    def is_full(self) -> bool:
        return self._used >= self.cap_bytes

    def _path_for(self, sha: str, ext: str) -> Path:
        return self.raw_dir / sha[:2] / sha[2:4] / f"{sha}.{ext}"

    async def put(self, data: bytes, content_type: str, url: str = "") -> PutResult:
        """Store bytes idempotently under the cap. Never raises on a full cap;
        returns capped=True so the caller can stop gracefully."""
        sha = hashlib.sha256(data).hexdigest()
        ext = ext_for(content_type, url)
        path = self._path_for(sha, ext)
        n = len(data)

        async with self._lock:
            if path.exists():
                # already in the zone: free, idempotent.
                return PutResult(sha, str(path), n, deduped=True)
            if self._used + n > self.cap_bytes:
                return PutResult(sha, str(path), n, deduped=False, capped=True)
            # reserve budget before releasing the lock for the actual write
            self._used += n
            reserved = True

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)        # atomic
            reserved = False
            return PutResult(sha, str(path), n, deduped=False)
        finally:
            if reserved:
                # write failed after reserving: give the budget back
                async with self._lock:
                    self._used -= n
