"""Small coordinate helpers."""
import numpy as np
from pyproj import Transformer


def utm_epsg(lat, lon):
    """WGS84 UTM EPSG code (326xx north / 327xx south) for a position."""
    zone = int((lon + 180.0) // 6.0) + 1
    return (32600 if lat >= 0.0 else 32700) + zone


def transform_bbox(bbox, src_epsg, dst_epsg, n=11):
    """Axis-aligned bbox of `bbox` reprojected (edges densified)."""
    if src_epsg == dst_epsg:
        return tuple(float(v) for v in bbox)
    xmin, ymin, xmax, ymax = bbox
    xs = np.linspace(xmin, xmax, n)
    ys = np.linspace(ymin, ymax, n)
    ex = np.concatenate([xs, xs, np.full(n, xmin), np.full(n, xmax)])
    ey = np.concatenate([np.full(n, ymin), np.full(n, ymax), ys, ys])
    tx, ty = Transformer.from_crs(f"EPSG:{src_epsg}", f"EPSG:{dst_epsg}",
                                  always_xy=True).transform(ex, ey)
    return (float(np.min(tx)), float(np.min(ty)),
            float(np.max(tx)), float(np.max(ty)))
