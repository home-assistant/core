"""Tests for the Jellyfin remote platform."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.remote import (
    DOMAIN as R_DOMAIN,
    RemoteService,
    RemoteServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.jellyfin.PLATFORMS", [Platform.REMOTE]):
        yield


async def test_remote(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Jellyfin remote."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


async def test_services(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_jellyfin: MagicMock,
    mock_api: MagicMock,
) -> None:
    """Test Jellyfin remote services."""
    state = hass.states.get("remote.jellyfin_device")
    assert state

    command = "Select"
    await hass.services.async_call(
        R_DOMAIN,
        RemoteService.SEND_COMMAND,
        {
            TargetKey.ENTITY_ID: state.entity_id,
            RemoteServiceArgument.COMMAND: command,
            RemoteServiceArgument.NUM_REPEATS: 1,
            RemoteServiceArgument.DELAY_SECS: 0,
            RemoteServiceArgument.HOLD_SECS: 0,
        },
        blocking=True,
    )
    assert len(mock_api.command.mock_calls) == 1
    assert mock_api.command.mock_calls[0].args == (
        "SESSION-UUID",
        command,
    )

    command = "MoveLeft"
    await hass.services.async_call(
        R_DOMAIN,
        RemoteService.SEND_COMMAND,
        {
            TargetKey.ENTITY_ID: state.entity_id,
            RemoteServiceArgument.COMMAND: command,
            RemoteServiceArgument.NUM_REPEATS: 2,
            RemoteServiceArgument.DELAY_SECS: 0,
            RemoteServiceArgument.HOLD_SECS: 0,
        },
        blocking=True,
    )
    assert len(mock_api.command.mock_calls) == 3
    assert mock_api.command.mock_calls[1].args == (
        "SESSION-UUID",
        command,
    )
    assert mock_api.command.mock_calls[2].args == (
        "SESSION-UUID",
        command,
    )
