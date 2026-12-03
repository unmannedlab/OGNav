"""Luxembourg: national lidar 2024 (Administration du cadastre et de la
topographie), on data.public.lu.

Discovery:  the tile index lidar2024-ta.gpkg, one 500 m tile per row
            (`Fichier`, e.g. 79000_80000), grouped in zips (`Dossier`) with
            a `DownloadLink`. CRS LUREF (EPSG:2169).
Delivery:   each zip holds about nine tiles and is ~2.4 GB, so only the
            AOI's tiles are read out of it with HTTP range requests (no key).

Verified against the live service (Dec 2026). The 2019 survey is also on
data.public.lu; the 2024 one covers the whole country and is used here.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import time
from typing import Optional

import requests

from .aoi import AOI
from .base import Asset, Collection, KIND_LAZ_TILE, LidarSource

DATASET_API = ("https://data.public.lu/api/1/datasets/"
               "lidar-2024-releve-3d-du-territoire-luxembourgeois/")
CRS = "EPSG:2169"
REGION = (5.7, 49.4, 6.6, 50.2)
MAX_AGE = 7 * 24 * 3600


class LuxembourgSource(LidarSource):
    name = "LU"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_lu")

    def _index(self) -> str:
        os.makedirs(self.cache_dir, exist_ok=True)
        dest = os.path.join(self.cache_dir, "lu_lidar2024_ta.gpkg")
        if os.path.exists(dest) and time.time() - os.path.getmtime(dest) < MAX_AGE:
            return dest
        r = self.session.get(DATASET_API, timeout=self.timeout)
        r.raise_for_status()
        url = next(res["url"] for res in r.json()["resources"]
                   if res["url"].lower().endswith("-ta.gpkg"))
        r = self.session.get(url, timeout=300)
        r.raise_for_status()
        with open(dest + ".part", "wb") as f:
            f.write(r.content)
        os.replace(dest + ".part", dest)
        return dest

    def search(self, aoi: AOI) -> list[Collection]:
        import warnings
        import geopandas as gpd
        from pyproj import Transformer
        from shapely.ops import transform as shp_transform
        to_lu = Transformer.from_crs("EPSG:4326", CRS, always_xy=True).transform
        bbox = shp_transform(to_lu, aoi.wgs84_polygon()).bounds
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # measured (M) polygons
            gdf = gpd.read_file(self._index(), bbox=bbox)
        if gdf.empty:
            return []
        gdf = gdf.to_crs(4326)
        gdf = gdf[gdf.intersects(aoi.wgs84_polygon())]
        if gdf.empty:
            return []
        by_zip: dict[str, list[str]] = {}
        for link, tile in zip(gdf["DownloadLink"], gdf["Fichier"]):
            by_zip.setdefault(link, []).append(f"{tile}.laz")
        return [Collection(
            source=self.name, id="lidar2024", name="Luxembourg lidar 2024",
            acquisition_date=dt.date(2024, 12, 31), crs=CRS,
            footprint=gdf.unary_union, extra={"zips": by_zip})]

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=link, kind=KIND_LAZ_TILE, crs=CRS, members=tiles)
                for link, tiles in collection.extra.get("zips", {}).items()]
