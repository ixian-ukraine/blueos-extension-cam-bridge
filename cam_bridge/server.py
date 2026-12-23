"""Camera bridge: answers the UGV streams pages with CORS and hands each camera
request to the right vendor driver.

Request handling (handle_light) is a plain function so it can be tested without
HTTP; the HTTP layer below only parses, routes and serialises.
"""
from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import math
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Tuple

from .drivers import DRIVERS, Detector, by_name
from .drivers.base import LIGHTS, MODES, CamError, LoginError
from .settings import Settings, SettingsStore

API_VERSION = 4
GUARD_HOLD_S = 60.0
MAX_BODY = 65536
MAX_DRAIN = 1 << 20  # read (and drop) at most this much of an oversized body


def cam_allowed(host: str, nets: list) -> bool:
    """True if every address `host` resolves to is inside `nets` (or no nets are set).
    Keeps the bridge from being used to reach anything that is not a camera."""
    if not nets:
        return True
    try:
        addrs = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addrs = {ipaddress.ip_address(i[4][0].split('%')[0]) for i in socket.getaddrinfo(host, None)}
        except OSError:
            return False
    return bool(addrs) and all(any(a in n for n in nets) for a in addrs)


def camera_key(cam: str) -> str:
    """One spelling per camera: scheme://host:port, lower-case, no path."""
    u = urllib.parse.urlparse(cam.strip())
    if u.scheme.lower() not in ('http', 'https') or not u.hostname:
        raise ValueError('cam must be an http(s) camera URL')
    scheme = u.scheme.lower()
    port = u.port or (443 if scheme == 'https' else 80)  # .port raises ValueError when invalid
    host = u.hostname.lower()
    if ':' in host:
        host = f'[{host}]'
    return f'{scheme}://{host}:{port}'


class LoginGuard:
    """After a failed login, keep away from that camera for hold_s seconds, so the
    page's automatic refreshes cannot lock the camera's account. Different
    credentials, or a successful login, lift the hold."""

    def __init__(self, hold_s: float = GUARD_HOLD_S, clock=time.monotonic):
        self.hold_s, self.clock = hold_s, clock
        self._failed = {}  # key -> (credential fingerprint, until)
        self._lock = threading.Lock()

    @staticmethod
    def _fp(user: str, password: str) -> str:
        return hashlib.sha256(f'{user}\0{password}'.encode()).hexdigest()

    def blocked(self, key: str, user: str, password: str) -> int:
        with self._lock:
            hit = self._failed.get(key)
            if hit is None:
                return 0
            fp, until = hit
            left = until - self.clock()
            if fp != self._fp(user, password) or left <= 0:
                del self._failed[key]
                return 0
            return math.ceil(left)

    def failed(self, key: str, user: str, password: str) -> None:
        with self._lock:
            self._failed[key] = (self._fp(user, password), self.clock() + self.hold_s)

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failed.pop(key, None)


def _err(code: int, msg: str) -> Tuple[int, dict]:
    return code, {'ok': False, 'error': msg}


def handle_light(req: object, settings: Settings, detector: Detector, guard: LoginGuard) -> Tuple[int, dict]:
    """POST /light. Read (no mode) or set a camera light; answer with the state the
    camera reports afterwards."""
    if not isinstance(req, dict):
        return _err(400, 'request must be a JSON object')
    cam = req.get('cam')
    try:
        key = camera_key(cam if isinstance(cam, str) else '')
    except ValueError:
        return _err(400, 'cam must be an http(s) camera URL')
    light = req.get('light') or 'ir'
    if light not in LIGHTS:
        return _err(400, f'light must be one of: {", ".join(LIGHTS)}')
    mode = req.get('mode')
    if mode is not None and mode not in MODES:
        return _err(400, f'mode must be one of: {", ".join(MODES)}')
    vendor = req.get('vendor')
    drv = None
    if vendor is not None:
        try:
            drv = by_name(vendor) if isinstance(vendor, str) else by_name('')
        except KeyError:
            return _err(400, f'unknown vendor {vendor!r}; known: {", ".join(d.vendor for d in DRIVERS)}')
    host = urllib.parse.urlparse(key).hostname
    if not cam_allowed(host, settings.cam_nets):
        nets = ', '.join(str(n) for n in settings.cam_nets)
        return _err(403, f'{host} is outside the camera networks ({nets})')

    user = password = ''
    try:
        if drv is None:
            drv = detector.detect(key)
        pi_user, pi_pass = settings.creds.get(drv.vendor, ('admin', ''))
        if pi_pass:  # logins kept on the Pi win over the page's
            user, password = pi_user, pi_pass
        else:
            user, password = str(req.get('user') or pi_user or 'admin'), str(req.get('pass') or '')
        wait = guard.blocked(key, user, password)
        if wait:
            return _err(502, f'camera login failed recently, retry in {wait} s (or fix the login)')
        with drv(key, user, password) as d:
            lights = d.lights()
            if light in lights:
                res = d.set(light, mode) if mode else d.read(light)
            elif mode:
                raise CamError(f'this camera has no {light} light')
            else:
                res = {'mode': 'none'}
            daynight = d.daynight()
        guard.succeeded(key)
    except LoginError as e:
        guard.failed(key, user, password)  # vendor stays cached: the camera did answer
        return _err(502, str(e))
    except CamError as e:
        if vendor is None:
            detector.forget(key)  # maybe a different camera now; probe again next time
        return _err(502, str(e))
    body = dict(res)
    body.update(ok=True, vendor=drv.vendor, lights=lights, light=light, daynight=daynight)
    return 200, body


REGISTER_SERVICE = {
    'name': 'Camera Bridge',
    'description': 'IR and white-light control for the UGV IP cameras, used by the UGV streams pages',
    'icon': 'mdi-lightbulb-night-outline',
    'company': 'Ixian Ukraine',
    'version': str(API_VERSION),
    'webpage': '',
    'api': '',
    'works_in_relative_paths': True,
}

STATUS_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Camera Bridge</title>
<style>body{margin:0;padding:24px;background:#000;color:#62ff7f;font:14px "IBM Plex Mono",ui-monospace,monospace}
h1{font-size:16px;letter-spacing:.12em;margin:0 0 14px}td{padding:2px 14px 2px 0}.dim{color:#3ccf58}
input,button,select{font:inherit;color:#62ff7f;background:#000;border:1px solid #2a8a40;padding:6px 10px}
button{cursor:pointer}pre{white-space:pre-wrap;color:#c8ffd2}</style></head><body>
<h1>CAMERA BRIDGE v%(version)s</h1>
<table><tr><td class="dim">port</td><td>%(port)s</td></tr>
<tr><td class="dim">cameras allowed</td><td>%(nets)s</td></tr>
%(creds)s</table>
<p class="dim">Page setting: Settings &rarr; Cameras &rarr; Bridge URL = http://{host}:%(port)s</p>
<p>Read a camera (read only, nothing is switched):<br>
<input id="cam" size="28" value="http://192.168.2.101">
<select id="vendor"><option value="">auto</option>%(vendors)s</select>
<button onclick="go('ir')">READ IR</button> <button onclick="go('white')">READ WHITE</button></p>
<pre id="out"></pre>
<script>async function go(light){const o=document.getElementById('out');o.textContent='...';
const body={cam:document.getElementById('cam').value,light};const v=document.getElementById('vendor').value;if(v)body.vendor=v;
try{const r=await fetch('light',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
o.textContent=JSON.stringify(await r.json(),null,2);}catch(e){o.textContent=String(e);}}</script></body></html>"""


def status_page(settings: Settings, port: int) -> str:
    esc = html.escape
    creds = ''.join(
        f'<tr><td class="dim">{esc(v)} login</td><td>'
        + (f'{esc(u)} / set on the bridge' if p else 'sent by the page') + '</td></tr>'
        for v, (u, p) in settings.creds.items())
    return STATUS_PAGE % {
        'version': API_VERSION, 'port': port,
        'nets': esc(', '.join(str(n) for n in settings.cam_nets) or 'any (CAM_NETS not set)'),
        'creds': creds,
        'vendors': ''.join(f'<option value="{esc(d.vendor)}">{esc(d.vendor)}</option>' for d in DRIVERS),
    }


def _is_settings(path: str) -> bool:
    return path == '/api/settings' or path.startswith('/api/settings/')


class _Handler(BaseHTTPRequestHandler):
    """CORS * for the pages' API (/light and friends). The settings API sends no
    CORS headers at all, so only the bridge's own page can read or change
    settings: another site open in an operator's browser cannot."""
    server_version = f'cam-bridge/{API_VERSION}'
    store: SettingsStore
    detector: Detector
    guard: LoginGuard

    def _cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Access-Control-Allow-Private-Network', 'true')
        self.send_header('Access-Control-Max-Age', '600')

    def _send(self, code: int, body: bytes, ctype: str, cors: bool = True, extra=()):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        if cors:
            self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict, cors: bool = True, extra=()):
        self._send(code, json.dumps(obj).encode(), 'application/json', cors, extra)

    def do_OPTIONS(self):
        self.send_response(204)
        if not _is_settings(self.path.split('?')[0]):
            self._cors()
        self.end_headers()

    def _get_settings(self, path: str):
        if path == '/api/settings':
            return self._json(200, self.store.public(), cors=False)
        if path == '/api/settings/password':
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            vendor = (q.get('vendor') or [''])[0]
            try:
                pw = self.store.password(vendor)
            except KeyError:
                return self._json(404, {'ok': False, 'error': f'unknown vendor {vendor!r}'}, cors=False)
            return self._json(200, {'password': pw}, cors=False, extra=[('Cache-Control', 'no-store')])
        return self._json(404, {'ok': False, 'error': 'not found'}, cors=False)

    def _post_settings(self, raw: bytes):
        ctype = (self.headers.get('Content-Type') or '').split(';')[0].strip().lower()
        if ctype != 'application/json':  # forces a CORS preflight, which this API never approves
            return self._json(415, {'ok': False, 'error': 'Content-Type must be application/json'}, cors=False)
        try:
            patch = json.loads(raw or b'{}')
        except ValueError:
            return self._json(400, {'ok': False, 'error': 'request body must be JSON'}, cors=False)
        try:
            pub = self.store.update(patch)
        except ValueError as e:
            return self._json(400, {'ok': False, 'error': str(e)}, cors=False)
        except OSError as e:
            self.log_message('settings save failed: %s', e)
            return self._json(500, {'ok': False, 'error': f'could not save settings: {e}'}, cors=False)
        self.log_message('settings saved (networks: %s)', ', '.join(pub['cam_nets']) or 'any')
        return self._json(200, dict(pub, ok=True), cors=False)

    def do_GET(self):
        path = self.path.split('?')[0]
        if _is_settings(path):
            return self._get_settings(path)
        s = self.store.current()
        if path == '/health':
            return self._json(200, {'ok': True, 'version': API_VERSION,
                                    'vendors': [d.vendor for d in DRIVERS],
                                    'cam_nets': [str(n) for n in s.cam_nets],
                                    'creds_on_bridge': {v: bool(p) for v, (_, p) in s.creds.items()}})
        if path == '/register_service':
            return self._json(200, REGISTER_SERVICE)
        if path in ('/', '/index.html'):
            page = status_page(s, self.server.server_address[1]).encode()
            return self._send(200, page, 'text/html; charset=utf-8')
        self._json(404, {'ok': False, 'error': 'not found'})

    def do_POST(self):
        path = self.path.split('?')[0]
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            if 0 < n <= MAX_DRAIN:
                self.rfile.read(n)  # drain so the client sees the answer, not a reset
            self.close_connection = True
            return self._json(400, {'ok': False, 'error': f'request too large (max {MAX_BODY} bytes)'})
        raw = self.rfile.read(n)
        if path == '/api/settings':
            return self._post_settings(raw)
        if path != '/light':
            return self._json(404, {'ok': False, 'error': 'not found'}, cors=not _is_settings(path))
        try:
            req = json.loads(raw or b'{}')
        except ValueError:
            return self._json(400, {'ok': False, 'error': 'request body must be JSON'})
        t0 = time.monotonic()
        try:
            code, body = handle_light(req, self.store.current(), self.detector, self.guard)
        except Exception as e:  # keep serving whatever a driver does
            self.log_message('bug: %r', e)
            code, body = 500, {'ok': False, 'error': f'bridge error: {e}'}
        if isinstance(req, dict):
            self.log_message('%s %s %s -> %s %s (%.0f ms)', req.get('cam'), str(req.get('light') or 'ir').upper(),
                             req.get('mode') or 'read', code, body.get('mode') or body.get('error'),
                             (time.monotonic() - t0) * 1000)
        self._json(code, body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64  # pages refresh every camera at once; default backlog is 5 on older Pythons


def make_server(store: SettingsStore) -> ThreadingHTTPServer:
    s = store.current()
    handler = type('Handler', (_Handler,), {'store': store, 'detector': Detector(), 'guard': LoginGuard()})
    return _Server((s.listen, s.port), handler)
