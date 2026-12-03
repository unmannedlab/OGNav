"""Germany, Bavaria: LDBV Laserdaten (OpenData Bayern, CC BY 4.0).

Discovery:  none needed: 1 km tiles in ETRS89 / UTM 32N (EPSG:25832) are
            served as https://geodaten.bayern.de/odd_data/laser/<E km>_<N km>.laz
            (the per-municipality Metalink lists on geodaten.bayern.de point
            at the same files). Each AOI tile's first bytes are read: a LAS
            header confirms the tile and gives its acquisition date; missing
            tiles answer 404.
Delivery:   LAZ per tile (no key), typically 50-150 MB. Whole-tile download
            + crop.

Verified against the live service (Dec 2026), e.g. 698_5332.laz (Munich),
LAS 1.2 point format 1, dated 2022-06-16.
"""

from __future__ import annotations

import datetime as dt
import math
import struct
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

BASE = "https://geodaten.bayern.de/odd_data/laser/"
CRS = "EPSG:25832"
REGION = (8.9, 47.2, 13.9, 50.6)


def _header_date(b: bytes) -> Optional[dt.date]:
    day, year = struct.unpack("<HH", b[90:94])
    if 1990 < year < 2100 and 1 <= day <= 366:
        return dt.date(year, 1, 1) + dt.timedelta(days=day - 1)
    return None


class BavariaSource(LidarSource):
    name = "BY"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        # the server ignores Range and gzips the whole tile on the fly
        # when gzip is accepted, so ask for the bytes as they are
        self.session.headers["Accept-Encoding"] = "identity"
        self.timeout = timeout

    def _probe(self, name: str):
        """(exists, date) from the tile's LAS header."""
        try:
            r = self.session.get(f"{BASE}{name}.laz", headers={"Range": "bytes=0-226"},
                                 timeout=self.timeout)
            if r.status_code in (200, 206) and r.content[:4] == b"LASF":
                return True, _header_date(r.content)
        except requests.RequestException:
            pass
        return False, None

    def search(self, aoi: AOI) -> list[Collection]:
        to_utm = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        x0, y0, x1, y1 = shp_transform(to_utm, aoi.wgs84_polygon()).bounds
        cand = [(f"{e}_{n}", shp_transform(to_geo, box(e * 1000, n * 1000,
                                                       (e + 1) * 1000, (n + 1) * 1000)))
                for e in range(math.floor(x0 / 1000), math.floor(x1 / 1000) + 1)
                for n in range(math.floor(y0 / 1000), math.floor(y1 / 1000) + 1)]
        with ThreadPoolExecutor(8) as pool:
            probes = list(pool.map(lambda c: self._probe(c[0]), cand))
        tiles = [(n, fp) for (n, fp), (ok, _) in zip(cand, probes) if ok]
        if not tiles:
            return []
        dates = [d for ok, d in probes if ok and d]
        return [Collection(source=self.name, id="laser", name="LDBV Laserdaten (Bavaria)",
                           acquisition_date=max(dates) if dates else None, crs=CRS,
                           vertical_datum="DHHN2016", extra={"tiles": tiles})]

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=f"{BASE}{n}.laz", kind=KIND_LAZ_TILE, footprint=fp, crs=CRS)
                for n, fp in collection.extra.get("tiles", [])]
