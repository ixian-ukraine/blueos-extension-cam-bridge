"""Driver registry and vendor detection.

Adding a vendor: write drivers/<vendor>.py with a Driver subclass and append it
to DRIVERS. Probing follows DRIVERS order; the server derives the vendor's
<VENDOR>_USER / <VENDOR>_PASS settings from Driver.vendor.
"""
from __future__ import annotations

import threading

from .base import PROBE_TIMEOUT_S, CamError, Unreachable
from .dahua import Dahua
from .uniview import Uniview

DRIVERS: list = [Dahua, Uniview]


def by_name(vendor: str, drivers=None) -> type:
    for d in DRIVERS if drivers is None else drivers:
        if d.vendor == vendor:
            return d
    raise KeyError(vendor)


class Detector:
    """Finds and caches which driver a camera needs. Misses are never cached."""

    def __init__(self, drivers=None, probe_timeout: float = PROBE_TIMEOUT_S):
        self.drivers = DRIVERS if drivers is None else drivers
        self.probe_timeout = probe_timeout
        self._cache = {}
        self._lock = threading.Lock()

    def detect(self, base: str) -> type:
        with self._lock:
            hit = self._cache.get(base)
        if hit is not None:
            return hit
        unreachable = None
        for d in self.drivers:  # outside the lock: probes are slow network calls
            try:
                ok = d.probe(base, self.probe_timeout)
            except Unreachable as e:
                unreachable, ok = e, False
            except Exception:  # a probe that blows up just means "not this vendor"
                ok = False
            if ok:
                with self._lock:
                    self._cache[base] = d
                return d
        if unreachable is not None:
            raise unreachable
        raise CamError('unknown camera type (no driver recognised it)')

    def forget(self, base: str) -> None:
        with self._lock:
            self._cache.pop(base, None)
