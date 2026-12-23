# vim: ft=dockerfile
# Camera Bridge: IR / white-light control of the UGV IP cameras for the streams pages.
FROM python:3.12-alpine

LABEL version="1.1.0"
LABEL org.opencontainers.image.source="https://github.com/ixian-ukraine/blueos-extension-cam-bridge"

COPY cam_bridge /app/cam_bridge
WORKDIR /app

# Defaults; change them in the extension's BlueOS settings ("Env": [...]).
ENV BRIDGE_LISTEN=0.0.0.0 \
    BRIDGE_PORT=8765 \
    CAM_NETS=192.168.2.0/24 \
    PYTHONUNBUFFERED=1

EXPOSE 8765
USER nobody
CMD ["python3", "-m", "cam_bridge"]

# Fixed host port 8765 so the pages find the bridge at http://{host}:8765 on every
# Pi address (Wi-Fi/LAN and VPN). Cameras are reached through the Pi's routing.
LABEL permissions='\
{\
    "ExposedPorts": {"8765/tcp": {}},\
    "HostConfig": {"PortBindings": {"8765/tcp": [{"HostPort": "8765"}]}},\
    "Env": ["CAM_NETS=192.168.2.0/24", "DAHUA_USER=admin", "DAHUA_PASS=", "UNIVIEW_USER=admin", "UNIVIEW_PASS="]\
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
