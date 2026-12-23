"""Fake Uniview camera speaking LAPI with HTTP digest auth on 127.0.0.1, seeded
with answers captured from a real IPC2124LB-AF28K-A2 (tests/fixtures/uniview_*.json)."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler

from tests.fake_dahua import _Base, fixture

REALM = '88263f5b7eb2'
NONCE = 'fakenonce0123456789'
OPAQUE = '07c984bd79faee74498abe2331d5e8db'
CH = '/LAPI/V1.0/Channels/0'


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


def _lapi(url, code=0, string='Succeed', status=200, data=None):
    return {'Response': {'ResponseURL': url, 'ResponseCode': code, 'SubResponseCode': 0,
                         'ResponseString': string, 'StatusCode': status, 'StatusString': string,
                         'Data': data if data is not None else 'null'}}


class _UniviewHandler(BaseHTTPRequestHandler):
    def _send(self, status, obj, headers=()):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain')
        for k, v in headers:
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self, method):
        f = self.fake
        h = self.headers.get('Authorization') or ''
        if not h.startswith('Digest '):
            return False
        p = dict(re.findall(r'(\w+)="?([^",]+)"?', h[7:]))
        ha1 = md5(f'{p.get("username")}:{REALM}:{f.password}')
        ha2 = md5(f'{method}:{p.get("uri")}')
        want = md5(f'{ha1}:{p.get("nonce")}:{p.get("nc")}:{p.get("cnonce")}:{p.get("qop")}:{ha2}')
        return p.get('username') == f.user and p.get('nonce') == NONCE and p.get('response') == want

    def _handle(self, method):
        f = self.fake
        path = self.path.split('?')[0]
        with f.lock:
            f.calls.append((method, path))
        if not path.startswith('/LAPI/'):
            data = b'404 Not Found'
            self.send_response(404)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        body = b''
        if method == 'PUT':
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if not self._authorized(method):
            with f.lock:
                f.auth_failures += 1
            return self._send(401, _lapi(path, 3, 'Not Authorized', 401),
                              [('WWW-Authenticate', f'Digest realm="{REALM}", nonce="{NONCE}", stale="false", '
                                                    f'algorithm="MD5", qop="auth", opaque="{OPAQUE}"')])
        with f.lock:
            key = path[len(CH) + 1:] if path.startswith(CH + '/') else path
            if key not in f.data:
                return self._send(200, _lapi(path, 1, 'Not Supported', 200))
            if method == 'PUT':
                f.data[key] = json.loads(body)
                f.puts.append((key, json.loads(body)))
                return self._send(200, _lapi(path))
            return self._send(200, _lapi(path, data=copy.deepcopy(f.data[key])))

    def do_GET(self):
        self._handle('GET')

    def do_PUT(self):
        self._handle('PUT')

    def do_POST(self):
        self._handle('POST')


class FakeUniview(_Base):
    handler = _UniviewHandler

    def __init__(self, user='admin', password='secret', ir=True):
        self.user, self.password = user, password
        self.data = {
            '/LAPI/V1.0/System/DeviceBasicInfo': fixture('uniview_device_basic_info.json')['Response']['Data'],
            'Image/Exposure': fixture('uniview_exposure.json')['Response']['Data'],
            'Image/LightMode': fixture('uniview_lightmode.json')['Response']['Data'],
        }
        if ir:
            self.data['Image/IRCtrl'] = fixture('uniview_irctrl.json')['Response']['Data']
        self.calls, self.puts = [], []
        self.auth_failures = 0
        self.lock = threading.Lock()

    @property
    def enable(self):
        return self.data['Image/IRCtrl']['Enable']

    @property
    def daynight(self):
        return self.data['Image/Exposure']['DayNight']['Mode']
