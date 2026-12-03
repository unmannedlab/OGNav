"""Command line: ognav --lat .. --lon .. --extent .. --out .."""
import argparse
import sys

from ognav.pipeline import NoLidarError, SOURCE_NAMES, run


def main(argv=None):
    sys.stdout.reconfigure(line_buffering=True)     # progress lines appear in order
    ap = argparse.ArgumentParser(
        prog='ognav',
        description="OGNav: traversability costmap for an area around a GPS "
                    "coordinate, from lidar, satellite imagery and OpenStreetMap.",
        epilog="US lidar is downloaded automatically; elsewhere pass --lidar.")
    ap.add_argument('--lat', type=float, help="centre latitude (WGS84)")
    ap.add_argument('--lon', type=float, help="centre longitude (WGS84)")
    ap.add_argument('--extent', type=float,
                    help="side of the square area in meters (e.g. 1000)")
    ap.add_argument('--out', default='ognav_output', help="output folder")
    ap.add_argument('--resolution', type=float, default=2.0, help="meters per cell")

    src = ap.add_argument_group('own data (optional)')
    src.add_argument('--lidar', nargs='+', metavar='LAS',
                     help="LAS/LAZ files (required where no public lidar covers the area); without "
                          "--lat/--lon the area is taken from these files")
    src.add_argument('--lidar-epsg', type=int,
                     help="EPSG code of the lidar if the files carry no CRS")
    src.add_argument('--image', help="satellite GeoTIFF instead of downloading one")
    src.add_argument('--osm', help="OSM GeoPackage instead of downloading one")
    src.add_argument('--no-osm', action='store_true', help="do not use OSM")

    adv = ap.add_argument_group('advanced')
    adv.add_argument('--lidar-source', default='auto',
                     help="comma list of " + ','.join(SOURCE_NAMES) + " (default: "
                          "newest available; 'ept' is fast but up to ~2 years old)")
    adv.add_argument('--device', default='auto', help="auto, cpu, cuda, cuda:1, ...")
    adv.add_argument('--max-points', type=int, default=40_000_000,
                     help="lidar point budget (denser data is thinned)")
    adv.add_argument('--weights', help="model weights (default: the bundled ognav/weights/ognav_costmap.pth)")
    adv.add_argument('--inputs-only', action='store_true',
                     help="stop after the input raster (no model / GPU needed)")
    a = ap.parse_args(argv)

    if a.lidar_source != 'auto' and not set(a.lidar_source.split(',')) <= set(SOURCE_NAMES):
        ap.error(f"--lidar-source: choose from {', '.join(SOURCE_NAMES)}")
    if not a.lidar and (a.lat is None or a.lon is None or not a.extent):
        ap.error("give --lat, --lon and --extent (or --lidar files)")

    try:
        run(lat=a.lat, lon=a.lon, extent=a.extent, out_dir=a.out, lidar=a.lidar,
            lidar_epsg=a.lidar_epsg, image=a.image, osm=a.osm, no_osm=a.no_osm,
            resolution=a.resolution, device=a.device, lidar_source=a.lidar_source,
            max_points=a.max_points, inputs_only=a.inputs_only, weights=a.weights)
    except NoLidarError as e:
        sys.exit(f"error: {e}")


if __name__ == '__main__':
    main()
