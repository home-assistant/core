"""Tests Starlink buttons."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from starlink_grpc import GrpcError

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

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
