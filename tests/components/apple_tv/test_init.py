"""Tests for the Apple TV integration connection management."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

from pyatv.const import FeatureName, FeatureState, PowerState
from pyatv.exceptions import ConnectionLostError, NotSupportedError, ProtocolError
from pyatv.interface import Playing
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.apple_tv import RECONNECT_INTERVAL
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    SERVICE_MEDIA_PLAY,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

ENTITY_ID = "media_player.living_room_living_room"


class _PowerWithoutStateSupport:
    """Power interface of a device that cannot report its power state."""

    listener: Any = None

    @property
    def power_state(self) -> PowerState:
        """Raise as the device does not support power state."""
        raise NotSupportedError


def _fire_reconnect_window(hass: HomeAssistant) -> None:
    """Run the postponed reconnect timer."""
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RECONNECT_INTERVAL + 1),
        fire_all=True,
    )


async def test_reconnect_after_wake_from_standby(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Reconnect when the device wakes from standby on the same connection."""
    assert mock_atv_connect.call_count == 1

    # The device goes to standby but the control connection stays up
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 1

    # Waking up re-establishes the connection so pyatv subscribes again
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2
    assert hass.states.get(ENTITY_ID) is not None

    # Entities must be bound to the new connection: a command has to reach the
    # device again, not be silently dropped because the transport was cleared
    # after the reconnect signal was already sent.
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_MEDIA_PLAY,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_atv.remote_control.play.assert_awaited()


async def test_no_reconnect_on_unknown_power_state(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Only an explicit "on" counts as waking up, not a move to unknown."""
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.Unknown)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1


async def test_no_reconnect_when_standby_was_not_seen(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Do not reconnect on a power update that this connection did not see."""
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1


async def test_postponed_reconnect_runs_after_rate_limit(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """A reconnect requested inside the rate limit is postponed, not dropped."""
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Second sleep/wake cycle within the rate limit window is postponed
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # ... but it still happens once the window has passed
    _fire_reconnect_window(hass)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 3


async def test_postponed_reconnect_cancelled_on_unload(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """A postponed reconnect must not run after the entry was unloaded."""
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Postpone another reconnect, then unload the entry
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()

    manager = setup_integration.runtime_data
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    await hass.async_block_till_done()

    # A late request from a device that is gone must not reconnect either
    manager.async_reconnect("playback update error")
    await hass.async_block_till_done()

    _fire_reconnect_window(hass)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2


async def test_reconnect_when_waking_after_connecting_to_sleeping_device(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconnect when the device was already asleep when connecting."""
    # The device is asleep before the connection is made, so setup cannot be
    # done by the fixture
    mock_atv.power.power_state = PowerState.Off
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 1

    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2


async def test_reconnect_on_playback_update_error(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Resubscribe when pyatv reports that the session itself failed."""
    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ConnectionLostError()
    )
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2


async def test_no_reconnect_on_metadata_error(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """A metadata error recurs on a new session, so it must not reconnect."""
    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ProtocolError("no output device")
    )
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1


async def test_postponed_reconnect_cancelled_when_updates_resume(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Drop a postponed recovery when updates start arriving again."""
    # Use up the rate limit, then report an error that gets postponed
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ConnectionLostError()
    )
    await hass.async_block_till_done()

    # The same session starts delivering updates again
    mock_atv.push_updater.listener.playstatus_update(mock_atv.push_updater, Playing())
    await hass.async_block_till_done()

    _fire_reconnect_window(hass)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2


async def test_postponed_wake_reconnect_skipped_when_asleep_again(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Drop a postponed wake reconnect if the device went back to standby."""
    # First sleep/wake cycle reconnects straight away
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Second cycle falls inside the rate limit window and is postponed
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # ... but the device goes back to standby before the window expires
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    await hass.async_block_till_done()

    _fire_reconnect_window(hass)
    await hass.async_block_till_done()

    # Reconnecting to a sleeping device would just wake it up again
    assert mock_atv_connect.call_count == 2


async def test_postponed_wake_reconnect_kept_for_playback_error(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """A playback error takes over a postponed wake and is never dropped."""
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Second cycle is postponed, then the device goes back to standby
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    await hass.async_block_till_done()

    # Playback updates stopped, so the reconnect must happen after all
    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ConnectionLostError()
    )
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    _fire_reconnect_window(hass)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 3


async def test_playback_update_keeps_pending_wake_reconnect(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Updates arriving must not cancel a postponed wake reconnect."""
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Wake again inside the window: postponed
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()

    # A regular metadata update says nothing about the wake being handled
    mock_atv.push_updater.listener.playstatus_update(mock_atv.push_updater, Playing())
    await hass.async_block_till_done()

    _fire_reconnect_window(hass)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 3


async def test_setup_when_power_state_not_supported(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A device without power state support connects and is never asleep."""
    mock_atv.power = _PowerWithoutStateSupport()
    mock_atv.features.set_state(FeatureName.PowerState, FeatureState.Unavailable)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1
    assert hass.states.get(ENTITY_ID) is not None

    # No standby was observed, so a power update must not reconnect
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1
