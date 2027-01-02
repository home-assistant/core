"""Test Home Assistant Hardware platform for ZHA."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homeassistant_hardware import (
    DOMAIN as HOMEASSISTANT_HARDWARE_DOMAIN,
)
from homeassistant.components.homeassistant_hardware.helpers import (
    async_register_firmware_info_callback,
)
from homeassistant.components.homeassistant_hardware.util import (
    ApplicationType,
    FirmwareInfo,
    OwningIntegration,
)
from homeassistant.components.zha import DOMAIN
from homeassistant.components.zha.homeassistant_hardware import get_firmware_info
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

RADIO_TYPES = pytest.mark.parametrize(
    ("radio_type", "firmware_type"),
    [
        ("ezsp", ApplicationType.EZSP),
        ("ziggurat", ApplicationType.SPINEL_ZIGGURAT),
    ],
)


@RADIO_TYPES
async def test_get_firmware_info_normal(
    hass: HomeAssistant, radio_type: str, firmware_type: ApplicationType
) -> None:
    """Test `get_firmware_info`."""

    zha = MockConfigEntry(
        domain=DOMAIN,
        unique_id="some_unique_id",
        data={
            "device": {
                "path": "/dev/ttyUSB1",
                "baudrate": 115200,
                "flow_control": None,
            },
            "radio_type": radio_type,
        },
        version=5,
    )
    zha.add_to_hass(hass)
    zha.mock_state(hass, ConfigEntryState.LOADED)

    # With ZHA running
    with patch(
        "homeassistant.components.zha.homeassistant_hardware.get_zha_gateway"
    ) as mock_get_zha_gateway:
        mock_get_zha_gateway.return_value.state.node_info.version = "1.2.3.4"
        fw_info_running = get_firmware_info(hass, zha)

    assert fw_info_running == FirmwareInfo(
        device="/dev/ttyUSB1",
        firmware_type=firmware_type,
        firmware_version="1.2.3.4",
        source="zha",
        owners=[OwningIntegration(config_entry_id=zha.entry_id)],
    )
    assert await fw_info_running.is_running(hass) is True

    # With ZHA not running
    zha.mock_state(hass, ConfigEntryState.NOT_LOADED)
    fw_info_not_running = get_firmware_info(hass, zha)

    assert fw_info_not_running == FirmwareInfo(
        device="/dev/ttyUSB1",
        firmware_type=firmware_type,
        firmware_version=None,
        source="zha",
        owners=[OwningIntegration(config_entry_id=zha.entry_id)],
    )
    assert await fw_info_not_running.is_running(hass) is False


@pytest.mark.parametrize(
    "data",
    [
        # Missing data
        {},
        # Bad radio type
        {"device": {"path": "/dev/ttyUSB1"}, "radio_type": "znp"},
    ],
)
async def test_get_firmware_info_errors(
    hass: HomeAssistant, data: dict[str, str | int | None]
) -> None:
    """Test `get_firmware_info` with config entry data format errors."""
    zha = MockConfigEntry(
        domain=DOMAIN,
        unique_id="some_unique_id",
        data=data,
        version=5,
    )
    zha.add_to_hass(hass)

    assert (get_firmware_info(hass, zha)) is None


@RADIO_TYPES
@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_hardware_firmware_info_provider_notification(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    radio_type: str,
    firmware_type: ApplicationType,
) -> None:
    """Test that the ZHA gateway provides hardware and firmware information."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, "radio_type": radio_type}
    )

    await async_setup_component(hass, HOMEASSISTANT_HARDWARE_DOMAIN, {})

    callback = MagicMock()
    async_register_firmware_info_callback(hass, "/dev/ttyUSB0", callback)

    await hass.config_entries.async_setup(config_entry.entry_id)

    callback.assert_called_once_with(
        FirmwareInfo(
            device="/dev/ttyUSB0",
            firmware_type=firmware_type,
            firmware_version="7.1.4.0 build 389",
            source="zha",
            owners=[OwningIntegration(config_entry_id=config_entry.entry_id)],
        )
    )
