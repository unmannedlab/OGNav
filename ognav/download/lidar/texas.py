"""Texas (TxGIO / TNRIS) lidar source via the legacy DataHub REST API.

Schema CONFIRMED against api.tnris.org (Jul 2026) -- see notes inline. Key
findings that shaped this client:

* The legacy API is CURRENT: it holds 2025 StratMap collections.
* `?category=Lidar` is an exact-match trap. Modern collections are categorized
  'Elevation,Lidar' (comma-joined), so the server filter drops them. We fetch
  all collections and match `'lidar' in category` client-side instead.
* Collections have NO `coverage_extent` (null) and resources carry no geometry.
  Spatial selection therefore comes from the collection's `tile_index_url`
  (zipped shapefile of tile footprints); it doubles as the coverage test.
* Resources: filter `resource_type_abbreviation == 'LPC'`. Download URL is
  built as  https://data.geographic.texas.gov/{collection_id}/resources/{resource}
  LPC assets are .zip (zipped LAZ).
* Native CRS is NAD83(2011)/UTM 14N/15N (EPSG 6343/6344), meters.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
from typing import Iterable, Optional

import requests
from shapely.geometry.base import BaseGeometry

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource, make_session

API_BASE = "https://api.tnris.org/api/v1"
CDN_HOST = "https://data.geographic.texas.gov"   # {collection_id}/resources/{file}

LIDAR_CATEGORY_TOKEN = "lidar"       # substring match against `category`
LPC_ABBR = "LPC"                     # resource_type_abbreviation for point clouds
# Tile-index column holding the tile id, in preference order.
TILEID_COLUMNS = ("tileid", "TILEID", "tile", "TILE", "demname", "name")


def _parse_date(v) -> Optional[dt.date]:
    if not v:
        return None
    try:
        return dt.datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class TexasSource(LidarSource):
    name = "TX"

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 aoi_counties: Optional[Iterable[str]] = None):
        # data.geographic.texas.gov 403s non-browser UAs; make_session sets them.
        self.session = session or make_session()
        self.timeout = timeout
        # Optional cheap pre-filter: only consider collections whose `counties`
        # intersect this set (resolved upstream from a counties layer). Avoids
        # downloading tile indexes for far-away collections.
        self.aoi_counties = {c.strip().lower() for c in (aoi_counties or [])}
        self._collections_cache: Optional[list[dict]] = None

    # -- paginated GET ----------------------------------------------------- #
    def _get_all(self, path: str, params: dict | None = None,
                 page_limit: int = 1000, max_pages: int = 50) -> list[dict]:
        url = f"{API_BASE}/{path.lstrip('/')}"
        params = dict(params or {})
        params.setdefault("limit", page_limit)
        out: list[dict] = []
        pages = 0
        while url and pages < max_pages:
            r = self.session.get(url, params=params, timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                out.extend(data)
                break
            out.extend(data.get("results", []))
            url = data.get("next")
            params = None            # `next` carries the querystring
            pages += 1
        return out

    def _all_collections(self) -> list[dict]:
        if self._collections_cache is None:
            # NB: deliberately NO category filter (exact-match trap).
            self._collections_cache = self._get_all("collections")
        return self._collections_cache

    # -- interface --------------------------------------------------------- #
    def search(self, aoi: AOI) -> list[Collection]:
        cols: list[Collection] = []
        for c in self._all_collections():
            category = str(c.get("category", "")).lower()
            rtypes = str(c.get("resource_types", "")).upper()
            if LIDAR_CATEGORY_TOKEN not in category and LPC_ABBR not in rtypes:
                continue
            if LPC_ABBR not in rtypes:
                continue  # has lidar branding but no point-cloud resources

            # Optional county pre-filter.
            if self.aoi_counties:
                counties = {x.strip().lower()
                            for x in str(c.get("counties", "")).split(",")}
                if counties and not (counties & self.aoi_counties):
                    continue

            cols.append(Collection(
                source=self.name,
                id=str(c.get("collection_id")),
                name=str(c.get("name", "")),
                acquisition_date=_parse_date(c.get("acquisition_date")),
                crs=str(c.get("spatial_reference") or "") or None,
                extra={
                    "tile_index_url": c.get("tile_index_url"),
                    "counties": c.get("counties"),
                    "resource_types": c.get("resource_types"),
                },
            ))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        """Return AOI-intersecting LPC assets. Empty => collection misses AOI.

        Coverage is decided by the tile index: if no tile intersects the AOI,
        we return [] and the orchestrator moves on to the next collection.
        """
        tile_ids = self._aoi_tile_ids(collection, aoi)
        if not tile_ids:          # None (no index) or empty (no intersection)
            return []

        resources = self._get_all("resources", {"collection_id": collection.id})
        assets: list[Asset] = []
        seen: set[str] = set()
        for r in resources:
            if str(r.get("resource_type_abbreviation", "")).upper() != LPC_ABBR:
                continue
            fname = str(r.get("resource", ""))
            if not fname or fname in seen:
                continue
            # Match the tile id as a delimited token (`..._<id>_lpc.zip`) so a
            # 7-digit id can't spuriously match inside a longer number.
            if not any(f"_{tid}_" in fname for tid in tile_ids):
                continue
            seen.add(fname)
            url = fname if fname.startswith("http") else \
                f"{CDN_HOST}/{collection.id}/resources/{fname}"
            assets.append(Asset(url=url, kind=KIND_LAZ_TILE,
                                size_bytes=int(r.get("filesize") or 0) or None))
        return assets

    # -- tile index -> AOI tile ids ---------------------------------------- #
    def _aoi_tile_ids(self, collection: Collection, aoi: AOI) -> Optional[set[str]]:
        """Download the collection's tile-index shapefile and return the LPC
        delivery-tile ids whose polygons intersect the AOI. None if no index.

        StratMap tile indexes are a 4x4 sub-tiling of the LPC delivery grid:
        index `tileid` = 7-digit LPC id + a `[a-d][1-4]` sub-tile suffix
        (e.g. '3096213c2' -> LPC tile '3096213'). We therefore key on the
        `tileid` column and also emit the leading-digit parent id, which is what
        appears in the LPC filenames. A fuzzy token fallback covers collections
        whose index lacks a recognizable id column.
        """
        import re

        idx_url = collection.extra.get("tile_index_url")
        if not idx_url:
            return None
        try:
            import geopandas as gpd
        except ImportError:
            raise RuntimeError("geopandas is required for Texas tile selection "
                               "(`pip install geopandas`).")

        with tempfile.TemporaryDirectory() as td:
            zpath = os.path.join(td, "tile_index.zip")
            with self.session.get(idx_url, stream=True, timeout=self.timeout) as resp:
                resp.raise_for_status()
                with open(zpath, "wb") as f:
                    for chunk in resp.iter_content(1 << 20):
                        f.write(chunk)
            gdf = gpd.read_file(f"/vsizip/{zpath}")   # GDAL /vsizip/ reads the .shp
            if gdf.crs is not None and gdf.crs.to_epsg() != 4326:
                gdf = gdf.to_crs(4326)                # index ships in EPSG:3857
            hit = gdf[gdf.intersects(aoi.wgs84_polygon())]

            ids: set[str] = set()
            id_col = next((c for c in TILEID_COLUMNS if c in gdf.columns), None)
            if id_col is not None:
                for v in hit[id_col]:
                    s = str(v).strip()
                    if not s or s.lower() == "none":
                        continue
                    ids.add(s)                        # full sub-tile id
                    m = re.match(r"\d+", s)
                    if m:
                        ids.add(m.group())            # leading digits = LPC id
            else:
                # Fallback: harvest specific-looking attribute tokens.
                for _, row in hit.iterrows():
                    for c in gdf.columns:
                        if c == "geometry":
                            continue
                        val = str(row[c]).strip()
                        if len(val) >= 4 and val.replace("_", "").isalnum():
                            ids.add(val)
            return ids
