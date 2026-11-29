"""Test apple_tv remote."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from homeassistant.components.apple_tv.remote import AppleTVRemote
from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_HOLD_SECS,
    ATTR_NUM_REPEATS,
)
from homeassistant.exceptions import HomeAssistantError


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


async def test_send_command_while_reconnecting_reports_not_connected() -> None:
    """A command sent while the connection is replaced must not report success."""
    manager = MagicMock(is_connecting=True)
    remote = AppleTVRemote("test", "test", manager)

    with pytest.raises(HomeAssistantError):
        await remote.async_send_command(
            ["home"],
            **{ATTR_NUM_REPEATS: 1, ATTR_DELAY_SECS: 0, ATTR_HOLD_SECS: 0.0},
        )

    # A remote that was deliberately disconnected keeps the previous behaviour
    manager.is_connecting = False
    await remote.async_send_command(
        ["home"],
        **{ATTR_NUM_REPEATS: 1, ATTR_DELAY_SECS: 0, ATTR_HOLD_SECS: 0.0},
    )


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
