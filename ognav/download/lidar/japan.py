"""Japan: prefectural airborne lidar on AWS Open Data (CC BY 4.0).

Buckets:    japan-pointcloud   (<prefecture>/<year>/<nn>/LP/Original/LAS/...)
            kanagawa-pointcloud (<year>/<nn>/LP/Original/LAS/...)
            New prefectures appear in japan-pointcloud over time; the folder
            tree is listed (and cached for a day), not hard-coded.
Tiles:      zipped LAS named by the national map sheet code of a 1:500 sheet
            (300 m N-S x 400 m E-W) in a JGD2011 plane rectangular zone, e.g.
            09KB5918 = zone 09, 1:50,000 sheet KB, 1:5,000 sheet 59, 1:500
            sheet 18; stored under .../LAS/09/KB/59/09KB5918.zip.
Delivery:   whole-tile download + crop. The LAS headers carry no CRS, so the
            zone's EPSG code (6668 + zone) is supplied.

Verified against the live buckets (Dec 2026): 09KB5918 decodes to
x -80.8..-80.4 km, y -15.6..-15.3 km in zone 9, matching the file bounds.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from pyproj import Transformer

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

ROOTS = [  # (bucket URL, has a prefecture level)
    ("https://japan-pointcloud.s3.ap-northeast-1.amazonaws.com", True),
    ("https://kanagawa-pointcloud.s3.ap-northeast-1.amazonaws.com", False),
]
REGION = (122.0, 24.0, 146.0, 46.0)
ROWS, COLS = "ABCDEFGHIJKLMNOPQRST", "ABCDEFGH"
MAX_AGE = 24 * 3600


def zone_epsg(zone: int) -> str:
    return f"EPSG:{6668 + zone}"          # JGD2011 / Japan Plane Rectangular CS


def sheet_code(zone: int, x: float, y: float) -> Optional[str]:
    """1:500 sheet code of an easting/northing (m) in plane rectangular zone."""
    r, c = math.floor((300000 - y) / 30000), math.floor((x + 160000) / 40000)
    if not (0 <= r < 20 and 0 <= c < 8):
        return None
    y_top, x_left = 300000 - r * 30000, -160000 + c * 40000
    rr, cc = math.floor((y_top - y) / 3000), math.floor((x - x_left) / 4000)
    y5, x5 = y_top - rr * 3000, x_left + cc * 4000
    r3, c3 = math.floor((y5 - y) / 300), math.floor((x - x5) / 400)
    return f"{zone:02d}{ROWS[r]}{COLS[c]}{rr}{cc}{r3}{c3}"


def sheets_for(zone: int, aoi: AOI) -> set[str]:
    tf = Transformer.from_crs("EPSG:4326", zone_epsg(zone), always_xy=True)
    x0, y0, x1, y1 = aoi.bounds_wgs84
    xs, ys = tf.transform([x0, x1, x1, x0], [y0, y0, y1, y1])
    codes = set()
    for x in _steps(min(xs), max(xs), 400):
        for y in _steps(min(ys), max(ys), 300):
            code = sheet_code(zone, x, y)
            if code:
                codes.add(code)
    return codes


def _steps(a, b, step):
    v = a
    while v < b:
        yield v
        v += step
    yield b


def _list(session, bucket, prefix, delimiter="/", timeout=60):
    prefixes, keys, token = [], [], None
    while True:
        params = {"list-type": "2", "prefix": prefix, "delimiter": delimiter}
        if token:
            params["continuation-token"] = token
        r = session.get(bucket + "/", params=params, timeout=timeout)
        r.raise_for_status()
        prefixes += [p for p in re.findall(r"<Prefix>([^<]+)</Prefix>", r.text) if p != prefix]
        keys += re.findall(r"<Key>([^<]+)</Key>", r.text)
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", r.text)
        if not m:
            return prefixes, keys
        token = m.group(1)


class JapanSource(LidarSource):
    name = "JP"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_jp")

    def _las_dirs(self) -> list[dict]:
        """Every .../LP/Original/LAS/<zone>/ folder: bucket, prefix, zone, year."""
        os.makedirs(self.cache_dir, exist_ok=True)
        cache = os.path.join(self.cache_dir, "jp_las_dirs.json")
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < MAX_AGE:
            with open(cache) as f:
                return json.load(f)
        ls = lambda b, p: _list(self.session, b, p, timeout=self.timeout)[0]
        roots = []
        for bucket, has_pref in ROOTS:
            roots += [(bucket, p) for p in ls(bucket, "")] if has_pref else [(bucket, "")]
        years = [(b, y) for b, p in roots for y in ls(b, p)
                 if re.search(r"(?:^|/)(\d{4})/$", y)]
        with ThreadPoolExecutor(12) as pool:
            nns = [(b, n) for (b, _), sub in zip(years, pool.map(lambda t: ls(*t), years))
                   for n in sub]
            zone_dirs = list(pool.map(lambda t: (t[0], ls(t[0], t[1] + "LP/Original/LAS/")), nns))
        out = []
        for bucket, dirs in zone_dirs:
            for d in dirs:
                m = re.search(r"(\d{4})/[^/]+/LP/Original/LAS/(\d{2})/$", d)
                if m:
                    out.append({"bucket": bucket, "prefix": d, "year": int(m.group(1)),
                                "zone": int(m.group(2))})
        with open(cache, "w") as f:
            json.dump(out, f)
        return out

    def search(self, aoi: AOI) -> list[Collection]:
        dirs = self._las_dirs()
        jobs = []
        for d in dirs:
            for code in sheets_for(d["zone"], aoi):
                jobs.append((d, code))
        # one listing per 1:5,000 sheet folder, not per tile
        folders = {(d["bucket"], f"{d['prefix']}{code[2:4]}/{code[4:6]}/")
                   for d, code in jobs}

        def run(f):
            return f, set(_list(self.session, f[0], f[1], delimiter="",
                                timeout=self.timeout)[1])

        with ThreadPoolExecutor(12) as pool:
            listed = dict(pool.map(run, folders))
        groups: dict[tuple, list[str]] = {}
        for d, code in jobs:
            folder = (d["bucket"], f"{d['prefix']}{code[2:4]}/{code[4:6]}/")
            key = f"{folder[1]}{code}.zip"
            if key in listed.get(folder, ()):
                where = d["prefix"].split("/LP/")[0]
                groups.setdefault((d["bucket"], where, d["year"], d["zone"]), []).append(
                    f"{d['bucket']}/{key}")
        cols = []
        for (bucket, where, year, zone), urls in groups.items():
            cols.append(Collection(
                source=self.name, id=f"{bucket.split('//')[1].split('.')[0]}/{where}",
                name=f"Japan {where} (zone {zone})", acquisition_date=dt.date(year, 12, 31),
                crs=zone_epsg(zone), extra={"urls": sorted(set(urls))}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=u, kind=KIND_LAZ_TILE, crs=collection.crs)
                for u in collection.extra.get("urls", [])]
