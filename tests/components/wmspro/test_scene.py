"""Test the wmspro scene support."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homeassistant.const import HomeAssistantService
from homeassistant.components.wmspro.const import DOMAIN
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import setup_config_entry


@pytest.mark.parametrize(
    "mock_hub_configuration",
    ["config_test.json"],
    indirect=True,
)
async def test_scene_room_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_dest_refresh: AsyncMock,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a scene room device is created correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_dest_refresh.mock_calls) == 2

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "42581"), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry == snapshot


@pytest.mark.parametrize(
    "mock_hub_configuration",
    ["config_test.json"],
    indirect=True,
)
async def test_scene_activate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hub_ping: AsyncMock,
    mock_hub_configuration: AsyncMock,
    mock_dest_refresh: AsyncMock,
    mock_scene_call: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a scene entity is created and activated correctly."""
    assert await setup_config_entry(hass, mock_config_entry)
    assert len(mock_hub_ping.mock_calls) == 1
    assert len(mock_hub_configuration.mock_calls) == 1
    assert len(mock_dest_refresh.mock_calls) == 2

    entity = hass.states.get("scene.raum_0_raum_0_gute_nacht")
    assert entity is not None
    assert entity == snapshot

    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant",
        HomeAssistantService.TURN_ON,
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=True,
    )

    assert len(mock_scene_call.mock_calls) == 1
