"""Tests for the Apple TV integration connection management."""

import asyncio
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from pyatv.const import FeatureName, FeatureState, PowerState
from pyatv.exceptions import ConnectionLostError, NotSupportedError, ProtocolError
from pyatv.interface import Playing
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.apple_tv import RECONNECT_INTERVAL
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN, RemoteService
from homeassistant.const import STATE_OFF, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

ENTITY_ID = "media_player.living_room_living_room"
REMOTE_ENTITY_ID = "remote.living_room_living_room"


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


@pytest.mark.usefixtures("setup_integration")
async def test_reconnect_after_wake_from_standby(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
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
        MediaPlayerService.MEDIA_PLAY,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_atv.remote_control.play.assert_awaited()


@pytest.mark.parametrize(
    "power_updates",
    [
        pytest.param(
            [(PowerState.On, PowerState.Off), (PowerState.Off, PowerState.Unknown)],
            id="unknown-after-standby",
        ),
        pytest.param([(PowerState.Off, PowerState.On)], id="on-without-standby"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_no_reconnect_on_unexpected_power_update(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    power_updates: list[tuple[PowerState, PowerState]],
) -> None:
    """Only an explicit "on" after an observed standby reconnects."""
    for old_state, new_state in power_updates:
        mock_atv.power.listener.powerstate_update(old_state, new_state)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1


@pytest.mark.usefixtures("setup_integration")
async def test_postponed_reconnect_runs_after_rate_limit(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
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
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A postponed reconnect must not run after the entry was unloaded."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.apple_tv")

    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Postpone another reconnect, i.e. a timer is now pending
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert "Postponing reconnect to" in caplog.text

    manager = setup_integration.runtime_data
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    await hass.async_block_till_done()

    # A late request from the integration that is being torn down must not
    # start a connect loop either
    manager.async_reconnect("playback update error")
    await hass.async_block_till_done()

    # The timer must have been cancelled with the entry: firing it must not run
    # the callback at all, not merely leave the connect loop refusing to start.
    caplog.clear()
    _fire_reconnect_window(hass)
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2
    assert "Reconnecting to" not in caplog.text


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


@pytest.mark.usefixtures("setup_integration")
async def test_reconnect_on_playback_update_error(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
) -> None:
    """Resubscribe when pyatv reports that the session itself failed."""
    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ConnectionLostError()
    )
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2


@pytest.mark.usefixtures("setup_integration")
async def test_no_reconnect_on_metadata_error(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
) -> None:
    """A metadata error recurs on a new session, so it must not reconnect."""
    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ProtocolError("no output device")
    )
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 1


@pytest.mark.usefixtures("setup_integration")
async def test_postponed_reconnect_cancelled_when_updates_resume(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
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


@pytest.mark.usefixtures("setup_integration")
async def test_postponed_wake_reconnect_skipped_when_asleep_again(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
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


@pytest.mark.usefixtures("setup_integration")
async def test_postponed_wake_reconnect_kept_for_playback_error(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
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


@pytest.mark.usefixtures("setup_integration")
async def test_playback_update_keeps_pending_wake_reconnect(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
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


@pytest.mark.parametrize(
    "error_first", [True, False], ids=["error-then-wake", "wake-then-error"]
)
@pytest.mark.usefixtures("setup_integration")
async def test_playback_update_keeps_mixed_wake_and_error_reconnect(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    error_first: bool,
) -> None:
    """Updates resuming only answer the error, not a wake waiting with it."""
    # Use up the rate limit with an immediate wake reconnect
    mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
    mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    def _wake() -> None:
        mock_atv.power.listener.powerstate_update(PowerState.On, PowerState.Off)
        mock_atv.power.listener.powerstate_update(PowerState.Off, PowerState.On)

    def _playback_error() -> None:
        mock_atv.push_updater.listener.playstatus_error(
            mock_atv.push_updater, ConnectionLostError()
        )

    # Both a wake and a playback error wait for the rate limit to expire
    for request in (
        [_playback_error, _wake] if error_first else [_wake, _playback_error]
    ):
        request()
        await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # Updates resuming answer the playback error, but say nothing about the
    # wake, which must still be reconnected for when the window expires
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


@pytest.mark.usefixtures("setup_integration")
async def test_command_while_reconnecting_raises(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
) -> None:
    """A command sent while the connection is replaced must not be dropped."""
    gate = asyncio.Event()

    async def _connect(*args: Any, **kwargs: Any) -> AsyncMock:
        await gate.wait()
        return mock_atv

    mock_atv_connect.side_effect = _connect

    # Playback updates stopped, so a replacement connection is being made
    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ConnectionLostError()
    )
    await hass.async_block_till_done()
    assert mock_atv_connect.call_count == 2

    # The transport is gone until the replacement is up: reporting success here
    # would mean the command silently never reached the device
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PLAY,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    mock_atv.remote_control.play.assert_not_awaited()

    # play_media has its own guard, as it is not wrapped by the decorator
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "https://example.com/video.mp4",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "url",
            },
            blocking=True,
        )
    mock_atv.stream.play_url.assert_not_awaited()

    # The power commands skip a cleared transport as well, so they must fail
    # rather than report success for a change that never reached the device
    for service, method in (
        (MediaPlayerService.TURN_ON, mock_atv.power.turn_on),
        (MediaPlayerService.TURN_OFF, mock_atv.power.turn_off),
    ):
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                MEDIA_PLAYER_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: ENTITY_ID},
                blocking=True,
            )
        method.assert_not_awaited()

    gate.set()
    await hass.async_block_till_done()

    # Once the replacement is connected the same command goes through
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_PLAY,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_atv.remote_control.play.assert_awaited()


async def test_retired_connection_listener_is_detached(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """A retired connection must no longer reach the manager."""
    listener_at_close: list[Any] = []
    mock_atv.close = MagicMock(
        side_effect=lambda: listener_at_close.append(mock_atv.listener)
    )
    assert mock_atv.listener is setup_integration.runtime_data

    mock_atv.push_updater.listener.playstatus_error(
        mock_atv.push_updater, ConnectionLostError()
    )
    await hass.async_block_till_done()

    # close() must not run while the manager is still attached: pyatv can call
    # connection_closed from the closed session after the replacement is up,
    # and that late call would tear the replacement down
    assert mock_atv_connect.call_count == 2
    assert listener_at_close == [None]
    assert mock_atv.listener is setup_integration.runtime_data


async def test_turn_off_detaches_retired_connection(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    setup_integration: MockConfigEntry,
) -> None:
    """Turning the remote off must not leave the manager on the closed session."""
    listener_at_close: list[Any] = []
    mock_atv.close = MagicMock(
        side_effect=lambda: listener_at_close.append(mock_atv.listener)
    )

    await hass.services.async_call(
        REMOTE_DOMAIN,
        RemoteService.TURN_OFF,
        {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The session is detached before it is closed, so a late connection_closed
    # cannot reach the manager and tear down the next connection
    assert listener_at_close == [None]
    # ... but the entity still has to learn that its transport is gone
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # Turning it back on connects again
    await hass.services.async_call(
        REMOTE_DOMAIN,
        RemoteService.TURN_ON,
        {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert mock_atv_connect.call_count == 2
    assert mock_atv.listener is setup_integration.runtime_data
