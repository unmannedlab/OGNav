"""Netherlands: AHN (Actueel Hoogtebestand Nederland), official COPC tiles.

Discovery:  the sheet index https://basisdata.nl/hwh-ahn/AUX/bladwijzer_AHN6.gpkg
            (layer `bladindeling`, 1 km sheets in RD New, EPSG:28992; layer
            `bladindeling_aoi` adds the AHN6 flight year `jaar`). A sheet is
            named by its lower-left corner, zero-padded to 6 digits.
Delivery:   COPC LAZ from Het Waterschapshuis via basisdata.nl (a redirect to
            object storage), read over HTTP for the AOI only (no key):
              AHN6  .../AHN6/01_LAZ/AHN6_<jaar>_C_<x>_<y>.COPC.LAZ
              AHN5  .../AHN5_KM/01_LAZ/AHN5_C_<x>_<y>.COPC.LAZ
              AHN4  .../AHN4_KM/01_LAZ/AHN4_C_<x>_<y>.COPC.LAZ
            AHN6 is still being flown, so each tile is checked before use.

Verified against the live service (Dec 2026): AHN5 COPC tiles answer ranged
reads; the URL scheme follows the cloudfetch project (MIT). Heights NAP.
"""

from __future__ import annotations

import datetime as dt
import os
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

BASE = "https://basisdata.nl/hwh-ahn"
INDEX = f"{BASE}/AUX/bladwijzer_AHN6.gpkg"
CRS = "EPSG:28992"
REGION = (3.2, 50.7, 7.3, 53.6)
MAX_AGE = 7 * 24 * 3600
# (version, url template, last acquisition year when the sheet has none)
VERSIONS = [
    ("AHN6", BASE + "/AHN6/01_LAZ/AHN6_{jaar}_C_{x}_{y}.COPC.LAZ", None),
    ("AHN5", BASE + "/AHN5_KM/01_LAZ/AHN5_C_{x}_{y}.COPC.LAZ", 2025),
    ("AHN4", BASE + "/AHN4_KM/01_LAZ/AHN4_C_{x}_{y}.COPC.LAZ", 2022),
]


class NetherlandsSource(LidarSource):
    name = "AHN"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_ahn")

    def _index(self) -> str:
        os.makedirs(self.cache_dir, exist_ok=True)
        dest = os.path.join(self.cache_dir, "ahn_bladwijzer.gpkg")
        if not (os.path.exists(dest) and time.time() - os.path.getmtime(dest) < MAX_AGE):
            r = self.session.get(INDEX, timeout=300)
            r.raise_for_status()
            with open(dest + ".part", "wb") as f:
                f.write(r.content)
            os.replace(dest + ".part", dest)
        return dest

    def _sheets(self, aoi: AOI) -> list[dict]:
        import geopandas as gpd
        to_rd = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        bbox = shp_transform(to_rd, aoi.wgs84_polygon()).bounds
        gdf = gpd.read_file(self._index(), layer="bladindeling_aoi", bbox=bbox)
        to_geo = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform
        sheets = {}
        for _, row in gdf.iterrows():
            x, y = int(round(row["left"])), int(round(row["bottom"]))
            sheets[(x, y)] = {
                "x": f"{x:06d}", "y": f"{y:06d}",
                "jaar": int(row["jaar"]) if row.get("jaar") else None,
                "footprint": shp_transform(to_geo, box(x, y, x + 1000, y + 1000))}
        return list(sheets.values())

    def _exists(self, url: str) -> bool:
        try:
            r = self.session.get(url, headers={"Range": "bytes=0-3"},
                                 timeout=self.timeout, allow_redirects=True)
            return r.status_code in (200, 206) and r.content[:4] == b"LASF"
        except requests.RequestException:
            return False

    def search(self, aoi: AOI) -> list[Collection]:
        sheets = self._sheets(aoi)
        if not sheets:
            return []
        cols = []
        with ThreadPoolExecutor(8) as pool:
            for version, tmpl, year in VERSIONS:
                urls = [tmpl.format(jaar=s["jaar"], x=s["x"], y=s["y"]) for s in sheets]
                ok = list(pool.map(self._exists, urls))
                found = [(u, s) for u, s, e in zip(urls, sheets, ok) if e]
                if not found:
                    continue
                years = [s["jaar"] for _, s in found if s["jaar"]] if year is None else [year]
                cols.append(Collection(
                    source=self.name, id=version, name=version,
                    acquisition_date=dt.date(max(years), 12, 31) if years else None,
                    crs=CRS, vertical_datum="NAP",
                    extra={"tiles": [(u, s["footprint"]) for u, s in found],
                           "complete": len(found) == len(sheets)}))
        # newest complete version first; a partial AHN6 only after AHN5
        cols.sort(key=lambda c: (c.extra["complete"], c.date_key), reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=u, kind=KIND_COPC, footprint=fp, crs=CRS)
                for u, fp in collection.extra.get("tiles", [])]
