"""Location seismic hazard — sample PGA at a coordinate from the GEM grid.

GEM Global Seismic Hazard Map v2026.1 is a global 14.1M-point grid of peak
ground acceleration (PGA, g; 475-yr return, 10%/50yr, rock). We read only the
Turkey bounding box (~44.5k points) and assign each listing the PGA of its
nearest grid node via a spatial-index nearest join. Bands are calibrated to
Turkey's own distribution (national median ≈ 0.20 g — the country is highly
seismic, so "low" here is low *for Turkey*, still non-trivial globally).

Data: GEM Foundation, CC BY-NC-SA 4.0 — TEST/DEMO use only.
"""
from __future__ import annotations

from pathlib import Path

import geopandas as gpd

ROOT = Path(__file__).resolve().parents[3]   # .../remax-turkey (renewable/ is 3 deep)
GPKG = ROOT / "data" / "geo" / "gem_gshm_v2026.1.gpkg"
TR_BBOX = (25.0, 34.0, 45.0, 43.0)   # minx, miny, maxx, maxy (incl. KKTC)


def pga_band(pga: float | None) -> str | None:
    if pga is None:
        return None
    if pga >= 0.40:
        return "very_high"
    if pga >= 0.25:
        return "high"
    if pga >= 0.15:
        return "moderate"
    return "low"


def load_turkey_pga() -> gpd.GeoDataFrame:
    g = gpd.read_file(GPKG, bbox=TR_BBOX)
    if g.crs is None:
        g = g.set_crs(4326)
    return g[["pga", "geometry"]].to_crs(4326)


def assign_pga(lonlat_rows: list[tuple], grid: gpd.GeoDataFrame | None = None) -> dict:
    """rows of (code, lon, lat) -> {code: (pga, band)} by nearest grid node."""
    if grid is None:
        grid = load_turkey_pga()
    codes = [r[0] for r in lonlat_rows]
    pts = gpd.GeoDataFrame(
        {"code": codes},
        geometry=gpd.points_from_xy([r[1] for r in lonlat_rows],
                                    [r[2] for r in lonlat_rows]),
        crs=4326)
    joined = gpd.sjoin_nearest(pts, grid, how="left", distance_col="_d")
    # sjoin_nearest can duplicate on ties; keep the first per code
    joined = joined.drop_duplicates("code")
    out = {}
    for code, pga in zip(joined["code"], joined["pga"]):
        p = None if pga != pga else float(pga)   # NaN guard
        out[code] = (p, pga_band(p))
    return out
