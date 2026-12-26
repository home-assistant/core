"""Test Music Assistant sensors."""

from unittest.mock import MagicMock

from music_assistant_models.enums import EventType, SleepTimerMode
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import (
    setup_integration_from_fixtures,
    snapshot_music_assistant_entities,
    trigger_subscription_callback,
)

ENTITY_ID = "sensor.test_player_1_sleep_timer"
MODE_ENTITY_ID = "sensor.test_player_1_sleep_timer_mode"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    music_assistant_client: MagicMock,
) -> None:
    """Test sensor entities."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    snapshot_music_assistant_entities(hass, entity_registry, snapshot, Platform.SENSOR)


@pytest.mark.parametrize(
    ("expires_at", "mode", "expected_state", "expected_mode"),
    [
        pytest.param(None, None, STATE_UNKNOWN, "off", id="no_timer"),
        pytest.param(
            1767225600.0,
            SleepTimerMode.DURATION,
            "2026-01-01T00:00:00+00:00",
            "duration",
            id="duration",
        ),
        pytest.param(
            None,
            SleepTimerMode.END_OF_CHAPTER,
            STATE_UNKNOWN,
            "end_of_chapter",
            id="end_of_chapter_paused",
        ),
        pytest.param(
            1767225600.0,
            None,
            "2026-01-01T00:00:00+00:00",
            "duration",
            id="server_without_modes",
        ),
        pytest.param(
            1767225600.0,
            SleepTimerMode.UNKNOWN,
            "2026-01-01T00:00:00+00:00",
            STATE_UNKNOWN,
            id="newer_mode",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sleep_timer_sensor(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    expires_at: float | None,
    mode: SleepTimerMode | None,
    expected_state: str,
    expected_mode: str,
) -> None:
    """Test the sleep timer sensors show the end and mode of the player's timer."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    player = music_assistant_client.players._players["00:00:00:00:00:01"]
    player.sleep_timer_expires_at = expires_at
    player.sleep_timer_mode = mode
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_UPDATED, "00:00:00:00:00:01"
    )
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state
    state = hass.states.get(MODE_ENTITY_ID)
    assert state
    assert state.state == expected_mode


@pytest.mark.parametrize(
    ("synced_to", "active_group", "active_source", "owner_id"),
    [
        pytest.param(
            "00:00:00:00:00:02",
            None,
            "00:00:00:00:00:02",
            "00:00:00:00:00:02",
            id="synced_to_leader",
        ),
        pytest.param(
            "00:00:00:00:00:02",
            None,
            "linein",
            "00:00:00:00:00:02",
            id="synced_to_leader_on_external_source",
        ),
        pytest.param(
            None,
            "test_group_player_1",
            "test_group_player_1",
            "test_group_player_1",
            id="group_member",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sleep_timer_sensor_follows_playback_owner(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    synced_to: str | None,
    active_group: str | None,
    active_source: str,
    owner_id: str,
) -> None:
    """Test a player playing along with another one shows that player's sleep timer."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    players = music_assistant_client.players._players
    player = players["00:00:00:00:00:01"]
    player.synced_to = synced_to
    player.active_group = active_group
    player.active_source = active_source
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_UPDATED, "00:00:00:00:00:01"
    )
    state = hass.states.get(MODE_ENTITY_ID)
    assert state
    assert state.state == "off"

    # the server keeps the timer on the player that owns the playback
    owner = players[owner_id]
    owner.sleep_timer_expires_at = 1767225600.0
    owner.sleep_timer_mode = SleepTimerMode.DURATION
    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_SLEEP_TIMER_UPDATED, owner_id
    )
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "2026-01-01T00:00:00+00:00"
    state = hass.states.get(MODE_ENTITY_ID)
    assert state
    assert state.state == "duration"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sleep_timer_sensor_of_removed_player(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test a player that left the client ignores sleep timer events."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    players = music_assistant_client.players._players
    state = hass.states.get(ENTITY_ID)
    assert state
    del players["00:00:00:00:00:01"]
    await trigger_subscription_callback(
        hass,
        music_assistant_client,
        EventType.PLAYER_SLEEP_TIMER_UPDATED,
        "00:00:00:00:00:02",
    )
    assert hass.states.get(ENTITY_ID) == state


async def test_sleep_timer_sensor_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    music_assistant_client: MagicMock,
) -> None:
    """Test the sleep timer sensors are added disabled."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    for entity_id in (ENTITY_ID, MODE_ENTITY_ID):
        entry = entity_registry.async_get(entity_id)
        assert entry
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
