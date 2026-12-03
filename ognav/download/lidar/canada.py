"""Canada: NRCan CanElevation lidar point clouds (national, all provinces
that share their lidar with NRCan).

Discovery:  the tile index GeoPackage on the public S3 mirror,
            https://canelevation-lidar-point-clouds.s3-ca-central-1.amazonaws.com/pointclouds_nuagespoints/Index_LiDARtiles_tuileslidar.gpkg
            (~460 MB). GDAL reads it over HTTP with a bbox filter, so only
            the AOI's rows are fetched (a few seconds). Fields: Provider,
            Project, Tile_name, URL. Index CRS NAD83(CSRS), EPSG:4617.
Delivery:   COPC LAZ per tile, read over HTTP for the AOI only (no key).

Verified against the live service (Dec 2026). The project name carries the
acquisition year (e.g. Ottawa_Gatineau_2020).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Optional

from shapely.ops import unary_union

from .aoi import AOI
from .base import Asset, Collection, KIND_COPC, LidarSource

INDEX = ("/vsicurl/https://canelevation-lidar-point-clouds.s3-ca-central-1.amazonaws.com/"
         "pointclouds_nuagespoints/Index_LiDARtiles_tuileslidar.gpkg")
REGION = (-141.1, 41.6, -52.5, 83.2)


def _year(project: str) -> Optional[dt.date]:
    years = [int(y) for y in re.findall(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", project)]
    return dt.date(max(years), 12, 31) if years else None


class CanadaSource(LidarSource):
    name = "CA"
    region = REGION

    def search(self, aoi: AOI) -> list[Collection]:
        import geopandas as gpd
        gdf = gpd.read_file(INDEX, bbox=aoi.bounds_wgs84)
        if gdf.empty:
            return []
        if gdf.crs is not None and gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs(4326)
        gdf = gdf[gdf.intersects(aoi.wgs84_polygon())]
        cols = []
        for project, grp in gdf.groupby("Project"):
            tiles = [(u, g) for u, g in zip(grp["URL"], grp.geometry)
                     if str(u).lower().endswith((".laz", ".copc.laz"))]
            if not tiles:
                continue
            cols.append(Collection(
                source=self.name, id=str(project), name=str(project),
                acquisition_date=_year(str(project)),
                footprint=unary_union([g for _, g in tiles]),
                extra={"tiles": tiles, "provider": grp["Provider"].iloc[0]}))
        cols.sort(key=lambda c: c.date_key, reverse=True)
        return cols

    def assets_for(self, collection: Collection, aoi: AOI) -> list[Asset]:
        return [Asset(url=u, kind=KIND_COPC, footprint=g)
                for u, g in collection.extra.get("tiles", [])]
