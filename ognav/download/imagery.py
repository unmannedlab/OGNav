#!/usr/bin/env python3
"""ESRI World Imagery tiles for a UTM bbox -> north-up GeoTIFF (RGB + alpha).

Pixel size is at least min_pixel_m and coarse enough for <= max_px pixels;
the tile zoom is the coarsest that resolves it.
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
TILE_PX = 256
RES0 = 156543.03392804097            # Web Mercator m/px at zoom 0 (equator)
ORIGIN_SHIFT = math.pi * 6378137.0
MAX_ZOOM = 18
MAX_FAILED_FRACTION = 0.2            # more failed tiles than this -> error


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

    # Tile range covering the bbox in Web Mercator (+ buffer).
    mx0, my0, mx1, my1 = transform_bbox(bounds, epsg, 3857)
    res = RES0 / (2 ** zoom)
    tile_m = TILE_PX * res
    n = 2 ** zoom

    def clamp(v):
        return max(0, min(n - 1, v))

    x0 = clamp(int(math.floor((mx0 - buffer_tiles * tile_m + ORIGIN_SHIFT) / tile_m)))
    x1 = clamp(int(math.floor((mx1 + buffer_tiles * tile_m + ORIGIN_SHIFT) / tile_m)))
    y0 = clamp(int(math.floor((ORIGIN_SHIFT - (my1 + buffer_tiles * tile_m)) / tile_m)))
    y1 = clamp(int(math.floor((ORIGIN_SHIFT - (my0 - buffer_tiles * tile_m)) / tile_m)))
    nx, ny = x1 - x0 + 1, y1 - y0 + 1
    log(f"imagery: {pixel_m:.2f} m/px, zoom {zoom}, {nx * ny} tiles")

    # Download (threaded) and stitch the Web Mercator mosaic.
    mosaic = np.zeros((ny * TILE_PX, nx * TILE_PX, 3), dtype=np.uint8)
    coords = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
    failed = 0
    with requests.Session() as session, ThreadPoolExecutor(workers) as pool:
        tiles = pool.map(lambda c: _download_tile(session, zoom, *c), coords)
        for (x, y), img in zip(coords, tiles):
            if img is None or img.shape[:2] != (TILE_PX, TILE_PX):
                failed += 1
                continue
            r, c = (y - y0) * TILE_PX, (x - x0) * TILE_PX
            mosaic[r:r + TILE_PX, c:c + TILE_PX] = img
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
