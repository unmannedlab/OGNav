"""Europe: Flai "Open LiDAR Data" (AWS Open Data, s3://open-lidar-data),
national lidar programmes re-published as COPC.

Adds countries that have no other automatic source here: Denmark, Finland,
Estonia, Latvia, Lithuania, Slovenia, Spain (incl. Canary Islands), Wallonia,
Saxony and Dublin, and a fast COPC copy of England's Environment Agency
surveys up to 2022. Datasets that a dedicated source already serves from
the original agency (France, the Netherlands, Luxembourg, Switzerland,
Poland, Flanders, NOAA) are skipped.

Discovery:  the bucket is walked for dataset folders holding copc/ and shp/
            (cached for a week). Each dataset's tile index
            shp/files_bbox_<name>.shp has one box per COPC file; its extent
            (from the .shp header) gates the dataset, the .shp/.shx are
            downloaded once (a few MB) to find the boxes touching the AOI,
            and only those rows of the (large) .dbf are read by HTTP Range
            for `fname` and `epsg`. Dates come from the repository README
            table, else from the years in the dataset name.
Delivery:   COPC, read over HTTP for the AOI only (no key).

Verified against the live bucket (Dec 2026). Licences differ by dataset
(mostly CC BY 4.0 / open government licences); see the README at
https://github.com/flai-ai/open-lidar-data.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import struct
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform

from .aoi import AOI
from .base import Asset, Collection, KIND_COPC, LidarSource

BUCKET = "https://open-lidar-data.s3.eu-central-1.amazonaws.com"
README = "https://raw.githubusercontent.com/flai-ai/open-lidar-data/main/README.md"
REGION = (-19.0, 27.0, 32.0, 71.0)            # Europe incl. the Canary Islands
SKIP = ("data/FR/IGN/", "data/NL/", "data/LU/", "data/CH/", "data/PL/",
        "data/BE/EODaS/", "data/US/")
MAX_AGE = 7 * 24 * 3600
MAX_DEPTH = 6


def _list(session, prefix, timeout=60) -> list[str]:
    """Sub-folders of a prefix (one level, all pages)."""
    out, token = [], None
    while True:
        params = {"list-type": "2", "prefix": prefix, "delimiter": "/"}
        if token:
            params["continuation-token"] = token
        r = session.get(BUCKET + "/", params=params, timeout=timeout)
        r.raise_for_status()
        out += [p for p in re.findall(r"<Prefix>([^<]+)</Prefix>", r.text) if p != prefix]
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", r.text)
        if not m:
            return out
        token = m.group(1)


def _keys(session, prefix, timeout=60) -> list[str]:
    r = session.get(BUCKET + "/", params={"list-type": "2", "prefix": prefix},
                    timeout=timeout)
    r.raise_for_status()
    return re.findall(r"<Key>([^<]+)</Key>", r.text)


class _Dbf:
    """Reads single records of a remote .dbf by HTTP Range."""

    def __init__(self, session, url, timeout=60):
        self.session, self.url, self.timeout = session, url, timeout
        head = self._range(0, 31)
        self.n, self.hlen, self.rlen = struct.unpack("<IHH", head[4:12])
        desc = self._range(32, self.hlen - 1)
        self.fields, off = [], 1                  # byte 0 of a record: deleted flag
        for i in range(0, len(desc) - 31, 32):
            if desc[i] == 0x0D:
                break
            name = desc[i:i + 11].split(b"\0")[0].decode("ascii", "replace")
            size = desc[i + 16]
            self.fields.append((name, off, size))
            off += size

    def _range(self, a, b) -> bytes:
        r = self.session.get(self.url, headers={"Range": f"bytes={a}-{b}"},
                             timeout=self.timeout)
        r.raise_for_status()
        return r.content

    def record(self, i: int) -> dict:
        start = self.hlen + i * self.rlen
        raw = self._range(start, start + self.rlen - 1)
        return {n: raw[o:o + s].decode("utf-8", "replace").strip() for n, o, s in self.fields}


def _shp_boxes(data: bytes):
    """(record index, (xmin, ymin, xmax, ymax)) for each shape in a .shp."""
    pos, i = 100, 0
    while pos + 8 <= len(data):
        length = struct.unpack(">i", data[pos + 4:pos + 8])[0] * 2
        content = data[pos + 8:pos + 8 + length]
        if len(content) >= 36 and struct.unpack("<i", content[:4])[0] != 0:
            yield i, struct.unpack("<4d", content[4:36])
        pos += 8 + length
        i += 1


def _years(s: str) -> list[int]:
    return [int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d\d)(?!\d)", s)]


class FlaiSource(LidarSource):
    name = "FLAI"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_flai")

    # -- catalogue ------------------------------------------------------- #
    def _readme_dates(self) -> dict[str, tuple[str, str, str]]:
        """dataset path -> (name, start, end) from the README table."""
        try:
            r = self.session.get(README, timeout=self.timeout)
            r.raise_for_status()
        except requests.RequestException:
            return {}
        out = {}
        for line in r.text.splitlines():
            cells = [c.strip().replace("\\_", "_").replace("\\(", "(").replace("\\)", ")")
                     for c in line.strip().strip("|").split("|")]
            if len(cells) >= 5 and cells[2].startswith("data/"):
                path = cells[2].rsplit("/copc", 1)[0].rstrip("/") + "/"
                out[path] = (cells[0], cells[3], cells[4])
        return out

    def _dataset(self, path: str, readme) -> Optional[dict]:
        shp = [k for k in _keys(self.session, path + "shp/", self.timeout)
               if k.lower().endswith(".shp")]
        if not shp:
            return None
        base = shp[0][:-4]
        r = self.session.get(f"{BUCKET}/{shp[0]}", headers={"Range": "bytes=0-99"},
                             timeout=self.timeout)
        r.raise_for_status()
        xmin, ymin, xmax, ymax = struct.unpack("<4d", r.content[36:68])
        dbf = _Dbf(self.session, f"{BUCKET}/{base}.dbf", self.timeout)
        epsg = dbf.record(0).get("epsg", "").split(".")[0] if dbf.n else ""
        if not epsg.isdigit():
            return None
        to_geo = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True).transform
        bbox = shp_transform(to_geo, box(xmin, ymin, xmax, ymax)).bounds
        name, start, end = readme.get(path, (None, None, None))
        years = _years(path)
        if not end and years:
            end = f"{max(years)}-12-31"
        label = path[len("data/"):].rstrip("/").replace("/", " ")
        return {"path": path, "base": base, "epsg": epsg, "bbox": bbox,
                "end": end, "name": f"{name} ({label})" if name else label}

    def _catalogue(self) -> list[dict]:
        os.makedirs(self.cache_dir, exist_ok=True)
        cache = os.path.join(self.cache_dir, "flai_datasets.json")
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < MAX_AGE:
            with open(cache) as f:
                return json.load(f)
        found, level = [], ["data/"]
        with ThreadPoolExecutor(16) as pool:
            for _ in range(MAX_DEPTH):
                nxt = []
                for parent, subs in zip(level, pool.map(
                        lambda p: _list(self.session, p, self.timeout), level)):
                    names = {s[len(parent):] for s in subs}
                    if "copc/" in names and "shp/" in names:
                        found.append(parent)
                    else:                   # skip Flai's re-classified copies
                        nxt += [s for s in subs if not s.startswith(SKIP)
                                and "flai_classification" not in s]
                level = nxt
                if not level:
                    break
            readme = self._readme_dates()

            def meta(p):
                try:
                    return self._dataset(p, readme)
                except Exception as e:
                    print(f"  [{self.name}] {p}: skipped ({e})")
                    return None

            out = [d for d in pool.map(meta, found) if d]
        with open(cache, "w") as f:
            json.dump(out, f)
        return out

    def _shp(self, base: str) -> bytes:
        dest = os.path.join(self.cache_dir, "flai_" + base.replace("/", "_") + ".shp")
        if not (os.path.exists(dest) and time.time() - os.path.getmtime(dest) < 4 * MAX_AGE):
            r = self.session.get(f"{BUCKET}/{base}.shp", timeout=300)
            r.raise_for_status()
            with open(dest + ".part", "wb") as f:
                f.write(r.content)
            os.replace(dest + ".part", dest)
        with open(dest, "rb") as f:
            return f.read()

    # -- LidarSource ------------------------------------------------------ #
    def search(self, aoi: AOI) -> list[Collection]:
        aoi_poly = aoi.wgs84_polygon()
        cols = []
        for d in self._catalogue():
            if not box(*d["bbox"]).intersects(aoi_poly):
                continue
            end = None
            try:
                end = dt.date.fromisoformat(str(d["end"])[:10]) if d["end"] else None
            except ValueError:
                pass
            cols.append(Collection(source=self.name, id=d["path"], name=d["name"],
                                   acquisition_date=end, crs=f"EPSG:{d['epsg']}",
                                   extra={"dataset": d}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        d = collection.extra["dataset"]
        crs = f"EPSG:{d['epsg']}"
        to_ds = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform
        to_geo = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform
        x0, y0, x1, y1 = shp_transform(to_ds, aoi.wgs84_polygon()).bounds
        hits = [(i, b) for i, b in _shp_boxes(self._shp(d["base"]))
                if b[0] <= x1 and b[2] >= x0 and b[1] <= y1 and b[3] >= y0]
        if not hits:
            return []
        dbf = _Dbf(self.session, f"{BUCKET}/{d['base']}.dbf", self.timeout)
        with ThreadPoolExecutor(8) as pool:
            recs = list(pool.map(lambda h: dbf.record(h[0]), hits))
        out = []
        for (_, b), rec in zip(hits, recs):
            fname = rec.get("fname")
            if fname:
                out.append(Asset(url=f"{BUCKET}/{d['path']}copc/{fname}", kind=KIND_COPC,
                                 footprint=shp_transform(to_geo, box(*b)), crs=crs))
        return out
