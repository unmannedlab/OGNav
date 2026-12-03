"""State identification and the source registry.

USGS is national and OpenTopography worldwide (both always queried);
sources in REGIONAL_SOURCES are added when the AOI touches their region. State sources are added when the AOI
intersects a state we have a client for. To add a state, implement a
`LidarSource` and register it in `STATE_SOURCES`.

Boundary layers (Census cartographic boundaries) are resolved automatically:
  * pass a path to a .shp or .zip, OR
  * omit it and the layer is downloaded once and cached under
    ~/.cache/lidar_fetch (override with $LIDAR_FETCH_CACHE; disable with
    download=False / --no-download).
"""

from __future__ import annotations

import inspect
import os
from typing import Optional

from .aoi import AOI
from .base import LidarSource
from .planetary import PlanetaryComputerSource
from .ept import EPTSource
from .opentopography import OpenTopographySource
from .bavaria import BavariaSource
from .berlin import BerlinSource
from .brandenburg import BrandenburgSource
from .canada import CanadaSource
from .csiro import CSIROSource
from .england import EnglandSource
from .ept import SaoPauloSource
from .flai import FlaiSource
from .flanders import FlandersSource
from .france import FranceSource
from .japan import JapanSource
from .luxembourg import LuxembourgSource
from .netherlands import NetherlandsSource
from .noaa import NOAASource
from .nrw import NRWSource
from .poland import PolandSource
from .scotland import ScotlandSource
from .swiss import SwissSource
from .texas import TexasSource
from .usgs import USGSSource

# abbr -> factory. Extend here as you add state clients.
STATE_SOURCES: dict[str, type[LidarSource]] = {
    "TX": TexasSource,
}

# National / regional sources outside the US, each with a rough lon/lat
# envelope (`region`) so it is only queried for AOIs that can touch it.
REGIONAL_SOURCES: list[type[LidarSource]] = [
    CanadaSource, NOAASource,                            # North America
    FranceSource, SwissSource, NRWSource, NetherlandsSource, LuxembourgSource,
    FlandersSource, BrandenburgSource, BerlinSource, BavariaSource,
    PolandSource, EnglandSource, ScotlandSource,         # Europe
    FlaiSource,                                          # Europe (Flai COPC mirror)
    JapanSource,                                         # Asia
    CSIROSource,                                         # Australia
    SaoPauloSource,                                      # South America
]


# The US and its territories (Alaska and the Aleutians past 180°, Hawaii,
# Puerto Rico, American Samoa, Guam and the Northern Marianas): the US
# sources (state lookup, USGS, EPT, Planetary Computer) are queried only here.
US_REGIONS = [(-180.0, -15.0, -64.0, 72.0), (172.0, 50.0, 180.0, 54.0),
              (144.0, 13.0, 146.5, 21.0)]


def _in_region(aoi: AOI, region) -> bool:
    x0, y0, x1, y1 = aoi.bounds_wgs84
    rx0, ry0, rx1, ry1 = region
    return x0 <= rx1 and x1 >= rx0 and y0 <= ry1 and y1 >= ry0


_CACHE = os.environ.get(
    "LIDAR_FETCH_CACHE",
    os.path.join(os.path.expanduser("~"), ".cache", "lidar_fetch"))
_CENSUS = {
    "state":  "https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_state_500k.zip",
    "county": "https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_county_500k.zip",
}


# -- boundary layer resolution ------------------------------------------- #
def _download_census(kind: str, cache_dir: Optional[str] = None) -> str:
    cache_dir = cache_dir or _CACHE
    os.makedirs(cache_dir, exist_ok=True)
    url = _CENSUS[kind]
    dest = os.path.join(cache_dir, os.path.basename(url))
    if not (os.path.exists(dest) and os.path.getsize(dest) > 0):
        print(f"  fetching {kind} boundaries -> {dest}")
        tmp = dest + ".part"
        # retried on 429/5xx (shared helper) instead of urlretrieve
        from ognav.download.http import request_with_retry
        r = request_with_retry(None, "GET", url, log=print, timeout=120)
        r.raise_for_status()
        with open(tmp, "wb") as f:
            f.write(r.content)
        os.replace(tmp, dest)
    return dest


def _resolve_layer(path: Optional[str], kind: str,
                   allow_download: bool,
                   cache_dir: Optional[str] = None) -> Optional[str]:
    if path:
        if os.path.exists(path):
            return path
        raise FileNotFoundError(
            f"{kind} boundary layer not found: {path!r}. A shapefile needs its "
            f"sidecar files (.shp/.shx/.dbf/.prj) together in one folder; you "
            f"can also pass the .zip directly, or omit the option to "
            f"auto-download the Census layer.")
    if allow_download:
        return _download_census(kind, cache_dir)
    # offline: use a previously cached layer if there is one
    cached = os.path.join(cache_dir or _CACHE, os.path.basename(_CENSUS[kind]))
    return cached if os.path.exists(cached) else None


def _load_layer(path: str):
    import geopandas as gpd
    src = (f"/vsizip/{os.path.abspath(path)}"
           if path.lower().endswith(".zip") else path)
    gdf = gpd.read_file(src)
    if gdf.crs is not None and gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs(4326)
    return gdf


# -- identification ------------------------------------------------------- #
def identify_states(aoi: AOI, states_path: str) -> set[str]:
    gdf = _load_layer(states_path)
    hit = gdf[gdf.intersects(aoi.wgs84_polygon())]
    for col in ("STUSPS", "STATE_ABBR", "STUSAB", "postal"):
        if col in gdf.columns:
            return {str(v).upper() for v in hit[col]}
    return {str(v) for v in hit.get("NAME", [])}


def identify_counties(aoi: AOI, counties_path: str) -> set[str]:
    gdf = _load_layer(counties_path)
    hit = gdf[gdf.intersects(aoi.wgs84_polygon())]
    for col in ("NAME", "NAMELSAD", "COUNTY"):
        if col in gdf.columns:
            return {str(v) for v in hit[col]}
    return set()


# -- assembly ------------------------------------------------------------- #
def sources_for(
    aoi: AOI,
    states_path: Optional[str] = None,
    counties_path: Optional[str] = None,
    download: bool = True,
    cache_dir: Optional[str] = None,
    **kwargs,
) -> list[LidarSource]:
    """Matching state sources + USGS (in the US), regional sources + OpenTopography. Boundary layers auto-download by default.

    Set download=False to stay offline; then a state layer is used only if you
    supply one, otherwise the run is USGS-only.
    """
    sources: list[LidarSource] = []
    states: set[str] = set()

    in_us = any(_in_region(aoi, r) for r in US_REGIONS)
    spath = _resolve_layer(states_path, "state", download, cache_dir) if in_us else None
    if spath:
        states = identify_states(aoi, spath)
        counties = None
        if any(a in STATE_SOURCES for a in states):
            cpath = _resolve_layer(counties_path, "county", download, cache_dir)
            counties = identify_counties(aoi, cpath) if cpath else None
        for abbr in states:
            factory = STATE_SOURCES.get(abbr)
            if factory is None:
                continue
            if factory is TexasSource and counties is not None:
                sources.append(TexasSource(aoi_counties=counties))
            else:
                sources.append(factory())

    if in_us:
        sources.append(USGSSource())   # national
        if states:                     # AWS EPT copy, found by state name
            sources.append(EPTSource(states, max_points=kwargs.get("max_points"),
                                     cache_dir=cache_dir))
        sources.append(PlanetaryComputerSource())   # COPC mirror (<= 2022)
    for factory in REGIONAL_SOURCES:
        if _in_region(aoi, factory.region):
            params = inspect.signature(factory.__init__).parameters
            opts = {"cache_dir": cache_dir, "max_points": kwargs.get("max_points")}
            sources.append(factory(**{k: v for k, v in opts.items() if k in params}))
    sources.append(OpenTopographySource(cache_dir=cache_dir))   # worldwide
    return sources
