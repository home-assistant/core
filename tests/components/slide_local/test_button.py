"""Tests for the Slide Local button platform."""

from unittest.mock import AsyncMock

from goslideapi.goslideapi import (
    AuthenticationFailed,
    ClientConnectionError,
    ClientTimeoutError,
    DigestAuthCalcError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import get_data, setup_platform


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_pressing_button(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test pressing button."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {
            TargetKey.ENTITY_ID: "button.slide_bedroom_calibrate",
        },
        blocking=True,
    )
    mock_slide_api.slide_calibrate.assert_called_once()


async def test_pressing_button_does_not_control_mismatched_device(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Do not control a different Slide at the configured address."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])
    mock_slide_api.slide_info.return_value = {
        **get_data(),
        "mac": "98f4ab0404ec",
    }

    with pytest.raises(HomeAssistantError, match="configured Slide has MAC"):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {
                TargetKey.ENTITY_ID: "button.slide_bedroom_calibrate",
            },
            blocking=True,
        )

    mock_slide_api.slide_calibrate.assert_not_called()


@pytest.mark.parametrize(
    ("exception"),
    [
        ClientConnectionError,
        ClientTimeoutError,
        AuthenticationFailed,
        DigestAuthCalcError,
    ],
)
async def test_pressing_button_exception(
    hass: HomeAssistant,
    exception: Exception,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test pressing button."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])

    mock_slide_api.slide_calibrate.side_effect = exception

    with pytest.raises(
        HomeAssistantError,
        match="Error while sending the calibration request to the device",
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {
                TargetKey.ENTITY_ID: "button.slide_bedroom_calibrate",
            },
            blocking=True,
        )
