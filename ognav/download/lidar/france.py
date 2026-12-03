"""France: IGN LiDAR HD (national programme, metropolitan France).

Discovery:  public WFS https://data.geopf.fr/wfs/ows, layer
            IGNF_LIDAR-HD_METADONNEE:metadata (one feature per 1 km tile).
Delivery:   each feature's `url_npl` is a COPC LAZ on data.geopf.fr, read
            over HTTP for the AOI only (no key).

Verified against the live service (Dec 2026). Properties used: url_npl,
date_fin_acquisition ('2021-08-12Z'), code_mission. Native CRS is
Lambert-93 (EPSG:2154), heights IGN69.
"""

from __future__ import annotations

import datetime as dt
from typing import Optional

import requests
from shapely.geometry import shape
from shapely.ops import unary_union

from .aoi import AOI
from .base import Asset, Collection, KIND_COPC, LidarSource

WFS = "https://data.geopf.fr/wfs/ows"
LAYER = "IGNF_LIDAR-HD_METADONNEE:metadata"
CRS = "EPSG:2154"
REGION = (-5.5, 41.2, 9.8, 51.2)      # lon/lat envelope of metropolitan France


def _parse_date(s) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class FranceSource(LidarSource):
    name = "FR"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    def _features(self, aoi: AOI) -> list[dict]:
        xmin, ymin, xmax, ymax = aoi.bounds_wgs84
        feats, start = [], 0
        while True:
            params = {"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature",
                      "typeName": LAYER, "outputFormat": "application/json",
                      "count": 1000, "startIndex": start,
                      # WFS 2.0 with the EPSG URN takes lat,lon order
                      "bbox": f"{ymin},{xmin},{ymax},{xmax},urn:ogc:def:crs:EPSG::4326"}
            r = self.session.get(WFS, params=params, timeout=self.timeout)
            r.raise_for_status()
            batch = r.json().get("features", [])
            feats += batch
            if len(batch) < 1000:
                return feats
            start += 1000

    def search(self, aoi: AOI) -> list[Collection]:
        aoi_poly = aoi.wgs84_polygon()
        feats = [f for f in self._features(aoi)
                 if f.get("geometry") and f["properties"].get("url_npl")
                 and shape(f["geometry"]).intersects(aoi_poly)]
        if not feats:
            return []
        # one national coverage: a single collection of the AOI's tiles
        dates = [d for d in (_parse_date(f["properties"].get("date_fin_acquisition"))
                             for f in feats) if d]
        missions = sorted({f["properties"].get("code_mission") or "?" for f in feats})
        return [Collection(
            source=self.name, id="LiDAR HD", name="LiDAR HD " + ",".join(missions),
            acquisition_date=max(dates) if dates else None, crs=CRS,
            vertical_datum="IGN69",
            footprint=unary_union([shape(f["geometry"]) for f in feats]),
            extra={"features": feats})]

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=f["properties"]["url_npl"], kind=KIND_COPC,
                      footprint=shape(f["geometry"]), crs=CRS)
                for f in collection.extra.get("features", [])]
