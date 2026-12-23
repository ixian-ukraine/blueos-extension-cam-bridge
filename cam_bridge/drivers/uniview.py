"""Uniview cameras over LAPI (HTTP + JSON, digest auth).

Calls and values come from the camera's own web UI (device_cap.xml, image page,
language file) and were confirmed on an IPC2124LB-AF28K-A2
(firmware DIPC-B6118.1.72.C00018.250811):

  GET/PUT /LAPI/V1.0/Channels/0/Image/IRCtrl    Enable: 0/1 = Smart Illumination off/on
                                                 Mode: 0 global, 1 overexposure restrain, 3 custom level
  GET/PUT /LAPI/V1.0/Channels/0/Image/Exposure  DayNight.Mode: 0 auto, 1 colour, 2 B&W, 3 scheduled

Uniview lights IR only in night (B&W) mode, so the page's modes map to both:
  on   = Smart Illumination on,  Day/Night forced B&W
  auto = Smart Illumination on,  Day/Night auto
  off  = Smart Illumination off (a B&W forced by "on" goes back to auto)

Digest auth is done here, not with urllib's handler: that handler retries a
rejected password up to five more times, which locks the camera's account.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from typing import List, Optional

from .base import TIMEOUT_S, CamError, Driver, LoginError, Unreachable

INFO = '/LAPI/V1.0/System/DeviceBasicInfo'
CH = '/LAPI/V1.0/Channels/0/'
DAYNIGHT = {0: 'auto', 1: 'color', 2: 'bw', 3: 'auto'}
DN_AUTO, DN_COLOR, DN_BW = 0, 1, 2


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _challenge(headers) -> Optional[dict]:
    h = headers.get('WWW-Authenticate') or ''
    if not h.lower().startswith('digest '):
        return None
    return dict(re.findall(r'(\w+)="?([^",]*)"?', h[7:]))


def _json(raw: bytes):
    try:
        return json.loads(raw or b'{}')
    except ValueError:
        return None


class Uniview(Driver):
    vendor = 'uniview'

    @classmethod
    def probe(cls, base: str, timeout: float) -> bool:
        try:
            with urllib.request.urlopen(base.rstrip('/') + INFO, timeout=timeout) as r:
                body = _json(r.read())
        except urllib.error.HTTPError as e:
            if e.code != 401 or _challenge(e.headers) is None:
                return False
            body = _json(e.read())
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(f'camera not reachable: {getattr(e, "reason", e)}')
        except Exception:
            return False
        return isinstance(body, dict) and isinstance(body.get('Response'), dict) \
            and 'ResponseURL' in body['Response']

    def __init__(self, base: str, user: str, password: str):
        super().__init__(base, user, password)
        self._chal = None
        self._nc = 0
        self._cache = {}

    def _auth_header(self, method: str, uri: str) -> str:
        c = self._chal
        self._nc += 1
        nc, cnonce = f'{self._nc:08x}', os.urandom(8).hex()
        ha1 = _md5(f'{self.user}:{c.get("realm", "")}:{self.password}')
        ha2 = _md5(f'{method}:{uri}')
        resp = _md5(f'{ha1}:{c.get("nonce", "")}:{nc}:{cnonce}:auth:{ha2}')
        parts = [f'username="{self.user}"', f'realm="{c.get("realm", "")}"', f'nonce="{c.get("nonce", "")}"',
                 f'uri="{uri}"', 'algorithm=MD5', f'response="{resp}"', 'qop=auth', f'nc={nc}', f'cnonce="{cnonce}"']
        if c.get('opaque'):
            parts.append(f'opaque="{c["opaque"]}"')
        return 'Digest ' + ', '.join(parts)

    def _send(self, method: str, uri: str, body: Optional[bytes]):
        """One HTTP exchange. Returns (status, headers, raw body)."""
        req = urllib.request.Request(self.base + uri, data=body, method=method)
        if body is not None:
            req.add_header('Content-Type', 'application/json')
        if self._chal is not None:
            req.add_header('Authorization', self._auth_header(method, uri))
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(f'camera not reachable: {getattr(e, "reason", e)}')

    def _request(self, method: str, uri: str, body: Optional[bytes] = None):
        status, headers, raw = self._send(method, uri, body)
        if status == 401:
            chal = _challenge(headers)
            fresh = self._chal is None or (chal or {}).get('stale', '').lower() == 'true'
            if chal is None or not fresh:
                raise LoginError('camera login failed: Not Authorized')
            self._chal, self._nc = chal, 0
            status, headers, raw = self._send(method, uri, body)  # exactly one authenticated retry
            if status == 401:
                raise LoginError('camera login failed: Not Authorized')
        doc = _json(raw)
        resp = doc.get('Response') if isinstance(doc, dict) else None
        if not isinstance(resp, dict):
            raise CamError(f'camera HTTP {status} on {uri} (not a Uniview LAPI device?)')
        if resp.get('ResponseCode') != 0:
            raise CamError(f'{uri} failed: {resp.get("ResponseString") or resp.get("ResponseCode")}')
        return resp.get('Data')

    def login(self) -> None:
        self._request('GET', INFO)

    def logout(self) -> None:
        self._chal = None  # LAPI digest has no session to close

    def _get(self, name: str) -> dict:
        if name not in self._cache:
            data = self._request('GET', CH + name)
            if not isinstance(data, dict):
                raise CamError(f'{CH + name} returned no data')
            self._cache[name] = data
        return self._cache[name]

    def _put(self, name: str, data: dict) -> None:
        self._request('PUT', CH + name, json.dumps(data).encode())
        self._cache.pop(name, None)  # read back from the camera next time

    def lights(self) -> List[str]:
        try:
            self._get('Image/IRCtrl')
        except LoginError:
            raise
        except Unreachable:
            raise
        except CamError:
            return []
        return ['ir']

    def _require(self, light: str):
        if light not in self.lights():
            raise CamError(f'this camera has no {light} light')

    def read(self, light: str) -> dict:
        self._require(light)
        enable = self._get('Image/IRCtrl').get('Enable')
        dn = (self._get('Image/Exposure').get('DayNight') or {}).get('Mode')
        if not enable or dn == DN_COLOR:
            mode = 'off'
        elif dn == DN_BW:
            mode = 'on'
        else:
            mode = 'auto'
        return {'mode': mode}

    def set(self, light: str, mode: str) -> dict:
        self._require(light)
        ir = dict(self._get('Image/IRCtrl'))
        exp = json.loads(json.dumps(self._get('Image/Exposure')))  # deep copy
        dn = exp.setdefault('DayNight', {})
        want_dn = {'on': DN_BW, 'auto': DN_AUTO}.get(mode)
        if mode == 'off' and dn.get('Mode') == DN_BW:
            want_dn = DN_AUTO  # don't leave the picture stuck in B&W without IR
        ir['Enable'] = 0 if mode == 'off' else 1
        self._put('Image/IRCtrl', ir)
        if want_dn is not None and dn.get('Mode') != want_dn:
            dn['Mode'] = want_dn
            self._put('Image/Exposure', exp)
        return self.read(light)

    def daynight(self) -> Optional[str]:
        try:
            dn = (self._get('Image/Exposure').get('DayNight') or {}).get('Mode')
        except CamError:
            return None
        return DAYNIGHT.get(dn, None if dn is None else str(dn))
