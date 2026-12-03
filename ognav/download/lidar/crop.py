"""Download -> (unzip) -> reproject-to-UTM -> crop -> merge, PURE PYTHON.

Replaces the PDAL CLI with laspy (LAS/LAZ I/O) + pyproj (reprojection) + numpy
(the crop mask). No `pdal` binary required.

Order is fixed per requirement: each tile is reprojected to the target UTM CRS
first, then cropped to the AOI rectangle in that CRS. UTM is north-up, so the
axis-aligned crop is "top = north" with no rotation.

Reprojection is horizontal only (X/Y); Z is carried through unchanged, matching
PDAL's default filters.reprojection behavior and preserving the native vertical
datum (e.g. NAVD88). Tiles are streamed in chunks so peak memory tracks the
(small) cropped output, not the (large) input tiles. Per-tile CRS is read from
each tile's header, so a collection split across UTM zones (e.g. TX 6343/6344)
is handled correctly.

Deps:  pip install "laspy[lazrs]" numpy pyproj requests
"""

from __future__ import annotations

import io
import os
import re
import tempfile
import time
import zipfile
from urllib.parse import urlparse

import numpy as np
import requests
from pyproj import CRS, Transformer

from ognav.download.http import RETRY_STATUS, retry_after

from .aoi import AOI
from .base import Asset, KIND_COPC, KIND_EPT, make_session

CHUNK = 2_000_000        # points per streamed chunk
OUT_SCALE = 0.001        # 1 mm; safe int32 range for AOI-sized outputs
RETRY_WAITS = (10, 20, 40, 80)   # seconds between download retries
# Hosts that build files on request and sometimes answer 404 meanwhile
# (England's survey tiles: about 1 request in 12), so 404 is retried there.
TRANSIENT_404_HOSTS = {"environment.data.gov.uk"}

# the costmap only reads x/y/z, intensity and classification, so the
# output keeps just those (LAS 1.4 point format 6). Holding every dimension
# of a multi-km AOI in memory is several GB.
OUT_POINT_FORMAT = 6
KEEP_DIMS = ("intensity", "classification", "return_number", "number_of_returns")


# -- I/O helpers ---------------------------------------------------------- #
def _download(url: str, dest_dir: str, session: requests.Session) -> str:
    if os.path.isfile(url):          # user-provided local file
        return url
    path = urlparse(url).path
    fname = os.path.basename(path)
    if re.fullmatch(r"\d+-\d+-\d+-\d+\.laz", fname):
        # EPT octree nodes share names across projects; an EPT at a bucket
        # root (no project folder) is named after its host
        parts = path.strip("/").split("/")
        fname = (parts[-3] if len(parts) >= 3 else urlparse(url).hostname) + "_" + fname
    elif "." not in fname:
        # no extension (England: .../<product>/<year>/<res>/<tile>), so the
        # tile id alone would collide across products and years
        fname = "_".join(path.strip("/").split("/")[-4:])
    dest = os.path.join(dest_dir, fname)
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    tmp = dest + ".part"
    # rockyweb.usgs.gov rate-limits (429) after the first tile; back
    # off and retry before letting the caller fall back to another source.
    # A partial .part (interrupted run or dropped connection) is resumed with
    # an HTTP Range request instead of starting over.
    retry = set(RETRY_STATUS) | ({404} if urlparse(url).hostname in TRANSIENT_404_HOSTS
                            else set())
    for attempt in range(len(RETRY_WAITS) + 1):
        have = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        # identity: some servers (geodaten.bayern.de) gzip binary files on
        # the fly when gzip is accepted, ignoring Range (no resume).
        headers = {"Accept-Encoding": "identity"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with session.get(url, stream=True, timeout=300, headers=headers) as r:
                if r.status_code == 416 and have:
                    break           # nothing left to fetch: .part is complete
                if r.status_code in retry and attempt < len(RETRY_WAITS):
                    wait = retry_after(r, RETRY_WAITS[attempt])
                    print(f"  HTTP {r.status_code} for {fname}; retrying in {wait} s")
                    time.sleep(wait)
                    continue
                r.raise_for_status()
                resumed = have and r.status_code == 206
                if have:
                    print(f"  {fname}: " + (f"resuming at {have / 1e6:.1f} MB" if resumed
                                            else "server ignored resume, restarting"))
                with open(tmp, "ab" if resumed else "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            break
        except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError,
                requests.Timeout) as e:
            if attempt == len(RETRY_WAITS):
                raise
            wait = RETRY_WAITS[attempt]
            print(f"  {fname}: connection lost ({e.__class__.__name__}); "
                  f"resuming in {wait} s")
            time.sleep(wait)
    os.replace(tmp, dest)
    return dest


class _HTTPRangeFile(io.RawIOBase):
    """Seekable read-only view of a remote file through HTTP Range requests,
    so zipfile can read one member of a multi-GB archive."""

    def __init__(self, url: str, session: requests.Session, block: int = 8 << 20):
        self.url, self.session, self.block = url, session, block
        r = session.get(url, headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
                        timeout=120,
                        allow_redirects=True)
        r.raise_for_status()
        if r.status_code != 206:
            raise OSError(f"{url}: server ignores Range requests")
        self.url = r.url                       # follow redirects once
        self.size = int(r.headers["Content-Range"].rsplit("/", 1)[1])
        self.pos, self._buf, self._buf_at = 0, b"", -1

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def _fetch(self, start, end):
        for attempt in range(len(RETRY_WAITS) + 1):
            r = self.session.get(self.url, headers={"Range": f"bytes={start}-{end}",
                                              "Accept-Encoding": "identity"},
                                 timeout=300)
            if r.status_code in RETRY_STATUS and attempt < len(RETRY_WAITS):
                time.sleep(retry_after(r, RETRY_WAITS[attempt]))
                continue
            r.raise_for_status()
            return r.content

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        b0 = self._buf_at
        if not (b0 >= 0 and b0 <= self.pos and self.pos + n <= b0 + len(self._buf)):
            start = self.pos
            self._buf = self._fetch(start, min(self.size, start + max(n, self.block)) - 1)
            self._buf_at = start
        i = self.pos - self._buf_at
        out = self._buf[i:i + n]
        self.pos += len(out)
        return out

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def _download_members(url: str, members: list[str], dest_dir: str,
                      session: requests.Session) -> list[str]:
    """Fetch only `members` of a remote zip (cached by member name)."""
    out, todo = [], []
    for m in members:
        dest = os.path.join(dest_dir, os.path.basename(m))
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            out.append(dest)
        else:
            todo.append(m)
    if todo:
        with zipfile.ZipFile(_HTTPRangeFile(url, session)) as z:
            names = {os.path.basename(n): n for n in z.namelist()}
            for m in todo:
                name = names.get(os.path.basename(m))
                if name is None:
                    print(f"  {m}: not in {os.path.basename(url)}; skipped")
                    continue
                dest = os.path.join(dest_dir, os.path.basename(m))
                print(f"  fetching {os.path.basename(m)} from {os.path.basename(url)}")
                with z.open(name) as src, open(dest + ".part", "wb") as f:
                    while chunk := src.read(8 << 20):
                        f.write(chunk)
                os.replace(dest + ".part", dest)
                out.append(dest)
    return out


def _extract_points(path: str, work: str) -> list[str]:
    """Return .las/.laz paths, extracting from a zip if needed (recognised by
    content: some servers send zips without a .zip name)."""
    if path.lower().endswith((".las", ".laz")) or not zipfile.is_zipfile(path):
        return [path]
    out = []
    with zipfile.ZipFile(path) as z:
        for member in z.namelist():
            if member.lower().endswith((".las", ".laz")):
                z.extract(member, work)
                out.append(os.path.join(work, member))
    return out


def _src_crs(header, fallback: str | None) -> CRS:
    try:
        crs = header.parse_crs()
    except Exception:
        crs = None
    if crs is not None:
        return crs
    if fallback is None:
        raise RuntimeError(
            "tile has no CRS in its header and no in_srs fallback was given. "
            "Pass in_srs=EPSG:xxxx (only safe if all tiles share that zone).")
    return CRS.from_user_input(fallback)


# -- main ----------------------------------------------------------------- #
def _tile_density(header, tf: Transformer) -> float:
    """Points per square meter of a tile: header extent measured in the
    target (UTM, meters) CRS, so feet and Web Mercator sources are right."""
    xs = [header.mins[0], header.maxs[0], header.maxs[0], header.mins[0]]
    ys = [header.mins[1], header.mins[1], header.maxs[1], header.maxs[1]]
    X, Y = tf.transform(xs, ys)
    area = 0.5 * abs(np.dot(X, np.roll(Y, 1)) - np.dot(Y, np.roll(X, 1)))
    return header.point_count / area if area > 0 else 0.0


def _bounds_in(aoi: AOI, crs: CRS, n: int = 11):
    """AOI rectangle (target CRS) as an axis-aligned bbox in `crs`."""
    xmin, ymin, xmax, ymax = aoi.bounds_proj
    xs = np.linspace(xmin, xmax, n)
    ys = np.linspace(ymin, ymax, n)
    ex = np.concatenate([xs, xs, np.full(n, xmin), np.full(n, xmax)])
    ey = np.concatenate([np.full(n, ymin), np.full(n, ymax), ys, ys])
    tx, ty = Transformer.from_crs(aoi.target_crs, crs, always_xy=True).transform(ex, ey)
    return tx.min(), ty.min(), tx.max(), ty.max()


def _tiles(assets, aoi, dl_dir, work, session, in_srs):
    """Yield (name, header, src_crs, chunks) per input. Local LAZ tiles are
    downloaded whole and streamed; COPC assets are queried over HTTP
    for the AOI only."""
    import laspy
    for asset in assets:
        if asset.kind == KIND_COPC:
            with laspy.CopcReader.open(asset.url) as rd:
                src_crs = _src_crs(rd.header, asset.crs or in_srs)
                bx0, by0, bx1, by1 = _bounds_in(aoi, src_crs)
                b = laspy.copc.Bounds(mins=np.array([bx0, by0]),
                                      maxs=np.array([bx1, by1]))
                name = os.path.basename(urlparse(asset.url).path)
                yield name, rd.header, src_crs, [rd.query(bounds=b)]
            continue
        if asset.members:
            paths = _download_members(asset.url, asset.members, dl_dir, session)
        else:
            paths = _extract_points(_download(asset.url, dl_dir, session), work)
        for path in paths:
            with laspy.open(path) as f:
                yield (os.path.basename(path), f.header,
                       _src_crs(f.header, asset.crs or in_srs), f.chunk_iterator(CHUNK))


def process(assets: list[Asset], aoi: AOI, out_path: str,
            session: requests.Session | None = None,
            workdir: str | None = None,
            in_srs: str | None = None,
            max_points: int | None = None) -> str:
    """Fetch, reproject-to-UTM, crop, and merge `assets` into `out_path`.

    `in_srs` is a fallback CRS applied ONLY to tiles whose header lacks one.
    Leave None to trust each tile's header (correct for multi-zone collections).
    `max_points` caps the output size: tiles denser than
    max_points / AOI area are randomly thinned to that density.
    """
    import laspy  # local import so the dep is only needed when cropping

    session = session or make_session()
    work = workdir or tempfile.mkdtemp(prefix="lidar_")
    os.makedirs(work, exist_ok=True)
    dl_dir = os.path.join(work, "downloads")
    os.makedirs(dl_dir, exist_ok=True)

    if not assets:
        raise RuntimeError("No assets to process.")

    # EPT octree nodes are many small files on S3; fetch them in
    # parallel up front (_tiles then finds them on disk). Tile hosts such as
    # rockyweb stay sequential so they are not hit harder.
    ept_urls = [a.url for a in assets if a.kind == KIND_EPT]
    if ept_urls:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda u: _download(u, dl_dir, session), ept_urls))

    target = aoi.target_crs
    xmin, ymin, xmax, ymax = aoi.bounds_proj

    # 2. Output header: lean point format (see OUT_POINT_FORMAT), target CRS.
    out_header = laspy.LasHeader(version="1.4", point_format=OUT_POINT_FORMAT)
    out_header.add_crs(target)
    copy_dims = list(KEEP_DIMS)
    target_density = (max_points / ((xmax - xmin) * (ymax - ymin))
                      if max_points else None)
    rng = np.random.default_rng(0)

    # 3. Stream each tile: reproject X/Y, mask to AOI, accumulate survivors.
    xs: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    zs: list[np.ndarray] = []
    acc: dict[str, list[np.ndarray]] = {d: [] for d in copy_dims}
    kept = 0

    for name, header, src_crs, chunks in _tiles(assets, aoi, dl_dir, work,
                                                session, in_srs):
        tf = Transformer.from_crs(src_crs, target, always_xy=True)
        tile_dims = set(header.point_format.dimension_names)
        keep_frac = 1.0
        if target_density:
            density = _tile_density(header, tf)
            if density > target_density:
                keep_frac = target_density / density
        for pts in chunks:
            X, Y = tf.transform(np.asarray(pts.x), np.asarray(pts.y))
            m = (X >= xmin) & (X <= xmax) & (Y >= ymin) & (Y <= ymax)
            if keep_frac < 1.0:
                m &= rng.random(len(m)) < keep_frac
            k = int(m.sum())
            if k == 0:
                continue
            xs.append(X[m]); ys.append(Y[m]); zs.append(np.asarray(pts.z)[m])
            for d in copy_dims:
                # Missing dim on a heterogeneous tile -> zero-fill to keep
                # column lengths aligned (single-collection tiles are uniform,
                # so this is a rare safety net).
                acc[d].append(np.asarray(pts[d])[m] if d in tile_dims
                              else np.zeros(k, dtype=np.uint16))
            kept += k
        print(f"  {name}: kept {kept} pts so far")

    if kept == 0:
        raise RuntimeError("No points fell inside the AOI "
                           "(check coverage / CRS / bounds).")

    # 4. Assemble and write.
    X = np.concatenate(xs); Y = np.concatenate(ys); Z = np.concatenate(zs)
    cols = {d: np.concatenate(acc[d]) for d in copy_dims}
    if max_points and kept > max_points:
        # per-tile thinning is approximate (EPT spreads a location's
        # points over several octree depths); trim to the budget exactly.
        keep = np.sort(rng.choice(kept, size=max_points, replace=False))
        X, Y, Z = X[keep], Y[keep], Z[keep]
        cols = {d: v[keep] for d, v in cols.items()}
        print(f"  thinned {kept} -> {max_points} points (max_points)")
        kept = max_points
    out_header.offsets = [np.floor(X.min()), np.floor(Y.min()), np.floor(Z.min())]
    out_header.scales = [OUT_SCALE, OUT_SCALE, OUT_SCALE]

    out = laspy.LasData(out_header)
    out.x = X; out.y = Y; out.z = Z
    for d in copy_dims:
        out[d] = cols[d]

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    out.write(out_path)   # .laz -> compressed via lazrs backend; .las -> raw
    print(f"  merged {kept} points -> {out_path}")
    return out_path
