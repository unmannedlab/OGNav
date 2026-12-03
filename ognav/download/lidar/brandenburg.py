"""Germany, Brandenburg: LGB Laserscandaten (open data, DL-DE BY 2.0).

Discovery:  the open-data folder https://data.geobasis-bb.de/geobasis/daten/als/laz/
            is a plain directory listing of 1 km tiles named
            als_33<east km>-<north km>.zip in ETRS89 / UTM 33N (EPSG:25833).
            The listing is cached for a day.
Delivery:   zipped LAZ per tile (no key). Whole-tile download + crop.

Verified against the live service (Dec 2026). The listing gives only the
publication date of each file, used as the date (flights are 2017-2022).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import tempfile
import time
from typing import Optional

import requests
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

BASE = "https://data.geobasis-bb.de/geobasis/daten/als/laz/"
CRS = "EPSG:25833"
REGION = (11.2, 51.3, 14.8, 53.6)
MAX_AGE = 24 * 3600


class BrandenburgSource(LidarSource):
    name = "BB"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 120,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_bb")

    def _listing(self) -> dict[str, str]:
        """tile name -> publication date (YYYY-MM-DD)."""
        os.makedirs(self.cache_dir, exist_ok=True)
        cache = os.path.join(self.cache_dir, "bb_als_listing.json")
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < MAX_AGE:
            with open(cache) as f:
                return json.load(f)
        r = self.session.get(BASE, timeout=self.timeout)
        r.raise_for_status()
        tiles = dict(re.findall(r'href="(als_\d+-\d+)\.zip".*?(\d{4}-\d{2}-\d{2})',
                                r.text, re.S))
        with open(cache, "w") as f:
            json.dump(tiles, f)
        return tiles

    def search(self, aoi: AOI) -> list[Collection]:
        listing = self._listing()
        to_utm = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        x0, y0, x1, y1 = shp_transform(to_utm, aoi.wgs84_polygon()).bounds
        tiles = []
        for e in range(math.floor(x0 / 1000), math.floor(x1 / 1000) + 1):
            for n in range(math.floor(y0 / 1000), math.floor(y1 / 1000) + 1):
                name = f"als_33{e}-{n}"
                if name in listing:
                    fp = shp_transform(to_geo, box(e * 1000, n * 1000,
                                                   (e + 1) * 1000, (n + 1) * 1000))
                    tiles.append((name, fp, listing[name]))
        if not tiles:
            return []
        date = max(dt.date.fromisoformat(d) for _, _, d in tiles)
        return [Collection(source=self.name, id="als", name="LGB Laserscandaten",
                           acquisition_date=date, crs=CRS, vertical_datum="DHHN2016",
                           extra={"tiles": tiles})]

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=f"{BASE}{n}.zip", kind=KIND_LAZ_TILE, footprint=fp, crs=CRS)
                for n, fp, _ in collection.extra.get("tiles", [])]
