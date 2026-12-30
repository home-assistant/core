"""Test sensor platform."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pynintendoauth.exceptions import HttpException
from pynintendoparental.player import Player, PlayerRegistry
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.nintendo_parental_controls.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration


async def test_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test sensor platform."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_player_sensor_none_handling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test player sensor returns None when player is not in device players."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.home_assistant_test_ha_gamer_used_screen_time"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "110"
    assert state.attributes["entity_picture"] == "http://localhost/image.png"

    mock_nintendo_client.devices["testdevid"].players.remove_player("testplayerid")
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"
    assert "entity_picture" not in state.attributes


async def test_last_sync_sensor_none_handling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test last synced sensor is unknown when there is no sync time."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.home_assistant_test_last_synced"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2026-11-06T06:00:00+00:00"

    mock_nintendo_device.last_sync = None
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"


async def test_player_sensor_added_after_failed_setup_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    mock_nintendo_player: Player,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test player sensors are added once a console's failed first update recovers."""
    # Players are only known after a console's first successful update.
    players = PlayerRegistry()
    mock_nintendo_device.players = players
    mock_nintendo_device.get_player.side_effect = players.get_player
    mock_nintendo_device.update.side_effect = HttpException(
        status_code=500, error_code="unknown", message="Unknown error"
    )
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.home_assistant_test_ha_gamer_used_screen_time"
    assert hass.states.get(entity_id) is None
    state = hass.states.get("sensor.home_assistant_test_last_synced")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    async def _update() -> None:
        players.add_player(mock_nintendo_player)

    mock_nintendo_device.update.side_effect = _update
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "110"
    assert entity_registry.async_get(entity_id).unique_id == (
        "testdevid_testplayerid_player_playing_time"
    )

    # Later polls don't add the same player's sensors again.
    entity_count = len(
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
    )
    mock_nintendo_device.update.side_effect = None
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.last_update_success
    assert (
        len(
            er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
        )
        == entity_count
    )
    assert "does not generate unique IDs" not in caplog.text


async def test_new_player(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    mock_new_nintendo_player: Player,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors are added for a player that appears after setup."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.home_assistant_test_sam_used_screen_time"
    assert hass.states.get(entity_id) is None

    mock_nintendo_device.players.add_player(mock_new_nintendo_player)
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"


async def test_new_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_new_nintendo_device: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensor entities are added for a device that appears after setup."""
    with patch(
        "homeassistant.components.nintendo_parental_controls._PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, mock_config_entry)

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    mock_nintendo_client.devices["newdevid"] = mock_new_nintendo_device
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "newdevid"), mock_config_entry.entry_id
    )
    assert device_entry
    assert len(er.async_entries_for_device(entity_registry, device_entry.id)) == len(
        entities
    )
    state = hass.states.get("sensor.second_switch_sam_used_screen_time")
    assert state is not None
    assert state.state == "0"
