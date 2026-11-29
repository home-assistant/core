"""Test apple_tv remote."""

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock

from pyatv.exceptions import ConnectionLostError
import pytest

from homeassistant.components.apple_tv.remote import AppleTVRemote
from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_HOLD_SECS,
    ATTR_NUM_REPEATS,
    DOMAIN as REMOTE_DOMAIN,
    RemoteService,
)
from homeassistant.const import ATTR_COMMAND, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

REMOTE_ENTITY_ID = "remote.living_room_living_room"


async def test_command_sequence_aborts_when_connection_changes() -> None:
    """Stop a command sequence when the connection is replaced mid-sequence."""
    remote = AppleTVRemote("test", "test", None)
    remote.atv = AsyncMock()
    replacement = AsyncMock()
    old_atv = remote.atv

    async def _replace_connection() -> None:
        """Simulate a reconnect while the sequence is running."""
        remote.atv = replacement

    old_atv.remote_control.home.side_effect = _replace_connection

    await remote.async_send_command(
        ["home", "home"],
        **{ATTR_NUM_REPEATS: 1, ATTR_DELAY_SECS: 0, ATTR_HOLD_SECS: 0.0},
    )

    # The first command caused the reconnect, the second was not sent on the
    # replacement connection and nothing was raised
    assert old_atv.remote_control.home.call_count == 1
    assert replacement.remote_control.home.call_count == 0


@pytest.mark.usefixtures("setup_integration")
async def test_send_command_while_reconnecting_reports_not_connected(
    hass: HomeAssistant,
    mock_atv: AsyncMock,
    mock_atv_connect: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A command sent while the connection is replaced must not report success."""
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
            REMOTE_DOMAIN,
            RemoteService.SEND_COMMAND,
            {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID, ATTR_COMMAND: ["home"]},
            blocking=True,
        )
    mock_atv.remote_control.home.assert_not_awaited()

    # The command reaches the device again once the replacement is up
    gate.set()
    await hass.async_block_till_done()
    await hass.services.async_call(
        REMOTE_DOMAIN,
        RemoteService.SEND_COMMAND,
        {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID, ATTR_COMMAND: ["home"]},
        blocking=True,
    )
    assert mock_atv.remote_control.home.call_count == 1

    # A remote that was deliberately disconnected keeps its previous behaviour:
    # the command is logged and dropped instead of raising
    await hass.services.async_call(
        REMOTE_DOMAIN,
        RemoteService.TURN_OFF,
        {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    caplog.set_level(logging.ERROR, logger="homeassistant.components.apple_tv.remote")
    await hass.services.async_call(
        REMOTE_DOMAIN,
        RemoteService.SEND_COMMAND,
        {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID, ATTR_COMMAND: ["home"]},
        blocking=True,
    )
    assert "Unable to send commands, not connected" in caplog.text


@pytest.mark.parametrize(
    ("command", "method", "hold_secs"),
    [
        ("up", "remote_control.up", 0.0),
        ("wakeup", "power.turn_on", 0.0),
        ("volume_up", "audio.volume_up", 0.0),
        ("home", "remote_control.home", 1.0),
        ("select", "remote_control.select", 1.0),
    ],
    ids=["up", "wakeup", "volume_up", "home", "select"],
)
async def test_send_command(command: str, method: str, hold_secs: float) -> None:
    """Test "send_command" method."""
    remote = AppleTVRemote("test", "test", None)
    remote.atv = AsyncMock()
    await remote.async_send_command(
        [command],
        **{ATTR_NUM_REPEATS: 1, ATTR_DELAY_SECS: 0, ATTR_HOLD_SECS: hold_secs},
    )
    assert len(remote.atv.method_calls) == 1
    if hold_secs >= 1:
        assert (
            str(remote.atv.method_calls[0])
            == f"call.{method}(action=<InputAction.Hold: 2>)"
        )
    else:
        assert str(remote.atv.method_calls[0]) == f"call.{method}()"
