# remax-turkey — raw zone (bronze) PoC

An **OpenClaw-style crawler agent** that downloads RE/MAX Türkiye property
listings (text + images) into a **content-addressed raw zone** — the full data
inventory that every later layer (matching, investor packs, CBI advisor,
comps) will be built on.

> **Scope (PoC):** prove the pipeline end-to-end with a **hard 100 GB cap**
> across text *and* images, stored locally. No normalization, no cloud
> required. Mirrors the proven `spain-tax/playwright_crawler_agent` shape.

## Why a "raw zone"
Medallion architecture: **raw/bronze** captures source bytes verbatim and
immutably; **silver** normalizes into a canonical `Listing` schema; **gold**
serves the product. This repo is the raw layer only. Capturing bytes verbatim
means re-crawls become *version history for free* (a price change = a new
content hash for the same URL), and no downstream schema decision can ever lose
data we already have.

## Grounded facts (measured against the live site, not assumed)
| Concern | Reality |
|---|---|
| robots.txt | `User-agent: *  Content-Signal: search=yes,ai-train=no  Allow: /` — crawling permitted for search/RAG; named AI-training bots (ClaudeBot, Bytespider…) are `Disallow: /`. We use an honest, non-impersonating UA. |
| Discovery | `/tr/emlak?...&page=N` → SSR HTML, ~36 `P########` codes/page; paginate until dry. Sitemap has only offices/agents, no listings. |
| Listing | `/tr/portfoy/{code}` → one plain `httpx` GET, SSR Next.js `__next_f` payload with description + image URLs. No browser needed to capture. |
| Images | `https://i.remax.com.tr/photos/{a}/{folderId}/{SIZE}/{hash}.webp` — pre-compressed WebP; `M` = web-res. |

## Layout
```
src/remax_turkey/
  config.py          CrawlerConfig — cap, politeness, workers, paths
  raw_zone.py        content-addressed store + hard byte-cap accounting
  catalog.py         SQLite inventory (captures / listings / images / runs)
  fetcher.py         polite async httpx (honest UA, rate-limit, retry)
  crawler.py         async orchestrator: discover → detail → image
  drivers/remax.py   URL building + code/image extraction
  scripts/run_crawl.py      CLI launcher (resumable)
  scripts/sizing_report.py  inventory + full-Türkiye storage projection
data/
  raw/sha256/aa/bb/<hash>.<ext>   the raw zone (storage-agnostic layout)
  catalog.sqlite                  the queryable inventory
  crawler-runs/                   per-run records
```

## Usage
```bash
source .venv/bin/activate
export PYTHONPATH=src

# smoke
python -m remax_turkey.scripts.run_crawl --cap-gb 0.5 --max-listings 8 --max-pages 1

# full PoC (100 GB cap, resumable — re-run to continue)
python -m remax_turkey.scripts.run_crawl

# inventory + projection
python -m remax_turkey.scripts.sizing_report
```

## Design properties (the 8 hard rules)
1. **Idempotent** — sha256 content-addressing; catalog upsert; re-runs skip what exists.
2. **Scalable** — async pools + bounded queues; resume from catalog; cap-bounded.
3. **Modular** — driver / zone / catalog / fetcher are independent seams.
4. **LangGraph-first** — the *crawl* uses the async-driver pattern (spain-tax
   precedent, throughput); the **raw→silver normalization is a LangGraph** (next phase).
5. **No bandaids** — honest UA, real robots/content-signal compliance, real dedup; SQLite is a deliberate PoC choice, not a hack.
6. **Isolation/security** — self-identifying UA with contact; no creds; data confined to the project dir.
7. **Operationalised** — CLI flags, live progress, run records, resumable, sizing report.
8. **Microservice** — standalone package, no external service deps (SQLite); swap to Mongo + S3/GCS mirror in the platform phase with no logic change.

## Storage path to cloud
The `raw/sha256/aa/bb/<hash>.<ext>` layout maps 1:1 to an S3/GCS key. GCS bucket
creation is currently blocked (billing delinquent across all accounts); when
restored, mirroring is `gsutil -m rsync -r data/raw gs://remax-turkey-raw-eu/raw`
— zero code change. Cloudflare R2 (S3-compatible, zero-egress) is the
recommended target if a free/cheap tier is preferred.
