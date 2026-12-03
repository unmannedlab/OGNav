"""Write costmaps and inputs as GeoTIFF + .npy (+ PNG preview, metadata)."""
import json
import os

import numpy as np
import rasterio
from rasterio.crs import CRS

INPUT_BANDS = ('height_m', 'slope_rad', 'intensity', 'osm_class')


def write_geotiff(path, array, frame, epsg, band_names=None):
    """(H,W) or (H,W,C) float array -> north-up float32 GeoTIFF."""
    arr = np.asarray(array, dtype=np.float32)
    arr = arr[None] if arr.ndim == 2 else np.moveaxis(arr, 2, 0)
    profile = dict(driver='GTiff', height=arr.shape[1], width=arr.shape[2],
                   count=arr.shape[0], dtype='float32', crs=CRS.from_epsg(epsg),
                   transform=frame.transform, compress='deflate', tiled=True)
    with rasterio.open(path, 'w', **profile) as ds:
        ds.write(arr)
        for i, name in enumerate(band_names or [], start=1):
            ds.set_band_description(i, name)


def write_preview(path, costmap):
    """Colour PNG of a [0,1] costmap (green = cheap, red = expensive)."""
    try:
        from matplotlib import colormaps
        rgb = colormaps['RdYlGn_r'](np.clip(costmap, 0, 1))[:, :, :3]
    except ImportError:
        rgb = np.repeat(np.clip(costmap, 0, 1)[:, :, None], 3, axis=2)
    from PIL import Image
    Image.fromarray((rgb * 255).astype(np.uint8)).save(path)


def _both(out_dir, name, arr, frame, epsg, bands=None):
    np.save(os.path.join(out_dir, name + '.npy'), np.asarray(arr, dtype=np.float32))
    write_geotiff(os.path.join(out_dir, name + '.tif'), arr, frame, epsg, bands)
    return [os.path.join(out_dir, name + '.tif'), os.path.join(out_dir, name + '.npy')]


def save_inputs(out_dir, frame, epsg, input_map, elevation=None):
    """Model input raster, plus the true elevation (m, NaN = no returns)."""
    os.makedirs(out_dir, exist_ok=True)
    written = _both(out_dir, 'inputs', input_map, frame, epsg, INPUT_BANDS)
    if elevation is not None:
        written += _both(out_dir, 'elevation', elevation, frame, epsg, ['elevation_m'])
    return written


def save_costmaps(out_dir, frame, epsg, costmap, terrain, meta):
    """Costmaps (if any) + metadata.json. Returns the paths written."""
    written = []
    if costmap is not None:
        written += _both(out_dir, 'costmap', costmap, frame, epsg, ['cost'])
        written += _both(out_dir, 'terrain_costmap', terrain, frame, epsg, ['cost'])
        write_preview(os.path.join(out_dir, 'costmap.png'), costmap)
        written.append(os.path.join(out_dir, 'costmap.png'))
    with open(os.path.join(out_dir, 'metadata.json'), 'w') as f:
        json.dump(meta, f, indent=2, default=str)
    return written + [os.path.join(out_dir, 'metadata.json')]
