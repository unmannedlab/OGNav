"""OpenTopography lidar source (worldwide, strongest in New Zealand).

Discovery:  https://portal.opentopography.org/API/otCatalog (no API key)
            productFormat=PointCloud, include_federated=false, so USGS 3DEP
            projects (already covered by the USGS sources) are left out.
Delivery:   OpenTopography's public bulk bucket,
            https://opentopography.s3.sdsc.edu/pc-bulk/<shortname>/
            Each dataset ships <shortname>_TileIndex.zip, a shapefile with tile
            bounds and a URL per tile. Whole-tile download + crop.

Notes
-----
* Verified against the live service (Dec 2026). Catalog fields used:
  Dataset.identifier.value ("OTLAS.<MMYYYY>.<EPSG>.<n>"), alternateName (the
  bucket folder), temporalCoverage ("YYYY-MM-DD" or "start / end"),
  spatialCoverage.geo.geojson, citation.
* Only OTLAS datasets are used. OTDS (community dataspace) datasets have no
  public tile bucket and are mostly drone, photogrammetry or satellite-derived
  point clouds.
* The EPSG code in the dataset id is passed as each tile's CRS fallback, used
  only when a tile header carries no CRS.
* A few datasets have no tile index; they are skipped.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
from typing import Optional

import requests
from shapely.geometry import shape
from shapely.ops import unary_union

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

CATALOG = "https://portal.opentopography.org/API/otCatalog"
BULK = "https://opentopography.s3.sdsc.edu/pc-bulk"
DATASET_PREFIX = "OTLAS"


def _parse_date(s: Optional[str]) -> Optional[dt.date]:
    """Last date of a temporalCoverage string ('2019-03-20 / 2020-03-14')."""
    if not s:
        return None
    try:
        return dt.datetime.strptime(s.split("/")[-1].strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _epsg_from_id(ident: str) -> Optional[str]:
    """'OTLAS.092020.2193.1' -> 'EPSG:2193'."""
    parts = ident.split(".")
    if len(parts) >= 3 and parts[2].isdigit():
        return f"EPSG:{parts[2]}"
    return None


def _footprint(ds: dict):
    try:
        feats = ds["spatialCoverage"]["geo"]["geojson"]["features"]
        geoms = [shape(f["geometry"]) for f in feats if f.get("geometry")]
    except (KeyError, TypeError, ValueError):
        return None
    geoms = [g if g.is_valid else g.buffer(0) for g in geoms]
    return unary_union(geoms) if geoms else None


class OpenTopographySource(LidarSource):
    name = "OT"

    def __init__(self, session: requests.Session | None = None, timeout: int = 120,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir

    # -- internal ---------------------------------------------------------- #
    def _datasets(self, aoi: AOI) -> list[dict]:
        xmin, ymin, xmax, ymax = aoi.bounds_wgs84
        params = {"productFormat": "PointCloud", "minx": xmin, "miny": ymin,
                  "maxx": xmax, "maxy": ymax, "detail": "true",
                  "outputFormat": "json", "include_federated": "false"}
        r = self.session.get(CATALOG, params=params, timeout=self.timeout)
        r.raise_for_status()
        return [d["Dataset"] for d in r.json().get("Datasets", []) if "Dataset" in d]

    def _tile_index(self, short: str) -> Optional[str]:
        """Local path of the dataset's tile index zip, or None if it has none."""
        cache = self.cache_dir or os.path.join(tempfile.gettempdir(), "ognav_ot")
        os.makedirs(cache, exist_ok=True)
        dest = os.path.join(cache, f"ot_{short}_TileIndex.zip")
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            return dest
        r = self.session.get(f"{BULK}/{short}/{short}_TileIndex.zip",
                             timeout=self.timeout)
        if r.status_code in (403, 404):
            return None
        r.raise_for_status()
        with open(dest + ".part", "wb") as f:
            f.write(r.content)
        os.replace(dest + ".part", dest)
        return dest

    # -- interface --------------------------------------------------------- #
    def search(self, aoi: AOI) -> list[Collection]:
        aoi_poly = aoi.wgs84_polygon()
        cols = []
        for ds in self._datasets(aoi):
            ident = (ds.get("identifier") or {}).get("value", "")
            short = ds.get("alternateName")
            if not ident.startswith(DATASET_PREFIX) or not short:
                continue
            fp = _footprint(ds)
            if fp is not None and not fp.intersects(aoi_poly):
                continue
            cols.append(Collection(
                source=self.name, id=ident, name=short,
                acquisition_date=_parse_date(ds.get("temporalCoverage")),
                crs=_epsg_from_id(ident), footprint=fp,
                extra={"title": ds.get("name"), "citation": ds.get("citation"),
                       "doi": ds.get("url")}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        import geopandas as gpd

        short = collection.name
        path = self._tile_index(short)
        if path is None:
            print(f"  [{self.name}] {short}: no tile index; skipped")
            return []
        gdf = gpd.read_file(f"/vsizip/{os.path.abspath(path)}")
        if gdf.crs is None:
            if not collection.crs:
                return []
            gdf = gdf.set_crs(collection.crs)
        gdf = gdf.to_crs(4326)
        gdf = gdf[gdf.intersects(aoi.wgs84_polygon())]

        cols = {c.lower(): c for c in gdf.columns}
        url_col, name_col = cols.get("url"), cols.get("filename")
        assets = []
        for _, row in gdf.iterrows():
            url = row[url_col] if url_col else None
            if not url and name_col:
                url = f"{BULK}/{short}/{row[name_col]}"
            if not url:
                continue
            assets.append(Asset(url=str(url), kind=KIND_LAZ_TILE,
                                footprint=row.geometry, crs=collection.crs))
        return assets
