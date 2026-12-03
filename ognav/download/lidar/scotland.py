"""Scotland: Scottish Remote Sensing Portal lidar (Scottish Government), on
the public S3 bucket srsp-open-data (AWS Open Data: scottish-lidar).

Discovery:  the bucket has no tile index, but each survey phase keeps its
            point clouds under lidar/<phase>/laz/27700/gridded/ named by
            British National Grid reference: 1 km tiles (NT2773_...) or, in
            phase 2, 5 km quadrants (HU30NE_...). The AOI's grid references
            are computed and the bucket is listed by those prefixes.
Delivery:   per-tile LAZ (no key). Whole-tile download + crop.

Verified against the live bucket (Dec 2026). Native CRS British National
Grid (EPSG:27700), heights ODN. Licence: Open Government Licence v3.0.
Acquisition dates come from the LAS header (one ranged read per phase).
"""

from __future__ import annotations

import datetime as dt
import math
import re
import struct
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from pyproj import Transformer
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

BUCKET = "https://srsp-open-data.s3.eu-west-2.amazonaws.com"
CRS = "EPSG:27700"
REGION = (-9.0, 54.5, -0.5, 61.0)
_LETTERS = "ABCDEFGHJKLMNOPQRSTUVWXYZ"          # no I
# Last capture year per phase. LAS headers are blank or carry processing
# dates, so a table is used. Phases 1, 3, 4 and the national programme are
# from the data.gov.uk / spatialdata.gov.scot records; 2, 5 and 6 are
# approximate. Unknown phases fall back to the LAS header date.
PHASE_YEARS = {
    "phase-1": 2012, "phase-2": 2014, "phase-3": 2016, "phase-4": 2019,
    "phase-5": 2020, "phase-6": 2022, "orkney-islands-council-23": 2023,
    "national-lidar-programme": 2025,
}


def _square(e: float, n: float) -> Optional[str]:
    """Two-letter 100 km square of a BNG coordinate."""
    e100, n100 = int(e // 100000), int(n // 100000)
    if not (0 <= e100 < 7 and 0 <= n100 < 13):
        return None
    l1 = (19 - n100) - (19 - n100) % 5 + (e100 + 10) // 5
    l2 = (19 - n100) * 5 % 25 + e100 % 5
    return _LETTERS[l1] + _LETTERS[l2]


def grid_refs(x0, y0, x1, y1) -> set[str]:
    """1 km (NT2773) and 5 km quadrant (NT27NE) names covering a BNG box."""
    refs = set()
    for ek in range(math.floor(x0 / 1000), math.floor(x1 / 1000) + 1):
        for nk in range(math.floor(y0 / 1000), math.floor(y1 / 1000) + 1):
            sq = _square(ek * 1000, nk * 1000)
            if sq is None:
                continue
            e, n = ek % 100, nk % 100
            refs.add(f"{sq}{e:02d}{n:02d}")
            quad = ("N" if n % 10 >= 5 else "S") + ("E" if e % 10 >= 5 else "W")
            refs.add(f"{sq}{e // 10}{n // 10}{quad}")
    return refs


def _s3_list(session, prefix: str, delimiter: Optional[str] = None,
             timeout: int = 60) -> tuple[list[str], list[tuple[str, int]]]:
    """(common prefixes, [(key, size)]) under `prefix`, all pages."""
    prefixes, keys, token = [], [], None
    while True:
        params = {"list-type": "2", "prefix": prefix}
        if delimiter:
            params["delimiter"] = delimiter
        if token:
            params["continuation-token"] = token
        r = session.get(BUCKET + "/", params=params, timeout=timeout)
        r.raise_for_status()
        prefixes += re.findall(r"<Prefix>([^<]+)</Prefix>", r.text)[1:] if delimiter else []
        keys += [(k, int(s)) for k, s in
                 re.findall(r"<Key>([^<]+)</Key>.*?<Size>(\d+)</Size>", r.text)]
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", r.text)
        if not m:
            return prefixes, keys
        token = m.group(1)


class ScotlandSource(LidarSource):
    name = "SCOT"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout

    def _header_date(self, key: str) -> Optional[dt.date]:
        """Creation date from the LAS public header (day of year, year)."""
        try:
            r = self.session.get(f"{BUCKET}/{key}", headers={"Range": "bytes=0-95"},
                                 timeout=self.timeout)
            day, year = struct.unpack("<HH", r.content[90:94])
            if 1990 < year < 2100 and 1 <= day <= 366:
                return dt.date(year, 1, 1) + dt.timedelta(days=day - 1)
        except Exception:
            pass
        return None

    def search(self, aoi: AOI) -> list[Collection]:
        to_bng = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        refs = grid_refs(*shp_transform(to_bng, aoi.wgs84_polygon()).bounds)
        if not refs:
            return []
        phases, _ = _s3_list(self.session, "lidar/", "/", self.timeout)
        jobs = [(p, ref) for p in phases for ref in sorted(refs)]

        def run(job):
            phase, ref = job
            _, keys = _s3_list(self.session, f"{phase}laz/27700/gridded/{ref}_",
                               timeout=self.timeout)
            return phase, [k for k, _ in keys if k.lower().endswith((".laz", ".las"))]

        found: dict[str, set[str]] = {}
        with ThreadPoolExecutor(12) as pool:
            for phase, keys in pool.map(run, jobs):
                if keys:
                    found.setdefault(phase, set()).update(keys)
        cols = []
        for phase, keys in found.items():
            name = phase.strip("/").split("/")[-1]
            if name in PHASE_YEARS:
                date = dt.date(PHASE_YEARS[name], 12, 31)
            else:
                date = self._header_date(sorted(keys)[0])
            cols.append(Collection(source=self.name, id=name, name=f"Scotland {name}",
                                   acquisition_date=date, crs=CRS, vertical_datum="ODN",
                                   extra={"keys": sorted(keys)}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=f"{BUCKET}/{k}", kind=KIND_LAZ_TILE, crs=CRS)
                for k in collection.extra.get("keys", [])]
