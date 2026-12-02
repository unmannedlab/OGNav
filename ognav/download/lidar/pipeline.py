"""Rank lidar collections covering an AOI: per source the newest covering
collection; across sources newest first (ties: state source). One source is
used per AOI (no mixing of collections)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .aoi import AOI
from .base import Asset, Collection, LidarSource


@dataclass
class Candidate:
    source: LidarSource
    collection: Collection
    assets: list[Asset]


def latest_covering(source: LidarSource, aoi: AOI,
                    max_probes: int = 10) -> Candidate | None:
    """First (newest) collection from `source` whose assets intersect the AOI."""
    for col in source.search(aoi)[:max_probes]:
        assets = source.assets_for(col, aoi)
        if assets:
            return Candidate(source, col, assets)
    return None


def ranked(aoi: AOI, sources: list[LidarSource],
           max_probes: int = 10) -> list[Candidate]:
    """All covering candidates, best first, so a caller can fall back
    to the next one when a download fails."""
    cands: list[Candidate] = []
    for src in sources:
        try:
            c = latest_covering(src, aoi, max_probes)
        except Exception as e:                       # one source failing != fatal
            print(f"  [{src.name}] search failed: {e}")
            continue
        if c:
            d = c.collection.acquisition_date or dt.date.min
            print(f"  [{src.name}] latest covering: {c.collection.name!r} "
                  f"({d}, {len(c.assets)} tiles)")
            cands.append(c)
        else:
            print(f"  [{src.name}] no covering collection found.")
    # newest date first; on ties prefer non-USGS (state) source
    cands.sort(key=lambda c: (c.collection.date_key, c.source.name != "USGS"),
               reverse=True)
    return cands


def choose(aoi: AOI, sources: list[LidarSource],
           max_probes: int = 10) -> Candidate | None:
    cands = ranked(aoi, sources, max_probes)
    return cands[0] if cands else None
