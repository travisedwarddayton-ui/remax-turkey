"""Report the raw-zone inventory + extrapolate full-Türkiye storage need.

    python -m remax_turkey.scripts.sizing_report

Turns the PoC sample into grounded projections: given the per-listing text and
image footprint actually observed, how much storage would the full inventory
take at N listings.
"""
from __future__ import annotations

from ..catalog import Catalog
from ..config import GIB, CrawlerConfig


def main() -> int:
    cfg = CrawlerConfig()
    cat = Catalog(cfg.catalog_db)
    s = cat.summary()
    n = s["listings"] or 0
    print("=== raw-zone inventory ===")
    print(f"  listings captured : {n}")
    print(f"  html  : {s['html_artifacts']:>7d} artifacts  {s['html_bytes']/GIB:8.3f} GiB")
    print(f"  image : {s['image_artifacts']:>7d} artifacts  {s['image_bytes']/GIB:8.3f} GiB")
    print(f"  total : {s['bytes_used']/GIB:8.3f} GiB  (cap {cfg.cap_bytes/GIB:.0f} GiB)")
    if n:
        per = s["bytes_used"] / n
        per_html = s["html_bytes"] / n
        per_img = s["image_bytes"] / n
        imgs_per = s["image_links"] / n
        print("\n=== per-listing (observed) ===")
        print(f"  text/html : {per_html/1024:8.1f} KiB")
        print(f"  images    : {per_img/1024/1024:8.2f} MiB  (~{imgs_per:.1f} imgs/listing)")
        print(f"  total     : {per/1024/1024:8.2f} MiB")
        print("\n=== full-Türkiye projection (this footprint) ===")
        for total in (100_000, 200_000, 300_000):
            print(f"  {total:>7,} listings -> {per*total/1024**4:6.2f} TiB "
                  f"(text {per_html*total/GIB:6.1f} GiB, img {per_img*total/1024**4:5.2f} TiB)")
    cat.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
