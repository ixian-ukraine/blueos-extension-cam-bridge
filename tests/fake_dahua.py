"""Fake Dahua camera speaking RPC2 on 127.0.0.1, seeded with tables captured from a
real camera (tests/fixtures/dahua_*.json, DH-IPC on the lab network)."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
REALM = 'Login to FAKE0123'
RANDOM = 'fake-random-1234'


def fixture(name):
    with open(os.path.join(FIXTURES, name)) as f:
        return json.load(f)


def md5u(s):
    return hashlib.md5(s.encode()).hexdigest().upper()


def ir_only(table):
    """Lighting_V2 table with only the InfraredLight entry left in every profile."""
    t = copy.deepcopy(table)
    for ch in t:
        for i, prof in enumerate(ch):
            ch[i] = [l for l in prof if l.get('LightType') == 'InfraredLight']
    return t


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64  # parallel-request tests; default backlog is 5 before Python 3.13


class _Base:
    """start()/stop()/context manager around a ThreadingHTTPServer on a free port."""
    handler = None

    def start(self):
        owner = self

        class H(self.handler):
            fake = owner

            def log_message(self, *a):
                pass
        self.httpd = _Server(('127.0.0.1', 0), H)
        self.port = self.httpd.server_address[1]
        self.base = f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


class _DahuaHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        f = self.fake
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
        method, params = body.get('method'), body.get('params') or {}
        with f.lock:
            if self.path == '/RPC2_Login':
                ans = f.login(params)
            elif self.path == '/RPC2':
                ans = f.rpc(method, params)
            else:
                self.send_error(404)
                return
        ans['id'] = body.get('id')
        data = json.dumps(ans).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeDahua(_Base):
    handler = _DahuaHandler

    def __init__(self, user='admin', password='secret', lighting_v2=True, lighting_v1=True, ir_only_v2=False):
        self.user, self.password = user, password
        self.tables = {'VideoInMode': fixture('dahua_videoinmode.json'),
                       'VideoInOptions': fixture('dahua_videoinoptions.json')}
        if lighting_v2:
            v2 = fixture('dahua_lighting_v2.json')
            self.tables['Lighting_V2'] = ir_only(v2) if ir_only_v2 else v2
        if lighting_v1:
            self.tables['Lighting'] = fixture('dahua_lighting_v1.json')
        self.calls = []          # (method, config name or None)
        self.denied = set()      # config names answered with "No permission"
        self.lock = threading.Lock()

    def login(self, params):
        self.calls.append(('login', 'step2' if params.get('password') else 'step1'))
        if not params.get('password'):
            return {'result': False, 'session': 'S1', 'error': {'code': 268632079, 'message': 'Component error: login challenge!'},
                    'params': {'realm': REALM, 'random': RANDOM, 'encryption': 'Default'}}
        want = md5u(f'{self.user}:{RANDOM}:{md5u(f"{self.user}:{REALM}:{self.password}")}')
        if params.get('userName') == self.user and params.get('password') == want:
            return {'result': True, 'session': 'S2', 'params': {'keepAliveInterval': 60}}
        return {'result': False, 'session': 'S1', 'error': {'code': 268632085, 'message': 'User or password not valid'},
                'params': {'remainLoginTimes': 4}}

    def rpc(self, method, params):
        name = params.get('name') if isinstance(params, dict) else None
        self.calls.append((method, name))
        if method == 'configManager.getConfig':
            if name in self.denied:
                return {'result': False, 'error': {'code': 268632075, 'message': 'No permission'}}
            if name in self.tables:
                return {'result': True, 'params': {'table': copy.deepcopy(self.tables[name])}}
            return {'result': False, 'error': {'code': 268959743, 'message': 'Unknown error! error code was not set in service!'}}
        if method == 'configManager.setConfig':
            self.tables[name] = copy.deepcopy(params['table'])
            return {'result': True, 'params': None}
        if method == 'global.logout':
            return {'result': True, 'params': None}
        return {'result': False, 'error': {'message': 'unknown method'}}

    def modes(self, light_type, name='Lighting_V2'):
        """Mode of `light_type` in every profile of channel 0."""
        out = []
        for prof in self.tables[name][0]:
            for l in (prof if isinstance(prof, list) else [prof]):
                if l.get('LightType', 'InfraredLight') == light_type:
                    out.append(l['Mode'])
        return out


class _HtmlHandler(BaseHTTPRequestHandler):
    def _html(self):
        data = b'<html><body>router</body></html>'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _html


class HtmlServer(_Base):
    """A device that is not a camera: answers every request with an HTML page."""
    handler = _HtmlHandler


def closed_port_base():
    """URL of a localhost port nothing listens on."""
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return f'http://127.0.0.1:{port}'
