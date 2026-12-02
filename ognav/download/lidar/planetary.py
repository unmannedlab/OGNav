"""USGS 3DEP lidar as COPC from Microsoft Planetary Computer, read over HTTP
for the AOI only. Data up to 2022.
"""

from __future__ import annotations

import datetime as dt

import requests
from shapely.geometry import shape

from .aoi import AOI
from .base import Asset, Collection, KIND_COPC, LidarSource

STAC_SEARCH = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
SAS_TOKEN = "https://planetarycomputer.microsoft.com/api/sas/v1/token/3dep-lidar-copc"
COLLECTION = "3dep-lidar-copc"


def _parse_date(s):
    if not s:
        return None
    try:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class PlanetaryComputerSource(LidarSource):
    name = "PC"

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.timeout = timeout
        self._token = None

    def _items(self, aoi: AOI) -> list[dict]:
        body = {"collections": [COLLECTION], "bbox": list(aoi.bounds_wgs84),
                "limit": 1000}
        r = self.session.post(STAC_SEARCH, json=body, timeout=self.timeout)
        r.raise_for_status()
        data = r.json()
        items = list(data.get("features", []))
        while True:
            nxt = next((l for l in data.get("links", []) if l.get("rel") == "next"), None)
            if nxt is None:
                break
            if nxt.get("method", "GET").upper() == "POST":
                r = self.session.post(nxt["href"], json=nxt.get("body", body),
                                      timeout=self.timeout)
            else:
                r = self.session.get(nxt["href"], timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            items.extend(data.get("features", []))
        return items

    def _sign(self, href: str) -> str:
        if self._token is None:
            r = self.session.get(SAS_TOKEN, timeout=self.timeout)
            r.raise_for_status()
            self._token = r.json()["token"]
        return f"{href}?{self._token}"

    def search(self, aoi: AOI) -> list[Collection]:
        by_proj: dict[str, list[dict]] = {}
        for it in self._items(aoi):
            proj = it["properties"].get("3dep:usgs_id") or it["id"]
            by_proj.setdefault(proj, []).append(it)
        cols = []
        for proj, its in by_proj.items():
            dates = [d for d in (_parse_date(i["properties"].get("end_datetime")
                                             or i["properties"].get("datetime"))
                                 for i in its) if d]
            cols.append(Collection(source=self.name, id=proj, name=proj,
                                   acquisition_date=max(dates) if dates else None,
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
            assets.append(Asset(url=self._sign(it["assets"]["data"]["href"]),
                                kind=KIND_COPC, footprint=fp))
        return assets
