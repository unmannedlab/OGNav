"""Point cloud / image -> the costmap grid frame."""
import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from pyproj import CRS, Transformer
from rasterio.warp import calculate_default_transform, reproject, Resampling

from ognav.costmap import input_gen
from ognav.las_reader import reader

Image.MAX_IMAGE_PIXELS = None
MAX_TIFF_PIXELS = 8192  # cap on the warped satellite image's largest side

LAS_UNITS = {'metre': 1.0, 'US survey foot': 1200.0 / 3937.0, 'foot': 0.3048}


def load_points(path, utm_epsg, src_epsg=None):
    """LAS/LAZ -> (N, 5) [x, y, z, intensity, class] in UTM meters."""
    points, epsg, unit = reader(path)
    epsg = src_epsg or epsg
    if epsg is None:
        raise ValueError(f"{path}: no CRS in the file; pass --lidar-epsg")
    if src_epsg:
        unit = CRS.from_epsg(src_epsg).axis_info[0].unit_name
    if unit not in LAS_UNITS:
        raise ValueError(f"{path}: unsupported unit {unit!r}")
    points = np.asarray(points, dtype=np.float64)
    points[:, 2] *= LAS_UNITS[unit]                        # heights to meters
    if int(epsg) != int(utm_epsg):                         # x/y: reprojection
        points[:, 0], points[:, 1] = Transformer.from_crs(
            CRS.from_epsg(int(epsg)), CRS.from_epsg(int(utm_epsg)),
            always_xy=True).transform(points[:, 0], points[:, 1])
    return points


def build_inputs(lidar_path, image_path, osm_path, utm_epsg, resolution):
    """-> (input_map (H,W,4), image (PIL, same frame), GridFrame, elevation (H,W))."""
    points = load_points(lidar_path, utm_epsg)
    out = input_gen.height_profile(points, resolution, utm_epsg, osm_path,
                                   return_elevation=True)
    if isinstance(out[0], str):
        raise RuntimeError("point cloud could not be processed")
    input_map, frame, elevation = out
    return input_map, warp_tiff_to_frame(image_path, frame, utm_epsg), frame, elevation


def warp_tiff_to_frame(image_path, grid_frame, target_crs):
    """Reproject + resample the satellite image into the grid frame: the
    pixel lattice is an integer subdivision of the costmap cells, so image
    pixels and LiDAR cells line up exactly. Returns a PIL image.
    """
    if str(target_crs).isdigit():
        target_crs = f"EPSG:{target_crs}"

    with rasterio.open(image_path) as src:
        # Native resolution of the source in the target CRS.
        try:
            t, _, _ = calculate_default_transform(
                src.crs, target_crs, src.width, src.height, *src.bounds)
            native_res = min(abs(t.a), abs(t.e))
        except Exception:
            native_res = grid_frame.res

        # Integer subdivision of the cell size, capped for memory.
        up = max(1, int(round(grid_frame.res / max(native_res, 1e-6))))
        while max(grid_frame.height, grid_frame.width) * up > MAX_TIFF_PIXELS and up > 1:
            up -= 1
        dst_res = grid_frame.res / up
        dst_h = grid_frame.height * up
        dst_w = grid_frame.width * up
        dst_transform = Affine(dst_res, 0.0, grid_frame.org_x,
                               0.0, -dst_res, grid_frame.top_y)

        n_bands = min(src.count, 3)
        dst = np.zeros((n_bands, dst_h, dst_w), dtype=np.float32)
        for b in range(1, n_bands + 1):
            reproject(
                source=rasterio.band(src, b),
                destination=dst[b - 1],
                src_transform=src.transform,
                src_crs=src.crs,
                dst_transform=dst_transform,
                dst_crs=target_crs,
                resampling=Resampling.bilinear,
            )

    # To uint8 (percentile stretch handles uint16 / float sources).
    lo = np.percentile(dst, 2)
    hi = np.percentile(dst, 98)
    img8 = (np.clip((dst - lo) / (hi - lo + 1e-6), 0, 1) * 255).astype(np.uint8)

    if n_bands == 3:
        return Image.fromarray(np.transpose(img8, (1, 2, 0)))
    return Image.fromarray(img8[0])
