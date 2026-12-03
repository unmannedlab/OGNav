"""US coasts and Great Lakes: NOAA Office for Coastal Management lidar
(Digital Coast), on AWS Open Data (noaa-nos-coastal-lidar-pds).

Discovery:  the COPC STAC catalog
            https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/laz/stac/catalog.json
            links ~720 dataset collections with extents and dates; the
            dataset table https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/laz/index.html
            gives each dataset's tile index (zipped shapefile, `url` per
            tile). Both are cached for a week. Per-dataset STAC item
            collections are not used: they run to hundreds of MB.
Delivery:   COPC LAZ, read over HTTP for the AOI only (no key).

Verified against the live bucket (Dec 2026). Many datasets are topobathy
or older coastal surveys not in 3DEP; CRS comes from each COPC header.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests
from shapely.geometry import box

from .aoi import AOI
from .base import Asset, Collection, KIND_COPC, LidarSource

CATALOG = "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/laz/stac/catalog.json"
TABLE = "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/laz/index.html"
REGION = (-180.0, -15.0, -64.0, 72.0)     # US coasts, Great Lakes, Pacific islands
MAX_AGE = 7 * 24 * 3600


def _bbox(b):
    """STAC bbox (2D or 3D) -> shapely box, or None."""
    if not b:
        return None
    return box(b[0], b[1], b[3], b[4]) if len(b) == 6 else box(*b[:4])


def _date(s) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class NOAASource(LidarSource):
    name = "NOAA"
    region = REGION

    def __init__(self, session: requests.Session | None = None, timeout: int = 60,
                 cache_dir: Optional[str] = None):
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "lidar-fetch/1.0")
        self.timeout = timeout
        self.cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_noaa")

    def _get(self, url):
        r = self.session.get(url, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _datasets(self) -> list[dict]:
        """[{href, title, bbox, end, tile_index}] for every COPC dataset that
        has a tile index (cached)."""
        os.makedirs(self.cache_dir, exist_ok=True)
        cache = os.path.join(self.cache_dir, "noaa_copc_datasets.json")
        if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < MAX_AGE:
            with open(cache) as f:
                return json.load(f)
        links = [l for l in self._get(CATALOG)["links"] if l.get("rel") == "child"]

        def meta(link):
            try:
                c = self._get(link["href"])
            except Exception:
                return None
            bboxes = c.get("extent", {}).get("spatial", {}).get("bbox") or []
            interval = (c.get("extent", {}).get("temporal", {}).get("interval") or [[None]])[0]
            return {"href": link["href"], "title": link.get("title") or c.get("title"),
                    "bbox": bboxes[0] if bboxes else None,
                    "end": interval[-1] if interval else None}

        r = self.session.get(TABLE, timeout=self.timeout)
        r.raise_for_status()
        tile_index = {}
        for row in re.findall(r"<tr>(.*?)</tr>", r.text, re.S):
            ti = re.findall(r'href="([^"]+)">tile index', row)
            cells = re.findall(r"<td>(.*?)</td>", row, re.S)
            if ti and cells:
                tile_index[re.sub(r"<[^>]+>", "", cells[-1]).strip()] = ti[0]
        with ThreadPoolExecutor(32) as pool:
            out = [m for m in pool.map(meta, links) if m and m["bbox"]]
        for m in out:
            m["tile_index"] = tile_index.get(m["href"].rstrip("/").split("/")[-3])
        out = [m for m in out if m["tile_index"]]
        with open(cache, "w") as f:
            json.dump(out, f)
        return out

    def _tile_index(self, url: str) -> str:
        os.makedirs(self.cache_dir, exist_ok=True)
        dest = os.path.join(self.cache_dir, "noaa_" + url.rstrip("/").split("/")[-1])
        if not (os.path.exists(dest) and os.path.getsize(dest) > 0):
            r = self.session.get(url, timeout=self.timeout)
            r.raise_for_status()
            with open(dest + ".part", "wb") as f:
                f.write(r.content)
            os.replace(dest + ".part", dest)
        return dest

    def search(self, aoi: AOI) -> list[Collection]:
        """Datasets whose extent touches the AOI, newest first; their tiles
        are listed in assets_for, only for the candidates actually tried."""
        aoi_poly = aoi.wgs84_polygon()
        cols = []
        for d in self._datasets():
            if not _bbox(d["bbox"]).intersects(aoi_poly):
                continue
            dsid = d["href"].rstrip("/").split("/")[-3]
            cols.append(Collection(source=self.name, id=dsid, name=d["title"] or dsid,
                                   acquisition_date=_date(d["end"]),
                                   extra={"tile_index": d["tile_index"]}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        import geopandas as gpd
        try:
            path = self._tile_index(collection.extra["tile_index"])
            gdf = gpd.read_file(f"/vsizip/{os.path.abspath(path)}")
        except Exception as e:
            print(f"  [{self.name}] {collection.id}: tile index unreadable ({e})")
            return []
        if gdf.crs is None or "url" not in gdf.columns:
            return []
        gdf = gdf.to_crs(4326)
        gdf = gdf[gdf.intersects(aoi.wgs84_polygon())]
        return [Asset(url=u, kind=KIND_COPC, footprint=g,
                      crs=s if isinstance(s, str) and s.startswith("EPSG") else None)
                for u, g, s in zip(gdf["url"], gdf.geometry,
                                   gdf["srs"] if "srs" in gdf.columns else [None] * len(gdf))
                if str(u).lower().endswith(".laz")]
