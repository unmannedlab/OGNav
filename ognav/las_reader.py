#!/usr/bin/env python3
"""LAS/LAZ reader with robust horizontal EPSG extraction.

Handles plain EPSG CRSs, compound CRSs (horizontal part used) and
ESRI-flavoured WKT that needs an authority search / UTM reconstruction.

Returns (points, epsg, unit_name). epsg is None if extraction fails --
caller must decide on a per-dataset override rather than guessing.

Run with --debug as a second argument to dump VLRs, datum, and
projection parameters when extraction fails.

NOTE on vertical datum: z values are left as-is (typically NAVD88
orthometric heights for 3DEP). Do NOT compare directly against RTK/GPS
ellipsoidal heights (~25-27 m geoid offset in Texas).
"""

import sys

import laspy
import numpy as np
from pyproj import CRS


# --------------------------------------------------------------------------
# CRS extraction
# --------------------------------------------------------------------------

# Parameter names differ between EPSG- and ESRI-flavored WKT; normalize.
_PARAM_ALIASES = {
    "longitude of natural origin": "cm",
    "central meridian": "cm",
    "longitude of origin": "cm",
    "scale factor at natural origin": "k0",
    "scale factor": "k0",
    "false easting": "fe",
    "false northing": "fn",
}


def _norm(name: str) -> str:
    return name.lower().replace("_", " ").strip()


def _unwrap(crs: CRS) -> CRS:
    """Reduce a CRS to its horizontal, non-bound core.

    Handles arbitrary nesting of Compound and Bound CRSs (e.g.
    COMPD_CS[ BOUNDCRS[ PROJCRS[...] + TOWGS84 ], VERT_CS[...] ] as
    produced by OGR/liblas). Gated on type_name because source_crs is
    also non-None for plain ProjectedCRS (returns the geographic base,
    which must NOT be unwrapped).
    """
    for _ in range(8):  # nesting depth guard
        if crs.is_compound:
            crs = crs.sub_crs_list[0]
        elif "Bound" in crs.type_name and crs.source_crs is not None:
            crs = crs.source_crs
        else:
            break
    return crs


def _projection_params(crs: CRS):
    """Return {cm, k0, fe, fn} for a projected CRS, or None."""
    conv = crs.coordinate_operation
    if conv is None:
        return None
    out = {}
    for p in conv.params:
        key = _PARAM_ALIASES.get(_norm(p.name))
        if key is not None and key not in out:
            out[key] = p.value
    return out if out else None


def _utm_epsg_fallback(crs: CRS, debug: bool = False):
    """Reconstruct EPSG for standard UTM CRSs whose WKT won't identify
    (ESRI naming, missing ID nodes, etc.).

    Only fires for textbook UTM (k0=0.9996, FE=500 km) and verifies the
    reconstruction numerically against the registry entry. Returns None
    otherwise.
    """
    params = _projection_params(crs)
    if debug:
        print(f"[debug] fallback params: {params}")
    if params is None:
        return None

    cm = params.get("cm")
    k0 = params.get("k0")
    fe = params.get("fe")
    fn = params.get("fn", 0)

    if cm is None or k0 is None or fe is None:
        return None
    if abs(k0 - 0.9996) > 1e-9 or abs(fe - 500000) > 1e-3:
        return None  # not standard UTM

    zone = int(round((cm + 183) / 6))
    if not 1 <= zone <= 60 or abs(cm - (zone * 6 - 183)) > 1e-6:
        return None
    north = abs(fn) < 1e-3

    datum = crs.datum.name if crs.datum is not None else ""
    if debug:
        print(f"[debug] fallback datum: {datum!r} zone={zone} north={north}")
    # Order matters: "2011" before bare "NAD83".
    if "2011" in datum:                       # NAD83(2011): 6330+zone (N only)
        candidate = 6329 + zone if north else None
    elif "NAD83" in datum or "NAD 1983" in datum or "NAD_1983" in datum:
        candidate = 26900 + zone if north else None
    elif "WGS" in datum and "84" in datum:    # WGS84: 326xx / 327xx
        candidate = (32600 if north else 32700) + zone
    else:
        return None
    if candidate is None:
        return None

    # Numeric verification against the registry entry: projection
    # parameters and ellipsoid must match. (crs.equals() is too strict
    # for ESRI-named variants.)
    try:
        ref = CRS.from_epsg(candidate)
    except Exception:
        return None
    ref_params = _projection_params(ref) or {}
    for key in ("cm", "k0", "fe"):
        if abs(params.get(key, float("nan")) - ref_params.get(key, float("nan"))) > 1e-6:
            if debug:
                print(f"[debug] fallback param mismatch on {key}")
            return None
    a1 = crs.ellipsoid.semi_major_metre if crs.ellipsoid else None
    a2 = ref.ellipsoid.semi_major_metre if ref.ellipsoid else None
    if a1 is None or a2 is None or abs(a1 - a2) > 1e-3:
        if debug:
            print(f"[debug] fallback ellipsoid mismatch: {a1} vs {a2}")
        return None
    return candidate


def _epsg_from_geokeys(las):
    """Direct read of ProjectedCSTypeGeoKey (3072) from GeoTIFF key VLRs.

    Covers files carrying GeoTIFF keys (record 34735) that laspy's
    parser mishandles. 32767 means user-defined -> unusable here.
    """
    for vlr in list(las.header.vlrs) + list(las.evlrs or []):
        if vlr.user_id == "LASF_Projection" and vlr.record_id == 34735:
            for key in vlr.geo_keys:
                if key.id == 3072 and key.value_offset != 32767:
                    return int(key.value_offset)
    return None


def _raw_wkt_crs_candidates(las):
    """Yield CRS objects parsed from every raw 2112 WKT record.

    Some files (liblas-touched) carry duplicate/variant WKT records;
    laspy uses only one. Try them all.
    """
    for vlr in list(las.header.vlrs) + list(las.evlrs or []):
        if vlr.record_id != 2112:
            continue
        try:
            if hasattr(vlr, "string"):
                wkt = vlr.string
            else:
                wkt = vlr.record_data.decode("utf-8", errors="replace")
            wkt = wkt.rstrip("\x00").strip()
            if wkt:
                yield CRS.from_wkt(wkt)
        except Exception:
            continue


def _identify(crs: CRS, debug: bool = False):
    """Best-effort horizontal EPSG for a single CRS (compound/bound OK)."""
    crs = _unwrap(crs)
    if debug:
        print(f"[debug] identifying: {crs.name!r} ({crs.type_name})")

    # 1. Direct identify, relaxed confidence.
    code = crs.to_epsg(min_confidence=25)
    if code is not None:
        return code

    # 2. Search all authorities; map non-EPSG entries to EPSG equivalents.
    match = crs.to_authority(min_confidence=25)
    if debug:
        print(f"[debug] to_authority: {match}")
    if match is not None:
        auth, code = match
        if auth == "EPSG":
            return int(code)
        try:
            equiv = CRS.from_authority(auth, code).to_epsg(min_confidence=25)
            if equiv is not None:
                return equiv
        except Exception:
            pass

    # 3. UTM parameter reconstruction.
    return _utm_epsg_fallback(crs, debug=debug)


def get_epsg(las, debug: bool = False):
    """Extract the horizontal EPSG code from a laspy LasData object.

    Returns (epsg, unit_name); either may be None.
    """
    crs = las.header.parse_crs()

    candidates = []
    if crs is not None:
        candidates.append(crs)
    # Raw WKT records as backup (duplicates are cheap to try).
    candidates.extend(_raw_wkt_crs_candidates(las))

    unit_name = None
    for cand in candidates:
        horiz = _unwrap(cand)
        if unit_name is None and horiz.axis_info:
            unit_name = horiz.axis_info[0].unit_name
        code = _identify(cand, debug=debug)
        if code is not None:
            # Prefer unit info from the identified code's registry entry.
            try:
                unit_name = CRS.from_epsg(code).axis_info[0].unit_name
            except Exception:
                pass
            return code, unit_name

    # GeoTIFF-key shortcut (files with 34735 but bad/absent WKT).
    code = _epsg_from_geokeys(las)
    if code is not None:
        try:
            unit_name = CRS.from_epsg(code).axis_info[0].unit_name
        except Exception:
            pass
        return code, unit_name

    if debug:
        print("[debug] all stages exhausted; VLR dump:")
        for v in list(las.header.vlrs) + list(las.evlrs or []):
            print(f"[debug]   {type(v).__name__} {v.user_id} "
                  f"{v.record_id} {v.description!r}")
        if crs is not None:
            horiz = _unwrap(crs)
            print(f"[debug] horiz name: {horiz.name!r} ({horiz.type_name})")
            print(f"[debug] datum: {horiz.datum.name if horiz.datum else None!r}")
            conv = horiz.coordinate_operation
            if conv is not None:
                print(f"[debug] method: {conv.method_name!r}")
                for p in conv.params:
                    print(f"[debug]   param {p.name!r} = {p.value}")

    return None, unit_name


# --------------------------------------------------------------------------
# Point reader
# --------------------------------------------------------------------------

def reader(file, debug: bool = False):
    """Read a LAS/LAZ file.

    Returns:
        points: (N, 5) float64 array [x, y, z, intensity, class]
                class remap: ground(2)->1, unclassified(1)->2, noise(7)->1
        epsg:   horizontal EPSG code or None
        unit:   horizontal axis unit name (e.g. 'metre',
                'US survey foot') or None
    """
    las = laspy.read(file)

    points = np.zeros((len(las.points), 5))
    points[:, 0] = las.x
    points[:, 1] = las.y
    points[:, 2] = las.z
    points[:, 3] = las.intensity

    classes = np.array(las.classification)
    tmp = classes.copy()
    classes[tmp == 2] = 1
    classes[tmp == 1] = 2
    classes[tmp == 7] = 1
    points[:, 4] = classes

    epsg, unit = get_epsg(las, debug=debug)
    return points, epsg, unit


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        print(f"usage: {sys.argv[0]} <file.las|file.laz> [--debug]")
        sys.exit(1)

    file_path = sys.argv[1]
    debug = len(sys.argv) == 3 and sys.argv[2] == "--debug"
    points, epsg, unit = reader(file_path, debug=debug)

    print(f"Read {len(points)} points from {file_path}")
    if epsg is not None:
        print(f"Extracted EPSG code: {epsg} (unit: {unit})")
        if unit is not None and "foot" in unit.lower():
            print("WARNING: horizontal units are feet, not meters -- "
                  "reproject before metric gridding.")
    else:
        print("WARNING: could not determine EPSG "
              f"(axis unit hint: {unit}) -- assign CRS manually"
              + ("" if debug else " (re-run with --debug for details)")
              + ".")