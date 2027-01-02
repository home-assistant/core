"""Common stuff for Fritz!Tools tests."""

from typing import Any

from fritzconnection.core.exceptions import FritzConnectionException
from fritzconnection.lib.fritzstatus import DefaultConnectionService

from homeassistant.components.fritz.const import DOMAIN
from homeassistant.const import (
    CONF_DEVICES,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
)
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_FRIENDLY_NAME,
    ATTR_UPNP_UDN,
    SsdpServiceInfo,
)

ATTR_HOST = "host"
ATTR_NEW_SERIAL_NUMBER = "NewSerialNumber"

MOCK_HOST = "fake_host"
MOCK_IPS = {
    "fritz.box": "192.168.178.1",
    "printer": "192.168.178.2",
    "server": "192.168.178.3",
    "phone": "192.168.178.4",
    "fritz-repeater": "192.168.178.5",
}
MOCK_MODELNAME = "FRITZ!Box 7530 AX"
MOCK_FIRMWARE = "256.07.29"
MOCK_FIRMWARE_AVAILABLE = "256.07.50"
MOCK_FIRMWARE_RELEASE_URL = (
    "http://download.avm.de/fritzbox/fritzbox-7530-ax/deutschland/fritz.os/info_de.txt"
)

# The serial number needs to be in sync with the MAC address of the router
# because the second is computed from the first one in the code.
MOCK_SERIAL_NUMBER = "1CED6F123411"
MOCK_MESH_MASTER_MAC = "1C:ED:6F:12:34:11"

MOCK_FIRMWARE_INFO = [True, "1.1.1", "some-release-url"]
MOCK_MESH_SSID = "TestSSID"

MOCK_MESH_MASTER_WIFI1_MAC = "1C:ED:6F:12:34:12"
MOCK_MESH_SLAVE_MAC = "1C:ED:6F:12:34:21"
MOCK_MESH_SLAVE_WIFI1_MAC = "1C:ED:6F:12:34:22"

MOCK_FB_SERVICES: dict[str, dict[str, Any]] = {
    "DeviceInfo1": {
        "GetInfo": {
            "NewSerialNumber": MOCK_SERIAL_NUMBER,
            "NewName": "TheName",
            "NewManufacturerName": "AVM",
            "NewManufacturerOUI": "00040E",
            "NewModelName": MOCK_MODELNAME,
            "NewDescription": f"{MOCK_MODELNAME} {MOCK_FIRMWARE}",
            "NewProductClass": "AVMFB7590AX",
            "NewSoftwareVersion": MOCK_FIRMWARE,
            "NewHardwareVersion": MOCK_MODELNAME,
            "NewSpecVersion": "1.0",
            "NewDeviceLog": "long string here ...",
            "NewUpTime": 2518179,
            "NewProvisioningCode": "000.044.004.000",
        },
    },
    "Hosts1": {
        "X_AVM-DE_GetMeshListPath": {},
        "X_AVM-DE_GetHostListPath": {},
    },
    "LANEthernetInterfaceConfig1": {
        "GetStatistics": {
            "NewBytesSent": 23004321,
            "NewBytesReceived": 12045,
        },
    },
    "LANConfigSecurity1": {
        "X_AVM-DE_GetCurrentUser": {
            "NewX_AVM-DE_CurrentUsername": "fake_user",
            "NewX_AVM-DE_CurrentUserRights": (
                "<rights>"
                "<path>BoxAdmin</path><access>readwrite</access>"
                "<path>Phone</path><access>readwrite</access>"
                "<path>Dial</path><access>readwrite</access>"
                "<path>NAS</path><access>none</access>"
                "<path>HomeAuto</path><access>readwrite</access>"
                "<path>App</path><access>readwrite</access>"
                "</rights>"
            ),
        }
    },
    "Layer3Forwarding1": {
        "GetDefaultConnectionService": {
            "NewDefaultConnectionService": "1.WANPPPConnection.1"
        }
    },
    "UserInterface1": {
        "GetInfo": {},
        "X_AVM-DE_GetInfo": {
            "NewX_AVM-DE_AutoUpdateMode": "notify",
            "NewX_AVM-DE_UpdateTime": "2026-05-17T18:54:37+02:00",
            "NewX_AVM-DE_LastFwVersion": "256.08.20,124233",
            "NewX_AVM-DE_LastInfoUrl": "http://download.avm.de/fritzbox/fritzbox-7530-ax/deutschland/fritz.os/info_en.txt",
            "NewX_AVM-DE_CurrentFwVersion": "256.08.25",
            "NewX_AVM-DE_UpdateSuccessful": "succeeded",
        },
    },
    "WANCommonIFC1": {
        "GetCommonLinkProperties": {
            "NewWANAccessType": "DSL",
            "NewLayer1DownstreamMaxBitRate": 10087000,
            "NewLayer1UpstreamMaxBitRate": 2105000,
            "NewPhysicalLinkStatus": "Up",
        },
        "GetAddonInfos": {
            "NewByteSendRate": 3438,
            "NewByteReceiveRate": 67649,
            "NewTotalBytesSent": 1712232562,
            "NewTotalBytesReceived": 5221019883,
            "NewX_AVM_DE_TotalBytesSent64": 1712232562,
            "NeWX_AVM_DE_TotalBytesReceived64": 5221019883,
        },
        "GetTotalBytesSent": {"NewTotalBytesSent": 1712232562},
        "GetTotalBytesReceived": {"NewTotalBytesReceived": 5221019883},
    },
    "WANCommonInterfaceConfig1": {
        "GetCommonLinkProperties": {
            "NewWANAccessType": "DSL",
            "NewLayer1UpstreamMaxBitRate": 51805000,
            "NewLayer1DownstreamMaxBitRate": 318557000,
            "NewPhysicalLinkStatus": "Up",
        }
    },
    "WANDSLInterfaceConfig1": {
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewDataPath": "Interleaved",
            "NewUpstreamCurrRate": 46720,
            "NewDownstreamCurrRate": 292030,
            "NewUpstreamMaxRate": 51348,
            "NewDownstreamMaxRate": 315978,
            "NewUpstreamNoiseMargin": 90,
            "NewDownstreamNoiseMargin": 80,
            "NewUpstreamAttenuation": 70,
            "NewDownstreamAttenuation": 120,
            "NewATURVendor": "41564d00",
            "NewATURCountry": "0400",
            "NewUpstreamPower": 500,
            "NewDownstreamPower": 500,
        }
    },
    "WANIPConn1": {
        "GetStatusInfo": {
            "NewConnectionStatus": "Connected",
            "NewUptime": 35307,
        },
        "GetExternalIPAddress": {"NewExternalIPAddress": "1.2.3.4"},
        "X_AVM_DE_GetExternalIPv6Address": {"NewExternalIPv6Address": "fec0::1"},
    },
    "WANPPPConnection1": {
        "GetInfo": {
            "NewEnable": True,
            "NewConnectionStatus": "Connected",
            "NewUptime": 57199,
            "NewUpstreamMaxBitRate": 46531924,
            "NewDownstreamMaxBitRate": 43430530,
            "NewExternalIPAddress": "1.2.3.4",
        },
        "GetPortMappingNumberOfEntries": {
            "NewPortMappingNumberOfEntries": 2,
        },
        "GetGenericPortMappingEntry": {
            0: {
                "NewInternalClient": "10.10.10.10",
                "NewPortMappingDescription": "Test Port Mapping",
                "NewInternalPort": 8080,
                "NewExternalPort": 80,
                "NewProtocol": "TCP",
                "NewEnabled": True,
            },
            1: {
                "NewInternalClient": "10.10.10.10",
                "NewPortMappingDescription": "Test Port Mapping",
                "NewInternalPort": 8081,
                "NewExternalPort": 81,
                "NewProtocol": "UDP",
                "NewEnabled": True,
            },
        },
    },
    "WLANConfiguration1": {
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewSSID": "MyWifi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewMACAddressControlEnabled": True,
        },
        "GetSSID": {
            "NewSSID": "MyWifi",
        },
        "GetSecurityKeys": {"NewKeyPassphrase": "1234567890"},
        "GetBeaconAdvertisement": {
            "NewBeaconAdvertisementEnabled": True,
        },
    },
    "WLANConfiguration2": {
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewSSID": "GuestWifi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewMACAddressControlEnabled": True,
        },
        "GetSSID": {
            "NewSSID": "GuestWifi",
        },
        "GetSecurityKeys": {"NewKeyPassphrase": "1234567890"},
        "GetBeaconAdvertisement": {
            "NewBeaconAdvertisementEnabled": True,
        },
    },
    "X_AVM-DE_Homeauto1": {
        "GetGenericDeviceInfos": [
            {
                "NewSwitchIsValid": "VALID",
                "NewMultimeterIsValid": "VALID",
                "NewTemperatureIsValid": "VALID",
                "NewDeviceId": 16,
                "NewAIN": "08761 0114116",
                "NewDeviceName": "FRITZ!DECT 200 #1",
                "NewTemperatureOffset": "0",
                "NewSwitchLock": "0",
                "NewProductName": "FRITZ!DECT 200",
                "NewPresent": "CONNECTED",
                "NewMultimeterPower": 1673,
                "NewHkrComfortTemperature": "0",
                "NewSwitchMode": "AUTO",
                "NewManufacturer": "AVM",
                "NewMultimeterIsEnabled": "ENABLED",
                "NewHkrIsTemperature": "0",
                "NewFunctionBitMask": 2944,
                "NewTemperatureIsEnabled": "ENABLED",
                "NewSwitchState": "ON",
                "NewSwitchIsEnabled": "ENABLED",
                "NewFirmwareVersion": "03.87",
                "NewHkrSetVentilStatus": "CLOSED",
                "NewMultimeterEnergy": 5182,
                "NewHkrComfortVentilStatus": "CLOSED",
                "NewHkrReduceTemperature": "0",
                "NewHkrReduceVentilStatus": "CLOSED",
                "NewHkrIsEnabled": "DISABLED",
                "NewHkrSetTemperature": "0",
                "NewTemperatureCelsius": "225",
                "NewHkrIsValid": "INVALID",
            },
            {},
        ],
    },
    "X_AVM-DE_HostFilter1": {
        "GetWANAccessByIP": {
            MOCK_IPS["printer"]: {"NewDisallow": False, "NewWANAccess": "granted"}
        }
    },
    "X_AVM-DE_UPnP1": {"GetInfo": {"NewEnable": True}},
}

# The last WLANConfiguration service is the guest Wi-Fi
MOCK_FB_SERVICES_GUEST_WIFI_NOT_ACCESSIBLE: dict[str, dict[str, Any]] = {
    **MOCK_FB_SERVICES,
    "WLANConfiguration2": {
        **MOCK_FB_SERVICES["WLANConfiguration2"],
        "GetInfo": FritzConnectionException("UPnPError 504"),
    },
}

MOCK_MESH_DATA = {
    "schema_version": "1.9",
    "nodes": [
        {
            "uid": "n-1",
            "device_name": "fritz.box",
            "device_model": "FRITZ!Box 7530 AX",
            "device_manufacturer": "AVM",
            "device_firmware_version": "256.07.29",
            "device_mac_address": MOCK_MESH_MASTER_MAC,
            "is_meshed": True,
            "mesh_role": "master",
            "meshd_version": "3.13",
            "node_interfaces": [
                {
                    "uid": "ni-5",
                    "name": "LANBridge",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_MASTER_MAC,
                    "blocking_state": "NOT_BLOCKED",
                    "node_links": [],
                },
                {
                    "uid": "ni-30",
                    "name": "LAN:2",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_MASTER_MAC,
                    "blocking_state": "NOT_BLOCKED",
                    "node_links": [],
                },
                {
                    "uid": "ni-32",
                    "name": "LAN:3",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_MASTER_MAC,
                    "blocking_state": "NOT_BLOCKED",
                    "node_links": [],
                },
                {
                    "uid": "ni-31",
                    "name": "LAN:1",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_MASTER_MAC,
                    "blocking_state": "NOT_BLOCKED",
                    "node_links": [
                        {
                            "uid": "nl-78",
                            "type": "LAN",
                            "state": "CONNECTED",
                            "last_connected": 1642872967,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-76",
                            "node_interface_1_uid": "ni-31",
                            "node_interface_2_uid": "ni-77",
                            "max_data_rate_rx": 1000000,
                            "max_data_rate_tx": 1000000,
                            "cur_data_rate_rx": 0,
                            "cur_data_rate_tx": 0,
                            "cur_availability_rx": 99,
                            "cur_availability_tx": 99,
                        }
                    ],
                },
                {
                    "uid": "ni-33",
                    "name": "LAN:4",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_MASTER_MAC,
                    "blocking_state": "NOT_BLOCKED",
                    "node_links": [],
                },
                {
                    "uid": "ni-230",
                    "name": "AP:2G:0",
                    "type": "WLAN",
                    "mac_address": MOCK_MESH_MASTER_WIFI1_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [
                        {
                            "uid": "nl-219",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618820,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-89",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-90",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 54000,
                            "cur_data_rate_tx": 65000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 51,
                            "tx_rsni": 255,
                            "rx_rcpi": -38,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-168",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1645162418,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-118",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-119",
                            "max_data_rate_rx": 144400,
                            "max_data_rate_tx": 144400,
                            "cur_data_rate_rx": 144400,
                            "cur_data_rate_tx": 130000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 37,
                            "tx_rsni": 255,
                            "rx_rcpi": -52,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-185",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1645273363,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-100",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-99",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 1000,
                            "cur_data_rate_tx": 1000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 35,
                            "tx_rsni": 255,
                            "rx_rcpi": -54,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-166",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618912,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-16",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-15",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 54000,
                            "cur_data_rate_tx": 65000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 41,
                            "tx_rsni": 255,
                            "rx_rcpi": -48,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-239",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618828,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-59",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-58",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 54000,
                            "cur_data_rate_tx": 65000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 43,
                            "tx_rsni": 255,
                            "rx_rcpi": -46,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-173",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1645331764,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-137",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-138",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 72200,
                            "cur_data_rate_tx": 65000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 38,
                            "tx_rsni": 255,
                            "rx_rcpi": -51,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-217",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618833,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-128",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-127",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 54000,
                            "cur_data_rate_tx": 72200,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 41,
                            "tx_rsni": 255,
                            "rx_rcpi": -48,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-198",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618820,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-105",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-106",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 48000,
                            "cur_data_rate_tx": 58500,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 28,
                            "tx_rsni": 255,
                            "rx_rcpi": -61,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-213",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618820,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-111",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-112",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 48000,
                            "cur_data_rate_tx": 1000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 44,
                            "tx_rsni": 255,
                            "rx_rcpi": -45,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-224",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618831,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-197",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-196",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 48000,
                            "cur_data_rate_tx": 1000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 51,
                            "tx_rsni": 255,
                            "rx_rcpi": -38,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-182",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618822,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-56",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-55",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 54000,
                            "cur_data_rate_tx": 72200,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 34,
                            "tx_rsni": 255,
                            "rx_rcpi": -55,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-205",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618820,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-109",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-108",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 54000,
                            "cur_data_rate_tx": 1000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 43,
                            "tx_rsni": 255,
                            "rx_rcpi": -46,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-240",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618827,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-95",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-96",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 48000,
                            "cur_data_rate_tx": 58500,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 25,
                            "tx_rsni": 255,
                            "rx_rcpi": -64,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-146",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1642872967,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-167",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-134",
                            "max_data_rate_rx": 144400,
                            "max_data_rate_tx": 144400,
                            "cur_data_rate_rx": 144400,
                            "cur_data_rate_tx": 130000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 48,
                            "tx_rsni": 255,
                            "rx_rcpi": -41,
                            "tx_rcpi": 255,
                        },
                        {
                            "uid": "nl-232",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1644618829,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-18",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-17",
                            "max_data_rate_rx": 72200,
                            "max_data_rate_tx": 72200,
                            "cur_data_rate_rx": 48000,
                            "cur_data_rate_tx": 21700,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 22,
                            "tx_rsni": 255,
                            "rx_rcpi": -67,
                            "tx_rcpi": 255,
                        },
                    ],
                    "ssid": MOCK_MESH_SSID,
                    "opmode": "AP",
                    "security": "WPA2_WPA3_MIXED",
                    "supported_streams_tx": [
                        ["20 MHz", 2],
                        ["40 MHz", 0],
                        ["80 MHz", 0],
                        ["160 MHz", 0],
                        ["80+80 MHz", 0],
                    ],
                    "supported_streams_rx": [
                        ["20 MHz", 2],
                        ["40 MHz", 0],
                        ["80 MHz", 0],
                        ["160 MHz", 0],
                        ["80+80 MHz", 0],
                    ],
                    "current_channel": 13,
                    "phymodes": ["g", "n", "ax"],
                    "channel_utilization": 0,
                    "anpi": -91,
                    "steering_enabled": True,
                    "11k_friendly": True,
                    "11v_friendly": True,
                    "legacy_friendly": True,
                    "rrm_compliant": False,
                    "channel_list": [
                        {"channel": 1},
                        {"channel": 2},
                        {"channel": 3},
                        {"channel": 4},
                        {"channel": 5},
                        {"channel": 6},
                        {"channel": 7},
                        {"channel": 8},
                        {"channel": 9},
                        {"channel": 10},
                        {"channel": 11},
                        {"channel": 12},
                        {"channel": 13},
                    ],
                },
            ],
        },
        {
            "uid": "n-76",
            "device_name": "printer",
            "device_model": "",
            "device_manufacturer": "",
            "device_firmware_version": "",
            "device_mac_address": "AA:BB:CC:00:11:22",
            "is_meshed": False,
            "mesh_role": "unknown",
            "meshd_version": "0.0",
            "node_interfaces": [
                {
                    "uid": "ni-77",
                    "name": "eth0",
                    "type": "LAN",
                    "mac_address": "AA:BB:CC:00:11:22",
                    "blocking_state": "UNKNOWN",
                    "node_links": [
                        {
                            "uid": "nl-78",
                            "type": "LAN",
                            "state": "CONNECTED",
                            "last_connected": 1642872967,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-76",
                            "node_interface_1_uid": "ni-31",
                            "node_interface_2_uid": "ni-77",
                            "max_data_rate_rx": 1000000,
                            "max_data_rate_tx": 1000000,
                            "cur_data_rate_rx": 0,
                            "cur_data_rate_tx": 0,
                            "cur_availability_rx": 99,
                            "cur_availability_tx": 99,
                        },
                        {
                            "uid": "nl-79",
                            "type": "LAN",
                            "state": "DISCONNECTED",
                            "last_connected": 1642872667,
                            "node_1_uid": "n-167",
                            "node_2_uid": "n-76",
                            "node_interface_1_uid": "ni-140",
                            "node_interface_2_uid": "ni-77",
                            "max_data_rate_rx": 1000000,
                            "max_data_rate_tx": 1000000,
                            "cur_data_rate_rx": 0,
                            "cur_data_rate_tx": 0,
                            "cur_availability_rx": 99,
                            "cur_availability_tx": 99,
                        },
                    ],
                }
            ],
        },
        {
            "uid": "n-167",
            "device_name": "fritz-repeater",
            "device_model": "FRITZ!Box 7490",
            "device_manufacturer": "AVM",
            "device_firmware_version": "113.07.29",
            "device_mac_address": MOCK_MESH_SLAVE_MAC,
            "is_meshed": True,
            "mesh_role": "slave",
            "meshd_version": "3.13",
            "node_interfaces": [
                {
                    "uid": "ni-140",
                    "name": "LAN:3",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_SLAVE_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [],
                },
                {
                    "uid": "ni-139",
                    "name": "LAN:4",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_SLAVE_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [],
                },
                {
                    "uid": "ni-141",
                    "name": "LAN:2",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_SLAVE_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [],
                },
                {
                    "uid": "ni-134",
                    "name": "UPLINK:2G:0",
                    "type": "WLAN",
                    "mac_address": MOCK_MESH_SLAVE_WIFI1_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [
                        {
                            "uid": "nl-146",
                            "type": "WLAN",
                            "state": "CONNECTED",
                            "last_connected": 1642872967,
                            "node_1_uid": "n-1",
                            "node_2_uid": "n-167",
                            "node_interface_1_uid": "ni-230",
                            "node_interface_2_uid": "ni-134",
                            "max_data_rate_rx": 144400,
                            "max_data_rate_tx": 144400,
                            "cur_data_rate_rx": 144400,
                            "cur_data_rate_tx": 130000,
                            "cur_availability_rx": 100,
                            "cur_availability_tx": 100,
                            "rx_rsni": 48,
                            "tx_rsni": 255,
                            "rx_rcpi": -41,
                            "tx_rcpi": 255,
                        }
                    ],
                    "ssid": "",
                    "opmode": "WDS_REPEATER",
                    "security": "WPA3PSK",
                    "supported_streams_tx": [
                        ["20 MHz", 3],
                        ["40 MHz", 3],
                        ["80 MHz", 0],
                        ["160 MHz", 0],
                        ["80+80 MHz", 0],
                    ],
                    "supported_streams_rx": [
                        ["20 MHz", 3],
                        ["40 MHz", 3],
                        ["80 MHz", 0],
                        ["160 MHz", 0],
                        ["80+80 MHz", 0],
                    ],
                    "current_channel": 13,
                    "phymodes": ["b", "g", "n"],
                    "channel_utilization": 0,
                    "anpi": 255,
                    "steering_enabled": True,
                    "11k_friendly": False,
                    "11v_friendly": True,
                    "legacy_friendly": True,
                    "rrm_compliant": False,
                    "channel_list": [
                        {"channel": 1},
                        {"channel": 2},
                        {"channel": 3},
                        {"channel": 4},
                        {"channel": 5},
                        {"channel": 6},
                        {"channel": 7},
                        {"channel": 8},
                        {"channel": 9},
                        {"channel": 10},
                        {"channel": 11},
                        {"channel": 12},
                        {"channel": 13},
                    ],
                    "client_position": "unknown",
                },
                {
                    "uid": "ni-143",
                    "name": "LANBridge",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_SLAVE_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [],
                },
                {
                    "uid": "ni-142",
                    "name": "LAN:1",
                    "type": "LAN",
                    "mac_address": MOCK_MESH_SLAVE_MAC,
                    "blocking_state": "UNKNOWN",
                    "node_links": [],
                },
            ],
        },
    ],
}

MOCK_NEW_DEVICE_NODE = {
    "uid": "n-900",
    "device_name": "server",
    "device_model": "",
    "device_manufacturer": "",
    "device_firmware_version": "",
    "device_mac_address": "AA:BB:CC:33:44:55",
    "is_meshed": False,
    "mesh_role": "unknown",
    "meshd_version": "0.0",
    "node_interfaces": [
        {
            "uid": "ni-901",
            "name": "eth0",
            "type": "LAN",
            "mac_address": "AA:BB:CC:33:44:55",
            "blocking_state": "UNKNOWN",
            "node_links": [
                {
                    "uid": "nl-902",
                    "type": "LAN",
                    "state": "CONNECTED",
                    "last_connected": 1642872967,
                    "node_1_uid": "n-1",
                    "node_2_uid": "n-900",
                    "node_interface_1_uid": "ni-31",
                    "node_interface_2_uid": "ni-901",
                    "max_data_rate_rx": 1000000,
                    "max_data_rate_tx": 1000000,
                    "cur_data_rate_rx": 0,
                    "cur_data_rate_tx": 0,
                    "cur_availability_rx": 99,
                    "cur_availability_tx": 99,
                }
            ],
        }
    ],
}

MOCK_WLAN_DEVICE_NODE = {
    "uid": "n-89",
    "device_name": "phone",
    "device_model": "",
    "device_manufacturer": "",
    "device_firmware_version": "",
    "device_mac_address": "AA:BB:CC:66:77:88",
    "is_meshed": False,
    "mesh_role": "unknown",
    "meshd_version": "0.0",
    "node_interfaces": [
        {
            "uid": "ni-90",
            "name": "wlan0",
            "type": "WLAN",
            "mac_address": "AA:BB:CC:66:77:88",
            "blocking_state": "UNKNOWN",
            "node_links": [
                {
                    "uid": "nl-219",
                    "type": "WLAN",
                    "state": "CONNECTED",
                    "last_connected": 1644618820,
                    "node_1_uid": "n-1",
                    "node_2_uid": "n-89",
                    "node_interface_1_uid": "ni-230",
                    "node_interface_2_uid": "ni-90",
                    "max_data_rate_rx": 72200,
                    "max_data_rate_tx": 86700,
                    "cur_data_rate_rx": 54000,
                    "cur_data_rate_tx": 65000,
                    "cur_availability_rx": 100,
                    "cur_availability_tx": 100,
                    "rx_rsni": 51,
                    "tx_rsni": 255,
                    "rx_rcpi": -38,
                    "tx_rcpi": 255,
                }
            ],
        }
    ],
}

MOCK_HOST_PRINTER = {
    "Index": 1,
    "IPAddress": MOCK_IPS["printer"],
    "MACAddress": "AA:BB:CC:00:11:22",
    "Active": True,
    "HostName": "printer",
    "InterfaceType": "Ethernet",
    "X_AVM-DE_Port": 1,
    "X_AVM-DE_Speed": 1000,
    "X_AVM-DE_UpdateAvailable": False,
    "X_AVM-DE_UpdateSuccessful": "unknown",
    "X_AVM-DE_InfoURL": None,
    "X_AVM-DE_MACAddressList": None,
    "X_AVM-DE_Model": None,
    "X_AVM-DE_URL": f"http://{MOCK_IPS['printer']}",
    "X_AVM-DE_Guest": False,
    "X_AVM-DE_RequestClient": "0",
    "X_AVM-DE_VPN": False,
    "X_AVM-DE_WANAccess": "granted",
    "X_AVM-DE_Disallow": False,
    "X_AVM-DE_IsMeshable": "0",
    "X_AVM-DE_Priority": "0",
    "X_AVM-DE_FriendlyName": "printer",
    "X_AVM-DE_FriendlyNameIsWriteable": "1",
}

MOCK_HOST_FRITZBOX = {
    "Index": 2,
    "IPAddress": MOCK_IPS["fritz.box"],
    "MACAddress": MOCK_MESH_MASTER_MAC,
    "Active": True,
    "HostName": "fritz.box",
    "InterfaceType": None,
    "X_AVM-DE_Port": 0,
    "X_AVM-DE_Speed": 0,
    "X_AVM-DE_UpdateAvailable": False,
    "X_AVM-DE_UpdateSuccessful": "unknown",
    "X_AVM-DE_InfoURL": None,
    "X_AVM-DE_MACAddressList": f"{MOCK_MESH_MASTER_MAC},{MOCK_MESH_MASTER_WIFI1_MAC}",
    "X_AVM-DE_Model": None,
    "X_AVM-DE_URL": f"http://{MOCK_IPS['fritz.box']}",
    "X_AVM-DE_Guest": False,
    "X_AVM-DE_RequestClient": "0",
    "X_AVM-DE_VPN": False,
    "X_AVM-DE_WANAccess": "granted",
    "X_AVM-DE_Disallow": False,
    "X_AVM-DE_IsMeshable": "1",
    "X_AVM-DE_Priority": "0",
    "X_AVM-DE_FriendlyName": "fritz.box",
    "X_AVM-DE_FriendlyNameIsWriteable": "0",
}

MOCK_HOST_SERVER = {
    "Index": 3,
    "IPAddress": MOCK_IPS["server"],
    "MACAddress": "AA:BB:CC:33:44:55",
    "Active": True,
    "HostName": "server",
    "InterfaceType": "Ethernet",
    "X_AVM-DE_Port": 1,
    "X_AVM-DE_Speed": 1000,
    "X_AVM-DE_UpdateAvailable": False,
    "X_AVM-DE_UpdateSuccessful": "unknown",
    "X_AVM-DE_InfoURL": None,
    "X_AVM-DE_MACAddressList": None,
    "X_AVM-DE_Model": None,
    "X_AVM-DE_URL": f"http://{MOCK_IPS['server']}",
    "X_AVM-DE_Guest": False,
    "X_AVM-DE_RequestClient": "0",
    "X_AVM-DE_VPN": False,
    "X_AVM-DE_WANAccess": "granted",
    "X_AVM-DE_Disallow": False,
    "X_AVM-DE_IsMeshable": "0",
    "X_AVM-DE_Priority": "0",
    "X_AVM-DE_FriendlyName": "server",
    "X_AVM-DE_FriendlyNameIsWriteable": "1",
}

MOCK_HOST_PHONE = {
    "Index": 4,
    "IPAddress": MOCK_IPS["phone"],
    "MACAddress": "AA:BB:CC:66:77:88",
    "Active": True,
    "HostName": "phone",
    "InterfaceType": "802.11",
    "X_AVM-DE_Port": 0,
    "X_AVM-DE_Speed": 0,
    "X_AVM-DE_UpdateAvailable": False,
    "X_AVM-DE_UpdateSuccessful": "unknown",
    "X_AVM-DE_InfoURL": None,
    "X_AVM-DE_MACAddressList": None,
    "X_AVM-DE_Model": None,
    "X_AVM-DE_URL": f"http://{MOCK_IPS['phone']}",
    "X_AVM-DE_Guest": False,
    "X_AVM-DE_RequestClient": "0",
    "X_AVM-DE_VPN": False,
    "X_AVM-DE_WANAccess": "granted",
    "X_AVM-DE_Disallow": False,
    "X_AVM-DE_IsMeshable": "0",
    "X_AVM-DE_Priority": "0",
    "X_AVM-DE_FriendlyName": "phone",
    "X_AVM-DE_FriendlyNameIsWriteable": "1",
}

MOCK_HOST_REPEATER = {
    "Index": 5,
    "IPAddress": MOCK_IPS["fritz-repeater"],
    "MACAddress": MOCK_MESH_SLAVE_MAC,
    "Active": True,
    "HostName": "fritz-repeater",
    "InterfaceType": "802.11",
    "X_AVM-DE_Port": 0,
    "X_AVM-DE_Speed": 144,
    "X_AVM-DE_UpdateAvailable": False,
    "X_AVM-DE_UpdateSuccessful": "unknown",
    "X_AVM-DE_InfoURL": None,
    "X_AVM-DE_MACAddressList": f"{MOCK_MESH_SLAVE_MAC},{MOCK_MESH_SLAVE_WIFI1_MAC}",
    "X_AVM-DE_Model": None,
    "X_AVM-DE_URL": f"http://{MOCK_IPS['fritz-repeater']}",
    "X_AVM-DE_Guest": False,
    "X_AVM-DE_RequestClient": "0",
    "X_AVM-DE_VPN": False,
    "X_AVM-DE_WANAccess": "granted",
    "X_AVM-DE_Disallow": False,
    "X_AVM-DE_IsMeshable": "1",
    "X_AVM-DE_Priority": "0",
    "X_AVM-DE_FriendlyName": "fritz-repeater",
    "X_AVM-DE_FriendlyNameIsWriteable": "0",
}

MOCK_HOST_ATTRIBUTES_DATA = [
    MOCK_HOST_PRINTER,
    MOCK_HOST_FRITZBOX,
    MOCK_HOST_SERVER,
]

MOCK_CALL_DEFLECTION_DATA = {
    "X_AVM-DE_OnTel1": {
        "GetDeflections": {
            "NewDeflectionList": (
                "<List><Item>"
                "<DeflectionId>0</DeflectionId>"
                "<Enable>1</Enable>"
                "<Type>fromAll</Type>"
                "<Number></Number>"
                "<DeflectionToNumber>+1234657890"
                "</DeflectionToNumber>"
                "<Mode>eImmediately</Mode>"
                "<Outgoing></Outgoing>"
                "<PhonebookID></PhonebookID>"
                "</Item></List>"
            )
        }
    }
}

MOCK_STATUS_CONNECTION_DATA = DefaultConnectionService("1", "WANPPPConnection", "1")
MOCK_STATUS_DEVICE_INFO_DATA = MOCK_FB_SERVICES["DeviceInfo1"]["GetInfo"]
MOCK_STATUS_AVM_DEVICE_LOG_DATA = MOCK_FB_SERVICES["DeviceInfo1"]["GetInfo"][
    "NewDeviceLog"
]

MOCK_USER_DATA = {
    CONF_HOST: "fake_host",
    CONF_PORT: 1234,
    CONF_PASSWORD: "fake_pass",
    CONF_USERNAME: "fake_user",
    CONF_SSL: False,
}

MOCK_CONFIG = {DOMAIN: {CONF_DEVICES: [MOCK_USER_DATA]}}

MOCK_USER_INPUT_SIMPLE = {
    CONF_HOST: "fake_host",
    CONF_PASSWORD: "fake_pass",
    CONF_USERNAME: "fake_user",
    CONF_SSL: False,
}
"""User input data without optional port."""

MOCK_DEVICE_INFO = {
    ATTR_HOST: MOCK_HOST,
    ATTR_NEW_SERIAL_NUMBER: MOCK_SERIAL_NUMBER,
}
MOCK_SSDP_DATA = SsdpServiceInfo(
    ssdp_usn="mock_usn",
    ssdp_st="mock_st",
    ssdp_location=f"https://{MOCK_IPS['fritz.box']}:12345/test",
    upnp={
        ATTR_UPNP_FRIENDLY_NAME: "fake_name",
        ATTR_UPNP_UDN: "uuid:only-a-test",
    },
)

MOCK_REQUEST = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b"<SessionInfo>"
    b"<SID>xxxxxxxxxxxxxxxx</SID>"
    b"<Challenge>xxxxxxxx</Challenge>"
    b"<BlockTime>0</BlockTime>"
    b"<Rights>"
    b"<Name>Dial</Name><Access>2</Access>"
    b"<Name>App</Name><Access>2</Access>"
    b"<Name>HomeAuto</Name><Access>2</Access>"
    b"<Name>BoxAdmin</Name><Access>2</Access>"
    b"<Name>Phone</Name><Access>2</Access>"
    b"<Name>NAS</Name><Access>2</Access>"
    b"</Rights>"
    b"<Users>"
    b'<User last="1">FakeFritzUser</User>'
    b"</Users>"
    b"</SessionInfo>\n"
)

MOCK_PROFILE_DATA: dict[str, Any] = {
    "profiles": {
        "filtprof1": "standard",
        "filtprof2": "guest",
        "filtprof3": "unrestricted",
    },
    "mac_to_landevice": {
        "aa:bb:cc:00:11:22": "landevice1",
        "aa:bb:cc:33:44:55": "landevice2",
        "aa:bb:cc:66:77:88": "landevice3",
    },
    "mac_to_profile": {
        "aa:bb:cc:00:11:22": "filtprof3",
        "aa:bb:cc:33:44:55": "filtprof1",
        "aa:bb:cc:66:77:88": "filtprof1",
    },
    "guest_macs": set(),
}
