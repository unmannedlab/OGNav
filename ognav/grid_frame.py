"""GridFrame: single source of truth for grid <-> UTM georeferencing.
"""

import numpy as np
from affine import Affine  # ships with rasterio


class GridFrame:
    def __init__(self, res, org_x, org_y, height, width):
        self.res = float(res)
        self.org_x = float(org_x)          # west edge  (UTM easting,  meters)
        self.org_y = float(org_y)          # south edge (UTM northing, meters)
        self.height = int(height)          # rows
        self.width = int(width)            # cols
        self.top_y = self.org_y + self.height * self.res  # north edge

        # rasterio-style affine: (col, row) [pixel corner] -> (x, y)
        self.transform = Affine(self.res, 0.0, self.org_x,
                                0.0, -self.res, self.top_y)

    # ------------------------------------------------------------------ #
    # Constructors
    # ------------------------------------------------------------------ #
    @classmethod
    def from_points(cls, x, y, res, snap=True):
        """Build a frame covering the given coordinates.

        snap=True anchors the origin to a fixed global lattice
        (floor(min/res)*res), so overlapping tiles / re-runs share cell
        boundaries instead of drifting by sub-cell offsets.
        """
        min_x, max_x = float(np.min(x)), float(np.max(x))
        min_y, max_y = float(np.min(y)), float(np.max(y))
        if snap:
            org_x = float(np.floor(min_x / res) * res)
            org_y = float(np.floor(min_y / res) * res)
        else:
            org_x, org_y = min_x, min_y
        width = max(1, int(np.ceil((max_x - org_x) / res + 1e-9)))
        height = max(1, int(np.ceil((max_y - org_y) / res + 1e-9)))
        return cls(res, org_x, org_y, height, width)

    @classmethod
    def from_meta(cls, meta):
        """Rebuild from the array saved by .meta() (cache files)."""
        meta = np.asarray(meta, dtype=np.float64).ravel()
        org_x, org_y, res, height, width = meta[:5]
        return cls(res, org_x, org_y, int(height), int(width))

    def meta(self):
        """Serializable description, replaces the old 2-element gps_org.npy."""
        return np.array([self.org_x, self.org_y, self.res,
                         self.height, self.width], dtype=np.float64)

    # ------------------------------------------------------------------ #
    # Conversions
    # ------------------------------------------------------------------ #
    def utm_to_grid(self, x, y, clip=False):
        """UTM (x=easting, y=northing) -> (row, col). Vectorized."""
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        col = np.floor((x - self.org_x) / self.res).astype(np.int64)
        row = np.floor((self.top_y - y) / self.res).astype(np.int64)
        if clip:
            row = np.clip(row, 0, self.height - 1)
            col = np.clip(col, 0, self.width - 1)
        if row.ndim == 0:
            return int(row), int(col)
        return row, col

    def grid_to_utm(self, row, col):
        """(row, col) -> UTM cell center (x, y). Vectorized."""
        row = np.asarray(row, dtype=np.float64)
        col = np.asarray(col, dtype=np.float64)
        x = self.org_x + (col + 0.5) * self.res
        y = self.top_y - (row + 0.5) * self.res
        if x.ndim == 0:
            return float(x), float(y)
        return x, y

    def contains(self, row, col):
        return (0 <= row < self.height) and (0 <= col < self.width)

    # ------------------------------------------------------------------ #
    # Convenience
    # ------------------------------------------------------------------ #
    @property
    def origin(self):
        """South-west corner (x, y) — OccupancyGrid origin."""
        return (self.org_x, self.org_y)

    @property
    def shape(self):
        return (self.height, self.width)

    @property
    def bounds(self):
        """(min_x, min_y, max_x, max_y)."""
        return (self.org_x, self.org_y,
                self.org_x + self.width * self.res, self.top_y)

    def __repr__(self):
        return (f"GridFrame(res={self.res}, origin=({self.org_x:.2f}, "
                f"{self.org_y:.2f}), shape=({self.height}, {self.width}))")