<div align="center">

# OGNav: Off-road Global Navigation

### Learning Traversability for Long Horizon Off-Road Navigation

**Kasi Viswanath · Jason M. Gregory · Shaunak Kolhe · Srikanth Saripalli**

[![arXiv](https://img.shields.io/badge/arXiv-2607.23743-b31b1b.svg)](https://arxiv.org/abs/2607.23743)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

<img src="docs/web_interface.png" alt="OGNav web interface: a traversability costmap over satellite imagery, with the area form, progress and downloads" width="100%">

*Costmap for a 500 m area in Texas, generated in the OGNav web interface:
green is easy to traverse, red is hard. The dirt track and clearings come out cheap,
dense forest expensive.*

</div>

## Abstract
Autonomous navigation across large off-road environments remains a challenging
problem. Onboard sensors perceive only the immediate surroundings, yet safe and
efficient routes depend on terrain features that extend well beyond the sensor
horizon. Geo-spatial data sources such as satellite imagery, aerial LiDAR, and
vector maps can close this gap, but learning traversability from them is
difficult: dense labels are unavailable at scale, and existing methods rely on
short-range sensing. We propose an efficient formulation that learns a
continuous traversability map from overhead data, supervised directly by
human-driven GPS trajectories and shaped by supervised geometric priors from
LiDAR. Alongside the model, we release a dataset, curated from public sources,
consisting of 299 scenes spanning ~1,244 km² of diverse terrain, paired with
1,130 km of human driving. In field trials on a Clearpath Warthog across seven
routes at two sites, our method achieves trajectories within 5.5% of human
path length and reduces operator interventions by ~85% compared to
local-planner-only autonomy.

## This repository
The trained OGNav model and everything needed to run it on a new area. Give a
GPS coordinate and the size of the area; OGNav downloads the data, builds the
model input, predicts the traversability costmap and writes it as a
georeferenced GeoTIFF and a NumPy array.

```
GPS + extent ─┬─► aerial lidar   (public: downloaded · otherwise: your LAS/LAZ)─┐
              ├─► satellite imagery (downloaded, worldwide)                  ├─► input raster ─► OGNav ─► costmap.tif / .npy
              └─► OpenStreetMap     (downloaded, worldwide)                  ─┘
```

The model fuses an encoding of the lidar raster (height, slope, intensity) with
DINOv3 satellite image features and predicts a cost in [0, 1] per cell;
OpenStreetMap tracks, buildings and water are then applied as overrides.

<!-- TODO: link the dataset (299 scenes, ~1,244 km², 1,130 km of driving) once it is hosted. -->

## Installation
Python ≥ 3.10. A CUDA GPU is recommended; the CPU works but is slower.
```bash
git clone https://github.com/unmannedlab/OGNav.git && cd OGNav
conda create -n ognav python=3.11 -y && conda activate ognav
pip install -e .
```
OGNav uses the DINOv3 satellite backbone
[`facebook/dinov3-vitl16-pretrain-sat493m`](https://huggingface.co/facebook/dinov3-vitl16-pretrain-sat493m),
which is gated on Hugging Face: request access on that page, create a read
token, and log in once:
```bash
hf auth login
```
The OGNav weights ship with the package (`ognav/weights/ognav_costmap.pth`).

## Quick start

### Web interface
```bash
ognav-web            # open http://localhost:8000
```
1. Enter the latitude, longitude and extent, click the map to set the centre,
   or **Draw area on map** and drag a box. The search box finds places by name.
   Tick **Show where public lidar is available** to shade the areas where
   lidar downloads automatically (rough outlines; hover for the source).
2. Press **Generate costmap** and follow the steps and the live log.
3. The **Inputs** tab shows the satellite image, elevation, slope, lidar
   intensity and OpenStreetMap as they become ready; the **Costmap** tab shows
   the result over satellite imagery. Click the map for the values at a point,
   and download the GeoTIFFs and arrays from the panel.

Runs are kept in `ognav_runs/`, one folder per area, and can be reopened from
**Previous runs** or with `http://localhost:8000/?run=<name>`. Results made
with the command line can be opened under **Open a results folder**.
`--port`, `--runs <folder>` and `--host` are available; the server has no
authentication, so expose it only on trusted networks.

### Command line
Where a public lidar source covers the area (see [Data sources](#data-sources):
the US, Canada, most of western and northern Europe, parts of Japan, New Zealand and
more) everything is downloaded:
```bash
ognav --lat 30.6115 --lon -96.4835 --extent 1000 --out rellis
```
Elsewhere, pass your own point cloud; the imagery and OpenStreetMap are
still downloaded. [docs/lidar_manual_sources.md](docs/lidar_manual_sources.md)
lists national portals where you can download lidar by hand (Scandinavia,
Spain, more German states, Australia and others):
```bash
ognav --lat 59.33 --lon 18.06 --extent 1000 --lidar tiles/*.laz --out site
ognav --lidar survey.laz --out site          # area taken from the files
```

| Option | |
|---|---|
| `--resolution 2.0` | Meters per cell |
| `--lidar-source ept` | Lidar source(s), comma separated: `usgs`, `tx`, `ept`, `pc`, `noaa`, `ca`, `fr`, `ch`, `nrw`, `bb`, `be`, `by`, `ahn`, `lu`, `vl`, `pl`, `ea`, `scot`, `jp`, `sp`, `flai`, `csiro`, `ot` (default: the newest available) |
| `--lidar-epsg CODE` | CRS of lidar files that carry none |
| `--image FILE.tif`, `--osm FILE.gpkg` | Use your own imagery or OpenStreetMap |
| `--no-osm` | Do not use OpenStreetMap |
| `--device cuda:1` | `auto` (default), `cpu`, `cuda`, … |
| `--inputs-only` | Build the input raster only (no model, no GPU) |

### Python
```python
from ognav.pipeline import run

result = run(lat=30.6115, lon=-96.4835, extent=1000, out_dir="rellis")
costmap = result["costmap"]        # (H, W) float32, 0 = easy, 1 = hard
frame = result["frame"]            # grid <-> UTM: frame.utm_to_grid(x, y), frame.grid_to_utm(r, c)
```

## Outputs
All rasters share one grid, north-up in the WGS84 UTM zone of the area. On a
web map the area therefore appears slightly turned (UTM grid convergence, up to
~3° near zone edges); the georeferencing is exact.

| File | Content |
|---|---|
| `costmap.tif` / `.npy` | Traversability cost in [0, 1] (1 = hard), with OpenStreetMap overrides |
| `terrain_costmap.tif` / `.npy` | Model output before the overrides |
| `costmap.png` | Preview (green = easy, red = hard) |
| `inputs.tif` / `.npy` | Model input: height (m), slope (rad), lidar intensity, OSM class |
| `elevation.tif` / `.npy` | Mean elevation of the lidar returns per cell (m) |
| `metadata.json` | CRS, transform, bounds, resolution and data sources |
| `sources/` | Downloaded data, reused when the area is run again |

In `inputs`, flat depressions are raised by the median height, the encoding
the model was trained with; use `elevation` for the terrain itself.

## Data sources
| Data | Source | Coverage |
|---|---|---|
| Aerial lidar | [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) (The National Map) | US, newest |
| | [TxGIO](https://geographic.texas.gov/) StratMap | Texas, newest |
| | USGS 3DEP on AWS (`usgs-lidar-public`, EPT) | US, fast, ~1–2 years behind |
| | USGS 3DEP on Microsoft Planetary Computer (COPC) | US, fast, up to 2022 |
| | [NOAA Digital Coast](https://coast.noaa.gov/digitalcoast/) coastal lidar (COPC on AWS) | US coasts and Great Lakes |
| | [NRCan CanElevation](https://open.canada.ca/data/en/dataset/7069387e-9986-4297-9f55-0288e9676947) (COPC) | Canada |
| | [IGN LiDAR HD](https://geoservices.ign.fr/lidarhd) (COPC) | France |
| | [swisstopo swissSURFACE3D](https://www.swisstopo.admin.ch/en/height-model-swisssurface3d) | Switzerland |
| | [Geobasis NRW 3D-Messdaten](https://www.opengeodata.nrw.de/produkte/geobasis/hm/3dm_l_las/) | Germany: North Rhine-Westphalia |
| | [LGB Laserscandaten](https://data.geobasis-bb.de/geobasis/daten/als/laz/) | Germany: Brandenburg |
| | [Berlin ALS 2021](https://gdi.berlin.de/data/a_als/atom/) | Germany: Berlin |
| | [OpenData Bayern: Laserdaten](https://geodaten.bayern.de/opengeodata/OpenDataDetail.html?pn=laserdaten) | Germany: Bavaria |
| | [AHN](https://www.ahn.nl/) (COPC, Het Waterschapshuis) | Netherlands |
| | [Lidar 2024](https://data.public.lu/fr/datasets/lidar-2024-releve-3d-du-territoire-luxembourgeois/) (data.public.lu) | Luxembourg |
| | [DHMV Open LiDAR](https://remotesensing.vlaanderen.be/apps/openlidar/) | Belgium: Flanders |
| | [GUGiK lidar](https://www.geoportal.gov.pl/en/data/lidar-measurements-lidar) | Poland |
| | [Environment Agency survey](https://environment.data.gov.uk/survey) | England |
| | [Scottish Remote Sensing Portal](https://remotesensingdata.gov.scot/) (AWS) | Scotland |
| | [Japan point clouds](https://registry.opendata.aws/japan_pointcloud/) (AWS) | Japan: prefectures published so far, Kanagawa |
| | [São Paulo M3DC](https://registry.opendata.aws/pmsp-lidar/) (EPT on AWS) | São Paulo city |
| | [Flai Open LiDAR Data](https://github.com/flai-ai/open-lidar-data) (COPC mirror on AWS) | Denmark, Finland, Estonia, Latvia, Lithuania, Slovenia, Spain, Saxony, part of Wallonia, Dublin; England to 2022 |
| | [CSIRO Data Access Portal](https://data.csiro.au/) | Australia: Fitzroy (WA), Mitchell and Herbert River (QLD), Norfolk Island |
| | [OpenTopography](https://opentopography.org/) (bulk point clouds) | New Zealand, research sites worldwide |
| | your own LAS/LAZ ([where to download by hand](docs/lidar_manual_sources.md)) | anywhere |
| Satellite imagery | Esri World Imagery | Worldwide |
| Vector map | OpenStreetMap (Overpass API) | Worldwide |

Only the sources whose region contains the area are queried. Lidar sources
are tried newest first, falling back to the next on failure; the
point cloud is cropped to the area, reprojected to UTM and thinned to
`--max-points` (40M). The USGS file server currently limits download speed
(~0.1 MB/s, about 10 minutes per tile); `--lidar-source ept` takes seconds
for a 1 km area when data a year or two older is acceptable. England's survey server builds each
5 km tile on request and is similarly slow (tens of minutes per tile); other
national sources take seconds to a few minutes for a 1 km area.

The web interface's coverage map is a static file,
`ognav/web/static/lidar_coverage.geojson`. Rebuild it after adding a source,
or now and then as OpenTopography and Japan grow:
`python -m ognav.download.lidar.coverage` (about a minute).

Map data © OpenStreetMap contributors (ODbL). Imagery © Esri and its
providers; check the Esri terms of use for your application.

## Notes
- The model runs on a 1024×1024 grid; the training scenes average ~4 km².
  Areas much larger than ~2 km per side lose detail.
- A 500 m area takes a few minutes end to end with the fast lidar source on a
  laptop GPU (RTX 4060); re-running an area reuses its downloads.

## License
The code and model weights are released under the [MIT License](LICENSE). The
data the pipeline downloads keeps its own terms (see [Data sources](#data-sources));
the DINOv3 backbone is subject to Meta's DINOv3 license.

## Citation
```bibtex
@ARTICLE{11753949,
  author={Viswanath, Kasi and Gregory, Jason M. and Kolhe, Shaunak and Saripalli, Srikanth},
  journal={IEEE Robotics and Automation Letters}, 
  title={Learning Traversability for Long Horizon Off-Road Navigation}, 
  year={2026},
  volume={11},
  number={12},
  pages={14252-14259},
  keywords={Roads;Laser radar;Learning (artificial intelligence);Modeling;Trajectory;Distance measurement;Navigation;Costing;Satellites;Conferences;Field robots;learning from demonstration;data sets for robot learning},
  doi={10.1109/LRA.2026.3747599}}
```
