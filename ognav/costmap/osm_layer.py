"""OSM -> semantic raster, registered to the shared GridFrame.


Class values:
    1 = track / road        (model-side: kept as "track")
    2 = background          (fill)
    3 = building            (impassable structures, from multipolygons)
    5 = water               (areal water + buffered waterway lines)

"""

import numpy as np
import pandas as pd
import geopandas as gpd
import rasterio.features

CLASS_TRACK = 1
CLASS_BACKGROUND = 2
CLASS_BUILDING = 4
CLASS_BARRIER = 4
CLASS_WATER = 5

INCLUDE_WETLAND = True
CLASS_WETLAND = CLASS_WATER  # used only if INCLUDE_WETLAND is True

# Total corridor widths in meters, keyed by OSM highway tag.
HIGHWAY_WIDTHS_M = {
    "motorway": 12.0, "motorway_link": 10.0,
    "trunk": 10.0, "trunk_link": 9.0,
    "primary": 9.0, "primary_link": 8.0,
    "secondary": 8.0, "secondary_link": 7.0,
    "tertiary": 7.0, "tertiary_link": 6.0,
    "residential": 6.0, "unclassified": 4.0, "service": 3.0,
    "track": 3.0, "path": 2.0, "footway": 2.0,
    "cycleway": 2.5, "bridleway": 2.5,
}
DEFAULT_HIGHWAY_WIDTH_M = 5.0
# Waterway line widths in meters, by subtype.
WATERWAY_WIDTHS_M = {
    "river": 15.0, "riverbank": 15.0, "canal": 10.0,
    "stream": 4.0, "ditch": 3.0, "drain": 3.0,
}
WATERWAY_LINE_WIDTH_M = 15.0

BARRIER_LINE_WIDTH_M = 2.0  # for fences, walls, hedges, etc.

MIN_CORRIDOR_CELLS = 1.2
# ---------------------------------------------------------------------- #
# Helpers
# ---------------------------------------------------------------------- #
def _read_layer(file_path, layer):
    try:
        gdf = gpd.read_file(file_path, layer=layer)
        return gdf if len(gdf) else None
    except Exception:
        return None


def _ensure_crs(gdf, crs):
    """Reproject to the grid CRS; assume it if the source CRS is missing."""
    if gdf is None:
        return None
    try:
        if gdf.crs is None:
            gdf = gdf.set_crs(crs)
        elif str(gdf.crs) != str(crs):
            gdf = gdf.to_crs(crs)
    except Exception as e:
        print(f"Warning: OSM CRS handling failed ({e}); using as-is.")
    return gdf


def _parse_width_m(value):
    """Best-effort parse of the OSM `width` tag ('4', '4 m', '3;4')."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    try:
        token = str(value).split(";")[0].strip().lower().replace("m", "").strip()
        w = float(token)
        return w if 0.0 < w < 100.0 else None
    except (ValueError, TypeError):
        return None


def _highway_width_m(row):
    w = _parse_width_m(row.get("width")) if "width" in row.index else None
    if w is not None:
        return w
    tag = row.get("highway")
    tag = str(tag).split(";")[0].strip() if tag is not None else ""
    return HIGHWAY_WIDTHS_M.get(tag, DEFAULT_HIGHWAY_WIDTH_M)




def _safe_buffer(geom, dist):
    try:
        g = geom if geom.is_valid else geom.buffer(0)
        return g.buffer(dist) if dist > 0 else g
    except Exception:
        return None


def _col(gdf, name):
    if name not in gdf.columns:
        gdf[name] = pd.NA
    return gdf


# ---------------------------------------------------------------------- #
# Main entry point
# ---------------------------------------------------------------------- #
def osm_reader(file_path, crs, grid_frame, base_value=CLASS_BACKGROUND ):
    """Rasterize OSM features into the grid defined by `grid_frame`.

    Parameters
    ----------
    file_path : path to .gpkg / .osm / .pbf readable by GDAL's OSM driver
    crs       : CRS of the grid (the UTM EPSG the point cloud lives in),
                e.g. "EPSG:32614" or 32614
    grid_frame: ognav.grid_frame.GridFrame (shared with the LiDAR rasters)

    Returns
    -------
    (H, W) uint8 semantic mask in the grid frame.
    """
    if isinstance(crs, (int,)) or (isinstance(crs, str) and crs.isdigit()):
        crs = f"EPSG:{crs}"

    out_shape = grid_frame.shape
    empty = np.full(out_shape, base_value, dtype=np.uint8)

    lines = _ensure_crs(_read_layer(file_path, "lines"), crs)
    polys = _ensure_crs(_read_layer(file_path, "multipolygons"), crs)

    if lines is None and polys is None:
        # Last-resort fallback for raw .osm XML via osmnx.
        try:
            import osmnx as ox
            gdf = ox.features_from_xml(
                file_path, tags={"highway": True, "waterway": True,
                                 "natural": True, "landuse": True,
                                 "building": True})
            gdf = _ensure_crs(gdf, crs)
            geom_type = gdf.geometry.geom_type
            lines = gdf[geom_type.isin(["LineString", "MultiLineString"])]
            polys = gdf[geom_type.isin(["Polygon", "MultiPolygon"])]
        except Exception as e:
            print(f"Warning: failed to read OSM data ({e}).")
            return empty

    # Burn order matters: later shapes overwrite earlier ones. Areas first
    # (water, buildings), water lines next, then roads LAST so a track tagged
    # across a bridge / courtyard stays traversable.
    water_shapes, building_shapes, road_shapes, barrier_shapes = [], [], [], []

    # --- polygon features from the multipolygons layer ------------------- #
    if polys is not None and len(polys):
        polys = _col(_col(_col(_col(polys, "natural"), "landuse"),
                          "waterway"), "building")

        # areal water
        waterway_l = polys["waterway"].astype("string").str.lower()
        # dams/weirs are structures, often the only crossing
        is_water = (
            polys["natural"].astype("string").str.lower().eq("water")
            | (polys["waterway"].notna()
               & ~waterway_l.isin(["dam", "weir", "lock_gate"]))
            | polys["landuse"].astype("string").str.lower()
                  .isin(["reservoir", "basin", "pond"])
        )

        for geom in polys.loc[is_water.fillna(False)].geometry:
            g = _safe_buffer(geom, 0.0)
            if g is not None and not g.is_empty:
                water_shapes.append((g, CLASS_WATER))

        # buildings -> impassable
        is_building = polys["building"].notna()
        for geom in polys.loc[is_building.fillna(False)].geometry:
            g = _safe_buffer(geom, 0.0)
            if g is not None and not g.is_empty:
                building_shapes.append((g, CLASS_BUILDING))

        # optional wetland (default off)
        if INCLUDE_WETLAND:
            is_wetland = polys["natural"].astype("string").str.lower().eq("wetland")
            for geom in polys.loc[is_wetland.fillna(False)].geometry:
                g = _safe_buffer(geom, 0.0)
                if g is not None and not g.is_empty:
                    water_shapes.append((g, CLASS_WETLAND))

    # --- line features ---------------------------------------------------- #
    if lines is not None and len(lines):
        lines = _col(_col(_col(lines, "highway"), "waterway"), "barrier") #add barrier column
        lines = lines[lines.geometry.notna()]
        line_like = lines.geometry.geom_type.isin(
            ["LineString", "MultiLineString"])
        lines = lines[line_like]

        for _, row in lines[lines["waterway"].notna()].iterrows():
            g = _safe_buffer(row.geometry, WATERWAY_LINE_WIDTH_M / 2.0)
            if g is not None and not g.is_empty:
                water_shapes.append((g, CLASS_WATER))

        for _, row in lines[lines["highway"].notna()].iterrows():
            g = _safe_buffer(row.geometry, _highway_width_m(row) / 2.0)
            if g is not None and not g.is_empty:
                road_shapes.append((g, CLASS_TRACK))

        for _, row in lines[lines["barrier"].notna()].iterrows():
            g = _safe_buffer(row.geometry, BARRIER_LINE_WIDTH_M / 2.0)
            if g is not None and not g.is_empty:
                barrier_shapes.append((g, CLASS_BARRIER))

    # Areas first, then roads last (burn-order priority: roads win over water
    # and buildings where tagged to cross them, e.g. bridges).
    shapes = water_shapes + building_shapes + barrier_shapes + road_shapes
    if not shapes:
        return empty

    # Placed with the frame's affine (north-up, no stretching).
    mask = rasterio.features.rasterize(
        shapes,
        out_shape=out_shape,
        transform=grid_frame.transform,
        fill=base_value,
        all_touched=False,
        dtype=np.uint8,
    )
    return mask
