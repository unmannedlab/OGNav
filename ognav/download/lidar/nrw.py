"""Germany, North Rhine-Westphalia: Geobasis NRW 3D-Messdaten (open data).

Discovery:  the open-data folder lists every tile in index.json, and
            3dm_meta.zip holds a CSV with each tile's acquisition date
            (`Aktualitaet`). Tiles are 1 km squares in ETRS89 / UTM 32N
            (EPSG:25832), named 3dm_32_<east km>_<north km>_1_nw.laz.
Delivery:   per-tile LAZ (no key). Whole-tile download + crop.

Verified against the live service (Dec 2026). Both index files are a few MB;
they are cached for a day.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import math
import os
import tempfile
import time
import zipfile
from typing import Optional

import requests
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

BASE = "https://www.opengeodata.nrw.de/produkte/geobasis/hm/3dm_l_las/3dm_l_las"
CRS = "EPSG:25832"
REGION = (5.8, 50.3, 9.5, 52.6)
MAX_AGE = 24 * 3600


def _tile_name(e_km: int, n_km: int) -> str:
    return f"3dm_32_{e_km}_{n_km}_1_nw"


class NRWSource(LidarSource):
    name = "NRW"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 120,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_nrw")

    def _cached(self, fname: str) -> bytes:
        os.makedirs(self.cache_dir, exist_ok=True)
        dest = os.path.join(self.cache_dir, "nrw_" + fname)
        if not (os.path.exists(dest) and time.time() - os.path.getmtime(dest) < MAX_AGE):
            r = self.session.get(f"{BASE}/{fname}", timeout=self.timeout)
            r.raise_for_status()
            with open(dest + ".part", "wb") as f:
                f.write(r.content)
            os.replace(dest + ".part", dest)
        with open(dest, "rb") as f:
            return f.read()

    def _available(self) -> set[str]:
        idx = json.loads(self._cached("index.json"))
        return {f["name"][:-4] for d in idx.get("datasets", [])
                for f in d.get("files", []) if f["name"].endswith(".laz")}

    def _dates(self) -> dict[str, dt.date]:
        with zipfile.ZipFile(io.BytesIO(self._cached("3dm_meta.zip"))) as z:
            text = z.read(z.namelist()[0]).decode("utf-8", "replace")
        lines = text.splitlines()
        start = next((i for i, l in enumerate(lines) if l.startswith("Kachelname;")), None)
        if start is None:
            return {}
        out = {}
        for row in csv.DictReader(lines[start:], delimiter=";"):
            try:
                out[row["Kachelname"]] = dt.datetime.strptime(
                    row["Aktualitaet"][:10], "%Y-%m-%d").date()
            except (KeyError, ValueError, TypeError):
                pass
        return out

    def _aoi_tiles(self, aoi: AOI) -> list[tuple[str, object]]:
        """(tile name, WGS84 footprint) for the 1 km tiles touching the AOI."""
        to_utm = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        x0, y0, x1, y1 = shp_transform(to_utm, aoi.wgs84_polygon()).bounds
        tiles = []
        for e in range(math.floor(x0 / 1000), math.floor(x1 / 1000) + 1):
            for n in range(math.floor(y0 / 1000), math.floor(y1 / 1000) + 1):
                fp = shp_transform(to_geo, box(e * 1000, n * 1000,
                                               (e + 1) * 1000, (n + 1) * 1000))
                tiles.append((_tile_name(e, n), fp))
        return tiles

    def search(self, aoi: AOI) -> list[Collection]:
        available = self._available()
        tiles = [(t, fp) for t, fp in self._aoi_tiles(aoi) if t in available]
        if not tiles:
            return []
        dates = self._dates()
        known = [dates[t] for t, _ in tiles if t in dates]
        return [Collection(
            source=self.name, id="3dm_nw", name="Geobasis NRW 3D-Messdaten",
            acquisition_date=max(known) if known else None, crs=CRS,
            vertical_datum="DHHN2016", extra={"tiles": tiles})]

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=f"{BASE}/{t}.laz", kind=KIND_LAZ_TILE, footprint=fp, crs=CRS)
                for t, fp in collection.extra.get("tiles", [])]
