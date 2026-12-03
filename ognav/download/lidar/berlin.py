"""Germany, Berlin: Airborne Laserscanning 2021 (Senatsverwaltung,
Datenlizenz Deutschland Zero 2.0).

Discovery:  ATOM feed https://gdi.berlin.de/data/a_als/atom/0.atom links nine
            district zips (Mitte.zip, Nord.zip, ...; 3-78 GB each). Their
            central directories are read over HTTP Range and cached for a
            week: members are 1 km tiles 3dm_33_<E km>_<N km>_1_be.las in
            ETRS89 / UTM 33N (EPSG:25833).
Delivery:   only the AOI's members are pulled out of the remote zips (each
            tile is ~0.3-0.9 GB of LAS, deflated), then cropped. Slow for
            large areas, but no key and no full-archive download.

Verified against the live service (Dec 2026). Flights 24-25 Feb and
2 Mar 2021, LAS 1.4, ~10 pts/m².
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

FEED = "https://gdi.berlin.de/data/a_als/atom/0.atom"
CRS = "EPSG:25833"
REGION = (13.05, 52.33, 13.78, 52.70)
DATE = dt.date(2021, 3, 2)
MAX_AGE = 7 * 24 * 3600


class BerlinSource(LidarSource):
    name = "BE"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 120,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_be")

    def _members(self) -> dict[str, str]:
        """tile name (3dm_33_E_N_1_be) -> district zip URL (cached)."""
        os.makedirs(self.cache_dir, exist_ok=True)
        cache = os.path.join(self.cache_dir, "be_als_members.json")
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < MAX_AGE:
            with open(cache) as f:
                return json.load(f)
        from .crop import _HTTPRangeFile
        r = self.session.get(FEED, timeout=self.timeout)
        r.raise_for_status()
        zips = sorted(set(re.findall(r'href="([^"]+\.zip)"', r.text)))

        def names(url):
            with zipfile.ZipFile(_HTTPRangeFile(url, self.session)) as z:
                return url, [n for n in z.namelist() if n.lower().endswith((".las", ".laz"))]

        out = {}
        with ThreadPoolExecutor(4) as pool:
            for url, members in pool.map(names, zips):
                for m in members:
                    out[os.path.splitext(os.path.basename(m))[0]] = url + "#" + m
        with open(cache, "w") as f:
            json.dump(out, f)
        return out

    def search(self, aoi: AOI) -> list[Collection]:
        to_utm = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        x0, y0, x1, y1 = shp_transform(to_utm, aoi.wgs84_polygon()).bounds
        members = self._members()
        tiles = []
        for e in range(math.floor(x0 / 1000), math.floor(x1 / 1000) + 1):
            for n in range(math.floor(y0 / 1000), math.floor(y1 / 1000) + 1):
                ref = members.get(f"3dm_33_{e}_{n}_1_be")
                if ref:
                    fp = shp_transform(to_geo, box(e * 1000, n * 1000,
                                                   (e + 1) * 1000, (n + 1) * 1000))
                    tiles.append((ref, fp))
        if not tiles:
            return []
        return [Collection(source=self.name, id="als2021", name="Berlin ALS 2021",
                           acquisition_date=DATE, crs=CRS, vertical_datum="DHHN2016",
                           extra={"tiles": tiles})]

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        out = []
        for ref, fp in collection.extra.get("tiles", []):
            url, member = ref.split("#", 1)
            out.append(Asset(url=url, kind=KIND_LAZ_TILE, footprint=fp, crs=CRS,
                             members=[member]))
        return out
