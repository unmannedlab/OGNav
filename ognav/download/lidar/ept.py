"""USGS 3DEP lidar from the AWS EPT bucket (usgs-lidar-public).

Projects are found by state name and checked against the AOI; only the
octree nodes over the AOI are downloaded (depth limited by the point budget).
Lags the newest USGS deliveries by a year or two.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, Optional

import requests
from pyproj import Transformer

from .aoi import AOI
from .base import Asset, Collection, KIND_EPT, LidarSource

BUCKET = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public"
LIST_CACHE_HOURS = 24
EPT_CRS = "EPSG:3857"


def _parse_date(name: str) -> Optional[dt.date]:
    """Approximate date from a project name: newest 4-digit year (…_2018,
    …_LAS_2019), else a delivery suffix like _D23 / _B24 (-> 2023 / 2024)."""
    years = [int(y) for y in re.findall(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", name)]
    if not years:
        years = [2000 + int(y) for y in re.findall(r"_[A-Z](\d\d)(?:_|$)", name)]
    return dt.date(max(years), 1, 1) if years else None


def _states_of(name: str) -> set[str]:
    """State abbreviations a project is named for (first tokens:
    'TX_...', 'USGS_LPC_TX_...', 'ARRA-CA_...', 'AR-TN_...')."""
    toks = re.split(r"[_-]", name)[:4]
    return {t for t in toks if len(t) == 2 and t.isupper()}


class EPTSource(LidarSource):
    name = "EPT"
    bucket = BUCKET          # subclasses point these at another EPT dataset
    ept_crs = EPT_CRS

    def __init__(self, states: Iterable[str], session: requests.Session | None = None,
                 timeout: int = 60, max_points: int | None = None,
                 cache_dir: str | None = None, workers: int = 16):
        self.states = {s.upper() for s in states}
        self.session = session or requests.Session()
        self.timeout = timeout
        self.max_points = max_points
        self.cache_dir = cache_dir
        self.workers = workers

    # -- discovery --------------------------------------------------------- #
    def _list_projects(self) -> list[str]:
        cache = os.path.join(self.cache_dir, "ept_projects.json") if self.cache_dir else None
        if cache and os.path.exists(cache) and \
                time.time() - os.path.getmtime(cache) < LIST_CACHE_HOURS * 3600:
            with open(cache) as f:
                return json.load(f)
        projects, token = [], None
        while True:
            params = {"list-type": "2", "delimiter": "/"}
            if token:
                params["continuation-token"] = token
            r = self.session.get(self.bucket + "/", params=params, timeout=self.timeout)
            r.raise_for_status()
            projects += re.findall(r"<Prefix>([^<]+)/</Prefix>", r.text)
            m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", r.text)
            if not m:
                break
            token = m.group(1)
        if cache:
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(cache, "w") as f:
                json.dump(projects, f)
        return projects

    def _get_json(self, url: str):
        r = self.session.get(url, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _aoi_3857(self, aoi: AOI):
        """AOI bbox in the EPT's CRS (Web Mercator for the USGS bucket)."""
        x0, y0, x1, y1 = aoi.bounds_wgs84
        tr = Transformer.from_crs("EPSG:4326", self.ept_crs, always_xy=True)
        (ax0, ax1), (ay0, ay1) = tr.transform([x0, x1], [y0, y1])
        return min(ax0, ax1), min(ay0, ay1), max(ax0, ax1), max(ay0, ay1)

    def search(self, aoi: AOI) -> list[Collection]:
        if not self.states:
            return []
        names = [p for p in self._list_projects() if _states_of(p) & self.states]
        ax0, ay0, ax1, ay1 = self._aoi_3857(aoi)

        def meta(name):
            try:
                return name, self._get_json(f"{self.bucket}/{name}/ept.json")
            except Exception:
                return name, None

        cols = []
        with ThreadPoolExecutor(self.workers) as pool:
            for name, m in pool.map(meta, names):
                if not m or m.get("dataType") != "laszip":
                    continue
                b = m.get("boundsConforming") or m["bounds"]
                if b[3] < ax0 or b[0] > ax1 or b[4] < ay0 or b[1] > ay1:
                    continue
                cols.append(Collection(source=self.name, id=name, name=name,
                                       acquisition_date=_parse_date(name),
                                       crs=self.ept_crs, extra={"ept": m}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    # -- octree traversal -------------------------------------------------- #
    def _max_depth(self, m: dict, aoi: AOI) -> int:
        """Deepest octree level needed for the point budget (all if none)."""
        if not self.max_points:
            return 64
        b = m["bounds"]
        width_m = b[3] - b[0]
        if self.ept_crs == "EPSG:3857":                              # 3857 -> m
            width_m *= math.cos(math.radians(aoi.lat))
        area = aoi.width_m * aoi.height_m
        spacing = 1.0 / math.sqrt(self.max_points / area)           # target, m
        return max(0, math.ceil(math.log2(width_m / (m["span"] * spacing))))

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        m = collection.extra["ept"]
        base = f"{self.bucket}/{collection.id}".rstrip("/")
        b = m["bounds"]
        size0 = b[3] - b[0]
        ax0, ay0, ax1, ay1 = self._aoi_3857(aoi)
        max_d = self._max_depth(m, aoi)

        def hits(key):
            d, x, y, _ = (int(v) for v in key.split("-"))
            s = size0 / (2 ** d)
            nx0, ny0 = b[0] + x * s, b[1] + y * s
            return d, not (nx0 + s < ax0 or nx0 > ax1 or ny0 + s < ay0 or ny0 > ay1)

        assets, files = [], ["0-0-0-0"]
        while files:
            hier = self._get_json(f"{base}/ept-hierarchy/{files.pop()}.json")
            for key, count in hier.items():
                d, inside = hits(key)
                if not inside or d > max_d:
                    continue
                if count == -1:
                    files.append(key)      # subtree file (it lists this node too)
                elif count > 0:
                    assets.append(Asset(url=f"{base}/ept-data/{key}.laz",
                                        kind=KIND_EPT, crs=self.ept_crs))
        return assets


class SaoPauloSource(EPTSource):
    """São Paulo city lidar (Prefeitura de São Paulo, Mapa 3D Digital da
    Cidade, 2017) as one EPT on AWS Open Data (ept-m3dc-pmsp). Native CRS
    SIRGAS 2000 / UTM 23S (EPSG:31983). Licence: GPL-3.0 per the registry."""

    name = "SP"
    bucket = "https://ept-m3dc-pmsp.s3.sa-east-1.amazonaws.com"
    ept_crs = "EPSG:31983"
    region = (-46.9, -24.1, -46.3, -23.3)

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 max_points: int | None = None, cache_dir: str | None = None):
        super().__init__([], session=session, timeout=timeout,
                         max_points=max_points, cache_dir=cache_dir)

    def search(self, aoi: AOI) -> list[Collection]:
        m = self._get_json(f"{self.bucket}/ept.json")
        b = m.get("boundsConforming") or m["bounds"]
        ax0, ay0, ax1, ay1 = self._aoi_3857(aoi)
        if b[3] < ax0 or b[0] > ax1 or b[4] < ay0 or b[1] > ay1:
            return []
        return [Collection(source=self.name, id="", name="São Paulo M3DC 2017",
                           acquisition_date=dt.date(2017, 12, 31), crs=self.ept_crs,
                           extra={"ept": m})]
