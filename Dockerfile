# vim: ft=dockerfile
# Camera Bridge: IR / white-light control of the UGV IP cameras for the streams pages.
FROM python:3.12-alpine

LABEL version="1.3.0"
LABEL org.opencontainers.image.source="https://github.com/ixian-ukraine/blueos-extension-cam-bridge"

RUN apk add --no-cache su-exec
COPY cam_bridge /app/cam_bridge
COPY entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh
WORKDIR /app

# Settings are edited on the bridge's page and kept in SETTINGS_FILE on the Pi.
# These values only seed the first start (and any <VENDOR>_USER/_PASS given here).
ENV BRIDGE_LISTEN=0.0.0.0 \
    BRIDGE_PORT=8765 \
    CAM_NETS=192.168.2.0/24 \
    SETTINGS_FILE=/usr/blueos/extensions/cam-bridge/settings.json \
    PYTHONUNBUFFERED=1

EXPOSE 8765
# Starts as root only to own the settings folder, then runs as nobody (entrypoint.sh).
ENTRYPOINT ["/entrypoint.sh"]

# Fixed host port 8765 so the pages find the bridge at http://{host}:8765 on every
# Pi address (Wi-Fi/LAN and VPN). Cameras are reached through the Pi's routing.
# The settings folder is a persistent BlueOS mount, so it survives updates.
LABEL permissions='\
{\
    "ExposedPorts": {"8765/tcp": {}},\
    "HostConfig": {\
        "PortBindings": {"8765/tcp": [{"HostPort": "8765"}]},\
        "Binds": ["/usr/blueos/extensions/cam-bridge:/usr/blueos/extensions/cam-bridge"]\
    }\
}'
LABEL authors='[\
    {\
        "name": "Pinnokio",\
        "email": "pinnokio@users.noreply.github.com"\
    }\
]'
LABEL company='{\
        "about": "Camera light control for the UGV streams pages",\
        "name": "Ixian Ukraine"\
    }'
LABEL type="device-integration"
LABEL tags='[\
        "camera",\
        "dahua",\
        "uniview",\
        "illuminator"\
    ]'
LABEL readme='https://raw.githubusercontent.com/ixian-ukraine/blueos-extension-cam-bridge/{tag}/README.md'
LABEL links='{\
        "website": "https://github.com/ixian-ukraine/blueos-extension-cam-bridge",\
        "support": "https://github.com/ixian-ukraine/blueos-extension-cam-bridge/issues"\
    }'
LABEL requirements="core >= 1.1"
