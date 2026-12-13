"""Test Websocket API http module."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
import logging
from typing import Any, cast
from unittest.mock import patch

from aiohttp import (
    ClientConnectionResetError,
    ServerDisconnectedError,
    WSCloseCode,
    WSMsgType,
    web,
)
from aiohttp.http import WebSocketWriter
from aiohttp.http_writer import StreamWriter
import pytest
from pytest_homeassistant.common import (
    async_call_logger_set_level,
    async_fire_time_changed,
)
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from homeassistant.components.websocket_api import (
    DOMAIN,
    async_register_command,
    const,
    http,
    websocket_command,
)
from homeassistant.components.websocket_api.auth import (
    AUTH_OK_MESSAGE,
    AUTH_REQUIRED_MESSAGE,
)
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.redact import REDACTED
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow


@pytest.fixture
def mock_low_queue():
    """Mock a low queue."""
    with patch("homeassistant.components.websocket_api.http.MAX_PENDING_MSG", 1):
        yield


@pytest.fixture
def mock_low_peak():
    """Mock a low queue."""
    with patch("homeassistant.components.websocket_api.http.PENDING_MSG_PEAK", 5):
        yield


@pytest.fixture
def server_closes() -> Generator[asyncio.Queue[web.WebSocketResponse]]:
    """Queue each server-side websocket when its close starts."""
    closes: asyncio.Queue[web.WebSocketResponse] = asyncio.Queue()
    close = web.WebSocketResponse.close

    async def queue_and_close(self: web.WebSocketResponse, **kwargs: Any) -> bool:
        closes.put_nowait(self)
        return await close(self, **kwargs)

    with patch.object(web.WebSocketResponse, "close", queue_and_close):
        yield closes


@pytest.fixture
def disconnected(hass: HomeAssistant) -> asyncio.Event:
    """Set when the server has finished closing a websocket."""
    event = asyncio.Event()

    @callback
    def set_event() -> None:
        event.set()

    async_dispatcher_connect(hass, const.SIGNAL_WEBSOCKET_DISCONNECTED, set_event)
    return event


async def test_pending_msg_overflow(
    hass: HomeAssistant, mock_low_queue, websocket_client: MockHAClientWebSocket
) -> None:
    """Test pending messages overflows."""
    for idx in range(10):
        await websocket_client.send_json({"id": idx + 1, "type": "ping"})
    msg = await websocket_client.receive()
    assert msg.type is WSMsgType.CLOSE


async def test_cleanup_on_cancellation(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test cleanup on cancellation."""

    subscriptions = None

    # Register a handler that registers a subscription
    @callback
    @websocket_command(
        {
            "type": "fake_subscription",
        }
    )
    def fake_subscription(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        nonlocal subscriptions
        msg_id: int = msg["id"]
        connection.subscriptions[msg_id] = callback(lambda: None)
        connection.send_result(msg_id)
        subscriptions = connection.subscriptions

    async_register_command(hass, fake_subscription)

    # Register a handler that raises on cancel
    @callback
    @websocket_command(
        {
            "type": "subscription_that_raises_on_cancel",
        }
    )
    def subscription_that_raises_on_cancel(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        nonlocal subscriptions
        msg_id: int = msg["id"]

        @callback
        def _raise():
            raise ValueError

        connection.subscriptions[msg_id] = _raise
        connection.send_result(msg_id)
        subscriptions = connection.subscriptions

    async_register_command(hass, subscription_that_raises_on_cancel)

    # Register a handler that cancels in handler
    @callback
    @websocket_command(
        {
            "type": "cancel_in_handler",
        }
    )
    def cancel_in_handler(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        raise asyncio.CancelledError

    async_register_command(hass, cancel_in_handler)

    await websocket_client.send_json({"id": 1, "type": "ping"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == "pong"
    assert not subscriptions
    await websocket_client.send_json({"id": 2, "type": "fake_subscription"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == 2
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert len(subscriptions) == 2
    await websocket_client.send_json(
        {"id": 3, "type": "subscription_that_raises_on_cancel"}
    )
    msg = await websocket_client.receive_json()
    assert msg["id"] == 3
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert len(subscriptions) == 3
    await websocket_client.send_json({"id": 4, "type": "cancel_in_handler"})
    await hass.async_block_till_done()
    msg = await websocket_client.receive()
    assert msg.type == WSMsgType.close
    assert len(subscriptions) == 0


async def test_delayed_response_handler(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a handler that responds after a connection has already been closed."""

    subscriptions = None

    # Register a handler that responds after it returns
    @callback
    @websocket_command(
        {
            "type": "late_responder",
        }
    )
    def async_late_responder(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        msg_id: int = msg["id"]
        nonlocal subscriptions
        subscriptions = connection.subscriptions
        connection.subscriptions[msg_id] = lambda: None
        connection.send_result(msg_id)

        async def _async_late_send_message():
            await asyncio.sleep(0.05)
            connection.send_event(msg_id, {"event": "any"})

        hass.async_create_task(_async_late_send_message())

    async_register_command(hass, async_late_responder)

    await websocket_client.send_json({"id": 1, "type": "ping"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == "pong"
    assert not subscriptions
    await websocket_client.send_json({"id": 2, "type": "late_responder"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == 2
    assert msg["type"] == "result"
    assert len(subscriptions) == 2
    assert await websocket_client.close()
    await hass.async_block_till_done()
    assert len(subscriptions) == 0

    assert "Tried to send message" in caplog.text
    assert "on closed connection" in caplog.text


async def test_ensure_disconnect_invalid_json(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test we get disconnected when sending invalid JSON."""

    await websocket_client.send_json({"id": 1, "type": "ping"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == "pong"
    await websocket_client.send_str("[--INVALID-JSON--]")
    msg = await websocket_client.receive()
    assert msg.type == WSMsgType.CLOSE


async def test_ensure_disconnect_invalid_binary(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test we get disconnected when sending invalid bytes."""

    await websocket_client.send_json({"id": 1, "type": "ping"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == "pong"
    await websocket_client.send_bytes(b"")
    msg = await websocket_client.receive()
    assert msg.type == WSMsgType.CLOSE


async def test_pending_msg_peak(
    hass: HomeAssistant,
    mock_low_peak,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test pending msg overflow command."""
    orig_handler = http.WebSocketHandler
    setup_instance: http.WebSocketHandler | None = None

    def instantiate_handler(*args):
        nonlocal setup_instance
        setup_instance = orig_handler(*args)
        return setup_instance

    with patch(
        "homeassistant.components.websocket_api.http.WebSocketHandler",
        instantiate_handler,
    ):
        websocket_client = await hass_ws_client()

    instance: http.WebSocketHandler = cast(http.WebSocketHandler, setup_instance)

    # Fill the queue past the allowed peak
    for _ in range(20):
        instance._send_message({"overload": "message"})

    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=const.PENDING_MSG_PEAK_TIME + 1)
    )

    msg = await websocket_client.receive()
    assert msg.type is WSMsgType.CLOSE
    assert "Client unable to keep up with pending messages" in caplog.text
    assert "Stayed over 5 for 10 seconds" in caplog.text
    assert "overload" in caplog.text


async def test_pending_msg_peak_recovery(
    hass: HomeAssistant,
    mock_low_peak,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test pending msg nears the peak but recovers."""
    orig_handler = http.WebSocketHandler
    setup_instance: http.WebSocketHandler | None = None

    def instantiate_handler(*args):
        nonlocal setup_instance
        setup_instance = orig_handler(*args)
        return setup_instance

    with patch(
        "homeassistant.components.websocket_api.http.WebSocketHandler",
        instantiate_handler,
    ):
        websocket_client = await hass_ws_client()

    instance: http.WebSocketHandler = cast(http.WebSocketHandler, setup_instance)

    # Make sure the call later is started
    for _ in range(10):
        instance._send_message({})

    for _ in range(10):
        msg = await websocket_client.receive()
        assert msg.type == WSMsgType.TEXT

    instance._send_message({})
    msg = await websocket_client.receive()
    assert msg.type == WSMsgType.TEXT

    # Cleanly shutdown
    instance._send_message({})
    instance._handle_task.cancel()

    msg = await websocket_client.receive()
    assert msg.type is WSMsgType.CLOSE
    assert "Client unable to keep up with pending messages" not in caplog.text


async def test_pending_msg_peak_but_does_not_overflow(
    hass: HomeAssistant,
    mock_low_peak,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test pending msg hits the low peak but recovers and does not overflow."""
    orig_handler = http.WebSocketHandler
    setup_instance: http.WebSocketHandler | None = None

    def instantiate_handler(*args):
        nonlocal setup_instance
        setup_instance = orig_handler(*args)
        return setup_instance

    with patch(
        "homeassistant.components.websocket_api.http.WebSocketHandler",
        instantiate_handler,
    ):
        websocket_client = await hass_ws_client()

    instance: http.WebSocketHandler = cast(http.WebSocketHandler, setup_instance)

    # Kill writer task and fill queue past peak
    for _ in range(5):
        instance._message_queue.append(None)

    # Trigger the peak check
    instance._send_message({})

    # Clear the queue
    instance._message_queue.clear()

    # Trigger the peak clear
    instance._send_message({})

    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=const.PENDING_MSG_PEAK_TIME + 1)
    )

    msg = await websocket_client.receive()
    assert msg.type == WSMsgType.TEXT

    assert "Client unable to keep up with pending messages" not in caplog.text


async def test_non_json_message(
    hass: HomeAssistant, websocket_client, caplog: pytest.LogCaptureFixture
) -> None:
    """Test trying to serialize non JSON objects."""
    bad_data = object()
    hass.states.async_set("test_domain.entity", "testing", {"bad": bad_data})
    await websocket_client.send_json({"id": 5, "type": "get_states"})

    msg = await websocket_client.receive_json()
    assert msg["id"] == 5
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == []
    assert "Unable to serialize to JSON. Bad data found" in caplog.text
    assert "State: test_domain.entity" in caplog.text
    assert "bad=<object" in caplog.text


async def test_prepare_fail_timeout(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test failing to prepare due to timeout."""
    with (
        patch(
            "homeassistant.components.websocket_api.http.web.WebSocketResponse.prepare",
            side_effect=(TimeoutError, web.WebSocketResponse.prepare),
        ),
        pytest.raises(ServerDisconnectedError),
    ):
        await hass_ws_client(hass)

    assert "Timeout preparing request" in caplog.text


async def test_prepare_fail_connection_reset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test failing to prepare due to connection reset."""
    with (
        patch(
            "homeassistant.components.websocket_api.http.web.WebSocketResponse.prepare",
            side_effect=(ConnectionResetError, web.WebSocketResponse.prepare),
        ),
        pytest.raises(ServerDisconnectedError),
    ):
        await hass_ws_client(hass)

    assert "Connection reset by peer while preparing WebSocket" in caplog.text


async def test_auth_timeout_logs_at_debug(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test auth timeout is logged at debug level not warning."""
    # Setup websocket API
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    disconnected = asyncio.Event()

    @callback
    def track_disconnected() -> None:
        disconnected.set()

    async_dispatcher_connect(
        hass, const.SIGNAL_WEBSOCKET_DISCONNECTED, track_disconnected
    )

    # Patch the auth timeout to be very short (0.001 seconds)
    with (
        caplog.at_level(logging.DEBUG, "homeassistant.components.websocket_api"),
        patch(
            "homeassistant.components.websocket_api.http.AUTH_MESSAGE_TIMEOUT", 0.001
        ),
    ):
        # Try to connect - will timeout quickly since we don't send auth
        ws = await client.ws_connect("/api/websocket")
        assert (await ws.receive_json())["type"] == "auth_required"
        # Receiving the close frame lets the client answer it, so the server
        # finishes closing without waiting for its close timeout
        assert (await ws.receive()).type is WSMsgType.CLOSE
        await disconnected.wait()

        # Check that "Did not receive auth message" is logged at debug, not warning
        debug_messages = [
            r.message for r in caplog.records if r.levelno == logging.DEBUG
        ]
        assert any(
            "Disconnected during auth phase: Did not receive auth message" in msg
            for msg in debug_messages
        )

        # Check it's NOT logged at warning level
        warning_messages = [
            r.message for r in caplog.records if r.levelno >= logging.WARNING
        ]
        for msg in warning_messages:
            assert "Did not receive auth message" not in msg


@pytest.mark.parametrize(
    "failing_message",
    [
        pytest.param(AUTH_REQUIRED_MESSAGE, id="auth_required"),
        pytest.param(AUTH_OK_MESSAGE, id="auth_ok"),
    ],
)
async def test_connection_reset_during_auth_logs_at_debug(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_access_token: str,
    caplog: pytest.LogCaptureFixture,
    failing_message: bytes,
) -> None:
    """Test a connection reset while sending an auth message is logged at debug."""
    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_client()

    disconnected = asyncio.Event()

    @callback
    def track_disconnected() -> None:
        disconnected.set()

    async_dispatcher_connect(
        hass, const.SIGNAL_WEBSOCKET_DISCONNECTED, track_disconnected
    )

    send_frame = WebSocketWriter.send_frame

    async def send_frame_or_reset(
        self: WebSocketWriter, message: bytes, *args: Any, **kwargs: Any
    ) -> None:
        # Only the server writes the auth messages
        if message == failing_message:
            raise ClientConnectionResetError("Cannot write to closing transport")
        await send_frame(self, message, *args, **kwargs)

    with (
        caplog.at_level(logging.DEBUG, "homeassistant.components.websocket_api"),
        patch.object(WebSocketWriter, "send_frame", send_frame_or_reset),
    ):
        ws = await client.ws_connect("/api/websocket")
        # Sent before reading, the server never gets to it when auth_required fails
        await ws.send_json({"type": "auth", "access_token": hass_access_token})
        # Reading until the close frame lets the client answer it
        async for _ in ws:
            pass
        await disconnected.wait()

    assert any(
        record.levelno == logging.DEBUG
        and "Disconnected during auth phase: Connection reset by peer"
        in record.getMessage()
        for record in caplog.records
    )
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


async def test_enable_coalesce(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test enabling coalesce."""
    websocket_client = await hass_ws_client(hass)

    await websocket_client.send_json(
        {
            "id": 1,
            "type": "supported_features",
            "features": {const.FEATURE_COALESCE_MESSAGES: 1},
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["id"] == 1
    assert msg["success"] is True
    send_tasks: list[asyncio.Future] = []
    ids: set[int] = set()
    start_id = 2

    for idx in range(10):
        id_ = idx + start_id
        ids.add(id_)
        send_tasks.append(websocket_client.send_json({"id": id_, "type": "ping"}))

    await asyncio.gather(*send_tasks)
    returned_ids: set[int] = set()
    for _ in range(10):
        msg = await websocket_client.receive_json()
        assert msg["type"] == "pong"
        returned_ids.add(msg["id"])

    assert ids == returned_ids

    # Now close
    send_tasks_with_close: list[asyncio.Future] = []
    start_id = 12
    for idx in range(10):
        id_ = idx + start_id
        send_tasks_with_close.append(
            websocket_client.send_json({"id": id_, "type": "ping"})
        )

    send_tasks_with_close.append(websocket_client.close())
    send_tasks_with_close.append(websocket_client.send_json({"id": 50, "type": "ping"}))

    with pytest.raises(ConnectionResetError):
        await asyncio.gather(*send_tasks_with_close)


async def test_binary_message(
    hass: HomeAssistant, websocket_client, caplog: pytest.LogCaptureFixture
) -> None:
    """Test binary messages."""
    binary_payloads = {
        104: ([], asyncio.Future()),
        105: ([], asyncio.Future()),
    }

    # Register a handler
    @callback
    @websocket_command(
        {
            "type": "get_binary_message_handler",
        }
    )
    def get_binary_message_handler(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ):
        unsub = None

        @callback
        def binary_message_handler(
            hass: HomeAssistant, connection: ActiveConnection, payload: bytes
        ):
            nonlocal unsub
            if msg["id"] == 103:
                raise ValueError("Boom")

            if payload:
                binary_payloads[msg["id"]][0].append(payload)
            else:
                binary_payloads[msg["id"]][1].set_result(
                    b"".join(binary_payloads[msg["id"]][0])
                )
                unsub()

        prefix, unsub = connection.async_register_binary_handler(binary_message_handler)

        connection.send_result(msg["id"], {"prefix": prefix})

    async_register_command(hass, get_binary_message_handler)

    # Register multiple binary handlers
    for i in range(101, 106):
        await websocket_client.send_json(
            {"id": i, "type": "get_binary_message_handler"}
        )
        result = await websocket_client.receive_json()
        assert result["id"] == i
        assert result["type"] == const.TYPE_RESULT
        assert result["success"]
        assert result["result"]["prefix"] == i - 100

    # Send message to binary
    await websocket_client.send_bytes((0).to_bytes(1, "big") + b"test0")
    await websocket_client.send_bytes((3).to_bytes(1, "big") + b"test3")
    await websocket_client.send_bytes((3).to_bytes(1, "big") + b"test3")
    await websocket_client.send_bytes((10).to_bytes(1, "big") + b"test10")
    await websocket_client.send_bytes((4).to_bytes(1, "big") + b"test4")
    await websocket_client.send_bytes((4).to_bytes(1, "big") + b"")
    await websocket_client.send_bytes((5).to_bytes(1, "big") + b"test5")
    await websocket_client.send_bytes((5).to_bytes(1, "big") + b"test5-2")
    await websocket_client.send_bytes((5).to_bytes(1, "big") + b"")

    # Verify received
    assert await binary_payloads[104][1] == b"test4"
    assert await binary_payloads[105][1] == b"test5test5-2"
    assert "Error handling binary message" in caplog.text
    assert "Received binary message for non-existing handler 0" in caplog.text
    assert "Received binary message for non-existing handler 3" in caplog.text
    assert "Received binary message for non-existing handler 10" in caplog.text


async def test_enable_disable_debug_logging(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test enabling and disabling debug logging."""
    assert await async_setup_component(hass, "logger", {"logger": {}})
    async with async_call_logger_set_level(
        "homeassistant.components.websocket_api", "DEBUG", hass=hass, caplog=caplog
    ):
        await websocket_client.send_json({"id": 1, "type": "ping"})
        msg = await websocket_client.receive_json()
        assert msg["id"] == 1
        assert msg["type"] == "pong"
        assert 'Sending b\'{"id":1,"type":"pong"}\'' in caplog.text
    async with async_call_logger_set_level(
        "homeassistant.components.websocket_api", "WARNING", hass=hass, caplog=caplog
    ):
        await websocket_client.send_json({"id": 2, "type": "ping"})
        msg = await websocket_client.receive_json()
        assert msg["id"] == 2
        assert msg["type"] == "pong"
        assert 'Sending b\'{"id":2,"type":"pong"}\'' not in caplog.text


async def test_received_secrets_are_redacted_in_debug_log(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_access_token: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test secrets in received messages don't reach the debug log."""
    with caplog.at_level(logging.DEBUG, "homeassistant.components.websocket_api"):
        client = await hass_ws_client(hass, hass_access_token)
        await client.send_json(
            {"id": 1, "type": "ping", "data": {"password": "nested-secret"}}
        )
        await client.receive_json()
        await client.send_json([{"id": 2, "type": "ping", "new_password": "batched"}])
        await client.receive_json()

    received = "\n".join(
        record.getMessage()
        for record in caplog.records
        if "Received" in record.getMessage()
    )
    assert hass_access_token not in received
    assert "nested-secret" not in received
    assert "batched" not in received
    assert received.count(REDACTED) == 3


@pytest.mark.parametrize(
    ("state", "close_code"),
    [
        pytest.param(CoreState.not_running, WSCloseCode.OK, id="not_running"),
        pytest.param(CoreState.running, WSCloseCode.OK, id="running"),
        pytest.param(CoreState.stopping, WSCloseCode.ABNORMAL_CLOSURE, id="stopping"),
        pytest.param(
            CoreState.final_write, WSCloseCode.ABNORMAL_CLOSURE, id="final_write"
        ),
    ],
)
async def test_close_waits_for_late_answer_unless_stopping(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    server_closes: asyncio.Queue[web.WebSocketResponse],
    disconnected: asyncio.Event,
    state: CoreState,
    close_code: WSCloseCode,
) -> None:
    """Test the server stops waiting for the close answer only while stopping."""
    hass.set_state(state)
    await websocket_client.send_str("[--INVALID-JSON--]")
    server_wsock = await server_closes.get()

    # The client answers the close frame only after the stop timeout passed
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=2))
    assert (await websocket_client.receive()).type is WSMsgType.CLOSE
    await disconnected.wait()

    assert server_wsock.close_code == close_code


@pytest.mark.parametrize(
    ("stop_timeout", "answer_after", "close_code"),
    [
        # A timeout real time cannot reach, so the answer always comes first
        pytest.param(10, timedelta(0), WSCloseCode.OK, id="answers_at_once"),
        pytest.param(
            1, timedelta(seconds=2), WSCloseCode.ABNORMAL_CLOSURE, id="answers_late"
        ),
    ],
)
async def test_stop_does_not_wait_for_close_answer(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    server_closes: asyncio.Queue[web.WebSocketResponse],
    disconnected: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    stop_timeout: float,
    answer_after: timedelta,
    close_code: WSCloseCode,
) -> None:
    """Test the stop closes websockets without waiting long for the answer."""
    hass.set_state(CoreState.stopping)
    with patch(
        "homeassistant.components.websocket_api.http.CLOSE_TIMEOUT_AT_STOP",
        stop_timeout,
    ):
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        server_wsock = await server_closes.get()

        async_fire_time_changed(hass, utcnow() + answer_after)
        assert (await websocket_client.receive()).type is WSMsgType.CLOSE
        await disconnected.wait()

    assert websocket_client.close_code == WSCloseCode.OK
    assert server_wsock.close_code == close_code
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


@pytest.mark.usefixtures("websocket_client")
async def test_stop_does_not_wait_for_stalled_drain(
    hass: HomeAssistant,
    server_closes: asyncio.Queue[web.WebSocketResponse],
    disconnected: asyncio.Event,
) -> None:
    """Test the stop does not wait for a close whose drain never ends."""
    stall: asyncio.Future[None] = hass.loop.create_future()

    async def stalled_drain(self: StreamWriter) -> None:
        await asyncio.shield(stall)

    hass.set_state(CoreState.stopping)
    try:
        with patch.object(StreamWriter, "drain", stalled_drain):
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
            server_wsock = await server_closes.get()
            async_fire_time_changed(hass, utcnow() + timedelta(seconds=2))
            async with asyncio.timeout(3):
                await disconnected.wait()
    finally:
        stall.cancel()

    assert server_wsock.close_code == WSCloseCode.ABNORMAL_CLOSURE
