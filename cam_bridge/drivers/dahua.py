"""Dahua cameras over RPC2, the JSON API the camera's own web UI uses.

Why RPC2: on current firmware (e.g. DH-IPC-HDW2449T-S-IL-BE 2.840) the CGI service
is off by default and ONVIF exposes no illuminator control. RPC2 works with both
off, but sends no CORS headers, which is why this bridge exists.

Lights live in the Lighting_V2 config (newer firmware: one entry per LightType per
profile) or the legacy Lighting config (IR only, one dict per profile).

IR only helps in black & white, so IR also sets Day/Night (VideoInOptions
DayNightColor, in the top-level, NormalOptions and NightOptions profiles, since the
camera switches profiles by itself): on = B&W (2), auto = auto (1), off = a B&W
forced by "on" goes back to auto. Same behaviour as the Uniview driver. White
light never touches Day/Night.
"""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.request
from typing import List, Optional

from .base import TIMEOUT_S, CamError, Driver, LoginError, Unreachable

MODE_TO_DAHUA = {'on': 'Manual', 'off': 'Off', 'auto': 'Auto'}
DAHUA_TO_MODE = {v: k for k, v in MODE_TO_DAHUA.items()}
LIGHT_TYPES = {'ir': 'InfraredLight', 'white': 'WhiteLight'}
DAYNIGHT = {0: 'color', 1: 'auto', 2: 'bw'}  # VideoInOptions.DayNightColor
DN_AUTO, DN_BW = 1, 2
BRIGHTNESS_KEYS = ('MiddleLight', 'NearLight', 'FarLight')


def md5u(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest().upper()


def _post(url: str, obj: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(obj).encode(),
                                 headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b'{}')


def _profiles(table):
    """Channel 0's profiles: Lighting_V2 nests [channel][profile][lights]."""
    return table[0] if table and isinstance(table[0], list) else table


def _entries(table, name: str, light_type: str):
    """The chosen light's dict in every profile of channel 0."""
    for prof in _profiles(table):
        if name == 'Lighting_V2':
            e = next((l for l in (prof if isinstance(prof, list) else [prof])
                      if l.get('LightType') == light_type), None)
            if e is not None:
                yield e
        elif light_type == 'InfraredLight':  # legacy Lighting: IR only
            yield prof


class Dahua(Driver):
    vendor = 'dahua'

    @classmethod
    def probe(cls, base: str, timeout: float) -> bool:
        try:
            a = _post(base.rstrip('/') + '/RPC2_Login',
                      {'method': 'global.login', 'id': 1,
                       'params': {'userName': 'admin', 'password': '', 'clientType': 'Web3.0'}}, timeout)
        except urllib.error.HTTPError:  # answered, just not RPC2
            return False
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(f'camera not reachable: {getattr(e, "reason", e)}')
        except Exception:  # non-JSON and the like: some other device
            return False
        return isinstance(a, dict) and isinstance((a.get('params') or {}).get('realm'), str)

    def __init__(self, base: str, user: str, password: str):
        super().__init__(base, user, password)
        self.session, self.seq = None, 0
        self._lighting = None  # (config name, table), fetched once per session

    def _call_raw(self, path: str, obj: dict) -> dict:
        self.seq += 1
        obj = dict(obj, id=self.seq)
        if self.session:
            obj['session'] = self.session
        try:
            return _post(self.base + path, obj, TIMEOUT_S)
        except urllib.error.HTTPError as e:
            raise CamError(f'camera HTTP {e.code} on {path}')
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(f'camera not reachable: {getattr(e, "reason", e)}')
        except ValueError:
            raise CamError(f'camera sent a non-JSON answer on {path} (not a Dahua RPC2 device?)')

    def login(self) -> None:
        a = self._call_raw('/RPC2_Login', {'method': 'global.login',
                                           'params': {'userName': self.user, 'password': '', 'clientType': 'Web3.0'}})
        self.session = a.get('session')
        p = a.get('params') or {}
        realm, rnd, enc = p.get('realm', ''), p.get('random', ''), p.get('encryption', 'Default')
        if enc == 'Basic':
            pw = base64.b64encode(f'{self.user}:{self.password}'.encode()).decode()
        else:  # "Default": two-step MD5 challenge, same as the web UI
            pw = md5u(f'{self.user}:{rnd}:{md5u(f"{self.user}:{realm}:{self.password}")}')
        b = self._call_raw('/RPC2_Login', {'method': 'global.login',
                                           'params': {'userName': self.user, 'password': pw, 'clientType': 'Web3.0',
                                                      'authorityType': enc, 'passwordType': enc}})
        if not b.get('result'):
            msg = (b.get('error') or {}).get('message') or 'login refused'
            bp = b.get('params') or {}
            extra = bp.get('remainLockSecond') or bp.get('remainLoginTimes')
            self.session = None
            raise LoginError(f'camera login failed: {msg}' + (f' ({extra})' if extra is not None else ''))
        self.session = b.get('session', self.session)

    def _call(self, method: str, params) -> dict:
        r = self._call_raw('/RPC2', {'method': method, 'params': params})
        if not r.get('result'):
            raise CamError(f'{method} failed: {(r.get("error") or {}).get("message", "no result")}')
        return r.get('params') or {}

    def logout(self) -> None:
        try:
            if self.session:
                self._call_raw('/RPC2', {'method': 'global.logout', 'params': None})
        except CamError:
            pass
        self.session = None

    def _get_lighting(self):
        """(name, table) of Lighting_V2, else Lighting. Raises with the camera's own
        message when neither can be read (no illuminator, no permission, ...);
        Unreachable propagates as is."""
        if self._lighting is None:
            why = 'no result'
            for n in ('Lighting_V2', 'Lighting'):
                try:
                    self._lighting = (n, self._call('configManager.getConfig', {'name': n})['table'])
                    break
                except Unreachable:
                    raise
                except (CamError, KeyError) as e:
                    why = str(e)
            else:
                raise CamError(f'camera has no Lighting_V2 / Lighting config (no illuminator?): {why}')
        return self._lighting

    def lights(self) -> List[str]:
        name, table = self._get_lighting()
        return [k for k, t in LIGHT_TYPES.items() if next(_entries(table, name, t), None) is not None]

    def _summary(self, name, table, light_type) -> dict:
        modes = [e.get('Mode') for e in _entries(table, name, light_type)]
        mode = (DAHUA_TO_MODE.get(modes[0], str(modes[0]).lower())
                if modes and len(set(modes)) == 1 else 'mixed')
        return {'mode': mode, 'profiles': modes, 'table': name}

    def _require(self, light: str):
        name, table = self._get_lighting()
        light_type = LIGHT_TYPES[light]
        if next(_entries(table, name, light_type), None) is None:
            raise CamError(f'this camera has no {light} ({light_type} in {name})')
        return name, table, light_type

    def read(self, light: str) -> dict:
        return self._summary(*self._require(light))

    def set(self, light: str, mode: str) -> dict:
        name, table, light_type = self._require(light)
        for e in _entries(table, name, light_type):
            e['Mode'] = MODE_TO_DAHUA[mode]
            if mode == 'on':  # make sure "on" is actually visible
                for key in BRIGHTNESS_KEYS:
                    for l in e.get(key) or []:
                        if not l.get('Light'):
                            l['Light'] = 50
        # One illuminator at a time: turning a light on or to auto switches the other
        # illuminators (IR / white / smart-dual) off, or they win and the chosen light
        # never fires. "off" only turns the chosen light off.
        if mode != 'off' and name == 'Lighting_V2':
            for prof in _profiles(table):
                for l in (prof if isinstance(prof, list) else [prof]):
                    if l.get('LightType') != light_type:
                        l['Mode'] = 'Off'
        self._call('configManager.setConfig', {'name': name, 'table': table, 'options': []})
        table = self._call('configManager.getConfig', {'name': name})['table']  # read back = real state
        self._lighting = (name, table)
        if light == 'ir':
            self._set_daynight(mode)
        return self._summary(name, table, light_type)

    def _set_daynight(self, mode: str) -> None:
        """Day/Night to match IR in every profile; written only when something changes."""
        table = self._call('configManager.getConfig', {'name': 'VideoInOptions'})['table']
        vio = table[0] if isinstance(table, list) else table
        changed = False
        for sub in (vio, vio.get('NormalOptions'), vio.get('NightOptions')):
            if not isinstance(sub, dict) or 'DayNightColor' not in sub:
                continue
            cur = sub['DayNightColor']
            new = {'on': DN_BW, 'auto': DN_AUTO}.get(mode, DN_AUTO if cur == DN_BW else cur)
            if new != cur:
                sub['DayNightColor'] = new
                changed = True
        if changed:
            self._call('configManager.setConfig', {'name': 'VideoInOptions', 'table': table, 'options': []})

    def daynight(self) -> Optional[str]:
        """Day/night colour mode of the ACTIVE profile. VideoInMode picks the profile
        (Mode 0 -> Config[0]); profile 0 = top-level options, 1 = NightOptions,
        2 = NormalOptions."""
        try:
            vim = self._call('configManager.getConfig', {'name': 'VideoInMode'})['table'][0]
            vio = self._call('configManager.getConfig', {'name': 'VideoInOptions'})['table'][0]
            prof = (vim.get('Config') or [0])[0] if vim.get('Mode', 0) == 0 else 0
            sub = {1: vio.get('NightOptions'), 2: vio.get('NormalOptions')}.get(prof) or vio
            val = sub.get('DayNightColor', vio.get('DayNightColor'))
            return DAYNIGHT.get(val, str(val))
        except (CamError, KeyError, IndexError, TypeError, AttributeError):
            return None
