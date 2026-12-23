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

Open **Camera Bridge** in the BlueOS sidebar (or `http://<pi>:8765/`). Its
**Settings** section has:

- **camera networks**: comma-separated subnets the bridge may contact (default
  `192.168.2.0/24`; empty = any host).
- **user / password per vendor** (Dahua, Uniview). The password field stays empty:
  leave it empty to keep the stored password, type a new one to replace it, or tick
  **clear** to remove it. **REVEAL** shows the stored password; **HIDE** masks it
  again.

**SAVE** applies the change to the next camera request, without a restart, and
writes it to `/usr/blueos/extensions/cam-bridge/settings.json` on the Pi, so it
survives restarts and extension updates.

Set the password for every camera vendor on the UGV. When a vendor's password is
set on the Pi, it replaces whatever the page sends. When it isn't, the page's
single camera login is sent to every camera of that vendor. After a failed login
the bridge leaves that camera alone for 60 s, so automatic page refreshes cannot
lock the camera's account. Saving a new password lifts that pause at once.

The page has no login of its own, the same as BlueOS: anyone who can reach the Pi
can open it. The settings API answers only the bridge's own page, so an ordinary
web page open in an operator's browser cannot read or change settings. A targeted
DNS-rebinding attack could still get through, the same exposure BlueOS itself has.

**Updating from 1.1.0 or older:** BlueOS's Update discards the extension's
**Custom settings**, including the `Env` logins (`DAHUA_PASS`, `UNIVIEW_PASS`,
`CAM_NETS`). Note them before updating, then open **Settings** on the bridge page,
enter them and press **SAVE**. Until then the bridge uses the page's camera login.
From 1.2.0 on, settings live in the file and survive updates.

If the page says the settings folder **is not a mounted folder**, the extension
is running without its `Binds` (for example after pasting old Custom settings):
changes work but are lost when the container is recreated.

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
- IR only helps in black & white, so for **both vendors** switching IR also sets
  Day/Night: `on` forces B&W, `auto` sets Day/Night to auto, `off` returns a B&W
  forced by `on` to auto (a Day/Night set to colour by hand stays colour). White
  light never touches Day/Night.
- Dahua cameras run one illuminator at a time: switching a light on or to auto
  turns the others off. Day/Night is set in all three profiles (normal, day,
  night), because the camera switches profiles by itself.
- Uniview: IR is Smart Illumination plus Day/Night. A Uniview camera whose
  Day/Night is forced to colour reads as `off`, because IR cannot fire. Tested on
  IPC2124LB-AF28K-A2 (IR only, so `white` reads `none`).

Errors are `{"ok": false, "error": "..."}` with status 400 (bad request), 403
(camera outside `CAM_NETS`), 404, 502 (camera unreachable, unknown type, login
failed or paused, light missing) or 500 (bridge bug).

Also: `GET /health`, `GET /register_service` (BlueOS sidebar entry).

Settings API, used by the bridge's page. It sends no CORS headers, so ordinary
web pages cannot use it from a browser:

- `GET /api/settings` → `{"cam_nets": [...], "vendors": {"dahua": {"user": "admin", "password_set": true}, ...}, "persisted": true, "persist_note": null, "load_error": null}` (no passwords).
- `GET /api/settings/password?vendor=dahua` → `{"password": "..."}` (`Cache-Control: no-store`).
- `POST /api/settings`, `Content-Type: application/json` required (else 415):
  `{"cam_nets": "192.168.2.0/24", "vendors": {"dahua": {"user": "admin", "password": "new", "clear": false}}}`.
  Fields left out are kept; an empty `password` keeps the stored one. 400 for bad
  input, 500 if the file cannot be written (the old settings stay).

## Run on a laptop

Python 3.8+, standard library only:

```sh
git clone https://github.com/ixian-ukraine/blueos-extension-cam-bridge
cd blueos-extension-cam-bridge
python3 -m cam_bridge                       # http://127.0.0.1:8765, any camera address
python3 -m cam_bridge --listen 0.0.0.0 --cam-nets 192.168.2.0/24
```

Options: `--listen`, `--port`, `--cam-nets`, `--settings-file`; logins come from
the environment (`DAHUA_PASS=... python3 -m cam_bridge`). Without a settings file
(`--settings-file` / `SETTINGS_FILE`), changes made on the bridge's page last until
it stops. In the streams page, set **Settings → Cameras → Bridge URL** to
`http://127.0.0.1:8765`.

## Adding a camera vendor

1. Add `cam_bridge/drivers/<vendor>.py` with a `Driver` subclass
   (`cam_bridge/drivers/base.py` describes each method). `probe` must recognise
   the camera without logging in: `True` for its API, `False` for any other
   answer, `Unreachable` when nothing answered.
2. Append the class to `DRIVERS` in `cam_bridge/drivers/__init__.py`. Its
   `<VENDOR>_USER` / `<VENDOR>_PASS` settings exist from then on.
3. Add a fake camera under `tests/` built from exchanges captured on a real
   camera, and tests like `tests/test_dahua.py`.
4. Nothing else: the settings page and the settings file pick the new vendor up
   from `DRIVERS`.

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
