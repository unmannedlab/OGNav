"""Local web interface for OGNav.

    ognav-web [--port 8000] [--runs ognav_runs]

then open http://localhost:8000. Enter a position and extent, follow the
progress, inspect the input rasters, then the costmap. Runs are kept in
--runs (one folder per area) and can be reopened.
"""
import argparse
import contextlib
import glob
import json
import mimetypes
import os
import re
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from ognav.web import render

STATIC = os.path.join(os.path.dirname(__file__), 'static')
DOWNLOADS = ['costmap.tif', 'costmap.npy', 'terrain_costmap.tif', 'terrain_costmap.npy',
             'costmap.png', 'inputs.tif', 'inputs.npy', 'elevation.tif', 'elevation.npy',
             'metadata.json']
RUN_NAME = re.compile(r'^[A-Za-z0-9_.\-]+$')
_RENDERED = {}          # (run_dir, layer, file mtime) -> (png, info)


def render_cached(run_dir, name):
    path = os.path.join(run_dir, render.LAYERS[name][0])
    key = (run_dir, name, os.path.getmtime(path))
    if key not in _RENDERED:
        if len(_RENDERED) > 64:
            _RENDERED.clear()
        _RENDERED[key] = render.render(run_dir, name)
    return _RENDERED[key]


class Job:
    """One pipeline run; events are appended and streamed to clients."""

    def __init__(self, run, params):
        self.run, self.params = run, params
        self.events = []
        self.cond = threading.Condition()
        self.finished = False

    def emit(self, kind, **data):
        with self.cond:
            self.events.append(dict(kind=kind, time=time.time(), **data))
            self.cond.notify_all()

    def wait_events(self, start, timeout=15.0):
        with self.cond:
            if len(self.events) <= start and not self.finished:
                self.cond.wait(timeout)
            return self.events[start:], self.finished


class _LogStream:
    """File-like object turning printed lines into log events."""

    def __init__(self, job):
        self.job, self.buf = job, ''

    def write(self, s):
        self.buf += s
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            if line.strip():
                self.job.emit('log', line=line.rstrip())
        return len(s)

    def flush(self):
        pass


class App:
    def __init__(self, runs_dir):
        self.runs_dir = os.path.abspath(runs_dir)
        os.makedirs(self.runs_dir, exist_ok=True)
        self.job = None
        self.lock = threading.Lock()

    def run_dir(self, run):
        if not RUN_NAME.match(run):
            raise ValueError('bad run name')
        return os.path.join(self.runs_dir, run)

    def start(self, p):
        from ognav.pipeline import run as pipeline_run
        lat, lon = float(p['lat']), float(p['lon'])
        extent = float(p.get('extent') or 1000)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or not 50 <= extent <= 20000:
            raise ValueError('latitude, longitude or extent out of range')
        lidar = [f for pat in re.split(r'[\n,]+', p.get('lidar') or '') if pat.strip()
                 for f in sorted(glob.glob(os.path.expanduser(pat.strip())))]
        if (p.get('lidar') or '').strip() and not lidar:
            raise ValueError('no lidar files match the given path')
        run = f"aoi_{lat:.4f}_{lon:.4f}_{int(extent)}m"
        with self.lock:
            if self.job and not self.job.finished:
                raise RuntimeError('a run is already in progress')
            job = self.job = Job(run, p)
        kwargs = dict(lat=lat, lon=lon, extent=extent, out_dir=self.run_dir(run),
                      lidar=lidar or None, lidar_epsg=int(p['lidar_epsg']) if p.get('lidar_epsg') else None,
                      no_osm=bool(p.get('no_osm')), resolution=float(p.get('resolution') or 2.0),
                      device=p.get('device') or 'auto', lidar_source=p.get('lidar_source') or 'auto',
                      inputs_only=bool(p.get('inputs_only')))

        def work():
            stream = _LogStream(job)
            try:
                with contextlib.redirect_stdout(stream):
                    pipeline_run(**kwargs, log=print,
                                 on_stage=lambda name, info=None: job.emit('stage', stage=name, info=info))
                job.emit('finished', ok=True)
            except Exception as e:
                job.emit('log', line=traceback.format_exc().rstrip())
                job.emit('finished', ok=False, error=str(e))
            finally:
                with job.cond:
                    job.finished = True
                    job.cond.notify_all()

        threading.Thread(target=work, daemon=True).start()
        return run

    def open_folder(self, path):
        """Make an existing OGNav output folder (CLI or elsewhere) viewable:
        linked into the runs folder. Returns its run name."""
        path = os.path.abspath(os.path.expanduser((path or '').strip()))
        if not os.path.isdir(path):
            raise ValueError(f'not a folder: {path}')
        if not any(os.path.exists(os.path.join(path, f)) for f in
                   ('costmap.tif', 'inputs.tif', 'elevation.tif')):
            raise ValueError('no OGNav outputs (costmap.tif / inputs.tif) in that folder')
        if os.path.dirname(path) == self.runs_dir:
            return os.path.basename(path)
        meta_path = os.path.join(path, 'metadata.json')
        if os.path.exists(meta_path):
            meta = json.load(open(meta_path))
            c = meta['center']
            base = f"aoi_{c['lat']:.4f}_{c['lon']:.4f}_{int(meta['extent_m'])}m"
        else:
            base = 'aoi_' + re.sub(r'[^A-Za-z0-9_.\-]+', '_', os.path.basename(path))
        name, n = base, 1
        while os.path.lexists(os.path.join(self.runs_dir, name)):
            link = os.path.join(self.runs_dir, name)
            if os.path.realpath(link) == os.path.realpath(path):
                return name                                   # already opened
            n += 1
            name = f"{base}_{n}"
        os.symlink(path, os.path.join(self.runs_dir, name))
        return name

    def runs(self):
        out = []
        for d in sorted(glob.glob(os.path.join(self.runs_dir, 'aoi_*')), key=os.path.getmtime, reverse=True):
            meta_path = os.path.join(d, 'metadata.json')
            meta = json.load(open(meta_path)) if os.path.exists(meta_path) else {}
            out.append(dict(run=os.path.basename(d), center=meta.get('center'),
                            extent_m=meta.get('extent_m'), created=meta.get('created'),
                            layers=render.available(d)))
        return out


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype='application/json', code=200, headers=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, default=str).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _error(self, code, msg):
            self._send(dict(error=msg), code=code)

        def do_GET(self):
            url = urlparse(self.path)
            parts = [unquote(p) for p in url.path.strip('/').split('/') if p]
            q = parse_qs(url.query)
            try:
                if not parts:
                    return self._static('index.html')
                if parts[0] == 'static' and len(parts) == 2:
                    return self._static(parts[1])
                if parts[:2] == ['api', 'runs'] and len(parts) == 2:
                    return self._send(app.runs())
                if parts[:2] == ['api', 'job']:
                    job = app.job
                    return self._send(dict(run=job.run, finished=job.finished) if job else {})
                if parts[:2] == ['api', 'aoi']:
                    from ognav.pipeline import aoi_corners
                    return self._send(aoi_corners(float(q['lat'][0]), float(q['lon'][0]),
                                                  float(q['extent'][0])))
                if parts[:2] == ['api', 'events']:
                    return self._events(int(q.get('from', ['0'])[0]))
                if parts[:2] == ['api', 'runs'] and len(parts) >= 4:
                    run_dir = app.run_dir(parts[2])
                    if parts[3] == 'layer' and len(parts) == 6 and parts[4] in render.LAYERS:
                        png, info = render_cached(run_dir, parts[4])
                        if parts[5] == 'png':
                            return self._send(png, 'image/png', headers={'Cache-Control': 'no-store'})
                        return self._send(info)
                    if parts[3] == 'value':
                        return self._send(render.values_at(run_dir, float(q['lat'][0]), float(q['lon'][0])))
                    if parts[3] == 'file' and len(parts) == 5 and parts[4] in DOWNLOADS:
                        path = os.path.join(run_dir, parts[4])
                        with open(path, 'rb') as f:
                            return self._send(f.read(), mimetypes.guess_type(path)[0] or 'application/octet-stream',
                                              headers={'Content-Disposition': f'attachment; filename="{parts[2]}_{parts[4]}"'})
                    if parts[3] == 'meta':
                        with open(os.path.join(run_dir, 'metadata.json')) as f:
                            return self._send(f.read())
                self._error(404, 'not found')
            except FileNotFoundError:
                self._error(404, 'not found')
            except (ValueError, KeyError) as e:
                self._error(400, str(e))
            except Exception as e:
                self._error(500, str(e))

        def do_POST(self):
            route = urlparse(self.path).path
            if route not in ('/api/run', '/api/open'):
                return self._error(404, 'not found')
            try:
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
                if route == '/api/open':
                    return self._send(dict(run=app.open_folder(body.get('path'))))
                self._send(dict(run=app.start(body)))
            except (ValueError, KeyError) as e:
                self._error(400, str(e))
            except RuntimeError as e:
                self._error(409, str(e))

        def _static(self, name):
            path = os.path.join(STATIC, os.path.basename(name))
            with open(path, 'rb') as f:
                self._send(f.read(), mimetypes.guess_type(path)[0] or 'text/plain')

        def _events(self, start):
            """Server-sent events of the current job, from event index `start`."""
            job = app.job
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            if job is None:
                return
            i = start
            try:
                while True:
                    events, finished = job.wait_events(i)
                    for ev in events:
                        self.wfile.write(f"id: {i}\ndata: {json.dumps(dict(ev, run=job.run), default=str)}\n\n".encode())
                        i += 1
                    if not events:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    if finished and i >= len(job.events):
                        return
            except (BrokenPipeError, ConnectionResetError):
                return

    return Handler


def main(argv=None):
    ap = argparse.ArgumentParser(prog='ognav-web', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8000)
    ap.add_argument('--runs', default='ognav_runs', help="folder for run outputs")
    a = ap.parse_args(argv)
    app = App(a.runs)
    server = ThreadingHTTPServer((a.host, a.port), make_handler(app))
    server.daemon_threads = True
    print(f"OGNav web interface: http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}"
          f"  (runs in {app.runs_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
