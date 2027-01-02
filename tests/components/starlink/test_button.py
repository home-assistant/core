"""Tests Starlink buttons."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from starlink_grpc import GrpcError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "button.starlink_restart"
REBOOT_TARGET = "homeassistant.components.starlink.coordinator.reboot"


async def test_reboot(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Test pressing the restart button reboots the dish."""
    with patch(REBOOT_TARGET) as mock_reboot:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mock_reboot.assert_called_once_with(init_integration.runtime_data.channel_context)


@pytest.mark.usefixtures("init_integration")
async def test_reboot_error(hass: HomeAssistant) -> None:
    """Test a communication error is raised as HomeAssistantError."""
    with (
        patch(REBOOT_TARGET, side_effect=GrpcError("error")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all button entities."""
    with patch("homeassistant.components.starlink.PLATFORMS", [Platform.BUTTON]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
