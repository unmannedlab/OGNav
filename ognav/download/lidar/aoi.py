"""Area-of-interest construction and CRS helpers.

An AOI is defined by a center point in EPSG:4326 (lon, lat) plus an extent in
meters. We materialize it in a north-up projected CRS (UTM zone of the center
by default) so that an axis-aligned crop is automatically north-up. We also keep
a WGS84 envelope for querying APIs that expect geographic bboxes.
"""

from __future__ import annotations

from dataclasses import dataclass

from pyproj import CRS, Transformer
from shapely.geometry import box
from shapely.ops import transform as shp_transform


def utm_crs_for(lon: float, lat: float) -> CRS:
    """Return the UTM CRS whose zone contains (lon, lat). North-up, meters."""
    zone = int((lon + 180.0) // 6) + 1
    epsg = 32600 + zone if lat >= 0 else 32700 + zone
    return CRS.from_epsg(epsg)


@dataclass
class AOI:
    """A rectangular area of interest, centered on a lon/lat point.

    Attributes
    ----------
    lon, lat        : center in EPSG:4326.
    width_m, height_m : extent in the target (projected) CRS units (meters).
    target_crs      : north-up projected CRS used for cropping/output.
    bounds_proj     : (xmin, ymin, xmax, ymax) in target_crs.
    bounds_wgs84    : (xmin, ymin, xmax, ymax) lon/lat envelope (for API queries).
    """

    lon: float
    lat: float
    width_m: float
    height_m: float
    target_crs: CRS
    bounds_proj: tuple[float, float, float, float]
    bounds_wgs84: tuple[float, float, float, float]

    @classmethod
    def from_center(
        cls,
        lon: float,
        lat: float,
        width_m: float,
        height_m: float | None = None,
        target_crs: CRS | int | str | None = None,
    ) -> "AOI":
        height_m = height_m if height_m is not None else width_m
        target = (
            utm_crs_for(lon, lat)
            if target_crs is None
            else CRS.from_user_input(target_crs)
        )

        to_proj = Transformer.from_crs("EPSG:4326", target, always_xy=True)
        cx, cy = to_proj.transform(lon, lat)
        xmin, ymin = cx - width_m / 2.0, cy - height_m / 2.0
        xmax, ymax = cx + width_m / 2.0, cy + height_m / 2.0
        bounds_proj = (xmin, ymin, xmax, ymax)

        # WGS84 envelope: transform the projected rectangle back and take bbox.
        to_geo = Transformer.from_crs(target, "EPSG:4326", always_xy=True).transform
        rect_geo = shp_transform(to_geo, box(*bounds_proj))
        bounds_wgs84 = rect_geo.bounds

        return cls(lon, lat, width_m, height_m, target,
                   bounds_proj, bounds_wgs84)

    def wgs84_polygon(self):
        """Shapely polygon of the AOI in EPSG:4326 (for point-in-footprint tests)."""
        return box(*self.bounds_wgs84)

    def bbox_wgs84_str(self, precision: int = 8) -> str:
        """'xmin,ymin,xmax,ymax' in lon/lat (TNM Access / bbox APIs)."""
        return ",".join(f"{c:.{precision}f}" for c in self.bounds_wgs84)
