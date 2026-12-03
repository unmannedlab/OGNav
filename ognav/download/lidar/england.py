"""England: Environment Agency lidar (Defra Data Services Platform).

Discovery:  POST a GeoJSON polygon to
            https://environment.data.gov.uk/tiles/collections/survey/search
            (the API behind https://environment.data.gov.uk/survey). It lists
            every product, year and 5 km OS grid tile touching the polygon.
Delivery:   point cloud products (national_lidar_programme_point_cloud) come
            as a zip with one LAZ per 5 km tile from the result's `uri`
            (no key). The server builds the zip on request, so the first
            bytes can take a minute or two. Whole-tile download + crop.

Verified against the live service (Dec 2026). Native CRS is British National
Grid (EPSG:27700), heights ODN. Licence: Open Government Licence v3.0.
"""

from __future__ import annotations

import datetime as dt
import json

import requests

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

SEARCH = "https://environment.data.gov.uk/tiles/collections/survey/search"
CRS = "EPSG:27700"
REGION = (-6.5, 49.8, 2.0, 55.9)


class EnglandSource(LidarSource):
    name = "EA"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 120):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    def search(self, aoi: AOI) -> list[Collection]:
        x0, y0, x1, y1 = aoi.bounds_wgs84
        poly = {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1],
                                                    [x0, y1], [x0, y0]]]}
        r = self.session.post(SEARCH, data=json.dumps(poly), timeout=self.timeout,
                              headers={"Content-Type": "application/geo+json"})
        r.raise_for_status()
        groups: dict[tuple[str, str], list[dict]] = {}
        for res in r.json().get("results", []):
            prod = res.get("product", {})
            if "point_cloud" not in prod.get("id", ""):
                continue
            groups.setdefault((prod["id"], res["year"]["id"]), []).append(res)
        cols = []
        for (prod, year), results in groups.items():
            try:
                date = dt.date(int(year), 12, 31)   # only the year is given
            except ValueError:
                date = None
            cols.append(Collection(
                source=self.name, id=f"{prod}_{year}",
                name=f"{results[0]['product'].get('label', prod)} {year}",
                acquisition_date=date, crs=CRS, vertical_datum="ODN",
                extra={"results": results}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        seen, assets = set(), []
        for res in collection.extra.get("results", []):
            if res["uri"] in seen:          # one tile may be listed per resolution
                continue
            seen.add(res["uri"])
            assets.append(Asset(url=res["uri"], kind=KIND_LAZ_TILE, crs=CRS))
        return assets
