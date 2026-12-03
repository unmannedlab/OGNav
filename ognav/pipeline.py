"""OGNav pipeline: position + extent -> georeferenced traversability costmap.

    sources (lidar, imagery, OSM) -> input raster -> OGNav model -> costmap

Public lidar is downloaded automatically where a source covers the area
(US, Canada, much of western Europe, parts of Japan, New Zealand, ...; see
ognav/download/lidar/registry.py); otherwise pass your own LAS/LAZ
(docs/lidar_manual_sources.md lists portals to download it by hand).
Satellite imagery (ESRI World Imagery) and OpenStreetMap are downloaded for
any location. Everything is cached in <out_dir>/sources, so re-running
resumes and skips what is already there.
"""
import datetime as dt
import json
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from pyproj import Transformer

from ognav import __version__
from ognav.download.lidar.aoi import AOI

SOURCE_NAMES = {'usgs': 'USGS', 'tx': 'TX', 'ept': 'EPT', 'pc': 'PC', 'ot': 'OT',
                'ca': 'CA', 'noaa': 'NOAA', 'bb': 'BB', 'be': 'BE', 'by': 'BY', 'fr': 'FR', 'ch': 'CH', 'nrw': 'NRW', 'ahn': 'AHN',
                'lu': 'LU', 'vl': 'VL', 'pl': 'PL', 'ea': 'EA', 'scot': 'SCOT', 'jp': 'JP',
                'sp': 'SP', 'flai': 'FLAI', 'csiro': 'CSIRO'}


class NoLidarError(RuntimeError):
    pass


def aoi_corners(lat, lon, extent):
    """Corners (lat, lon) of the square AOI, which is square in its UTM zone
    and therefore turned by the grid convergence on a north-up web map."""
    aoi = AOI.from_center(lon, lat, extent)
    x0, y0, x1, y1 = aoi.bounds_proj
    lons, lats = Transformer.from_crs(aoi.target_crs, "EPSG:4326", always_xy=True).transform(
        [x0, x1, x1, x0], [y0, y0, y1, y1])
    return [[la, lo] for la, lo in zip(lats, lons)]


# ---------------------------------------------------------------------- #
# Lidar
# ---------------------------------------------------------------------- #
def download_lidar(aoi, out_laz, work, sources='auto', max_points=None, log=print):
    """Newest public lidar covering the AOI, cropped to it."""
    from ognav.download.lidar import crop
    from ognav.download.lidar.base import make_session
    from ognav.download.lidar.pipeline import ranked
    from ognav.download.lidar.registry import sources_for

    srcs = sources_for(aoi, cache_dir=os.path.join(work, 'cache'), max_points=max_points)
    if sources != 'auto':
        wanted = {SOURCE_NAMES[s] for s in sources.split(',')}
        srcs = [s for s in srcs if s.name in wanted]
    candidates = ranked(aoi, srcs)
    if not candidates:
        raise NoLidarError(
            "no public lidar covers this location; "
            "pass your own point cloud with --lidar")
    for c in candidates:                       # newest first, fall back on failure
        col = c.collection
        log(f"lidar: {c.source.name} {col.name!r} ({col.acquisition_date}), "
            f"{len(c.assets)} tiles")
        try:
            crop.process(c.assets, aoi, out_laz, session=make_session(),
                         workdir=os.path.join(work, 'lidar_tiles'), max_points=max_points)
            return dict(source=c.source.name, collection=col.name,
                        date=str(col.acquisition_date))
        except Exception as e:
            log(f"lidar: {c.source.name} failed ({e}); trying the next source")
    raise NoLidarError("all lidar sources failed to download")


def crop_user_lidar(files, aoi, out_laz, work, lidar_epsg=None, max_points=None):
    """User LAS/LAZ files -> one cloud cropped to the AOI, in its UTM zone."""
    from ognav.download.lidar import crop
    from ognav.download.lidar.base import Asset
    crop.process([Asset(url=os.path.abspath(f)) for f in files], aoi, out_laz,
                 workdir=os.path.join(work, 'lidar_tiles'),
                 in_srs=f"EPSG:{lidar_epsg}" if lidar_epsg else None,
                 max_points=max_points)
    return dict(source='user', collection=[os.path.basename(f) for f in files], date=None)


def aoi_from_lidar(files, lidar_epsg=None):
    """(lat, lon, extent_m) covering the given LAS/LAZ files."""
    import laspy
    from ognav.las_reader import get_epsg
    xs, ys, epsg = [], [], None
    for f in files:
        with laspy.open(f) as r:
            epsg = lidar_epsg or get_epsg(r)[0]
            if epsg is None:
                raise ValueError(f"{f}: no CRS in the file; pass --lidar-epsg")
            to_ll = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
            lon, lat = to_ll.transform([r.header.mins[0], r.header.maxs[0]],
                                       [r.header.mins[1], r.header.maxs[1]])
            xs += list(lon)
            ys += list(lat)
    lat, lon = (min(ys) + max(ys)) / 2, (min(xs) + max(xs)) / 2
    utm = AOI.from_center(lon, lat, 1.0).target_crs
    tx, ty = Transformer.from_crs("EPSG:4326", utm, always_xy=True).transform(xs, ys)
    return lat, lon, float(max(max(tx) - min(tx), max(ty) - min(ty)))


# ---------------------------------------------------------------------- #
# Pipeline
# ---------------------------------------------------------------------- #
def pick_device(device):
    import torch
    if device == 'auto':
        return 'cuda' if torch.cuda.is_available() else 'cpu'
    return device


def run(lat=None, lon=None, extent=None, out_dir='ognav_output', lidar=None,
        lidar_epsg=None, image=None, osm=None, no_osm=False, resolution=2.0,
        device='auto', lidar_source='auto', max_points=40_000_000,
        inputs_only=False, weights=None, log=print, on_stage=None):
    """Build the costmap for a square AOI and write it to out_dir.

    lidar: list of LAS/LAZ files (required where no public lidar covers the
    area). Without lat/lon the AOI is the extent of these files. on_stage(name, info) is called as
    steps finish: aoi, imagery, osm, lidar, inputs, model, done.
    """
    stage = on_stage or (lambda name, info=None: None)
    from ognav.download.imagery import fetch_imagery
    from ognav.download.osm import fetch_osm
    from ognav.export import save_costmaps, save_inputs
    from ognav.raster import build_inputs

    if lat is None or lon is None:
        if not lidar:
            raise ValueError("give --lat/--lon, or --lidar files to take the area from")
        lat, lon, ext = aoi_from_lidar(lidar, lidar_epsg)
        extent = extent or ext
    if not extent:
        raise ValueError("give --extent (meters)")

    aoi = AOI.from_center(lon, lat, extent)
    epsg = aoi.target_crs.to_epsg()
    src = os.path.join(out_dir, 'sources')
    os.makedirs(src, exist_ok=True)
    log(f"AOI: ({lat:.6f}, {lon:.6f}), {extent:.0f} m square, EPSG:{epsg}")
    stage('aoi', dict(lat=lat, lon=lon, extent=extent, epsg=epsg,
                      bounds_wgs84=list(aoi.bounds_wgs84),
                      corners=aoi_corners(lat, lon, extent)))

    laz = os.path.join(src, 'lidar.laz')
    lidar_info_path = os.path.join(src, 'lidar.json')
    tif = image or os.path.join(src, 'image.tif')
    gpkg = osm or os.path.join(src, 'osm.gpkg')

    def get_image():
        if not os.path.exists(tif):
            fetch_imagery(aoi.bounds_proj, epsg, tif + '.part.tif', log=log)
            os.replace(tif + '.part.tif', tif)
        stage('imagery', tif)

    def get_osm():
        if not (no_osm or os.path.exists(gpkg) or os.path.exists(gpkg + '.none')):
            try:
                if fetch_osm(aoi.bounds_proj, epsg, gpkg, log=log) is None:
                    open(gpkg + '.none', 'w').close()       # no OSM features here
            except Exception as e:
                log(f"osm: failed, continuing without it ({e})")
        stage('osm', gpkg if os.path.exists(gpkg) and not no_osm else None)

    # imagery and OSM come from other hosts: fetch them during the lidar step
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(get_image), pool.submit(get_osm)]
        if os.path.exists(laz) and os.path.exists(lidar_info_path):
            log("lidar: using cached sources/lidar.laz")
            with open(lidar_info_path) as f:
                lidar_info = json.load(f)
        else:
            lidar_info = (crop_user_lidar(lidar, aoi, laz, src, lidar_epsg, max_points)
                          if lidar else
                          download_lidar(aoi, laz, src, lidar_source, max_points, log))
            with open(lidar_info_path, 'w') as f:
                json.dump(lidar_info, f, indent=2)
        stage('lidar', lidar_info)
        for j in jobs:
            j.result()

    osm_path = gpkg if os.path.exists(gpkg) and not no_osm else None
    log(f"inputs: rasterizing at {resolution} m/cell")
    input_map, image_pil, frame, elevation = build_inputs(laz, tif, osm_path, epsg, resolution)
    for p in save_inputs(out_dir, frame, epsg, input_map, elevation):
        log(f"wrote {p}")
    stage('inputs', list(frame.shape))
    if max(frame.shape) > 1280:
        log(f"note: {frame.shape[1]}x{frame.shape[0]} cells; the model runs at "
            f"1024x1024 (trained on ~2 km tiles at ~2 m), larger areas lose detail")

    costmap = terrain = None
    used_device = None
    if not inputs_only:
        from ognav.costmap.generate import DEFAULT_WEIGHTS, costmap_gen, release_model
        used_device = pick_device(device)
        log(f"costmap: running the model on {used_device}")
        stage('model', used_device)
        try:
            costmap, terrain = costmap_gen(input_map, image_pil, used_device,
                                           weights or DEFAULT_WEIGHTS)
        except Exception as e:
            if used_device == 'cpu' or 'out of memory' not in str(e).lower():
                raise
            log("costmap: GPU out of memory, retrying on the CPU")
            release_model()
            used_device = 'cpu'
            costmap, terrain = costmap_gen(input_map, image_pil, 'cpu',
                                           weights or DEFAULT_WEIGHTS)

    meta = dict(
        ognav_version=__version__,
        created=dt.datetime.now().isoformat(timespec='seconds'),
        center=dict(lat=lat, lon=lon), extent_m=extent, epsg=epsg,
        resolution_m=resolution, shape=list(frame.shape),
        transform=list(frame.transform)[:6],
        bounds=[frame.org_x, frame.org_y, frame.org_x + frame.width * frame.res, frame.top_y],
        device=used_device,
        sources=dict(lidar=lidar_info,
                     imagery='user' if image else 'ESRI World Imagery',
                     osm=None if osm_path is None else
                     ('user' if osm else 'OpenStreetMap contributors (ODbL)')),
    )
    for p in save_costmaps(out_dir, frame, epsg, costmap, terrain, meta):
        log(f"wrote {p}")
    stage('done', meta)
    return dict(costmap=costmap, terrain=terrain, input_map=input_map,
                frame=frame, epsg=epsg, meta=meta)


def to_lonlat(frame, epsg, row, col):
    """Grid cell centre -> (lon, lat); handy when using the arrays."""
    x, y = frame.grid_to_utm(np.asarray(row), np.asarray(col))
    return Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True).transform(x, y)
