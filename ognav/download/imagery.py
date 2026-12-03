#!/usr/bin/env python3
"""ESRI World Imagery tiles for a UTM bbox -> north-up GeoTIFF (RGB + alpha).

Pixel size is at least min_pixel_m and coarse enough for <= max_px pixels;
the tile zoom is the coarsest that resolves it. Where ESRI has no imagery at
that zoom (it then serves grey "Map data not yet available" tiles, common in
rural areas), its tilemap service is asked which tiles exist: the zoom steps
down while most tiles are missing, and any tile still missing is filled by
enlarging the nearest coarser tile that exists.
"""
import io
import math
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import rasterio
import requests
from affine import Affine
from PIL import Image
from pyproj import CRS, Transformer
from rasterio.transform import from_bounds
from rasterio.warp import reproject, Resampling

from ognav.geo import transform_bbox
from ognav.download.http import request_with_retry

TILE_URL = ("https://services.arcgisonline.com/ArcGIS/rest/services/"
            "World_Imagery/MapServer/tile/{z}/{y}/{x}")
TILEMAP_URL = ("https://services.arcgisonline.com/ArcGIS/rest/services/"
               "World_Imagery/MapServer/tilemap/{z}/{y}/{x}/{h}/{w}")
TILE_PX = 256
RES0 = 156543.03392804097            # Web Mercator m/px at zoom 0 (equator)
ORIGIN_SHIFT = math.pi * 6378137.0
MAX_ZOOM = 18
MAX_FAILED_FRACTION = 0.2            # more failed tiles than this -> error
MAX_ZOOM_DROP = 6                    # how far below the wanted zoom to look
TILEMAP_CHUNK = 32


def _missing_tiles(session, z, x0, y0, x1, y1):
    """Tiles in the range that ESRI has no imagery for at zoom z, from its
    tilemap service. Tiles it cannot answer for are assumed to exist."""
    missing = set()
    for ty in range(y0, y1 + 1, TILEMAP_CHUNK):
        for tx in range(x0, x1 + 1, TILEMAP_CHUNK):
            w, h = min(TILEMAP_CHUNK, x1 - tx + 1), min(TILEMAP_CHUNK, y1 - ty + 1)
            try:
                r = session.get(TILEMAP_URL.format(z=z, y=ty, x=tx, h=h, w=w), timeout=20)
                j = r.json()
                loc, data = j["location"], j["data"]
                if not j.get("valid", True):
                    continue
                for i, v in enumerate(data):
                    if not v:
                        missing.add((loc["left"] + i % loc["width"],
                                     loc["top"] + i // loc["width"]))
            except Exception:
                continue
    return {t for t in missing if x0 <= t[0] <= x1 and y0 <= t[1] <= y1}


def _fallback_tile(session, z, x, y, min_zoom, cache):
    """Tile (z, x, y) cut from the nearest coarser tile that exists and
    enlarged to 256 px, or None."""
    for k in range(1, z - min_zoom + 1):
        pz, px, py = z - k, x >> k, y >> k
        if (pz, px, py) not in cache:
            ok = not _missing_tiles(session, pz, px, py, px, py)
            cache[(pz, px, py)] = _download_tile(session, pz, px, py) if ok else None
        parent = cache[(pz, px, py)]
        if parent is None:
            continue
        size = TILE_PX >> k
        if size < 1:
            return None
        ox, oy = (x - (px << k)) * size, (y - (py << k)) * size
        crop = Image.fromarray(parent[oy:oy + size, ox:ox + size])
        return np.asarray(crop.resize((TILE_PX, TILE_PX), Image.BILINEAR))
    return None


def _pick_zoom(pixel_m, lat):
    """Coarsest zoom whose ground resolution at `lat` is <= pixel_m."""
    ground0 = RES0 * math.cos(math.radians(lat))
    z = math.ceil(math.log2(ground0 / pixel_m))
    return max(1, min(MAX_ZOOM, z))


def _download_tile(session, z, x, y, timeout=20):
    """One XYZ tile as an RGB uint8 array, or None on failure (429/5xx are
    retried with backoff first)."""
    try:
        r = request_with_retry(session, "GET", TILE_URL.format(z=z, x=x, y=y),
                               waits=(2, 4, 8, 16, 32), timeout=timeout)
        if r.status_code == 200:
            return np.asarray(Image.open(io.BytesIO(r.content)).convert('RGB'))
    except Exception:
        pass
    return None


def fetch_imagery(bounds, epsg, out_path, min_pixel_m=0.3, max_px=8192,
                  buffer_tiles=1, workers=4, log=print):
    """Write a GeoTIFF of `bounds` (xmin, ymin, xmax, ymax in EPSG `epsg`)."""
    xmin, ymin, xmax, ymax = bounds
    pixel_m = max(min_pixel_m, max(xmax - xmin, ymax - ymin) / max_px)

    lon_c, lat_c = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True) \
        .transform((xmin + xmax) / 2, (ymin + ymax) / 2)
    zoom = _pick_zoom(pixel_m, lat_c)

    mx0, my0, mx1, my1 = transform_bbox(bounds, epsg, 3857)

    def tile_range(z):
        """Tiles covering the bbox in Web Mercator (+ buffer) at zoom z."""
        tile_m = TILE_PX * RES0 / (2 ** z)
        n = 2 ** z

        def clamp(v):
            return max(0, min(n - 1, v))

        return (clamp(int(math.floor((mx0 - buffer_tiles * tile_m + ORIGIN_SHIFT) / tile_m))),
                clamp(int(math.floor((ORIGIN_SHIFT - (my1 + buffer_tiles * tile_m)) / tile_m))),
                clamp(int(math.floor((mx1 + buffer_tiles * tile_m + ORIGIN_SHIFT) / tile_m))),
                clamp(int(math.floor((ORIGIN_SHIFT - (my0 - buffer_tiles * tile_m)) / tile_m))))

    with requests.Session() as session, ThreadPoolExecutor(workers) as pool:
        # Step down while ESRI has no imagery for most of the area at this zoom.
        wanted, min_zoom = zoom, max(1, zoom - MAX_ZOOM_DROP)
        while True:
            x0, y0, x1, y1 = tile_range(zoom)
            missing = _missing_tiles(session, zoom, x0, y0, x1, y1)
            total = (x1 - x0 + 1) * (y1 - y0 + 1)
            if len(missing) <= total / 2 or zoom <= min_zoom:
                break
            zoom -= 1
        if zoom != wanted:
            log(f"imagery: no zoom-{wanted} imagery here, using zoom {zoom} "
                f"(~{RES0 * math.cos(math.radians(lat_c)) / 2 ** zoom:.1f} m/px source)")
        res = RES0 / (2 ** zoom)
        tile_m = TILE_PX * res
        nx, ny = x1 - x0 + 1, y1 - y0 + 1
        log(f"imagery: {pixel_m:.2f} m/px, zoom {zoom}, {nx * ny} tiles")

        # Download (threaded) and stitch the Web Mercator mosaic; tiles ESRI
        # lacks at this zoom come from coarser ones.
        mosaic = np.zeros((ny * TILE_PX, nx * TILE_PX, 3), dtype=np.uint8)
        coords = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
        parents = {}

        def get(c):
            if c in missing:
                return _fallback_tile(session, zoom, *c, max(1, zoom - MAX_ZOOM_DROP), parents)
            return _download_tile(session, zoom, *c)

        failed = 0
        for (x, y), img in zip(coords, pool.map(get, coords)):
            if img is None or img.shape[:2] != (TILE_PX, TILE_PX):
                failed += 1
                continue
            r, c = (y - y0) * TILE_PX, (x - x0) * TILE_PX
            mosaic[r:r + TILE_PX, c:c + TILE_PX] = img
    if missing:
        log(f"imagery: {len(missing)}/{len(coords)} tiles filled from coarser zooms")
    if failed > MAX_FAILED_FRACTION * len(coords):
        raise RuntimeError(f"imagery: {failed}/{len(coords)} tiles failed "
                           f"(no internet?)")
    if failed:
        log(f"imagery: {failed}/{len(coords)} tiles failed, left black")

    src_transform = Affine(res, 0, -ORIGIN_SHIFT + x0 * tile_m,
                           0, -res, ORIGIN_SHIFT - y0 * tile_m)

    # Reproject the mosaic onto the north-up UTM grid.
    width_px = max(1, int(round((xmax - xmin) / pixel_m)))
    height_px = max(1, int(round((ymax - ymin) / pixel_m)))
    dst_transform = from_bounds(xmin, ymin, xmax, ymax, width_px, height_px)
    dst_crs = CRS.from_epsg(epsg)
    dst = np.zeros((3, height_px, width_px), dtype=np.uint8)
    for b in range(3):
        reproject(source=mosaic[:, :, b], destination=dst[b],
                  src_transform=src_transform, src_crs=CRS.from_epsg(3857),
                  dst_transform=dst_transform, dst_crs=dst_crs,
                  resampling=Resampling.bilinear)
    alpha = (dst.sum(axis=0) > 0).astype(np.uint8) * 255

    profile = dict(driver="GTiff", height=height_px, width=width_px, count=4,
                   dtype="uint8", crs=dst_crs, transform=dst_transform,
                   tiled=True, compress="deflate", predictor=2)
    with rasterio.open(out_path, "w", **profile) as ds:
        ds.write(dst, [1, 2, 3])
        ds.write(alpha, 4)
    log(f"imagery: wrote {out_path} ({width_px}x{height_px})")
    return out_path
