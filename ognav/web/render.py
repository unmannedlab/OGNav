"""Raster layers of a run -> coloured PNG overlays in Web Mercator.

Rasters are warped to EPSG:3857 here so they line up with the web basemap
exactly (UTM grids are rotated relative to it).
"""
import io
import os

import numpy as np
import rasterio
from PIL import Image
from pyproj import Transformer
from rasterio.warp import Resampling, calculate_default_transform, reproject

MAX_PX = 2048
OSM_COLORS = {1: (255, 152, 0), 3: (220, 40, 40), 5: (30, 120, 255)}  # track, building, water

# name: (file in run dir, band(s), colormap, value range or None for 2-98 %, label, unit)
LAYERS = {
    'satellite':       ('sources/image.tif', (1, 2, 3), 'rgb', None, 'Satellite image', ''),
    'height':          ('elevation.tif', 1, 'terrain', None, 'Elevation', 'm'),
    'slope':           ('inputs.tif', 2, 'magma', (0.0, 0.7), 'Slope', 'rad'),
    'intensity':       ('inputs.tif', 3, 'gray', None, 'Lidar intensity', ''),
    'osm':             ('inputs.tif', 4, 'osm', None, 'OpenStreetMap', ''),
    'terrain_costmap': ('terrain_costmap.tif', 1, 'RdYlGn_r', (0.0, 1.0), 'Terrain cost (model)', ''),
    'costmap':         ('costmap.tif', 1, 'RdYlGn_r', (0.0, 1.0), 'Cost', ''),
}
INPUT_LAYERS = ['satellite', 'height', 'slope', 'intensity', 'osm']
COSTMAP_LAYERS = ['costmap', 'terrain_costmap']


def available(run_dir):
    return [n for n, spec in LAYERS.items() if os.path.exists(os.path.join(run_dir, spec[0]))]


def _warp(src, bands, resampling):
    """Bands of an open dataset -> (array (C,H,W), 3857 transform, bounds)."""
    scale = max(1.0, max(src.width, src.height) / MAX_PX)
    tr, w, h = calculate_default_transform(
        src.crs, 'EPSG:3857', src.width, src.height, *src.bounds,
        dst_width=int(src.width / scale), dst_height=int(src.height / scale))
    out = np.full((len(bands), h, w), np.nan, dtype=np.float32)
    for i, b in enumerate(bands):
        reproject(rasterio.band(src, b), out[i], src_transform=src.transform,
                  src_crs=src.crs, dst_transform=tr, dst_crs='EPSG:3857',
                  dst_nodata=np.nan, resampling=resampling)
    x0, y1 = tr * (0, 0)
    x1, y0 = tr * (w, h)
    return out, (x0, y0, x1, y1)


def _colorize(vals, cmap, vrange):
    valid = np.isfinite(vals)
    rgba = np.zeros(vals.shape + (4,), dtype=np.uint8)
    if not valid.any():
        return rgba, (0.0, 0.0)
    if cmap == 'osm':
        cls = np.rint(np.nan_to_num(vals)).astype(int)
        for c, col in OSM_COLORS.items():
            m = valid & (cls == c)
            rgba[m, :3] = col
            rgba[m, 3] = 230
        return rgba, (0.0, 0.0)
    lo, hi = vrange or tuple(np.percentile(vals[valid], [2, 98]))
    t = np.clip((vals - lo) / (hi - lo + 1e-9), 0, 1)
    from matplotlib import colormaps
    rgba[:] = (colormaps[cmap](np.nan_to_num(t)) * 255).astype(np.uint8)
    rgba[~valid, 3] = 0
    return rgba, (float(lo), float(hi))


def render(run_dir, name):
    """-> (png bytes, info dict with bounds [[s, w], [n, e]], range, label)."""
    path, bands, cmap, vrange, label, unit = LAYERS[name]
    bands = bands if isinstance(bands, tuple) else (bands,)
    resampling = Resampling.nearest if cmap == 'osm' else Resampling.bilinear
    with rasterio.open(os.path.join(run_dir, path)) as src:
        arr, (x0, y0, x1, y1) = _warp(src, bands, resampling)
        if cmap == 'rgb' and src.count >= 4:                 # alpha band
            alpha, _ = _warp(src, (4,), Resampling.nearest)
        else:
            alpha = None
    if cmap == 'rgb':
        valid = np.isfinite(arr).all(axis=0)
        rgba = np.zeros(arr.shape[1:] + (4,), dtype=np.uint8)
        rgba[..., :3] = np.clip(np.nan_to_num(arr), 0, 255).transpose(1, 2, 0).astype(np.uint8)
        rgba[..., 3] = np.where(valid & ((alpha[0] > 0) if alpha is not None else True), 255, 0)
        rng = (0.0, 0.0)
    else:
        rgba, rng = _colorize(arr[0], cmap, vrange)
    empty = not (rgba[..., 3] > 0).any()
    buf = io.BytesIO()
    Image.fromarray(rgba, 'RGBA').save(buf, format='PNG')
    to_ll = Transformer.from_crs('EPSG:3857', 'EPSG:4326', always_xy=True)
    w, s = to_ll.transform(x0, y0)
    e, n = to_ll.transform(x1, y1)
    return buf.getvalue(), dict(name=name, label=label, unit=unit, cmap=cmap,
                                range=rng, bounds=[[s, w], [n, e]], empty=empty)


def values_at(run_dir, lat, lon):
    """Raster values of all available layers at a WGS84 point."""
    out = {}
    for name in available(run_dir):
        path, bands, cmap, _, label, unit = LAYERS[name]
        if cmap == 'rgb':
            continue
        with rasterio.open(os.path.join(run_dir, path)) as src:
            x, y = Transformer.from_crs('EPSG:4326', src.crs, always_xy=True).transform(lon, lat)
            row, col = src.index(x, y)
            if not (0 <= row < src.height and 0 <= col < src.width):
                continue
            v = float(next(src.sample([(x, y)], indexes=bands))[0])
            out[name] = dict(label=label, unit=unit, value=v)
    return out
