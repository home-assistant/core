"""Test the Apple TV integration setup and connection handling."""

from collections.abc import Callable
from functools import partial
import logging
from unittest.mock import AsyncMock, patch

from pyatv import exceptions
import pytest

from homeassistant.core import HomeAssistant

from .common import airplay_service, create_conf, mrp_service

FOUND = [create_conf("127.0.0.1", "Living Room", mrp_service())]
WITHOUT_MRP = [create_conf("127.0.0.1", "Living Room", airplay_service())]

UNAVAILABLE = 'Apple TV "Living Room" is unavailable: {reason}'
RE_ESTABLISHED = 'Connection was re-established to device "Living Room"'


async def _reconnect(
    hass: HomeAssistant,
    disconnect: Callable[[], None],
    scan: AsyncMock,
    connect: AsyncMock,
) -> None:
    """Drop the connection and run the connect loop until it reconnects."""
    with (
        patch("homeassistant.components.apple_tv.scan", scan),
        patch("homeassistant.components.apple_tv.connect", connect),
        patch("homeassistant.components.apple_tv.BACKOFF_TIME_LOWER_LIMIT", 0),
        patch("homeassistant.components.apple_tv.randrange", return_value=0),
    ):
        disconnect()
        await hass.async_block_till_done(wait_background_tasks=True)


def _log_records(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """Return level and message of the integration's info and up records."""
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == "homeassistant.components.apple_tv"
        and record.levelno >= logging.INFO
    ]


@pytest.mark.parametrize(
    ("scan_results", "connect_errors", "reason"),
    [
        pytest.param(
            [FOUND] * 3,
            [exceptions.ProtocolError("Failed to set up remote control channel")] * 2,
            "Failed to set up remote control channel",
            id="protocol_error",
        ),
        pytest.param(
            [FOUND] * 3,
            [ConnectionRefusedError(111, "Connect call failed")] * 2,
            "[Errno 111] Connect call failed",
            id="connection_refused",
        ),
        pytest.param(
            [FOUND] * 3,
            [TimeoutError()] * 2,
            "TimeoutError",
            id="timeout",
        ),
        pytest.param(
            [[], [], FOUND],
            [],
            "not found at 127.0.0.1",
            id="not_found",
        ),
        pytest.param(
            [WITHOUT_MRP, WITHOUT_MRP, FOUND],
            [],
            "MRP not found yet",
            id="protocol_missing",
        ),
    ],
)
@pytest.mark.parametrize(
    ("callback_name", "callback_args", "disconnect_reason"),
    [
        pytest.param("connection_closed", (), None, id="closed"),
        pytest.param(
            "connection_lost", (ConnectionResetError("lost"),), "lost", id="lost"
        ),
        pytest.param(
            "connection_lost",
            (ConnectionResetError(),),
            "ConnectionResetError",
            id="lost_without_message",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_reconnect_logs_once_when_unavailable(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_atv: AsyncMock,
    scan_results: list[list[object]],
    connect_errors: list[Exception],
    reason: str,
    callback_name: str,
    callback_args: tuple[Exception, ...],
    disconnect_reason: str | None,
) -> None:
    """Test an outage is logged once at info level, and once when it is over."""
    caplog.clear()
    scan = AsyncMock(side_effect=scan_results)
    connect = AsyncMock(side_effect=[*connect_errors, mock_atv])

    disconnect = partial(getattr(mock_atv.listener, callback_name), *callback_args)
    await _reconnect(hass, disconnect, scan, connect)

    assert scan.call_count == 3
    assert _log_records(caplog) == [
        (logging.INFO, UNAVAILABLE.format(reason=disconnect_reason or reason)),
        (logging.INFO, RE_ESTABLISHED),
    ]
    assert [
        (record.levelno, record.exc_info[1])
        for record in caplog.records
        if record.exc_info
    ] == [(logging.DEBUG, error) for error in connect_errors]


@pytest.mark.usefixtures("init_integration")
async def test_every_outage_is_logged(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_atv: AsyncMock,
) -> None:
    """Test a new outage is logged again after the connection was re-established."""
    caplog.clear()
    scan = AsyncMock(return_value=FOUND)
    connect = AsyncMock(
        side_effect=[TimeoutError(), mock_atv, ConnectionRefusedError(), mock_atv]
    )

    await _reconnect(hass, mock_atv.listener.connection_closed, scan, connect)
    await _reconnect(hass, mock_atv.listener.connection_closed, scan, connect)

    assert _log_records(caplog) == [
        (logging.INFO, UNAVAILABLE.format(reason="TimeoutError")),
        (logging.INFO, RE_ESTABLISHED),
        (logging.INFO, UNAVAILABLE.format(reason="ConnectionRefusedError")),
        (logging.INFO, RE_ESTABLISHED),
    ]


@pytest.mark.usefixtures("init_integration")
async def test_reconnect_logs_unexpected_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_atv: AsyncMock,
) -> None:
    """Test an unexpected error while reconnecting is logged with a traceback."""
    caplog.clear()
    scan = AsyncMock(return_value=FOUND)
    connect = AsyncMock(side_effect=[RuntimeError("boom"), mock_atv])

    await _reconnect(hass, mock_atv.listener.connection_closed, scan, connect)

    assert connect.call_count == 2
    assert _log_records(caplog) == [(logging.ERROR, "Failed to connect")]
    assert next(
        record for record in caplog.records if record.levelno == logging.ERROR
    ).exc_info
