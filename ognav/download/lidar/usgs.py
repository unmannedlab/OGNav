"""USGS 3DEP lidar source (national coverage) via the TNM Access API.

Discovery:  https://tnmaccess.nationalmap.gov/api/v1/products
            dataset "Lidar Point Cloud (LPC)", formats LAS/LAZ.
Delivery:   per-tile LAZ URLs (rockyweb). Whole-tile download + crop.

Notes
-----
* Verified against TNM docs (Jul 2026). Field names used: items[].downloadURL,
  publicationDate, sizeInBytes, boundingBox{minX,minY,maxX,maxY}, and the
  project name embedded in the URL path (.../Projects/<PROJECT>/...).
* Clip-on-read via the public EPT bucket (usgs-lidar-public) is possible but
  requires resolving the EPT project name, which does not map 1:1 to the TNM
  project string. Left as an opt-in TODO; whole-tile crop is the robust default.
"""

from __future__ import annotations

import datetime as dt
from urllib.parse import urlparse

import requests
from shapely.geometry import box
from shapely.ops import unary_union

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

TNM_ENDPOINT = "https://tnmaccess.nationalmap.gov/api/v1/products"
LPC_DATASET = "Lidar Point Cloud (LPC)"
PAGE_SIZE = 1000


def _project_name(url: str) -> str:
    parts = urlparse(url).path.split("/")
    if "Projects" in parts:
        i = parts.index("Projects")
        if i + 1 < len(parts):
            return parts[i + 1]
    return "unknown_project"


def _parse_date(s: str | None):
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(s[:19], fmt).date()
        except ValueError:
            continue
    return None


def _item_bbox(item: dict):
    bb = item.get("boundingBox") or {}
    try:
        return box(bb["minX"], bb["minY"], bb["maxX"], bb["maxY"])
    except (KeyError, TypeError):
        return None


class USGSSource(LidarSource):
    name = "USGS"

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    # -- internal ---------------------------------------------------------- #
    def _query(self, aoi: AOI) -> list[dict]:
        items, offset = [], 0
        while True:
            params = {
                "bbox": aoi.bbox_wgs84_str(),
                "datasets": LPC_DATASET,
                "prodFormats": "LAS,LAZ",
                "outputFormat": "JSON",
                "max": PAGE_SIZE,
                "offset": offset,
            }
            r = self.session.get(TNM_ENDPOINT, params=params, timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            batch = data.get("items", [])
            items.extend(batch)
            if not batch or len(items) >= data.get("total", len(items)):
                break
            offset += PAGE_SIZE
        # keep only point-cloud files
        return [it for it in items
                if (it.get("downloadURL") or "").lower().endswith((".laz", ".las"))]

    # -- interface --------------------------------------------------------- #
    def search(self, aoi: AOI) -> list[Collection]:
        items = self._query(aoi)
        by_proj: dict[str, list[dict]] = {}
        for it in items:
            by_proj.setdefault(_project_name(it["downloadURL"]), []).append(it)

        collections = []
        for proj, its in by_proj.items():
            dates = [d for d in (_parse_date(x.get("publicationDate")) for x in its) if d]
            boxes = [b for b in (_item_bbox(x) for x in its) if b is not None]
            footprint = unary_union(boxes) if boxes else None
            collections.append(Collection(
                source=self.name,
                id=proj,
                name=proj,
                acquisition_date=max(dates) if dates else None,
                footprint=footprint,
                extra={"items": its},   # cache tile items for assets_for
            ))
        collections.sort(key=lambda c: c.date_key, reverse=True)
        return collections

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        aoi_poly = aoi.wgs84_polygon()
        assets = []
        for it in collection.extra.get("items", []):
            bb = _item_bbox(it)
            if bb is not None and not bb.intersects(aoi_poly):
                continue  # tile does not touch AOI
            assets.append(Asset(
                url=it["downloadURL"],
                kind=KIND_LAZ_TILE,
                footprint=bb,
                size_bytes=int(it.get("sizeInBytes") or 0) or None,
            ))
        return assets
