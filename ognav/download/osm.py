#!/usr/bin/env python3
"""OpenStreetMap for a UTM bbox -> GeoPackage ('lines', 'multipolygons').

Overpass query for the tags the costmap uses, falling back to a mirror and
then the plain /api/map dump, within a time budget.
"""
import os
import time

import geopandas as gpd
import requests
from shapely.geometry import box

from ognav.geo import transform_bbox
from ognav.download.http import RETRY_STATUS, retry_after

ENDPOINTS = ("https://overpass-api.de/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter")
# Last resort: the plain bbox dump (all features; costmap.osm_layer filters by
# tag); a separate code path on the server.
MAP_URL = "https://overpass-api.de/api/map"
USER_AGENT = "ognav-osm-fetch/1.0"
TIMEOUT = 180      # longest single Overpass query (s)
MAXSIZE = 256 * 2**20   # Overpass memory limit; plenty for a few-km AOI.
# Overpass hands out queue slots by the declared timeout/maxsize: asking for
# more than needed gets queries rejected (429/504) on a busy server.
RETRIES = 4
RETRY_SLEEP = 15   # Overpass 429 = no free slot; it frees within ~a minute
MAX_SECONDS = 240  # total budget for all attempts; OSM is optional
WAY_TAGS = ("highway", "waterway", "barrier", "natural", "landuse", "building")
REL_TAGS = ("waterway", "natural", "landuse", "building")
LAYERS = ("lines", "multipolygons")


def _query(s, w, n, e, timeout):
    bb = f"({s},{w},{n},{e})"
    parts = [f'way["{t}"]{bb};' for t in WAY_TAGS]
    parts += [f'relation["{t}"]{bb};' for t in REL_TAGS]
    return (f"[out:xml][timeout:{timeout}][maxsize:{MAXSIZE}];"
            f"({''.join(parts)});(._;>;);out body;")


def _download(bbox, log, max_seconds):
    """Overpass XML for bbox (s, w, n, e): the filtered query on each
    endpoint, then the /api/map dump, all within max_seconds."""
    start = time.monotonic()
    deadline = start + max_seconds
    query_deadline = start + 0.7 * max_seconds     # leave time for /api/map
    last = None
    for url in ENDPOINTS:
        for attempt in range(RETRIES):
            left = query_deadline - time.monotonic()
            if left < 10:
                break
            q_timeout = int(min(TIMEOUT, left - 5))
            try:
                r = requests.post(url, data={"data": _query(*bbox, q_timeout)},
                                  timeout=q_timeout + 5,
                                  headers={"User-Agent": USER_AGENT})
                if r.status_code == 200 and r.content:
                    return r.content
                last = f"HTTP {r.status_code}"
                wait = (retry_after(r, RETRY_SLEEP * (attempt + 1))
                        if r.status_code in RETRY_STATUS else RETRY_SLEEP)
            except Exception as ex:
                last = str(ex)
                wait = RETRY_SLEEP
            wait = min(wait, max(0.0, query_deadline - time.monotonic() - 10))
            log(f"osm: {url} attempt {attempt + 1} failed: {last}; "
                f"retrying in {wait:.0f} s")
            time.sleep(wait)

    left = deadline - time.monotonic()
    if left >= 10:
        s, w, n, e = bbox
        log("osm: trying the /api/map fallback")
        try:
            r = requests.get(MAP_URL, params={"bbox": f"{w},{s},{e},{n}"},
                             timeout=left, headers={"User-Agent": USER_AGENT})
            if r.status_code == 200 and r.content:
                return r.content
            last = f"/api/map HTTP {r.status_code}"
        except Exception as ex:
            last = f"/api/map {ex}"
    raise RuntimeError(f"osm: gave up after {max_seconds:.0f} s ({last})")


def fetch_osm(bounds, epsg, out_gpkg, log=print, max_seconds=MAX_SECONDS):
    """Write `out_gpkg` for `bounds` (xmin, ymin, xmax, ymax in EPSG `epsg`).

    Returns the path, or None if the AOI has no matching OSM features. Raises
    if Overpass does not answer within max_seconds (all attempts together).
    """
    w, s, e, n = transform_bbox(bounds, epsg, 4326)
    log(f"osm: querying Overpass for ({s:.5f}, {w:.5f}, {n:.5f}, {e:.5f})")
    xml = _download((s, w, n, e), log, max_seconds)

    raw = os.path.splitext(out_gpkg)[0] + ".osm"
    with open(raw, "wb") as f:
        f.write(xml)

    # Clip in the site CRS so the AOI edges stay straight.
    aoi = gpd.GeoDataFrame(geometry=[box(*bounds)], crs=f"EPSG:{epsg}")
    saved = False
    try:
        for layer in LAYERS:
            try:
                gdf = gpd.read_file(raw, layer=layer)
            except Exception:
                continue
            if gdf.empty:
                continue
            if gdf.crs is None:
                gdf = gdf.set_crs("EPSG:4326")
            gdf = gpd.clip(gdf.to_crs(epsg), aoi)
            if gdf.empty:
                continue
            gdf.to_file(out_gpkg, layer=layer, driver="GPKG",
                        mode="a" if saved else "w")
            saved = True
            log(f"osm: layer '{layer}': {len(gdf)} features")
    finally:
        os.remove(raw)

    if not saved:
        log("osm: no matching features in the AOI")
        return None
    return out_gpkg
