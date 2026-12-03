"""Latest lidar for an AOI from the freshest source, cropped to WGS84 UTM.

Sources: USGS (rockyweb), TxGIO (Texas), USGS EPT on AWS, Planetary
Computer COPC, NOAA coastal, OpenTopography (worldwide), and national or
regional programmes elsewhere (Canada, France, Switzerland, NRW, Brandenburg,
Netherlands, Luxembourg, Flanders, Poland, England, Scotland, Japan,
São Paulo); see registry.REGIONAL_SOURCES.
"""

from .aoi import AOI
from .base import Asset, Collection, LidarSource
from .usgs import USGSSource
from .texas import TexasSource
from .opentopography import OpenTopographySource
from .registry import sources_for

# NB: `pipeline` is intentionally NOT imported here. Importing it would place
# it in sys.modules before `python3 -m ognav.download.lidar.pipeline` executes it,
# triggering a RuntimeWarning. Import it explicitly if you need `run`:
#     from ognav.download.lidar.pipeline import run

__all__ = ["AOI", "Asset", "Collection", "LidarSource",
           "USGSSource", "TexasSource", "OpenTopographySource", "sources_for"]
