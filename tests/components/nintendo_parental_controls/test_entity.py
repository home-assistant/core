"""Test Nintendo parental controls entities."""

from datetime import time
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
from pynintendoparental.application import ApplicationRegistry
from pynintendoparental.device import Device
from pynintendoparental.enum import DeviceTimerMode
from pynintendoparental.player import Player, PlayerRegistry
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.nintendo_parental_controls.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration


def _mock_player(player_id: str, nickname: str) -> Player:
    """Return a mocked player."""
    player = MagicMock(spec=Player)
    player.player_id = player_id
    player.nickname = nickname
    player.apps = []
    player.playing_time = 0
    player.player_image = None
    return player


def _mock_device(device_id: str, name: str) -> Device:
    """Return a mocked device."""
    players = PlayerRegistry()
    device = AsyncMock(spec=Device)
    device.device_id = device_id
    device.name = name
    device.extra = {
        "firmwareVersion": {"displayedVersion": "20.0.0"},
        "serialNumber": "SN00000002",
    }
    device.limit_time = 60
    device.today_playing_time = 0
    device.today_time_remaining = 60
    device.bedtime_end = time(hour=7)
    device.bedtime_alarm = time(hour=20)
    device.timer_mode = DeviceTimerMode.DAILY
    device.extra_playing_time = None
    device.forced_termination_mode = False
    device.model = "Switch 2"
    device.generation = "P01"
    device.applications = ApplicationRegistry()
    device.players = players
    device.get_player = MagicMock(side_effect=players.get_player)
    return device


async def test_new_player(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    mock_nintendo_device: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entities are added for a player that appears after setup."""
    await setup_integration(hass, mock_config_entry)
    assert not hass.states.get("sensor.home_assistant_test_sam_used_screen_time")

    mock_nintendo_device.players.add_player(_mock_player("newplayerid", "Sam"))
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("sensor.home_assistant_test_sam_used_screen_time")
    assert state
    assert state.state == "0"


async def test_new_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nintendo_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entities are added for a device that appears after setup."""
    await setup_integration(hass, mock_config_entry)
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )

    new_device = _mock_device("newdevid", "Second Switch")
    new_device.players.add_player(_mock_player("newplayerid", "Sam"))
    mock_nintendo_client.devices["newdevid"] = new_device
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
    assert state
    assert state.state == "0"
