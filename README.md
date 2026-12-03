# OGNav

**Learning Traversability for Long Horizon Off-Road Navigation**
Kasi Viswanath, Jason M. Gregory, Shaunak Kolhe, Srikanth Saripalli
[arXiv:2607.23743](https://arxiv.org/abs/2607.23743)

OGNav predicts a continuous traversability costmap from overhead data:
aerial lidar, satellite imagery and OpenStreetMap. The model was trained on
human-driven GPS trajectories with lidar geometric priors.

This repository gives you a costmap for any area: pass a GPS coordinate and
the size of the area, and it downloads the data, runs the model and writes
the costmap as a georeferenced GeoTIFF and a NumPy array.

```
GPS + extent ──► lidar (US: downloaded / elsewhere: yours)  ─┐
              ├► satellite imagery (downloaded)               ├─► input raster ─► OGNav ─► costmap.tif / .npy
              └► OpenStreetMap (downloaded)                  ─┘
```

## Install
Python ≥ 3.10, a CUDA GPU is recommended (CPU works, slower).
```bash
git clone <this repo> && cd OGNav
pip install -e .
```
The model uses the DINOv3 satellite backbone
[`facebook/dinov3-vitl16-pretrain-sat493m`](https://huggingface.co/facebook/dinov3-vitl16-pretrain-sat493m)
from Hugging Face. Accept its license on that page, then log in once:
```bash
hf auth login
```
The OGNav weights are included (`ognav/weights/ognav_costmap.pth`).

## Usage
**In the US**: everything is downloaded.
```bash
ognav --lat 30.6115 --lon -96.4835 --extent 1000 --out rellis
```

**Outside the US**: public lidar is only downloaded for the US, so pass
your own LAS/LAZ files; imagery and OpenStreetMap are still downloaded.
```bash
ognav --lat 46.52 --lon 6.63 --extent 1000 --lidar tiles/*.laz --out site
ognav --lidar my_survey.laz --out site      # area = extent of the files
```
Files without a CRS need `--lidar-epsg <code>`.

Other options:

| Option | |
|---|---|
| `--resolution 2.0` | Meters per cell |
| `--image FILE.tif` / `--osm FILE.gpkg` | Use your own imagery / OSM instead of downloading |
| `--no-osm` | Do not use OpenStreetMap |
| `--lidar-source ept` | Lidar source(s): `usgs`, `tx`, `ept`, `pc` (default: newest available) |
| `--device cuda:1` | `auto` (default), `cpu`, `cuda`, ... |
| `--inputs-only` | Stop after building the input raster (no GPU needed) |

### Web interface
```bash
ognav-web            # then open http://localhost:8000
```
Enter the latitude, longitude and extent, click the map to set the centre,
or **Draw area on map** and drag a box (the area becomes the square covering
it); the search box finds places by name. Then **Generate costmap**. The progress panel shows each step and the live log;
the **Inputs** tab shows the satellite image, height, slope, intensity and
OSM rasters as they become ready, and the **Costmap** tab the result over
satellite imagery with downloads. Click a raster for its values at that
point. Runs are kept in `ognav_runs/` (one folder per area) and can be
reopened from the list or with `http://localhost:8000/?run=<name>`. To view
results made elsewhere (e.g. with the `ognav` command), enter their folder
under **Open a results folder**; it is linked into the runs list.
Options: `--port`, `--runs <folder>`, `--host 0.0.0.0` to reach it from other
machines (no authentication: use on trusted networks only). Lidar files for
areas outside the US are given as paths on the machine running the server.

### Python
```python
from ognav.pipeline import run
result = run(lat=30.6115, lon=-96.4835, extent=1000, out_dir="rellis")
costmap = result["costmap"]          # (H, W) float32, 0 = easy, 1 = hard
```

## Outputs
Written to `--out` (all rasters share one grid, north-up in the WGS84 UTM
zone of the area; on a web map the area appears turned by the UTM grid
convergence, up to ~3° near zone edges):

| File | |
|---|---|
| `costmap.tif` / `.npy` | Traversability cost in [0, 1] (1 = hard), with OSM overrides: tracks cheap, buildings and water expensive |
| `terrain_costmap.tif` / `.npy` | Model output before the OSM overrides |
| `costmap.png` | Preview (green = cheap, red = expensive) |
| `inputs.tif` / `.npy` | Model input: height (m; flat depressions are raised by the median height, as in training), slope (rad), lidar intensity, OSM class |
| `elevation.tif` / `.npy` | Mean elevation of the lidar returns per cell (m), NaN where there are none |
| `metadata.json` | CRS, transform, bounds, resolution, data sources |
| `sources/` | Downloaded data (cached: re-running reuses it) |

## Data sources
| Data | Source | Coverage |
|---|---|---|
| Lidar | [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) via The National Map | US, newest |
| | [TxGIO](https://geographic.texas.gov/) StratMap | Texas, newest |
| | USGS 3DEP on AWS (`usgs-lidar-public`, EPT) | US, fast, ~1–2 years behind |
| | USGS 3DEP on Microsoft Planetary Computer (COPC) | US, fast, up to 2022 |
| Imagery | ESRI World Imagery | Worldwide |
| Vector map | OpenStreetMap via Overpass | Worldwide |

Lidar sources are tried newest first and fall back if a download fails. The
cloud is cropped to the area, reprojected to UTM and thinned to
`--max-points` (40M). USGS's own file server currently throttles downloads
(~0.1 MB/s, about 10 min per tile); `--lidar-source ept` is much faster
(seconds for 1 km) when slightly older data is acceptable.

Map data © OpenStreetMap contributors (ODbL). Check the ESRI World Imagery
terms of use for your application.

## Notes
- The model runs at 1024×1024 cells and was trained on scenes of about 2 km
  at ~2 m; areas much larger than ~2 km lose detail.
- Typical times for a 1 km area: lidar seconds (EPT) to tens of minutes
  (USGS server), imagery seconds, OSM up to a few minutes when Overpass is
  busy; the model step is quick on a GPU and slower on the CPU.

## Citation
```bibtex
@article{viswanath2026ognav,
  title   = {Learning Traversability for Long Horizon Off-Road Navigation},
  author  = {Viswanath, Kasi and Gregory, Jason M. and Kolhe, Shaunak and Saripalli, Srikanth},
  journal = {arXiv preprint arXiv:2607.23743},
  year    = {2026}
}
```
