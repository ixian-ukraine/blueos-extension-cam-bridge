"""What every camera driver implements, and the vocabulary shared with the pages.

Light keys and modes are the streams pages' terms; each driver maps them to its
camera's own. A driver instance is one logged-in session, used as a context
manager: `with Driver(base, user, password) as d: d.read('ir')`.
"""
from __future__ import annotations

from typing import List, Optional

LIGHTS = ('ir', 'white')
MODES = ('on', 'off', 'auto')
PROBE_TIMEOUT_S = 3.0
TIMEOUT_S = 8


class CamError(Exception):
    """The camera could not do what was asked: unreachable, refused, unsupported."""


class LoginError(CamError):
    """The camera rejected the credentials (or locked the account)."""


class Unreachable(CamError):
    """Nothing usable came back: connection refused, timed out, no route."""


class Driver:
    vendor = ''

    @classmethod
    def probe(cls, base: str, timeout: float) -> bool:
        """Unauthenticated fingerprint: True if the camera at `base` speaks this API,
        False if it answered in some other way. Raises Unreachable when it could not
        be reached at all, so the page hears "not reachable", not "unknown type"."""
        raise NotImplementedError

    def __init__(self, base: str, user: str, password: str):
        self.base, self.user, self.password = base.rstrip('/'), user, password

    def login(self) -> None:
        raise NotImplementedError

    def logout(self) -> None:
        """End the session. Never raises."""
        raise NotImplementedError

    def __enter__(self):
        self.login()
        return self

    def __exit__(self, *exc):
        self.logout()
        return False

    def lights(self) -> List[str]:
        """The subset of LIGHTS this camera has."""
        raise NotImplementedError

    def read(self, light: str) -> dict:
        """Current state of `light`: {'mode': 'on'|'off'|'auto'|'mixed', ...extras}."""
        raise NotImplementedError

    def set(self, light: str, mode: str) -> dict:
        """Switch `light` to `mode`, then return read(light) as the camera reports it."""
        raise NotImplementedError

    def daynight(self) -> Optional[str]:
        """'color' | 'auto' | 'bw', or None when the camera does not say."""
        raise NotImplementedError
