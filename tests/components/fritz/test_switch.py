"""Tests for Fritz!Tools switch platform."""

from copy import deepcopy
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from fritzconnection.core.exceptions import FritzActionError
from fritzconnection.lib.fritzhosts import FritzHosts
from fritzconnection.lib.fritzstatus import DefaultConnectionService
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fritz import switch as fritz_switch
from homeassistant.components.fritz.const import DOMAIN, SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_registry import EntityRegistry
from homeassistant.util import slugify

from .conftest import FritzConnectionMock, wifi_services_with_ssids
from .const import (
    MOCK_CALL_DEFLECTION_DATA,
    MOCK_FB_SERVICES,
    MOCK_FB_SERVICES_GUEST_WIFI_NOT_ACCESSIBLE,
    MOCK_HOST_ATTRIBUTES_DATA,
    MOCK_MESH_MASTER_MAC,
    MOCK_SERIAL_NUMBER,
    MOCK_USER_DATA,
)

MOCK_WLANCONFIGS_24_5_GUEST_SAME_SSID: dict[str, dict] = {
    "WLANConfiguration1": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:12",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration2": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration3": {
        "GetSSID": {"NewSSID": "WiFi-Guest"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi-Guest",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
}
MOCK_WLANCONFIGS_24_5_GUEST_DIFF_SSID: dict[str, dict] = {
    "WLANConfiguration1": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:12",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration2": {
        "GetSSID": {"NewSSID": "WiFi2"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi2",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration3": {
        "GetSSID": {"NewSSID": "WiFi-Guest"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi-Guest",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
}
MOCK_WLANCONFIGS_24_GUEST: dict[str, dict] = {
    "WLANConfiguration1": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:12",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration2": {
        "GetSSID": {"NewSSID": "WiFi-Guest"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi-Guest",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
}
MOCK_WLANCONFIGS_24_5_5HIGH_GUEST: dict[str, dict] = {
    "WLANConfiguration1": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:12",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration2": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration3": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 112,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration4": {
        "GetSSID": {"NewSSID": "WiFi-Guest"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi-Guest",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
}
MOCK_WLANCONFIGS_24_5_5HIGH_UNKNOWN_GUEST: dict[str, dict] = {
    "WLANConfiguration1": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:12",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration2": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 52,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration3": {
        "GetSSID": {"NewSSID": "WiFi"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 112,
            "NewSSID": "WiFi",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration4": {
        "GetSSID": {"NewSSID": "WiFi-Unknown"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi-Unknown",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
    "WLANConfiguration5": {
        "GetSSID": {"NewSSID": "WiFi-Guest"},
        "GetSecurityKeys": {"NewKeyPassphrase": "mysecret"},
        "GetInfo": {
            "NewEnable": True,
            "NewStatus": "Up",
            "NewMaxBitRate": "Auto",
            "NewChannel": 13,
            "NewSSID": "WiFi-Guest",
            "NewBeaconType": "11iandWPA3",
            "NewX_AVM-DE_PossibleBeaconTypes": "None,11i,11iandWPA3",
            "NewMACAddressControlEnabled": False,
            "NewStandard": "ax",
            "NewBSSID": "1C:ED:6F:12:34:13",
            "NewBasicEncryptionModes": "None",
            "NewBasicAuthenticationMode": "None",
            "NewMaxCharsSSID": 32,
            "NewMinCharsSSID": 1,
            "NewAllowedCharsSSID": (
                "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "abcdefghijklmnopqrstuvwxyz"
                " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
            ),
            "NewMinCharsPSK": 64,
            "NewMaxCharsPSK": 64,
            "NewAllowedCharsPSK": "0123456789ABCDEFabcdef",
        },
    },
}


@pytest.mark.parametrize(
    ("fc_data", "expected_wifi_switches"),
    [
        (
            {**MOCK_FB_SERVICES, **MOCK_WLANCONFIGS_24_5_GUEST_SAME_SSID},
            [
                "switch.mock_title_wi_fi_main_2_4ghz",
                "switch.mock_title_wi_fi_main_5ghz",
                "switch.mock_title_wi_fi_guest",
            ],
        ),
        (
            {**MOCK_FB_SERVICES, **MOCK_WLANCONFIGS_24_5_GUEST_DIFF_SSID},
            [
                "switch.mock_title_wi_fi_main_2_4ghz",
                "switch.mock_title_wi_fi_main_5ghz",
                "switch.mock_title_wi_fi_guest",
            ],
        ),
        (
            {**MOCK_FB_SERVICES, **MOCK_WLANCONFIGS_24_GUEST},
            [
                "switch.mock_title_wi_fi_main_2_4ghz",
                "switch.mock_title_wi_fi_guest",
            ],
        ),
        (
            {**MOCK_FB_SERVICES, **MOCK_WLANCONFIGS_24_5_5HIGH_GUEST},
            [
                "switch.mock_title_wi_fi_main_2_4ghz",
                "switch.mock_title_wi_fi_main_5ghz",
                "switch.mock_title_wi_fi_main_5ghz_high_6ghz",
                "switch.mock_title_wi_fi_guest",
            ],
        ),
        (
            {**MOCK_FB_SERVICES, **MOCK_WLANCONFIGS_24_5_5HIGH_UNKNOWN_GUEST},
            [
                "switch.mock_title_wi_fi_main_2_4ghz",
                "switch.mock_title_wi_fi_main_5ghz",
                "switch.mock_title_wi_fi_main_5ghz_high_6ghz",
                "switch.mock_title_wi_fi_guest",
            ],
        ),
        (
            {**MOCK_FB_SERVICES, **MOCK_CALL_DEFLECTION_DATA},
            [
                "switch.mock_title_wi_fi_main_2_4ghz",
                "switch.mock_title_wi_fi_guest",
            ],
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switch_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    fc_class_mock,
    fh_class_mock,
    snapshot: SnapshotAssertion,
    expected_wifi_switches: list[str],
) -> None:
    """Test setup of Fritz!Tools switches."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert [
        e for e in entity_registry.entities if e.startswith("switch.mock_title_wi_fi")
    ] == expected_wifi_switches


async def test_switch_no_device_conn_type(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test Fritz!Tools switches when no device connection type is available."""

    entity_id = "switch.mock_title_port_forward_test_port_mapping"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    fs_class_mock.get_default_connection_service.return_value = (
        DefaultConnectionService("", "", "")
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id) is None


async def test_switch_empty_port_entities_list(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test Fritz!Tools switches with empty port entities."""

    entity_id = "switch.mock_title_port_forward_test_port_mapping"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_get_num_port_mapping",
        return_value=None,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id) is None


async def test_switch_no_port_entities_list(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test Fritz!Tools switches with no port entities."""

    entity_id = "switch.mock_title_port_forward_test_port_mapping"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.fritz.coordinator.AvmWrapper.async_get_port_mapping",
        return_value=None,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id) is None


async def test_switch_no_profile_entities_list(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test Fritz!Tools switches with no profile entities."""

    entity_id = "switch.printer_internet_access"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    services = deepcopy(MOCK_FB_SERVICES)
    services.pop("X_AVM-DE_HostFilter1")
    fc_class_mock.return_value = FritzConnectionMock(services)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id) is None


async def test_switch_no_mesh_wifi_uplink(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
) -> None:
    """Test Fritz!Tools switches when no mesh WiFi uplink."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    fh_class_mock.get_mesh_topology.side_effect = FritzActionError(
        "No mesh WiFi uplink"
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("wan_access_data", "expected_state"),
    [
        pytest.param(None, STATE_UNKNOWN, id="none"),
        pytest.param("unknown", STATE_UNKNOWN, id="unknown"),
        pytest.param("error", STATE_UNKNOWN, id="error"),
        pytest.param("granted", STATE_ON, id="granted"),
        pytest.param("denied", STATE_OFF, id="denied"),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_switch_device_wan_access(
    hass: HomeAssistant,
    fh_class_mock: type[FritzHosts],
    wan_access_data: str | None,
    expected_state: str,
) -> None:
    """Test profile switch of a device with an IP reflects its WAN access state."""

    entity_id = "switch.printer_internet_access"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    attributes = deepcopy(MOCK_HOST_ATTRIBUTES_DATA)
    for host in attributes:
        host["X_AVM-DE_WANAccess"] = wan_access_data

    fh_class_mock.get_hosts_attributes = MagicMock(return_value=attributes)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == expected_state


@pytest.mark.parametrize(
    "ip_address",
    [
        pytest.param("", id="empty"),
        pytest.param(None, id="none"),
    ],
)
async def test_switch_device_no_ip_address(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
    ip_address: str | None,
) -> None:
    """Test Fritz!Tools switches when device has no IP address."""

    entity_id = "switch.printer_internet_access"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    attributes = deepcopy(MOCK_HOST_ATTRIBUTES_DATA)
    attributes[0]["IPAddress"] = ip_address

    fh_class_mock.get_hosts_attributes = MagicMock(return_value=attributes)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id) is None


@pytest.mark.parametrize(
    "ip_address",
    [
        pytest.param("", id="empty"),
        pytest.param(None, id="none"),
    ],
)
@pytest.mark.usefixtures("fc_class_mock", "fs_class_mock")
async def test_switch_tracked_device_lost_ip_address(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fh_class_mock: type[FritzHosts],
    ip_address: str | None,
) -> None:
    """Test profile switch of a tracked device becomes unavailable without an IP."""

    entity_id = "switch.printer_internet_access"

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    # WAN access stays "granted", so only the missing IP makes it unavailable
    attributes = deepcopy(MOCK_HOST_ATTRIBUTES_DATA)
    attributes[0]["IPAddress"] = ip_address
    fh_class_mock.get_hosts_attributes = MagicMock(return_value=attributes)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("entity_id", "wrapper_method", "state_value"),
    [
        (
            "switch.mock_title_port_forward_test_port_mapping",
            "async_add_port_mapping",
            STATE_ON,
        ),
        (
            "switch.printer_internet_access",
            "async_set_allow_wan_access",
            STATE_ON,
        ),
        (
            "switch.mock_title_call_deflection_0",
            "async_set_deflection_enable",
            STATE_ON,
        ),
        (
            "switch.mock_title_wi_fi_guest",
            "async_set_wlan_configuration",
            STATE_ON,
        ),
    ],
)
async def test_switch_turn_on_off(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
    entity_id: str,
    wrapper_method: str,
    state_value: str,
) -> None:
    """Test Fritz!Tools switches turn on and turn off."""

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    fc_class_mock.return_value = FritzConnectionMock(
        MOCK_FB_SERVICES | MOCK_CALL_DEFLECTION_DATA
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    with patch(
        f"homeassistant.components.fritz.coordinator.AvmWrapper.{wrapper_method}",
    ) as mock_set_action:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_set_action.assert_called_once()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    with patch(
        f"homeassistant.components.fritz.coordinator.AvmWrapper.{wrapper_method}",
    ) as mock_set_action_2:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_set_action_2.assert_called_once()

    assert (state := hass.states.get(entity_id))
    assert state.state == state_value


async def test_switch_wifi_coordinator_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fc_class_mock,
    fh_class_mock,
) -> None:
    """Test Wi-Fi switch state is refreshed by the coordinator."""
    entity_id = "switch.mock_title_wi_fi_guest"
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    fc_data = deepcopy(MOCK_FB_SERVICES)
    fc_data["WLANConfiguration2"]["GetInfo"]["NewEnable"] = False
    fc_class_mock.return_value.override_services(fc_data)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF


@pytest.mark.parametrize("fc_data", [MOCK_FB_SERVICES_GUEST_WIFI_NOT_ACCESSIBLE])
@pytest.mark.usefixtures("fc_class_mock", "fh_class_mock")
async def test_switch_guest_wifi_not_accessible(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the guest Wi-Fi switch is skipped when the guest Wi-Fi is not accessible."""
    entity_id = "switch.mock_title_wi_fi_main_2_4ghz"
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    with patch("homeassistant.components.fritz.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        e for e in entity_registry.entities if e.startswith("switch.mock_title_wi_fi")
    ] == [entity_id]

    # Coordinator updates must not poll the inaccessible guest Wi-Fi
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


async def test_switch_port_coordinator_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fc_class_mock,
    fh_class_mock,
) -> None:
    """Test port forward switch state is refreshed by the coordinator."""
    entity_id = "switch.mock_title_port_forward_test_port_mapping"
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON

    fc_data = deepcopy(MOCK_FB_SERVICES)
    fc_data["WANPPPConnection1"]["GetGenericPortMappingEntry"][0]["NewEnabled"] = False
    fc_class_mock.return_value.override_services(fc_data)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("ssid_1", "ssid_2", "old_descriptions", "new_identifiers"),
    [
        (
            "Main WiFi / +",
            "Guest WiFi / +",
            [
                "Wi-Fi Main WiFi / +",
                "Wi-Fi Guest WiFi / +",
            ],
            ["main_2_4ghz", "guest"],
        ),
        (
            "My WiFi / +",
            "My WiFi / +",
            [
                "Wi-Fi My WiFi / + (2.4Ghz)",
                "Wi-Fi My WiFi / + (5Ghz)",
            ],
            ["main_2_4ghz", "guest"],
        ),
    ],
)
async def test_migrate_to_new_unique_id(
    hass: HomeAssistant,
    fc_class_mock,
    fh_class_mock,
    fs_class_mock,
    entity_registry: EntityRegistry,
    device_registry: dr.DeviceRegistry,
    ssid_1: str,
    ssid_2: str,
    old_descriptions: list[str],
    new_identifiers: list[str],
) -> None:
    """Test migrate from old unique ids to new unique ids."""

    MOCK_UNIQUE_ID = "1234567890"

    fc_class_mock.return_value.override_services(
        wifi_services_with_ssids(ssid_1, ssid_2)
    )

    entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_USER_DATA, unique_id=MOCK_UNIQUE_ID
    )
    entry.add_to_hass(hass)

    entity_ids: list[str] = []
    old_unique_ids: list[str] = []
    new_unique_ids: list[str] = []
    for old_description, new_identifier in zip(
        old_descriptions, new_identifiers, strict=True
    ):
        old_unique_id = f"{MOCK_SERIAL_NUMBER}-{slugify(old_description)}"
        new_unique_id = f"{MOCK_SERIAL_NUMBER}-wi_fi_{new_identifier}"
        old_unique_ids.append(old_unique_id)
        new_unique_ids.append(new_unique_id)
        entity_ids.append(f"switch.fritz_{slugify(old_unique_id)}")

        entity_registry.async_get_or_create(
            disabled_by=None,
            domain=Platform.SWITCH,
            platform=DOMAIN,
            unique_id=old_unique_id,
            config_entry=entry,
        )

    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, MOCK_SERIAL_NUMBER)},
        connections={
            (dr.CONNECTION_NETWORK_MAC, MOCK_MESH_MASTER_MAC),
        },
    )
    await hass.async_block_till_done()

    for entity_id, old_unique_id in zip(entity_ids, old_unique_ids, strict=True):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry
        assert entity_entry.unique_id == old_unique_id

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for entity_id, new_unique_id in zip(entity_ids, new_unique_ids, strict=True):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry
        assert entity_entry.unique_id == new_unique_id


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_migrate_to_identical_unique_id(
    hass: HomeAssistant,
    fc_class_mock: MagicMock,
    entity_registry: EntityRegistry,
) -> None:
    """Test switch setup preserves an entity whose unique ID is unchanged."""
    fc_class_mock.return_value.override_services(
        wifi_services_with_ssids("Main WiFi", "Guest")
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    unique_id = f"{MOCK_SERIAL_NUMBER}-wi_fi_guest"
    existing_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=unique_id,
        config_entry=entry,
        disabled_by=None,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (existing_entry := entity_registry.async_get(existing_entity.entity_id))
    assert existing_entry.unique_id == unique_id
    assert (state := hass.states.get(existing_entity.entity_id))
    assert state.state == STATE_ON
    assert (state := hass.states.get("switch.mock_title_wi_fi_main_2_4ghz"))
    assert state.state == STATE_ON


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_migrate_skips_when_new_unique_id_already_exists(
    hass: HomeAssistant,
    fc_class_mock: MagicMock,
    entity_registry: EntityRegistry,
) -> None:
    """Test switch migration skips without crashing if the target unique ID exists."""
    fc_class_mock.return_value.override_services(
        wifi_services_with_ssids("Main WiFi", "GuestWiFi")
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    # Pre-register both an old SSID-based entity and an entity already holding the new ID.
    old_unique_id = f"{MOCK_SERIAL_NUMBER}-{slugify('Wi-Fi GuestWiFi')}"
    new_unique_id = f"{MOCK_SERIAL_NUMBER}-wi_fi_guest"
    assert old_unique_id != new_unique_id

    old_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=old_unique_id,
        config_entry=entry,
        disabled_by=None,
    )
    existing_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=new_unique_id,
        config_entry=entry,
        disabled_by=None,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (old_entry := entity_registry.async_get(old_entity.entity_id))
    assert old_entry.unique_id == old_unique_id
    assert (existing_entry := entity_registry.async_get(existing_entity.entity_id))
    assert existing_entry.unique_id == new_unique_id
    assert (state := hass.states.get(existing_entity.entity_id))
    assert state.state == STATE_ON


@pytest.mark.usefixtures("fh_class_mock", "fs_class_mock")
async def test_migrate_removes_overlapping_legacy_entry_when_target_exists(
    hass: HomeAssistant,
    fc_class_mock: MagicMock,
    entity_registry: EntityRegistry,
) -> None:
    """Test overlapping legacy main entry is not reused by the guest switch."""
    fc_class_mock.return_value.override_services(
        wifi_services_with_ssids("Guest", "GuestNet")
    )

    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_DATA)
    entry.add_to_hass(hass)

    # Main SSID "Guest" produces legacy ID matching the guest switch's target ID.
    legacy_main_unique_id = f"{MOCK_SERIAL_NUMBER}-{slugify('Wi-Fi Guest')}"
    new_main_unique_id = f"{MOCK_SERIAL_NUMBER}-wi_fi_main_2_4ghz"

    legacy_main_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=legacy_main_unique_id,
        suggested_object_id="legacy_main_wifi",
        config_entry=entry,
        disabled_by=None,
    )
    existing_main_entity = entity_registry.async_get_or_create(
        domain=Platform.SWITCH,
        platform=DOMAIN,
        unique_id=new_main_unique_id,
        config_entry=entry,
        disabled_by=None,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(legacy_main_entity.entity_id) is None
    assert (
        existing_entry := entity_registry.async_get(existing_main_entity.entity_id)
    )
    assert existing_entry.unique_id == new_main_unique_id
    assert (state := hass.states.get(existing_main_entity.entity_id))
    assert state.state == STATE_ON

    guest_entity_id = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, legacy_main_unique_id
    )
    assert guest_entity_id is not None
    assert guest_entity_id != legacy_main_entity.entity_id


@pytest.mark.parametrize(
    ("wifi_index", "wifi_count", "expected_name"),
    [
        (1, 2, "Main 2.4Ghz"),
        (2, 2, "Guest"),
        (1, 3, "Main 2.4Ghz"),
        (2, 3, "Main 5Ghz"),
        (3, 3, "Guest"),
        (1, 4, "Main 2.4Ghz"),
        (2, 4, "Main 5Ghz"),
        (3, 4, "Main 5Ghz High / 6Ghz"),
        (4, 4, "Guest"),
        (1, 5, "Main 2.4Ghz"),
        (2, 5, "Main 5Ghz"),
        (3, 5, "Main 5Ghz High / 6Ghz"),
        (4, 5, None),
        (5, 5, "Guest"),
    ],
)
def test_wifi_naming_helper(
    wifi_index: int, wifi_count: int, expected_name: str | None
) -> None:
    """Test Wi-Fi naming helper covers supported and fallback branches."""
    assert fritz_switch._wifi_naming(wifi_index, wifi_count) == expected_name
