"""LiDAR point cloud -> (H, W, 4) model input in a GridFrame.

Channels [height, slope (rad), intensity, OSM class], north-up. Empty cells
get the per-channel max (the distribution the model was trained on).
"""

import numpy as np
import open3d
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

from ognav.costmap import osm_layer
from ognav.grid_frame import GridFrame


# ---------------------------------------------------------------------- #
# Point cloud helpers
# ---------------------------------------------------------------------- #
def pc2voxel(pc_color, cmap_res):
    """Voxel-downsample and estimate normals. Returns an Open3D cloud or None."""
    pc = open3d.geometry.PointCloud()
    pc.points = open3d.utility.Vector3dVector(
        pc_color[:, 0:3].astype(np.float64))

    colors = np.zeros((pc_color.shape[0], 3), dtype=np.float64)
    colors[:, 0] = pc_color[:, 3] / 65535.0 * 255.0      # intensity
    colors[:, 2] = pc_color[:, 3] / 65535.0 * 255.0
    if pc_color.shape[1] > 4:
        colors[:, 1] = pc_color[:, 4]                    # optional extra channel
    pc.colors = open3d.utility.Vector3dVector(colors / 255.0)

    try:
        downpc = pc.voxel_down_sample(voxel_size=0.25 * cmap_res)
        if len(downpc.points) == 0:
            raise RuntimeError("empty after downsampling")
    except RuntimeError:
        print("voxel not processed; falling back to full cloud")
        downpc = pc

    downpc.estimate_normals(
        search_param=open3d.geometry.KDTreeSearchParamHybrid(
            radius=cmap_res, max_nn=30))
    return downpc


# ---------------------------------------------------------------------- #
# Main entry point
# ---------------------------------------------------------------------- #
def height_profile(point_org, cmap_res, epsg_code, osm_file, return_elevation=False):
    """Rasterize a UTM point cloud into the 4-channel model input.

    Parameters
    ----------
    point_org : (N, >=4) array, columns [x(easting), y(northing), z, intensity, ...]
                in the metric CRS given by epsg_code.
    cmap_res  : cell size in meters (float; sub-meter supported).
    epsg_code : EPSG of the coordinates (used for OSM reprojection).
    osm_file  : path to OSM data, or None.

    Returns
    -------
    (cat, frame) where
        cat   : (H, W, 4) float32 [height, slope, intensity, OSM], north-up
        frame : GridFrame — the shared georeference for everything downstream
    Returns ('False', None) if the cloud could not be processed.
    With return_elevation, also the true mean elevation per cell (m, NaN
    where there are no returns): the height channel encodes depressions
    for the model (see below), so it is not a plain elevation map.
    """
    pts = np.asarray(point_org, dtype=np.float64).copy()

    # --- Z outlier filter FIRST, so the extent is computed on clean data --- #
    z = pts[:, 2]
    z_mean, z_std = float(np.mean(z)), float(np.std(z))
    keep = (z >= z_mean - 3.0 * z_std) & (z <= z_mean + 3.0 * z_std)
    pts = pts[keep]
    if len(pts) == 0:
        return "False", None

    # Z outliers are dropped above, before the frame is sized.
    # Origin snapped to a global lattice: re-runs share cell boundaries.
    frame = GridFrame.from_points(pts[:, 0], pts[:, 1], cmap_res, snap=True)
    H, W = frame.shape

    # OSM channel, rasterized in the same frame
    if osm_file is not None:
        semantic = osm_layer.osm_reader(osm_file, epsg_code, frame)
    else:
        semantic = np.full((H, W), osm_layer.CLASS_BACKGROUND,
                           dtype=np.uint8)

    print("Processing Pointcloud")
    pcd = pc2voxel(pts, cmap_res)
    print("Normals Estimated")

    xyz = np.asarray(pcd.points)
    intensity = np.asarray(pcd.colors)[:, 0]
    normals_z = np.abs(np.asarray(pcd.normals)[:, 2])

    # --- Bin directly into the north-up frame ----------------------------- #
    rows, cols = frame.utm_to_grid(xyz[:, 0], xyz[:, 1])
    valid = (rows >= 0) & (rows < H) & (cols >= 0) & (cols < W)
    rows, cols = rows[valid], cols[valid]

    slope_vals = np.arccos(np.clip(normals_z[valid], -1.0, 1.0))

    height_map = np.zeros((H, W), dtype=np.float32)
    intensity_map = np.zeros((H, W), dtype=np.float32)
    slope_map = np.zeros((H, W), dtype=np.float32)
    map_count = np.zeros((H, W), dtype=np.int32)

    np.add.at(height_map, (rows, cols), xyz[valid, 2].astype(np.float32))
    np.add.at(intensity_map, (rows, cols), intensity[valid].astype(np.float32))
    np.add.at(slope_map, (rows, cols), slope_vals.astype(np.float32))
    np.add.at(map_count, (rows, cols), 1)

    observed = map_count > 0
    denom = np.maximum(map_count, 1).astype(np.float32)
    height_map /= denom
    intensity_map /= denom
    slope_map /= denom

    # Same intensity inversion as before.
    intensity_map = np.abs(intensity_map - float(np.max(intensity_map)))

    elevation = np.where(observed, height_map, np.nan).astype(np.float32)

    # Negative obstacles (as trained): flat cells below the median flat
    # height get the median added, so depressions stand out to the model.
    plain = observed & (slope_map < 0.1)
    if np.any(plain):
        median_height = float(np.median(height_map[plain]))
        negative_obs = plain & (height_map < median_height)
        height_map[negative_obs] += median_height

    # Empty cells -> per-channel max (unchanged contract with the model).
    if np.any(observed):
        height_map[~observed] = float(height_map[observed].max())
        intensity_map[~observed] = float(intensity_map[observed].max())
        slope_map[~observed] = float(slope_map[observed].max())

    cat = np.zeros((H, W, 4), dtype=np.float32)
    cat[:, :, 0] = height_map
    cat[:, :, 1] = slope_map
    cat[:, :, 2] = intensity_map
    cat[:, :, 3] = semantic.astype(np.float32)

    return (cat, frame, elevation) if return_elevation else (cat, frame)