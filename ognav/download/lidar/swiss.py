"""Switzerland: swisstopo swissSURFACE3D (national lidar point cloud).

Discovery:  STAC https://data.geo.admin.ch/api/stac/v0.9, collection
            ch.swisstopo.swisssurface3d (one item per 1 km tile and edition).
Delivery:   zipped LAS/LAZ per tile (no key). Whole-tile download + crop.

Verified against the live service (Dec 2026). Native CRS is LV95
(EPSG:2056), heights LN02. Items carry the edition year as `datetime`.
"""

from __future__ import annotations

import datetime as dt
from typing import Optional

import requests
from shapely.geometry import shape
from shapely.ops import unary_union

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

STAC_ITEMS = ("https://data.geo.admin.ch/api/stac/v0.9/collections/"
              "ch.swisstopo.swisssurface3d/items")
CRS = "EPSG:2056"
REGION = (5.9, 45.8, 10.5, 47.9)


def _parse_date(s) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class SwissSource(LidarSource):
    name = "CH"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    def _items(self, aoi: AOI) -> list[dict]:
        url = STAC_ITEMS
        params = {"bbox": aoi.bbox_wgs84_str(), "limit": 100}
        items = []
        while url:
            r = self.session.get(url, params=params, timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            items += data.get("features", [])
            url = next((l["href"] for l in data.get("links", [])
                        if l.get("rel") == "next"), None)
            params = None                     # the next link carries them
        return items

    def search(self, aoi: AOI) -> list[Collection]:
        by_year: dict[str, list[dict]] = {}
        for it in self._items(aoi):
            year = str(it["properties"].get("datetime") or "")[:4] or "unknown"
            by_year.setdefault(year, []).append(it)
        cols = []
        for year, its in by_year.items():
            dates = [d for d in (_parse_date(i["properties"].get("datetime"))
                                 for i in its) if d]
            cols.append(Collection(
                source=self.name, id=f"swisssurface3d_{year}",
                name=f"swissSURFACE3D {year}",
                acquisition_date=max(dates) if dates else None, crs=CRS,
                vertical_datum="LN02",
                footprint=unary_union([shape(i["geometry"]) for i in its
                                       if i.get("geometry")]),
                extra={"items": its}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        aoi_poly = aoi.wgs84_polygon()
        assets = []
        for it in collection.extra.get("items", []):
            fp = shape(it["geometry"]) if it.get("geometry") else None
            if fp is not None and not fp.intersects(aoi_poly):
                continue
            for a in it.get("assets", {}).values():
                href = a.get("href", "")
                if href.lower().endswith((".las.zip", ".laz.zip", ".laz", ".las")):
                    assets.append(Asset(url=href, kind=KIND_LAZ_TILE,
                                        footprint=fp, crs=CRS))
        return assets
