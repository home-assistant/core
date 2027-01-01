"""Axis button platform tests."""

from unittest.mock import AsyncMock, patch

from axis.errors import ResponseError, Unauthorized
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.axis.const import CONF_COMPANION
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import ConfigEntryFactoryType
from .const import DEFAULT_HOST, MODEL, NAME

API_DISCOVERY_FIRMWARE_MANAGEMENT = {
    "id": "fwmgr",
    "version": "1.4",
    "name": "Firmware management",
}
ENTITY_ID = f"{BUTTON_DOMAIN}.{NAME}_restart"
FIRMWARE_REBOOT = "axis.interfaces.firmware_management.FirmwareManagementHandler.reboot"
RESTART_CGI = "axis.interfaces.restart_cgi.RestartHandler.restart"


async def test_button(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_factory: ConfigEntryFactoryType,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the restart button entity."""
    with patch("homeassistant.components.axis.PLATFORMS", [Platform.BUTTON]):
        config_entry = await config_entry_factory()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    "config_entry_data",
    [
        {
            CONF_HOST: DEFAULT_HOST,
            CONF_USERNAME: "root",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
            CONF_MODEL: MODEL,
            CONF_NAME: NAME,
            CONF_COMPANION: True,
        }
    ],
)
@pytest.mark.usefixtures("config_entry_setup")
async def test_no_restart_button_on_companion(hass: HomeAssistant) -> None:
    """Test Companion devices get no restart button."""
    assert hass.states.get(ENTITY_ID) is None


async def _press(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )


@pytest.mark.parametrize("api_discovery_items", [API_DISCOVERY_FIRMWARE_MANAGEMENT])
@pytest.mark.usefixtures("config_entry_setup")
async def test_restart_with_firmware_management(hass: HomeAssistant) -> None:
    """Test restarting through the firmware management API when supported."""
    with (
        patch(FIRMWARE_REBOOT) as mock_reboot,
        patch(RESTART_CGI) as mock_restart,
    ):
        await _press(hass)

    mock_reboot.assert_awaited_once()
    mock_restart.assert_not_awaited()


@pytest.mark.usefixtures("config_entry_setup")
async def test_restart_with_restart_cgi(hass: HomeAssistant) -> None:
    """Test restarting through restart.cgi without firmware management."""
    with (
        patch(FIRMWARE_REBOOT) as mock_reboot,
        patch(RESTART_CGI) as mock_restart,
    ):
        await _press(hass)

    mock_reboot.assert_not_awaited()
    mock_restart.assert_awaited_once()


@pytest.mark.parametrize(
    ("side_effect", "translation_key"),
    [
        pytest.param(Unauthorized, "restart_unauthorized", id="unauthorized"),
        pytest.param(ResponseError, "restart_failed", id="failed"),
    ],
)
async def test_restart_error(
    hass: HomeAssistant,
    config_entry_setup: MockConfigEntry,
    side_effect: type[Exception],
    translation_key: str,
) -> None:
    """Test errors from the device raise a translated error."""
    with (
        patch(RESTART_CGI, AsyncMock(side_effect=side_effect)),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _press(hass)

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"name": config_entry_setup.title}
