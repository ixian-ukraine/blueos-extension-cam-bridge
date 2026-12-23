"""python3 -m cam_bridge: run the bridge (settings file, else options and environment)."""
from __future__ import annotations

import os
import sys

from .drivers import DRIVERS
from .server import API_VERSION, make_server
from .settings import SettingsStore, load_settings


def main(argv=None) -> int:
    store = SettingsStore.load(load_settings(sys.argv[1:] if argv is None else argv, os.environ))
    s = store.current()
    srv = make_server(store)
    logins = ', '.join(f"{v}: {'on bridge' if p else 'from page'}" for v, (_, p) in s.creds.items())
    print(f'cam-bridge v{API_VERSION} listening on http://{s.listen}:{srv.server_address[1]}'
          f"  vendors: {', '.join(d.vendor for d in DRIVERS)}"
          f"  cameras: {', '.join(map(str, s.cam_nets)) or 'any'}"
          f'  login: {logins}'
          f"  settings: {s.settings_file or 'in memory'}  (Ctrl+C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
