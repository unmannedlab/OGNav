"""Source abstractions.

A `LidarSource` knows how to (1) discover lidar *collections* covering an AOI
and (2) enumerate the downloadable *assets* (tiles / cloud-optimized point
clouds) for a chosen collection. Concrete sources (USGS, Texas, ...) implement
this interface so the orchestrator can treat them uniformly.
"""

from __future__ import annotations

import abc
import datetime as dt
from dataclasses import dataclass, field
from typing import Optional

from shapely.geometry.base import BaseGeometry

from .aoi import AOI

# Asset delivery kinds. Determines how crop.py reads them.
KIND_LAZ_TILE = "laz_tile"   # whole file, download then crop
KIND_EPT = "ept"             # Entwine Point Tile node (.laz), fetched in parallel
KIND_COPC = "copc"           # Cloud-Optimized Point Cloud (readers.copc), clip-on-read

# data.geographic.texas.gov returns 403 to non-browser User-Agents. Use these
# headers for every request that touches TxGIO hosts (API, tile index, and the
# actual tile downloads in crop.py). Harmless for USGS/rockyweb too.
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/137.0 Safari/537.36"),
    "Accept": "*/*",
    "Referer": "https://geographic.texas.gov/",
}


def make_session():
    """A requests.Session pre-loaded with browser-like headers (avoids 403s)."""
    import requests
    s = requests.Session()
    s.headers.update(BROWSER_HEADERS)
    return s


@dataclass
class Asset:
    url: str
    kind: str = KIND_LAZ_TILE
    footprint: Optional[BaseGeometry] = None   # EPSG:4326, if known
    size_bytes: Optional[int] = None
    crs: Optional[str] = None        # CRS if the file header lacks one (EPT nodes)
    # For a large remote zip: only these members are fetched (HTTP range
    # reads of the zip directory and those entries), not the whole archive.
    members: Optional[list[str]] = None

    @property
    def is_archive(self) -> bool:
        return self.url.lower().endswith(".zip")


@dataclass
class Collection:
    """A single lidar acquisition/project covering (part of) the AOI."""

    source: str                          # e.g. "USGS", "TX"
    id: str                              # source-native identifier
    name: str
    acquisition_date: Optional[dt.date]  # last collection date; None if unknown
    crs: Optional[str] = None            # native CRS, if advertised
    vertical_datum: Optional[str] = None # e.g. "NAVD88"; important for merging
    footprint: Optional[BaseGeometry] = None  # EPSG:4326 coverage, if known
    category: str = "lidar"
    extra: dict = field(default_factory=dict)

    @property
    def date_key(self) -> dt.date:
        """Sort key; unknown dates sort oldest."""
        return self.acquisition_date or dt.date.min

    def covers(self, aoi: AOI) -> Optional[bool]:
        """True/False if footprint known and (fully) contains the AOI, else None."""
        if self.footprint is None:
            return None
        return self.footprint.contains(aoi.wgs84_polygon())

    def intersects(self, aoi: AOI) -> Optional[bool]:
        if self.footprint is None:
            return None
        return self.footprint.intersects(aoi.wgs84_polygon())


class LidarSource(abc.ABC):
    """Interface every source must implement."""

    name: str = "abstract"

    @abc.abstractmethod
    def search(self, aoi: AOI) -> list[Collection]:
        """Return collections intersecting the AOI, best-effort newest-first."""

    @abc.abstractmethod
    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        """Return downloadable/clippable assets for `collection` limited to AOI."""
