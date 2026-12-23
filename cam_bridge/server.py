"""Camera bridge: answers the UGV streams pages with CORS and hands each camera
request to the right vendor driver.

Request handling (handle_light) is a plain function so it can be tested without
HTTP; the HTTP layer below only parses, routes and serialises.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import math
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Tuple

from .drivers import DRIVERS, Detector, by_name
from .drivers.base import LIGHTS, MODES, CamError, LoginError

API_VERSION = 4
GUARD_HOLD_S = 60.0


@dataclass
class Settings:
    listen: str = '127.0.0.1'
    port: int = 8765
    cam_nets: List = field(default_factory=list)              # ipaddress networks; empty = any host
    creds: Dict[str, Tuple[str, str]] = field(default_factory=dict)  # vendor -> (user, password)


def load_settings(argv: list, env: Mapping) -> Settings:
    ap = argparse.ArgumentParser(prog='python3 -m cam_bridge',
                                 description='Camera light bridge for the UGV streams pages.')
    ap.add_argument('--listen', default=env.get('BRIDGE_LISTEN', '127.0.0.1'),
                    help='address to bind (0.0.0.0 to serve the network)')
    ap.add_argument('--port', type=int, default=int(env.get('BRIDGE_PORT', '8765')))
    ap.add_argument('--cam-nets', default=env.get('CAM_NETS', ''),
                    help='comma-separated subnets the bridge may contact; empty = any host')
    a = ap.parse_args(argv)
    try:
        nets = [ipaddress.ip_network(n.strip(), strict=False) for n in a.cam_nets.split(',') if n.strip()]
    except ValueError as e:
        ap.error(f'--cam-nets / CAM_NETS: {e}')
    creds = {}
    for d in DRIVERS:
        v = d.vendor.upper()
        creds[d.vendor] = (env.get(f'{v}_USER') or 'admin', env.get(f'{v}_PASS') or '')
    return Settings(listen=a.listen, port=a.port, cam_nets=nets, creds=creds)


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
