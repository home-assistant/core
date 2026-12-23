"""Test the Ubiquiti airOS buttons."""

from unittest.mock import AsyncMock

from airos.exceptions import AirOSDataMissingError, AirOSDeviceConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

REBOOT_ENTITY_ID = "button.nanostation_5ac_ap_name_restart"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reboot_button_press_success(
    hass: HomeAssistant,
    mock_airos_client: AsyncMock,
    mock_async_get_firmware_data: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that pressing the reboot button utilizes the correct calls."""
    await setup_integration(hass, mock_config_entry, [Platform.BUTTON])

    entity = entity_registry.async_get(REBOOT_ENTITY_ID)
    assert entity
    assert entity.unique_id == f"{mock_config_entry.unique_id}_reboot"

    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: REBOOT_ENTITY_ID},
        blocking=True,
    )

    mock_airos_client.reboot.assert_awaited_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reboot_button_press_fail(
    hass: HomeAssistant,
    mock_airos_client: AsyncMock,
    mock_async_get_firmware_data: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that pressing the reboot button utilizes the correct calls."""
    await setup_integration(hass, mock_config_entry, [Platform.BUTTON])

    mock_airos_client.reboot.return_value = False

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: REBOOT_ENTITY_ID},
            blocking=True,
        )

    mock_airos_client.reboot.assert_awaited_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "exception",
    [
        AirOSDeviceConnectionError,
        AirOSDataMissingError,
    ],
)
async def test_reboot_button_press_exceptions(
    hass: HomeAssistant,
    mock_airos_client: AsyncMock,
    mock_async_get_firmware_data: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
) -> None:
    """Test reboot failure is handled gracefully."""
    await setup_integration(hass, mock_config_entry, [Platform.BUTTON])

    mock_airos_client.login.side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: REBOOT_ENTITY_ID},
            blocking=True,
        )

    mock_airos_client.reboot.assert_not_awaited()

    mock_airos_client.login.side_effect = None
    mock_airos_client.reboot.side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button",
            "press",
            {ATTR_ENTITY_ID: REBOOT_ENTITY_ID},
            blocking=True,
        )

    mock_airos_client.reboot.assert_awaited_once()

    mock_airos_client.reboot.side_effect = None

    await hass.services.async_call(
        "button",
        "press",
        {ATTR_ENTITY_ID: REBOOT_ENTITY_ID},
        blocking=True,
    )
    mock_airos_client.reboot.assert_awaited()


@pytest.mark.parametrize(
    "ap_status_fixture", ["airos_wave_nano_ap-ptp.json"], indirect=True
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "mock_airos_client",
    "mock_async_get_firmware_data",
)
async def test_no_reboot_button_on_wave(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Wave devices get no reboot button."""
    await setup_integration(hass, mock_config_entry, [Platform.BUTTON])

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
