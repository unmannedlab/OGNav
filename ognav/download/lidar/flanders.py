"""Belgium, Flanders: Digitaal Hoogtemodel Vlaanderen (DHMV) raw lidar,
from the EODaS Open LiDAR portal (Digitaal Vlaanderen).

Discovery:  WFS https://remotesensing.vlaanderen.be/services/openlidar/wfs,
            layers openlidar:LiDAR_DHMV_II_LAZtiles (2013-2015) and
            openlidar:LiDAR_DHMV_I_LAZtiles (2001-2004): one feature per
            500 m tile per flight strip, with `tile_location` and `tile_date`.
Delivery:   https://remotesensing.vlaanderen.be/download/openlidar/<tile_location>
            (LAZ, no key). Whole-tile download + crop; overlapping strips
            are merged, which is the full point cloud.

Verified against the live service (Dec 2026). Native CRS Belgian Lambert 72
(EPSG:31370), heights TAW.
"""

from __future__ import annotations

import datetime as dt
from typing import Optional

import requests
from shapely.geometry import shape
from shapely.ops import transform as shp_transform
from pyproj import Transformer

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

WFS = "https://remotesensing.vlaanderen.be/services/openlidar/wfs"
DOWNLOAD = "https://remotesensing.vlaanderen.be/download/openlidar/"
LAYERS = [("DHMV II", "openlidar:LiDAR_DHMV_II_LAZtiles"),
          ("DHMV I", "openlidar:LiDAR_DHMV_I_LAZtiles")]
CRS = "EPSG:31370"
REGION = (2.5, 50.6, 5.95, 51.55)


def _date(s) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class FlandersSource(LidarSource):
    name = "VL"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    def _features(self, layer: str, aoi: AOI) -> list[dict]:
        xmin, ymin, xmax, ymax = aoi.bounds_wgs84
        feats, start = [], 0
        while True:
            r = self.session.get(WFS, timeout=self.timeout, params={
                "service": "WFS", "version": "2.0.0", "request": "GetFeature",
                "typeNames": layer, "outputFormat": "application/json",
                "count": 1000, "startIndex": start, "sortBy": "tile_id",  # paging needs an order
                "bbox": f"{ymin},{xmin},{ymax},{xmax},urn:ogc:def:crs:EPSG::4326"})
            r.raise_for_status()
            batch = r.json().get("features", [])
            feats += batch
            if len(batch) < 1000:
                return feats
            start += 1000

    def search(self, aoi: AOI) -> list[Collection]:
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        aoi_poly = aoi.wgs84_polygon()
        cols = []
        for label, layer in LAYERS:
            tiles = []
            for f in self._features(layer, aoi):
                p = f.get("properties", {})
                if not p.get("tile_location"):
                    continue
                fp = shp_transform(to_geo, shape(f["geometry"])) if f.get("geometry") else None
                if fp is not None and not fp.intersects(aoi_poly):
                    continue
                tiles.append((DOWNLOAD + p["tile_location"], fp, _date(p.get("tile_date"))))
            if not tiles:
                continue
            dates = [d for _, _, d in tiles if d]
            cols.append(Collection(
                source=self.name, id=label.replace(" ", "_"), name=label,
                acquisition_date=max(dates) if dates else None, crs=CRS,
                vertical_datum="TAW", extra={"tiles": tiles}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=u, kind=KIND_LAZ_TILE, footprint=fp, crs=CRS)
                for u, fp, _ in collection.extra.get("tiles", [])]
