"""Tests for the Slide Local switch platform."""

from typing import Any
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


@pytest.mark.parametrize("service", [SwitchService.TURN_OFF, SwitchService.TURN_ON])
@pytest.mark.parametrize(
    ("info", "exception", "translation_key"),
    [
        pytest.param(None, ClientConnectionError, "touchgo_error", id="offline"),
        pytest.param(None, None, "touchgo_error", id="no-data"),
        pytest.param(
            {**get_data(), "mac": "112233445566"},
            None,
            "update_error_mac_mismatch",
            id="wrong-device",
        ),
    ],
)
async def test_service_validation_error(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    info: dict[str, Any] | None,
    exception: type[Exception] | None,
    translation_key: str,
) -> None:
    """Test validation preserves action and MAC mismatch errors."""
    await setup_platform(hass, mock_config_entry, [Platform.SWITCH])
    mock_slide_api.slide_info.return_value = info
    mock_slide_api.slide_info.side_effect = exception

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "switch.slide_bedroom_touchgo"},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    mock_slide_api.slide_set_touchgo.assert_not_called()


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
