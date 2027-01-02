"""Common fixtures for the my-PV tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from my_pv import MyPVDeviceMainMode
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.my_pv.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD

from . import ELWA2_SERIAL_NUMBER

SETUP_CONFIGURATION = {
    "bstmode": {
        "type": "enumeration",
        "options": {"0": "Off", "1": "On", "2": "Offline active", "3": "Relais"},
    },
    "bsttemp": {"type": "number", "step": 0.1, "unit": "°C", "min": 5.0, "max": 95.0},
    "ww1boost": {"type": "number", "step": 0.1, "unit": "°C", "min": 5.0, "max": 95.0},
    "ww_boost_h": {"type": "number", "step": 0.1, "unit": "°C", "min": 0.1, "max": 9.9},
    "ww_targ_h": {"type": "number", "step": 0.1, "unit": "°C", "min": 0.1, "max": 9.9},
    "ww1target": {"step": 0.1, "unit": "°C", "min": 5.0, "max": 95.0},
}

COMMAND_CONFIGURATION = {"reboot_device": {"type": "any"}}

SETUP_VALUE = {
    "bstmode": "0",
    "bsttemp": 55.0,
    "ww1boost": 65.0,
    "ww_boost_h": 3.5,
    "ww_targ_h": 4.5,
}

DATA_CONFIGURATION = {
    "boostpower": {"type": "number", "unit": "W"},
    "cur_eth_mode": {
        "options": {"0": "LAN", "1": "WLAN", "2": "AP"},
        "type": "enumeration",
    },
    "freq": {"type": "number", "unit": "Hz"},
    "power": {"type": "number", "unit": "W"},
    "screen_mode_flag": {
        "options": {
            "0": "Standby",
            "1": "Heat",
            "2": "Boost",
            "3": "Heating finished",
            "4": "No connection / Disabled",
            "5": "Error",
            "6": "Block active",
        },
        "type": "enumeration",
    },
    "status": {
        "options": {
            "1": "no_connection",
            "2": "heat",
            "3": "standby",
            "4": "boost",
            "5": "heating_finished",
            "9": "setup_mode",
            "20": "legionella_boost",
            "21": "device_disabled",
            "22": "block_active",
            "201": "error_overtemperature_fuse",
            "202": "error_overtemperature",
            "203": "error_device_overheat",
            "204": "error_hardware",
            "205": "error_temperature_sensor",
        },
        "type": "enumeration",
    },
    "temp1": {"type": "number", "unit": "°C"},
    "temp2": {"type": "number", "unit": "°C"},
    "temp3": {"type": "number", "unit": "°C"},
    "temp4": {"type": "number", "unit": "°C"},
    "temp_ps": {"type": "number", "unit": "°C"},
    "tempchip": {"type": "number", "unit": "°C"},
    "uptime": {"type": "number", "unit": "h"},
    "volt_mains": {"type": "number", "unit": "V"},
    "ww1target": {"type": "number", "unit": "°C"},
}

DATA_VALUE = {
    "boostpower": 0,
    "cur_eth_mode": "0",
    "freq": 49.965,
    "power": 3445,
    "screen_mode_flag": "4",
    "status": "2",
    "temp1": 12.3,
    "temp2": 23.4,
    "temp3": 34.5,
    "temp4": 45.6,
    "temp_ps": 56.7,
    "tempchip": 45.0,
    "uptime": 2,
    "volt_mains": 238,
    "ww1target": 60.0,
}


@pytest.fixture
def setup_configuration() -> dict[str, Any]:
    """The setup configuration."""
    return SETUP_CONFIGURATION


@pytest.fixture
def setup_values() -> dict[str, Any]:
    """The setup values."""
    return SETUP_VALUE


@pytest.fixture
def data_values() -> dict[str, Any]:
    """The data values."""
    return DATA_VALUE


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the my-PV mocked config entry for local devices."""
    return MockConfigEntry(
        title="my-PV AC ELWA 2 0000000000",
        domain=DOMAIN,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_PASSWORD: "test-password",
        },
        unique_id=ELWA2_SERIAL_NUMBER,
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Prevent running the real integration setup during tests."""
    with patch(
        "homeassistant.components.my_pv.async_setup_entry",
        return_value=None,
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_my_pv_client(
    setup_configuration: dict[str, Any],
    setup_values: dict[str, Any],
    data_values: dict[str, Any],
) -> Generator[AsyncMock]:
    """Mock the my-PV client across the integration."""
    with (
        patch(
            "homeassistant.components.my_pv.MyPVLocalDevice",
            autospec=True,
        ) as mock_client,
        patch(
            "homeassistant.components.my_pv.config_flow.MyPVLocalDevice",
            new=mock_client,
        ),
    ):
        client = mock_client.return_value
        client.connect = AsyncMock(return_value=True)
        client.disconnect = AsyncMock(return_value=True)
        client.serial_number = ELWA2_SERIAL_NUMBER
        client.model = "AC ELWA 2"
        client.mac_address = "98:6d:35:c0:00:00"
        client.setup_uri = "http://127.0.0.1/"
        client.hardware_version = "v1.5A"
        client.firmware_version = "e0002200"
        client.latest_firmware_version = "e0002200"
        client.firmware_update_available = False
        client.firmware_update_progress = None
        client.connected = True
        client.is_on = True
        client.turn_on = AsyncMock(return_value=True)
        client.turn_off = AsyncMock(return_value=True)
        client.primary_mode = MyPVDeviceMainMode.HOT_WATER
        client.current_temperature = 54.3
        client.target_temperature = 62.1
        client.set_target_temperature = AsyncMock(return_value=True)
        client.get_setup_configurations = Mock(return_value=setup_configuration)
        client.get_setup_configuration = Mock(side_effect=setup_configuration.get)
        client.get_setup_value = Mock(side_effect=setup_values.get)
        client.set_setup_value = AsyncMock(return_value=True)
        client.get_command_configuration = Mock(side_effect=COMMAND_CONFIGURATION.get)
        client.send_command = AsyncMock(return_value=True)
        client.get_data_configurations = Mock(return_value=DATA_CONFIGURATION)
        client.get_data_configuration = Mock(side_effect=DATA_CONFIGURATION.get)
        client.get_data_value = Mock(side_effect=data_values.get)
        client.get_data_option = Mock(
            side_effect=lambda key: DATA_CONFIGURATION[key]["options"].get(
                str(data_values[key])
            )
        )
        client.supports_data = Mock(side_effect=DATA_CONFIGURATION.__contains__)
        client.fetch_data = AsyncMock(return_value=True)

        yield client
