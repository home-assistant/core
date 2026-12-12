"""Tests for the Slide Local switch platform."""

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

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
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
    await setup_platform(hass, mock_config_entry, [Platform.SWITCH])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service"),
    [
        SwitchService.TURN_OFF,
        SwitchService.TURN_ON,
        SwitchService.TOGGLE,
    ],
)
async def test_services(
    hass: HomeAssistant,
    service: str,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test switch."""
    await setup_platform(hass, mock_config_entry, [Platform.SWITCH])

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "switch.slide_bedroom_touchgo",
        },
        blocking=True,
    )
    mock_slide_api.slide_set_touchgo.assert_called_once()


async def test_service_does_not_control_mismatched_device(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Do not control a different Slide at the configured address."""
    await setup_platform(hass, mock_config_entry, [Platform.SWITCH])
    mock_slide_api.slide_info.return_value = {
        **get_data(),
        "mac": "98f4ab0404ec",
    }

    with pytest.raises(HomeAssistantError, match="configured Slide has MAC"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "switch.slide_bedroom_touchgo",
            },
            blocking=True,
        )

    mock_slide_api.slide_set_touchgo.assert_not_called()
    state = hass.states.get("switch.slide_bedroom_touchgo")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("exception", "service"),
    [
        (ClientConnectionError, SwitchService.TURN_OFF),
        (ClientTimeoutError, SwitchService.TURN_ON),
        (AuthenticationFailed, SwitchService.TURN_OFF),
        (DigestAuthCalcError, SwitchService.TURN_ON),
    ],
)
async def test_service_exception(
    hass: HomeAssistant,
    exception: Exception,
    service: str,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test pressing button."""
    await setup_platform(hass, mock_config_entry, [Platform.SWITCH])

    mock_slide_api.slide_set_touchgo.side_effect = exception

    with pytest.raises(
        HomeAssistantError,
        match=(
            "Error while sending the request setting Touch&Go"
            f" to {service[5:]} to the device"
        ),
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: "switch.slide_bedroom_touchgo",
            },
            blocking=True,
        )
