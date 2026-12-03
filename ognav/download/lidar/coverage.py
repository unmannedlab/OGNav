"""Rough map of where public lidar can be downloaded automatically, one
outline per source, for the web interface's "Lidar coverage" overlay.

    python -m ognav.download.lidar.coverage [out.geojson]

writes ognav/web/static/lidar_coverage.geojson by default. The outlines are
simplified to about 300 m and are a guide only: the download step queries
each source for the exact area. Sources and how their outline is made:

    USGS 3DEP (USGS, EPT, PC)   union of the 3DEP EPT boundaries
                                (hobuinc/usgs-lidar resources.geojson)
    CA  CanElevation            union of NRCan's lidar project footprints
    OT  OpenTopography          each OTLAS dataset's own footprint
    JP  Japan point clouds      the 1:5,000 map sheets (3 x 4 km) that have
                                folders in the buckets
    SP  São Paulo               the EPT's bounds
    CSIRO                       the tiles named in each collection's file list
    FLAI Wallonia               the tile boxes of the Flai datasets (partial)
    others (national/state)     the country or state outline (Natural Earth),
                                as these programmes cover the whole territory

NOAA coastal lidar is left out: its dataset extents are bounding boxes that
would overstate it, and on US coasts it is mostly inside 3DEP anyway.
Rebuild after adding a source or every few months (OpenTopography and Japan
grow).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import requests
from pyproj import Transformer
from shapely.geometry import box, mapping, shape
from shapely.ops import transform as shp_transform, unary_union

DEFAULT_OUT = os.path.join(os.path.dirname(__file__), "..", "..", "web", "static",
                           "lidar_coverage.geojson")
USGS_BOUNDARIES = ("https://raw.githubusercontent.com/hobuinc/usgs-lidar/master/"
                   "boundaries/resources.geojson")
CANADA_PROJECTS = ("https://canelevation-lidar-point-clouds.s3-ca-central-1.amazonaws.com/"
                   "pointclouds_nuagespoints/Index_LiDARprojects_projetslidar.zip")
NE = "https://naciscdn.org/naturalearth/10m/cultural/"
SIMPLIFY_DEG = 0.003          # ~300 m
DECIMALS = 4

# (source code, label, Natural Earth filter): admin-0 by ISO a3, or admin-1
# by field and value, clipped to the source's region box.
TERRITORIES = [
    ("FR", "IGN LiDAR HD (France)", ("adm0", "FRA")),
    ("CH", "swisstopo (Switzerland)", ("adm0", "CHE")),
    ("AHN", "AHN (Netherlands)", ("adm0", "NLD")),
    ("LU", "Lidar 2024 (Luxembourg)", ("adm0", "LUX")),
    ("PL", "GUGiK (Poland)", ("adm0", "POL")),
    ("EA", "Environment Agency (England)", ("adm1", "geonunit", "England")),
    ("SCOT", "Scottish lidar", ("adm1", "geonunit", "Scotland")),
    ("VL", "DHMV (Flanders)", ("adm1", "geonunit", "Flemish Region")),
    ("NRW", "Geobasis NRW (Germany)", ("adm1", "name", "Nordrhein-Westfalen")),
    ("BB", "LGB Brandenburg (Germany)", ("adm1", "name", "Brandenburg")),
    ("BE", "Berlin ALS 2021 (Germany)", ("adm1", "name", "Berlin")),
    ("BY", "LDBV Bavaria (Germany)", ("adm1", "name", "Bayern")),
    ("FLAI", "Flai Open LiDAR: Denmark", ("adm0", "DNK")),
    ("FLAI", "Flai Open LiDAR: Finland", ("adm0", "FIN")),
    ("FLAI", "Flai Open LiDAR: Estonia", ("adm0", "EST")),
    ("FLAI", "Flai Open LiDAR: Latvia", ("adm0", "LVA")),
    ("FLAI", "Flai Open LiDAR: Lithuania", ("adm0", "LTU")),
    ("FLAI", "Flai Open LiDAR: Slovenia", ("adm0", "SVN")),
    ("FLAI", "Flai Open LiDAR: Spain", ("adm0", "ESP")),
    ("FLAI", "Flai Open LiDAR: Saxony", ("adm1", "name", "Sachsen")),
]


def _session():
    s = requests.Session()
    s.headers["User-Agent"] = "lidar-fetch/1.0"
    return s


def _cached(session, url, cache_dir):
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, url.rstrip("/").split("/")[-1])
    if not os.path.exists(path):
        r = session.get(url, timeout=300)
        r.raise_for_status()
        with open(path + ".part", "wb") as f:
            f.write(r.content)
        os.replace(path + ".part", path)
    return path


def _clean(geom):
    geom = geom if geom.is_valid else geom.buffer(0)
    return geom.simplify(SIMPLIFY_DEG, preserve_topology=True)


def usgs(session, cache_dir, log):
    with open(_cached(session, USGS_BOUNDARIES, cache_dir)) as f:
        feats = json.load(f)["features"]
    geoms = [_clean(shape(f["geometry"])) for f in feats if f.get("geometry")]
    log(f"USGS 3DEP: {len(geoms)} projects")
    return unary_union(geoms)


def canada(session, cache_dir, log):
    import geopandas as gpd
    path = _cached(session, CANADA_PROJECTS, cache_dir)
    gdf = gpd.read_file(f"zip://{os.path.abspath(path)}").to_crs(4326)
    log(f"CanElevation: {len(gdf)} projects")
    return unary_union([_clean(g) for g in gdf.geometry if g is not None])


def opentopography(session, log):
    from .opentopography import CATALOG, DATASET_PREFIX, _footprint
    r = session.get(CATALOG, timeout=300, params={
        "productFormat": "PointCloud", "minx": -180, "miny": -90, "maxx": 180, "maxy": 90,
        "detail": "true", "outputFormat": "json", "include_federated": "false"})
    r.raise_for_status()
    out = []
    for d in r.json().get("Datasets", []):
        ds = d.get("Dataset", {})
        ident = (ds.get("identifier") or {}).get("value", "")
        if not ident.startswith(DATASET_PREFIX) or not ds.get("alternateName"):
            continue
        fp = _footprint(ds)
        if fp is not None and not fp.is_empty:
            out.append(_clean(fp))
    log(f"OpenTopography: {len(out)} datasets")
    return unary_union(out)


def japan(cache_dir, log):
    from .japan import COLS, ROWS, JapanSource, _list, zone_epsg
    src = JapanSource(session=_session(), cache_dir=cache_dir)
    dirs = src._las_dirs()

    def sheets(d):              # zone dir -> its 1:50,000 then 1:5,000 folders
        found = []
        for ab in _list(src.session, d["bucket"], d["prefix"])[0]:
            for cd in _list(src.session, d["bucket"], ab)[0]:
                m = re.search(r"/([A-T])([A-H])/(\d)(\d)/$", cd)
                if m:
                    found.append((d["zone"],) + m.groups())
        return found

    with ThreadPoolExecutor(12) as pool:
        cells = {c for found in pool.map(sheets, dirs) for c in found}
    by_zone = {}
    for zone, a, b, rr, cc in cells:
        y_top = 300000 - ROWS.index(a) * 30000 - int(rr) * 3000
        x_left = -160000 + COLS.index(b) * 40000 + int(cc) * 4000
        by_zone.setdefault(zone, []).append(box(x_left, y_top - 3000, x_left + 4000, y_top))
    geoms = []
    for zone, boxes in by_zone.items():
        to_geo = Transformer.from_crs(zone_epsg(zone), "EPSG:4326", always_xy=True).transform
        geoms.append(shp_transform(to_geo, unary_union(boxes)))
    log(f"Japan: {len(cells)} map sheets in {len(by_zone)} zones")
    return _clean(unary_union(geoms))


def flai_tiles(prefix, cache_dir, log):
    """Union of the tile boxes of the Flai datasets under `prefix` (for
    mirrors that cover only part of a region, e.g. Wallonia)."""
    from .flai import FlaiSource, _shp_boxes
    src = FlaiSource(session=_session(), cache_dir=cache_dir)
    geoms = []
    for d in src._catalogue():
        if d["path"].startswith(prefix):
            to_geo = Transformer.from_crs(f"EPSG:{d['epsg']}", "EPSG:4326",
                                          always_xy=True).transform
            boxes = unary_union([box(*b) for _, b in _shp_boxes(src._shp(d["base"]))])
            # close the hairline gaps between tile boxes, then simplify (metres)
            boxes = boxes.buffer(50).buffer(-50).simplify(100)
            geoms.append(shp_transform(to_geo, boxes))
    log(f"Flai {prefix}: {len(geoms)} datasets")
    return _clean(unary_union(geoms)) if geoms else None


def csiro(cache_dir, log):
    from .csiro import COLLECTIONS, CSIROSource
    src = CSIROSource(session=_session(), cache_dir=cache_dir)
    geoms = []
    for cid, _, _, parse in COLLECTIONS:
        by_crs = {}
        for _, x0, y0, size, crs in src._tiles(cid, parse):
            by_crs.setdefault(crs, []).append(box(x0, y0, x0 + size, y0 + size))
        for crs, boxes in by_crs.items():
            to_geo = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform
            geoms.append(shp_transform(to_geo, unary_union(boxes)))
    log(f"CSIRO: {len(geoms)} survey areas")
    return _clean(unary_union(geoms))


def sao_paulo(session, log):
    from .ept import SaoPauloSource
    r = session.get(SaoPauloSource.bucket.rstrip("/") + "/ept.json", timeout=60)
    r.raise_for_status()
    x0, y0, _, x1, y1, _ = r.json()["boundsConforming"]
    to_geo = Transformer.from_crs("EPSG:31983", "EPSG:4326", always_xy=True).transform
    log("São Paulo: EPT bounds")
    return shp_transform(to_geo, box(x0, y0, x1, y1))


def territories(session, cache_dir, log):
    import geopandas as gpd
    from .registry import REGIONAL_SOURCES
    regions = {f.name: f.region for f in REGIONAL_SOURCES}
    adm0 = gpd.read_file(f"zip://{_cached(session, NE + 'ne_10m_admin_0_countries.zip', cache_dir)}")
    adm1 = gpd.read_file(f"zip://{_cached(session, NE + 'ne_10m_admin_1_states_provinces.zip', cache_dir)}")
    out = []
    for code, label, rule in TERRITORIES:
        if rule[0] == "adm0":
            rows = adm0[adm0["ADM0_A3"] == rule[1]]
        else:
            rows = adm1[adm1[rule[1]] == rule[2]]
        geom = unary_union(list(rows.geometry))
        if code in regions:
            geom = geom.intersection(box(*regions[code]))
        if geom.is_empty:
            log(f"  {code}: no outline found")
            continue
        out.append((code, label, _clean(geom)))
    log(f"National/state outlines: {len(out)}")
    return out


def _round(geom):
    """GeoJSON geometry with coordinates rounded to DECIMALS."""
    def rnd(c):
        return [rnd(x) for x in c] if isinstance(c[0], (list, tuple)) else \
            [round(c[0], DECIMALS), round(c[1], DECIMALS)]
    g = mapping(geom)
    return {"type": g["type"], "coordinates": rnd(json.loads(json.dumps(g["coordinates"])))}


def build(out_path: str = DEFAULT_OUT, cache_dir: str | None = None, log=print) -> str:
    cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "ognav_coverage")
    session = _session()
    parts = [("USGS", "USGS 3DEP (USGS / AWS EPT / Planetary Computer)", usgs(session, cache_dir, log)),
             ("CA", "NRCan CanElevation (Canada)", canada(session, cache_dir, log))]
    parts += territories(session, cache_dir, log)
    parts += [("JP", "Japan point clouds", japan(cache_dir, log)),
              ("SP", "São Paulo city (M3DC)", sao_paulo(session, log)),
              ("FLAI", "Flai Open LiDAR: Wallonia (2021-2022, partial)",
               flai_tiles("data/BE/SPW/", cache_dir, log)),
              ("CSIRO", "CSIRO airborne lidar (Australia)", csiro(cache_dir, log)),
              ("OT", "OpenTopography", opentopography(session, log))]
    feats = [{"type": "Feature", "properties": {"source": code, "name": label},
              "geometry": _round(_clean(geom))}
             for code, label, geom in parts if geom is not None and not geom.is_empty]
    out_path = os.path.abspath(out_path)
    with open(out_path, "w") as f:
        json.dump({"type": "FeatureCollection", "generated": dt.date.today().isoformat(),
                   "features": feats}, f, separators=(",", ":"))
    log(f"wrote {out_path} ({os.path.getsize(out_path) / 1e6:.1f} MB, {len(feats)} sources)")
    return out_path


if __name__ == "__main__":
    build(*sys.argv[1:2])
