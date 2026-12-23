# Camera Bridge (BlueOS extension)

Lets the UGV streams pages (`ugv-streams-simple.html`, `ugv-streams-basic-ir.html`)
switch the IP cameras' IR and white light. A browser cannot talk to the cameras
directly: they send no CORS headers, and Dahua firmware has its CGI service off
and no illuminator control over ONVIF. The bridge runs on the UGV Pi, speaks each
camera's own API, and answers the page.

- One address for every camera: `http://{host}:8765`, where `{host}` is whichever
  Pi address the page uses (Wi-Fi `192.168.2.2` or the VPN address).
- Camera vendors: **Dahua** (RPC2) and **Uniview** (LAPI). Each vendor is one
  driver; the bridge recognises a camera's vendor by itself.
- Camera logins can live on the Pi, so browsers don't need the passwords.
- The bridge only contacts addresses inside `CAM_NETS`.

## Install

From the Ixian Ukraine catalog. In BlueOS open **Extensions → Settings (gear) →
Extensions Manifest → +** and add, once per vehicle:

- **Name:** Ixian Ukraine
- **URL:** `https://raw.githubusercontent.com/ixian-ukraine/blueos-extensions/main/manifest.json`

Then install **Camera Bridge** from the store. Platform: Linux ARM64 (64-bit BlueOS).

If the older manually installed "UGV Camera Bridge" (`ixian.ugv-cam-bridge`) is on
the vehicle, remove it first: both use port 8765.

## Settings

In BlueOS, the extension's **Edit → Custom settings**, `"Env"` list:

| Variable | Default | Meaning |
|---|---|---|
| `CAM_NETS` | `192.168.2.0/24` | Comma-separated subnets the bridge may contact |
| `DAHUA_USER` / `DAHUA_PASS` | `admin` / empty | Login for Dahua cameras |
| `UNIVIEW_USER` / `UNIVIEW_PASS` | `admin` / empty | Login for Uniview cameras |
| `BRIDGE_PORT` | `8765` | Port inside the container; keep it in step with the port binding |

Set the password for every camera vendor on the UGV. When a vendor's password is
set on the Pi, it replaces whatever the page sends. When it isn't, the page's
single camera login is sent to every camera of that vendor. After a failed login
the bridge leaves that camera alone for 60 s, so automatic page refreshes cannot
lock the camera's account.

## Check it

- `http://<pi>:8765/` shows the settings and can read a camera's lights without
  switching anything.
- `http://<pi>:8765/health` → `{"ok": true, "version": 4, "vendors": [...], ...}`.
- Logs: on the Pi's host shell, `docker logs -f` with the container name from
  `docker ps`. Each request logs one line: camera, light, mode, result, time.

## API

JSON in and out, CORS `*` (including Private Network Access preflights).

`POST /light`

```json
{"cam": "http://192.168.2.101", "light": "ir", "mode": "on", "vendor": "dahua", "user": "admin", "pass": "..."}
```

- `cam` (required): the camera's URL on the UGV network. Only scheme, host and
  port are used.
- `light`: `ir` (default) or `white`.
- `mode`: `on`, `off` or `auto`; omit it to only read.
- `vendor`: skip detection; must be a known driver name.
- `user` / `pass`: used only when the vendor's password is not set on the Pi.

Answer:

```json
{"ok": true, "vendor": "dahua", "lights": ["ir", "white"], "light": "ir",
 "mode": "on", "daynight": "bw", "profiles": ["Manual", "Manual", "Manual"], "table": "Lighting_V2"}
```

- `mode` is read back from the camera after switching: `on`, `off`, `auto`,
  `mixed` (profiles disagree), or `none` when the camera has no such light.
- `daynight`: the active profile's colour mode, `color`, `auto` or `bw` (IR only
  helps in `bw`), or `null` when the camera doesn't say.
- Dahua extras: `profiles` (mode per profile), `table` (config used).
- Dahua cameras run one illuminator at a time: switching a light on or to auto
  turns the others off.
- Uniview cameras light IR only in night (black & white) mode, so the bridge
  sets both Smart Illumination and Day/Night: `on` = Smart Illumination on and
  Day/Night forced to B&W; `auto` = Smart Illumination on and Day/Night auto;
  `off` = Smart Illumination off (a B&W forced by `on` returns to auto). A
  Uniview camera whose Day/Night is forced to colour reads as `off`, because IR
  cannot fire. Tested on IPC2124LB-AF28K-A2 (IR only, so `white` reads `none`).

Errors are `{"ok": false, "error": "..."}` with status 400 (bad request), 403
(camera outside `CAM_NETS`), 404, 502 (camera unreachable, unknown type, login
failed or paused, light missing) or 500 (bridge bug).

Also: `GET /health`, `GET /register_service` (BlueOS sidebar entry).

## Run on a laptop

Python 3.8+, standard library only:

```sh
git clone https://github.com/ixian-ukraine/blueos-extension-cam-bridge
cd blueos-extension-cam-bridge
python3 -m cam_bridge                       # http://127.0.0.1:8765, any camera address
python3 -m cam_bridge --listen 0.0.0.0 --cam-nets 192.168.2.0/24
```

The same settings exist as options: `--listen`, `--port`, `--cam-nets`; logins
come from the environment (`DAHUA_PASS=... python3 -m cam_bridge`). In the page,
set **Settings → Cameras → Bridge URL** to `http://127.0.0.1:8765`.

## Adding a camera vendor

1. Add `cam_bridge/drivers/<vendor>.py` with a `Driver` subclass
   (`cam_bridge/drivers/base.py` describes each method). `probe` must recognise
   the camera without logging in: `True` for its API, `False` for any other
   answer, `Unreachable` when nothing answered.
2. Append the class to `DRIVERS` in `cam_bridge/drivers/__init__.py`. Its
   `<VENDOR>_USER` / `<VENDOR>_PASS` settings exist from then on.
3. Add a fake camera under `tests/` built from exchanges captured on a real
   camera, and tests like `tests/test_dahua.py`.
4. Add the vendor's variables to the `Env` list in the Dockerfile's
   `permissions` label and to the settings table above.

Tests: `python3 -m unittest discover -s tests -v`.

## Release

1. Change `LABEL version` in the `Dockerfile`, commit.
2. Push the same version as a tag (e.g. `1.1.0`). The **Publish** workflow runs
   the tests, then the org's shared workflow builds the ARM64 image, smoke-tests
   `/health`, pushes `ghcr.io/ixian-ukraine/blueos-extension-cam-bridge:<tag>` and
   attaches `blueos-manifest.json` to the GitHub release.
3. The catalog picks the release up within the hour (or run **Refresh catalog** in
   `ixian-ukraine/blueos-extensions`).

First release only: make the GHCR package public once (**Package settings →
Change visibility → Public**), then run **Refresh catalog**.
