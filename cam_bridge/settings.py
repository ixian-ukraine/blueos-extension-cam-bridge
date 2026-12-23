"""Bridge settings: where they come from, where they are kept, how the page edits them.

Order: a settings file (SETTINGS_FILE), once it exists, wins. Until then the
command line and environment decide, and the first save from the page writes the
file. The live Settings object is replaced on every change, never mutated, so a
request always sees one consistent version.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field, replace
from typing import Dict, List, Mapping, Optional, Tuple

from .drivers import DRIVERS


@dataclass
class Settings:
    listen: str = '127.0.0.1'
    port: int = 8765
    cam_nets: List = field(default_factory=list)              # ipaddress networks; empty = any host
    creds: Dict[str, Tuple[str, str]] = field(default_factory=dict)  # vendor -> (user, password)
    settings_file: Optional[str] = None                       # None = edits stay in memory
    settings_ephemeral: bool = False                          # file's folder is not a mount (entrypoint.sh)


def parse_nets(value) -> list:
    """'a, b' or ['a', 'b'] -> networks. Raises ValueError with the bad entry."""
    if isinstance(value, str):
        items = value.split(',')
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        items = value
    else:
        raise ValueError('cam_nets must be a comma-separated string or a list of subnets')
    nets = []
    for n in items:
        if n.strip():
            try:
                nets.append(ipaddress.ip_network(n.strip(), strict=False))
            except ValueError as e:
                raise ValueError(f'bad subnet {n.strip()!r}: {e}')
    return nets


def load_settings(argv: list, env: Mapping) -> Settings:
    ap = argparse.ArgumentParser(prog='python3 -m cam_bridge',
                                 description='Camera light bridge for the UGV streams pages.')
    ap.add_argument('--listen', default=env.get('BRIDGE_LISTEN', '127.0.0.1'),
                    help='address to bind (0.0.0.0 to serve the network)')
    ap.add_argument('--port', type=int, default=int(env.get('BRIDGE_PORT', '8765')))
    ap.add_argument('--cam-nets', default=env.get('CAM_NETS', ''),
                    help='comma-separated subnets the bridge may contact; empty = any host')
    ap.add_argument('--settings-file', default=env.get('SETTINGS_FILE') or None,
                    help='JSON file the settings page saves to; once it exists it wins over these options')
    a = ap.parse_args(argv)
    try:
        nets = parse_nets(a.cam_nets)
    except ValueError as e:
        ap.error(f'--cam-nets / CAM_NETS: {e}')
    creds = {}
    for d in DRIVERS:
        v = d.vendor.upper()
        creds[d.vendor] = (env.get(f'{v}_USER') or 'admin', env.get(f'{v}_PASS') or '')
    return Settings(listen=a.listen, port=a.port, cam_nets=nets, creds=creds, settings_file=a.settings_file,
                    settings_ephemeral=env.get('CAM_BRIDGE_SETTINGS_EPHEMERAL') == '1')


def _from_file(base: Settings, doc) -> Settings:
    if not isinstance(doc, dict):
        raise ValueError('not a JSON object')
    # A missing key keeps the start-up list: a trimmed file must never mean "any host".
    nets = parse_nets(doc['cam_nets']) if 'cam_nets' in doc else base.cam_nets
    creds_doc = doc.get('creds', {})
    if not isinstance(creds_doc, dict):
        raise ValueError('creds must be an object')
    creds = dict(base.creds)
    for vendor, c in creds_doc.items():
        if vendor not in creds:
            continue  # a driver this version doesn't have
        if not (isinstance(c, dict) and isinstance(c.get('user'), str) and isinstance(c.get('password', ''), str)):
            raise ValueError(f'creds.{vendor} must have string user and password')
        creds[vendor] = (c['user'] or 'admin', c.get('password', ''))
    return replace(base, cam_nets=nets, creds=creds)


def _to_file(s: Settings) -> dict:
    return {'cam_nets': [str(n) for n in s.cam_nets],
            'creds': {v: {'user': u, 'password': p} for v, (u, p) in s.creds.items()}}


class SettingsStore:
    def __init__(self, initial: Settings, path: Optional[str] = None, load_error: Optional[str] = None):
        self._current = initial
        self.path = path
        self.load_error = load_error
        self._lock = threading.Lock()

    @classmethod
    def load(cls, base: Settings) -> 'SettingsStore':
        path = base.settings_file
        if not path or not os.path.exists(path):
            return cls(base, path)
        try:
            with open(path) as f:
                return cls(_from_file(base, json.load(f)), path)
        except (OSError, ValueError) as e:
            msg = f'{path}: {e}; using start-up settings until the next save'
            print(f'cam-bridge: settings file ignored: {msg}', file=sys.stderr, flush=True)
            return cls(base, path, load_error=msg)

    def current(self) -> Settings:
        return self._current

    def public(self) -> dict:
        s = self._current
        note = None
        if self.path and s.settings_ephemeral:
            note = (f'{os.path.dirname(self.path)} is not a mounted folder: settings are lost when the '
                    'container is recreated (check the extension\'s Binds)')
        return {'cam_nets': [str(n) for n in s.cam_nets],
                'vendors': {v: {'user': u, 'password_set': bool(p)} for v, (u, p) in s.creds.items()},
                'persisted': bool(self.path) and not s.settings_ephemeral,
                'persist_note': note,
                'load_error': self.load_error}

    def password(self, vendor: str) -> str:
        return self._current.creds[vendor][1]

    def update(self, patch) -> dict:
        if not isinstance(patch, dict):
            raise ValueError('settings must be a JSON object')
        with self._lock:
            s = self._current
            nets = parse_nets(patch['cam_nets']) if 'cam_nets' in patch else s.cam_nets
            vendors = patch.get('vendors', {})
            if not isinstance(vendors, dict):
                raise ValueError('vendors must be an object')
            creds = dict(s.creds)
            for vendor, c in vendors.items():
                if vendor not in creds:
                    raise ValueError(f'unknown vendor {vendor!r}; known: {", ".join(creds)}')
                if not isinstance(c, dict):
                    raise ValueError(f'vendors.{vendor} must be an object')
                user, password = creds[vendor]
                if 'user' in c:
                    if not isinstance(c['user'], str) or not c['user'].strip():
                        raise ValueError(f'{vendor}: user must not be empty')
                    user = c['user'].strip()
                if not isinstance(c.get('password', ''), str):
                    raise ValueError(f'{vendor}: password must be text')
                if not isinstance(c.get('clear', False), bool):
                    raise ValueError(f'{vendor}: clear must be true or false')
                if c.get('clear'):
                    password = ''
                elif c.get('password'):
                    password = c['password']
                creds[vendor] = (user, password)
            new = replace(s, cam_nets=nets, creds=creds)
            if self.path:
                self._save(new)  # OSError leaves the live settings untouched
            self._current = new
            self.load_error = None
        return self.public()

    def _save(self, s: Settings) -> None:
        d = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(prefix='.settings-', suffix='.tmp', dir=d)
        try:
            with os.fdopen(fd, 'w') as f:
                os.fchmod(f.fileno(), 0o600)
                json.dump(_to_file(s), f, indent=2)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
