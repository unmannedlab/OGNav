"""Australia: airborne lidar published on the CSIRO Data Access Portal
(data.csiro.au, CC BY 4.0, public files, no login).

Collections (the only airborne point clouds on the portal; the others are
handheld scans of caves and buildings):
    78820  Fitzroy (WA) and Mitchell (QLD) catchments, 2016 (NAWRA),
           LAS, 1.5 km tiles named <E>_<N> (lower-left corner)
    69377  Herbert River catchment around Ingham (QLD), 2025,
           LAZ, 1 km tiles named ..._<E>_<N>_1K_Las.laz
    43016  Norfolk Island, 2019, LAS, 1 km tiles named
           ..._<E km><N km>_58_....las (MGA zone 58)

Discovery:  each collection's file list (DAP web service
            /dap/ws/v2/collections/<id>/data, cached for a week); tile
            footprints come from the file names.
Delivery:   each file's DAP link redirects to a signed S3 URL; whole-tile
            download + crop.

Verified against the live portal (Dec 2026). The Fitzroy/Mitchell and
Norfolk files carry no CRS; GDA94 / MGA (EPSG:283xx) is assumed (both
surveys predate GDA2020; using the wrong one shifts points by ~1.5 m).
Herbert River headers carry EPSG:7855.
"""

from __future__ import annotations

import datetime as dt
import json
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

API = "https://data.csiro.au/dap/ws/v2/collections/{id}/data"
REGION = (112.0, -44.0, 169.0, -9.0)        # Australia and Norfolk Island
MAX_AGE = 7 * 24 * 3600


def _fitzroy_mitchell(fname):
    m = re.search(r"/(\d{6})_(\d{7})\.las$", fname, re.I)
    if not m:
        return None
    crs = ("EPSG:28351" if "Fitzroy" in fname else
           "EPSG:28354" if "Mitchell" in fname else None)
    return (int(m.group(1)), int(m.group(2)), 1500, crs) if crs else None


def _herbert(fname):
    m = re.search(r"_(\d{6})_(\d{7})_1K_Las\.laz$", fname, re.I)
    return (int(m.group(1)), int(m.group(2)), 1000, "EPSG:7855") if m else None


def _norfolk(fname):
    m = re.search(r"_(\d{3})(\d{4})_58_[^/]*\.las$", fname, re.I)
    return (int(m.group(1)) * 1000, int(m.group(2)) * 1000, 1000, "EPSG:28358") if m else None


# (collection id, name, survey date, tile parser)
COLLECTIONS = [
    (69377, "CSIRO Herbert River catchment lidar 2025", dt.date(2025, 12, 31), _herbert),
    (43016, "CSIRO Norfolk Island lidar 2019", dt.date(2019, 12, 31), _norfolk),
    (78820, "CSIRO Fitzroy (WA) and Mitchell (QLD) lidar 2016", dt.date(2016, 12, 17),
     _fitzroy_mitchell),
]


class CSIROSource(LidarSource):
    name = "CSIRO"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 120,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_csiro")

    def _tiles(self, cid, parse) -> list[list]:
        """[[url, x0, y0, size, crs], ...] for a collection (cached)."""
        os.makedirs(self.cache_dir, exist_ok=True)
        cache = os.path.join(self.cache_dir, f"csiro_{cid}_tiles.json")
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < MAX_AGE:
            with open(cache) as f:
                return json.load(f)
        r = self.session.get(API.format(id=cid), headers={"Accept": "application/json"},
                             timeout=self.timeout)
        r.raise_for_status()
        files = r.json().get("file") or []
        out = []
        for f in files if isinstance(files, list) else [files]:
            t = parse("/" + str(f.get("filename", "")))
            href = (f.get("link") or {}).get("href")
            if t and href:
                out.append([href, *t])
        with open(cache, "w") as f:
            json.dump(out, f)
        return out

    def search(self, aoi: AOI) -> list[Collection]:
        aoi_poly = aoi.wgs84_polygon()
        cols = []
        for cid, label, date, parse in COLLECTIONS:
            tiles, transformers = [], {}
            for url, x0, y0, size, crs in self._tiles(cid, parse):
                if crs not in transformers:
                    transformers[crs] = (
                        Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform,
                        Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform)
                    transformers[crs] += (shp_transform(transformers[crs][0], aoi_poly),)
                _, to_geo, aoi_native = transformers[crs]
                tile = box(x0, y0, x0 + size, y0 + size)
                if tile.intersects(aoi_native):
                    tiles.append((url, shp_transform(to_geo, tile), crs))
            if tiles:
                cols.append(Collection(source=self.name, id=str(cid), name=label,
                                       acquisition_date=date, crs=tiles[0][2],
                                       vertical_datum="AHD", extra={"tiles": tiles}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=u, kind=KIND_LAZ_TILE, footprint=fp, crs=crs)
                for u, fp, crs in collection.extra.get("tiles", [])]
