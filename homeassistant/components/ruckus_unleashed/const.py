"""Constants for the Ruckus integration."""

from typing import Final

from homeassistant.const import Platform

DOMAIN = "ruckus_unleashed"
PLATFORMS = [Platform.DEVICE_TRACKER]
SCAN_INTERVAL = 30

CONF_MAC_FILTER = "mac_filter"

MANUFACTURER = "Ruckus"

COORDINATOR = "coordinator"
UNDO_UPDATE_LISTENERS = "undo_update_listeners"

KEY_SYS_CLIENTS = "clients"
KEY_SYS_TITLE = "title"
KEY_SYS_SERIAL = "serial"

API_MESH_NAME: Final = "name"
API_MESH_PSK: Final = "psk"

API_CLIENT_HOSTNAME: Final = "hostname"
API_CLIENT_MAC: Final = "mac"
API_CLIENT_IP: Final = "ip"
API_CLIENT_AP_MAC: Final = "ap"

API_AP_MAC: Final = "mac"
API_AP_SERIALNUMBER: Final = "serial"
API_AP_DEVNAME: Final = "devname"
API_AP_MODEL: Final = "model"
API_AP_FIRMWAREVERSION: Final = "version"

API_SYS_SYSINFO: Final = "sysinfo"
API_SYS_SYSINFO_VERSION: Final = "version"
API_SYS_SYSINFO_SERIAL: Final = "serial"
API_SYS_IDENTITY: Final = "identity"
API_SYS_IDENTITY_NAME: Final = "name"
API_SYS_UNLEASHEDNETWORK: Final = "unleashed-network"
API_SYS_UNLEASHEDNETWORK_TOKEN: Final = "unleashed-network-token"
