"""Test the Airthings BLE config flow."""

import struct
from unittest.mock import patch

from airthings_ble import (
    AirthingsDevice,
    AirthingsDeviceType,
    DisconnectedError,
    UnsupportedDeviceError,
)
from bleak import BleakError
from home_assistant_bluetooth import BluetoothServiceInfoBleak
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.airthings_ble.const import DEVICE_MODEL, DOMAIN
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_IGNORE, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import (
    UNKNOWN_AIRTHINGS_SERVICE_INFO,
    UNKNOWN_SERVICE_INFO,
    VIEW_PLUS_SERVICE_INFO,
    WAVE_DEVICE_INFO,
    WAVE_SERVICE_INFO,
    patch_airthings_ble,
    patch_async_ble_device_from_address,
    patch_async_setup_entry,
)


@pytest.mark.parametrize(
    ("identifier", "expected_name"),
    [
        pytest.param("123456", "Airthings Wave Plus (2930123456)", id="identifier"),
        pytest.param("", "Airthings Wave Plus", id="no_identifier"),
    ],
)
async def test_bluetooth_discovery(
    hass: HomeAssistant, identifier: str, expected_name: str
) -> None:
    """Test discovery via bluetooth with a valid device."""
    wave_plus_device = AirthingsDeviceType.WAVE_PLUS
    with (
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(
            AirthingsDevice(
                manufacturer="Airthings AS",
                model=wave_plus_device,
                name="Airthings Wave Plus",
                identifier=identifier,
            )
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_BLUETOOTH},
            data=WAVE_SERVICE_INFO,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": expected_name}

    with patch_async_setup_entry():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"not": "empty"}
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_name
    assert result["result"].unique_id == "cc:cc:cc:cc:cc:cc"
    assert result["data"] == {DEVICE_MODEL: wave_plus_device.value}
    assert result["result"].data == {DEVICE_MODEL: wave_plus_device.value}


async def test_user_setup_device_added_while_form_open(hass: HomeAssistant) -> None:
    """Test picking a device that was configured while the form was open aborts."""
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(
            AirthingsDevice(
                manufacturer="Airthings AS",
                model=AirthingsDeviceType.WAVE_PLUS,
                name="Airthings Wave Plus",
                identifier="123456",
            )
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM

    MockConfigEntry(domain=DOMAIN, unique_id=WAVE_SERVICE_INFO.address).add_to_hass(
        hass
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: WAVE_SERVICE_INFO.address}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_bluetooth_discovery_no_BLEDevice(hass: HomeAssistant) -> None:
    """Test discovery via bluetooth but there's no BLEDevice."""
    with patch_async_ble_device_from_address(None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_BLUETOOTH},
            data=WAVE_SERVICE_INFO,
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (ValueError("bad data"), "unknown"),
        (TimeoutError(), "cannot_connect"),
        (DisconnectedError(), "cannot_connect"),
        (BleakError(), "cannot_connect"),
        (UnsupportedDeviceError(), "unsupported_device"),
    ],
)
async def test_bluetooth_discovery_airthings_ble_update_failed(
    hass: HomeAssistant, exc: Exception, reason: str
) -> None:
    """Test discovery via bluetooth but there's an exception from airthings-ble."""
    with (
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(side_effect=exc),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_BLUETOOTH},
            data=WAVE_SERVICE_INFO,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("source", "data"),
    [
        pytest.param(SOURCE_BLUETOOTH, WAVE_SERVICE_INFO, id="discovery"),
        pytest.param(SOURCE_USER, None, id="manual"),
    ],
)
@pytest.mark.parametrize(
    ("exc", "error_name"),
    [
        (ValueError("private payload"), "ValueError"),
        (struct.error("private payload"), "struct.error"),
    ],
)
async def test_invalid_device_data_logging(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    source: str,
    data: BluetoothServiceInfoBleak | None,
    exc: Exception,
    error_name: str,
) -> None:
    """Log the decoding error once without exposing the device payload."""
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(side_effect=exc),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"
    assert caplog.messages.count(f"Invalid Airthings data ({error_name})") == 1
    assert "private payload" not in caplog.text


@pytest.mark.parametrize(
    ("source", "data"),
    [
        pytest.param(SOURCE_BLUETOOTH, WAVE_SERVICE_INFO, id="discovery"),
        pytest.param(SOURCE_USER, None, id="manual"),
    ],
)
async def test_unexpected_device_error(
    hass: HomeAssistant, source: str, data: BluetoothServiceInfoBleak | None
) -> None:
    """Unexpected errors must propagate instead of aborting the flow."""
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(side_effect=RuntimeError("unexpected device error")),
        pytest.raises(RuntimeError, match="unexpected device error"),
    ):
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": source}, data=data
        )


async def test_bluetooth_discovery_already_setup(hass: HomeAssistant) -> None:
    """Test discovery via bluetooth with a valid device when already setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cc:cc:cc:cc:cc:cc",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=WAVE_DEVICE_INFO,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_setup(hass: HomeAssistant) -> None:
    """Test the user initiated form."""
    wave_plus_device = AirthingsDeviceType.WAVE_PLUS
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(
            AirthingsDevice(
                manufacturer="Airthings AS",
                model=wave_plus_device,
                name="Airthings Wave Plus",
                identifier="123456",
            )
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] is None
    assert result["data_schema"] is not None
    schema = result["data_schema"].schema

    assert schema.get(CONF_ADDRESS).container == {
        "cc:cc:cc:cc:cc:cc": "Airthings Wave Plus (2930123456)"
    }

    with patch(
        "homeassistant.components.airthings_ble.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADDRESS: "cc:cc:cc:cc:cc:cc"}
        )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Airthings Wave Plus (2930123456)"
    assert result["result"].unique_id == "cc:cc:cc:cc:cc:cc"
    assert result["data"] == {DEVICE_MODEL: wave_plus_device.value}
    assert result["result"].data == {DEVICE_MODEL: wave_plus_device.value}


async def test_user_setup_replaces_ignored_device(hass: HomeAssistant) -> None:
    """Test the user initiated form can replace an ignored device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cc:cc:cc:cc:cc:cc",
        source=SOURCE_IGNORE,
    )
    entry.add_to_hass(hass)
    wave_plus_device = AirthingsDeviceType.WAVE_PLUS
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(
            AirthingsDevice(
                manufacturer="Airthings AS",
                model=wave_plus_device,
                name="Airthings Wave Plus",
                identifier="123456",
            )
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] is None
    assert result["data_schema"] is not None
    schema = result["data_schema"].schema

    assert schema.get(CONF_ADDRESS).container == {
        "cc:cc:cc:cc:cc:cc": "Airthings Wave Plus (2930123456)"
    }

    with patch(
        "homeassistant.components.airthings_ble.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADDRESS: "cc:cc:cc:cc:cc:cc"}
        )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Airthings Wave Plus (2930123456)"
    assert result["result"].unique_id == "cc:cc:cc:cc:cc:cc"
    assert result["data"] == {DEVICE_MODEL: wave_plus_device.value}
    assert result["result"].data == {DEVICE_MODEL: wave_plus_device.value}


async def test_user_setup_no_device(hass: HomeAssistant) -> None:
    """Test the user initiated form without any device detected."""
    with patch(
        "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_setup_existing_and_unknown_device(hass: HomeAssistant) -> None:
    """Test the user initiated form with existing devices and unknown ones."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cc:cc:cc:cc:cc:cc",
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
        return_value=[UNKNOWN_SERVICE_INFO, WAVE_SERVICE_INFO],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


@pytest.mark.parametrize(
    ("exc", "reason", "service_info"),
    [
        (struct.error("bad data"), "unknown", WAVE_SERVICE_INFO),
        (UnsupportedDeviceError(), "no_devices_found", UNKNOWN_AIRTHINGS_SERVICE_INFO),
    ],
)
async def test_user_setup_unknown_error(
    hass: HomeAssistant,
    exc: Exception,
    reason: str,
    service_info: BluetoothServiceInfoBleak,
) -> None:
    """Test the user initiated form with an unknown error."""
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(service_info),
        patch_airthings_ble(None, exc),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    "exc", [BleakError("An error"), TimeoutError(), DisconnectedError()]
)
async def test_user_setup_unable_to_connect(
    hass: HomeAssistant, exc: Exception
) -> None:
    """Test the user initiated form with a device that's failing connection."""
    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(side_effect=exc),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_unsupported_device(hass: HomeAssistant) -> None:
    """Test the user initiated form with an unsupported device."""
    with patch(
        "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
        return_value=[UNKNOWN_SERVICE_INFO, VIEW_PLUS_SERVICE_INFO],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_bluetooth_confirm_firmware_required(hass: HomeAssistant) -> None:
    """Test discovery via bluetooth with a valid device."""
    device = AirthingsDevice(
        manufacturer="Airthings AS",
        model=AirthingsDeviceType.WAVE_ENHANCE_EU,
        name="Airthings Wave Enhance",
        identifier="123456",
    )
    device.firmware.update_current_version("1.0.0")
    device.firmware.update_required_version("2.6.1")
    with (
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(device),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_BLUETOOTH},
            data=WAVE_SERVICE_INFO,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"

    with patch_async_setup_entry():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"not": "empty"}
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "firmware_upgrade_required"


async def test_step_user_firmware_required(hass: HomeAssistant) -> None:
    """Test the user has selected a device with a firmware upgrade required."""
    device = AirthingsDevice(
        manufacturer="Airthings AS",
        model=AirthingsDeviceType.WAVE_ENHANCE_EU,
        name="Airthings Wave Enhance",
        identifier="123456",
    )
    device.firmware.update_current_version("1.0.0")
    device.firmware.update_required_version("2.6.1")

    with (
        patch(
            "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
            return_value=[WAVE_SERVICE_INFO],
        ),
        patch_async_ble_device_from_address(WAVE_SERVICE_INFO),
        patch_airthings_ble(device),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.airthings_ble.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADDRESS: "cc:cc:cc:cc:cc:cc"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "firmware_upgrade_required"


async def test_discovering_unsupported_devices(hass: HomeAssistant) -> None:
    """Test discovering unsupported devices."""
    with patch(
        "homeassistant.components.airthings_ble.config_flow.async_discovered_service_info",
        return_value=[UNKNOWN_AIRTHINGS_SERVICE_INFO, UNKNOWN_SERVICE_INFO],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
