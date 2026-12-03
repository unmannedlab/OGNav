"""Poland: GUGiK lidar measurement data (Dane pomiarowe LIDAR), national.

Discovery:  WFS 2.0 sheet indexes, one feature type per survey year
            (gugik:SkorowidzDanychPomiarowychLIDAR<YEAR>):
              PL-EVRF2007-NH heights, 2018+:
                https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarEVRF2007/WFS/Skorowidze
              PL-KRON86-NH heights, 2010-2019:
                https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarKRON86/WFS/Skorowidze
            Output is GML only. Fields used: url_do_pobrania (LAZ link),
            akt_data (acquisition date), format, plus the envelope.
Delivery:   per-sheet LAZ on opendata.geoportal.gov.pl (no key). Whole-tile
            download + crop. Native CRS PL-1992 (EPSG:2180).

Verified against the live service (Dec 2026). The year list is read from
GetCapabilities, so new years appear without a code change.
"""

from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

SERVICES = {
    "EVRF2007": "https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarEVRF2007/WFS/Skorowidze",
    "KRON86": "https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarKRON86/WFS/Skorowidze",
}
CRS = "EPSG:2180"
REGION = (14.0, 49.0, 24.2, 55.0)
NS = {"gugik": "http://www.gugik.gov.pl", "gml": "http://www.opengis.net/gml/3.2",
      "wfs": "http://www.opengis.net/wfs/2.0"}


def _date(s) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class PolandSource(LidarSource):
    name = "PL"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 90):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    def _layers(self, url: str) -> list[tuple[int, str]]:
        r = self.session.get(url, params={"SERVICE": "WFS", "REQUEST": "GetCapabilities"},
                             timeout=self.timeout)
        r.raise_for_status()
        names = set(re.findall(r"<(?:wfs:)?Name>(gugik:SkorowidzDanychPomiarowychLIDAR(\d{4}))<",
                               r.text))
        return sorted(((int(y), n) for n, y in names), reverse=True)

    def _features(self, url: str, layer: str, aoi: AOI) -> list[dict]:
        xmin, ymin, xmax, ymax = aoi.bounds_wgs84
        r = self.session.get(url, timeout=self.timeout, params={
            "SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature",
            "TYPENAMES": layer, "COUNT": 500,
            "BBOX": f"{ymin},{xmin},{ymax},{xmax},urn:ogc:def:crs:EPSG::4326"})
        r.raise_for_status()
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        feats = []
        for member in ET.fromstring(r.content).iter():
            if not member.tag.endswith("}" + layer.split(":")[1]):
                continue
            get = lambda tag: member.findtext(f"gugik:{tag}", namespaces=NS)
            url_laz = get("url_do_pobrania")
            if not url_laz or (get("format") or "LAZ").upper() not in ("LAZ", "LAS"):
                continue
            lo = member.findtext(".//gml:lowerCorner", namespaces=NS)
            hi = member.findtext(".//gml:upperCorner", namespaces=NS)
            fp = None
            if lo and hi:
                # EPSG:2180 in GML is northing, easting
                (n0, e0), (n1, e1) = (map(float, lo.split())), (map(float, hi.split()))
                fp = shp_transform(to_geo, box(e0, n0, e1, n1))
            feats.append({"url": url_laz, "footprint": fp,
                          "date": _date(member.findtext("gugik:akt_data/gml:timePosition",
                                                        namespaces=NS))})
        return feats

    def search(self, aoi: AOI) -> list[Collection]:
        aoi_poly = aoi.wgs84_polygon()
        jobs = [(system, url, year, layer) for system, url in SERVICES.items()
                for year, layer in self._layers(url)]

        def run(job):
            system, url, year, layer = job
            try:
                return job, self._features(url, layer, aoi)
            except Exception as e:                    # one year failing != fatal
                print(f"  [{self.name}] {layer} ({system}): {e}")
                return job, []

        cols = []
        with ThreadPoolExecutor(6) as pool:
            for (system, _, year, layer), feats in pool.map(run, jobs):
                feats = [f for f in feats if f["footprint"] is None
                         or f["footprint"].intersects(aoi_poly)]
                if not feats:
                    continue
                dates = [f["date"] for f in feats if f["date"]]
                cols.append(Collection(
                    source=self.name, id=f"{system}_{year}",
                    name=f"GUGiK LIDAR {year} ({system})",
                    acquisition_date=max(dates) if dates else dt.date(year, 12, 31),
                    crs=CRS, vertical_datum=system, extra={"features": feats}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        seen, assets = set(), []
        for f in collection.extra.get("features", []):
            if f["url"] not in seen:
                seen.add(f["url"])
                assets.append(Asset(url=f["url"], kind=KIND_LAZ_TILE,
                                    footprint=f["footprint"], crs=CRS))
        return assets
