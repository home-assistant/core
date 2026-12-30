"""Test the Kodi integration init."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
from pykodi import CannotConnectError, InvalidAuthError, ProtocolError, TransportError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.kodi.const import DOMAIN
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.setup import async_setup_component

from . import init_integration, setup_integration
from .util import MockConnection, http_error

WATCHDOG_INTERVAL = timedelta(seconds=10)
POLL_INTERVAL = timedelta(seconds=10)
CREDENTIAL_CHECK_INTERVAL = timedelta(minutes=1)

websocket = pytest.mark.parametrize(
    "can_subscribe", [pytest.param(True, id="websocket")]
)


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test successful unload of entry."""
    with patch(
        "homeassistant.components.kodi.media_player.async_setup_entry",
        return_value=None,
    ):
        entry = await init_integration(hass)

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
@pytest.mark.usefixtures("mock_kodi")
async def test_setup_rejected_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_http_kodi: MagicMock,
) -> None:
    """Test setup fails and starts reauth when the web server rejects the login."""
    mock_http_kodi.ping.side_effect = InvalidAuthError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "Login to 1.1.1.1 failed"
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
    mock_connection.close.assert_awaited_once()


@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
@pytest.mark.usefixtures("mock_kodi")
async def test_setup_checks_credentials_over_http(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_http_connection: MagicMock,
    mock_http_kodi: MagicMock,
) -> None:
    """Test setup pings the web server of Kodi with the credentials of the entry."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_SSL: True}
    )
    with patch(
        "homeassistant.components.kodi.get_kodi_connection",
        side_effect=[mock_connection, mock_http_connection],
    ) as get_kodi_connection:
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert get_kodi_connection.call_args_list[1] == call(
        "1.1.1.1",
        8080,
        None,
        "user",
        "pass",
        True,
        session=async_get_clientsession(hass),
    )
    mock_http_kodi.ping.assert_awaited_once()


@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
@pytest.mark.parametrize(
    ("side_effect", "return_value"),
    [
        pytest.param(CannotConnectError("Timeout"), None, id="cannot_connect"),
        pytest.param(
            ProtocolError(-32601, "Method not found"), None, id="protocol_error"
        ),
        pytest.param(None, False, id="no_pong"),
    ],
)
@pytest.mark.usefixtures("mock_kodi", "mock_connection")
async def test_setup_without_credential_check(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
    side_effect: Exception | None,
    return_value: bool | None,
) -> None:
    """Test setup goes on when the ping fails for another reason than the login."""
    mock_http_kodi.ping.side_effect = side_effect
    mock_http_kodi.ping.return_value = return_value

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_setup_skips_credentials_of_unreachable_kodi(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_http_kodi: MagicMock,
) -> None:
    """Test setup does not ping the web server of a Kodi it cannot connect to."""
    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_http_kodi.ping.assert_not_awaited()


@pytest.mark.parametrize(
    "can_subscribe",
    [pytest.param(True, id="websocket"), pytest.param(False, id="http")],
)
@pytest.mark.usefixtures("mock_kodi", "mock_connection")
async def test_setup_rejected_credentials_while_stopping(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
) -> None:
    """Test setup starts no reauth when Home Assistant stops during its ping."""

    async def ping() -> bool:
        hass.set_state(CoreState.stopping)
        raise InvalidAuthError

    mock_http_kodi.ping.side_effect = ping

    await setup_integration(hass, mock_config_entry)

    mock_http_kodi.ping.assert_awaited_once()
    assert not hass.config_entries.flow.async_progress()


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_reauth_after_rejected_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_http_kodi: MagicMock,
) -> None:
    """Test the entry loads again once reauth gets credentials that work."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connect.side_effect = connect
    mock_http_kodi.ping.side_effect = InvalidAuthError
    await setup_integration(hass, mock_config_entry)
    flow = hass.config_entries.flow.async_progress()[0]

    mock_http_kodi.ping.side_effect = None
    with (
        patch("homeassistant.components.kodi.config_flow.Kodi.ping", return_value=True),
        patch(
            "homeassistant.components.kodi.config_flow.get_kodi_connection",
            return_value=MockConnection(),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_USERNAME: "user", CONF_PASSWORD: "new"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "new"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_http_kodi.ping.await_count == 2


@websocket
async def test_failed_setup_closes_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
) -> None:
    """Test a failed setup closes the connection and drops its subscriptions."""
    mock_kodi.get_application_properties.side_effect = lambda properties: {}

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_connection.close.assert_awaited_once()

    await mock_connection.server.System.OnQuit("xbmc", None)

    mock_connection.close.assert_awaited_once()


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_cancelled_setup_closes_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
) -> None:
    """Test a setup that is cancelled while it connects closes the connection."""
    connecting = asyncio.Event()

    async def connect() -> None:
        connecting.set()
        await asyncio.Event().wait()

    mock_connection.connect.side_effect = connect
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    async with asyncio.timeout(5):
        await connecting.wait()
        setup.cancel()
        await asyncio.wait([setup])
        await hass.async_block_till_done()

    mock_connection.close.assert_awaited_once()


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_home_assistant_stop_closes_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test stopping Home Assistant closes the connection for good."""
    await setup_integration(hass, mock_config_entry)

    await hass.async_stop()

    mock_connection.close.assert_awaited_once()

    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_connection.connect.assert_awaited_once()


@websocket
async def test_home_assistant_stop_during_setup_closes_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test stopping Home Assistant while the setup reads the version."""
    reading = asyncio.Event()
    closed = asyncio.Event()

    async def get_application_properties(properties: list[str]) -> dict:
        reading.set()
        await closed.wait()
        raise TransportError("Connection closed")

    async def close() -> None:
        mock_connection.connected = False
        closed.set()

    mock_kodi.get_application_properties.side_effect = get_application_properties
    mock_connection.close.side_effect = close
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    async with asyncio.timeout(5):
        await reading.wait()
        hass.set_state(CoreState.stopping)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        assert await setup

    mock_connection.close.assert_awaited_once()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert "Unable to remove unknown job listener" not in caplog.text
    mock_connection.connect.assert_awaited_once()


@websocket
async def test_unload_before_home_assistant_started(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entry unloaded during startup does not connect once started."""
    hass.set_state(CoreState.not_running)
    await setup_integration(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_connection.connect.assert_awaited_once()
    mock_kodi.ping.assert_not_awaited()


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_pending_reconnect_does_not_block(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a pending reconnect does not hold up waiting for Home Assistant."""
    await setup_integration(hass, mock_config_entry)
    connecting = asyncio.Event()

    async def connect() -> None:
        connecting.set()
        await asyncio.Event().wait()

    mock_connection.connected = False
    mock_connection.connect.side_effect = connect
    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    async with asyncio.timeout(1):
        await connecting.wait()
        await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_unload_while_reconnecting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading ends a pending reconnect before it closes the connection."""
    await setup_integration(hass, mock_config_entry)
    connecting = asyncio.Event()
    calls: list[str] = []

    async def connect() -> None:
        connecting.set()
        try:
            await asyncio.Event().wait()
        finally:
            calls.append("connect ended")

    async def close() -> None:
        calls.append("close")

    mock_connection.connected = False
    mock_connection.connect.side_effect = connect
    mock_connection.close.side_effect = close
    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.sleep(0)
    assert connecting.is_set()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert calls == ["connect ended", "close"]


async def test_http_connection_has_no_watchdog(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entry without websocket only polls Kodi."""
    await setup_integration(hass, mock_config_entry)
    # The poll reads the version, there is no watchdog to do it
    mock_kodi.get_application_properties.assert_awaited_once_with(["version"])

    freezer.tick(WATCHDOG_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_connection.subscribe.assert_not_called()
    mock_kodi.ping.assert_not_awaited()


async def advance_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, interval: timedelta
) -> None:
    """Let the given time pass in steps of 10 s, waiting for the background tasks after each step."""
    step = timedelta(seconds=10)
    while interval > timedelta(0):
        freezer.tick(min(step, interval))
        interval -= step
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


def reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> list[ConfigFlowResult]:
    """Return the reauthentication flows of the entry."""
    return list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    ("side_effect", "return_value", "reauth"),
    [
        pytest.param(InvalidAuthError, None, True, id="rejected"),
        pytest.param(CannotConnectError("Timeout"), None, False, id="cannot_connect"),
        pytest.param(
            ProtocolError(-32601, "Method not found"),
            None,
            False,
            id="protocol_error",
        ),
        pytest.param(None, True, False, id="accepted"),
    ],
)
@websocket
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_watchdog_check_starts_reauth_only_for_rejected_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    side_effect: type[Exception] | Exception | None,
    return_value: bool | None,
    reauth: bool,
) -> None:
    """Test the check of the watchdog starts reauthentication only for rejected credentials."""
    await setup_integration(hass, mock_config_entry)
    mock_http_kodi.ping.side_effect = side_effect
    mock_http_kodi.ping.return_value = return_value

    await advance_time(hass, freezer, CREDENTIAL_CHECK_INTERVAL)

    assert mock_http_kodi.ping.await_count == 2
    assert bool(reauth_flows(hass, mock_config_entry)) is reauth
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("poll_error", "reauth"),
    [
        pytest.param(http_error(401, "Unauthorized"), True, id="unauthorized"),
        pytest.param(
            http_error(500, "Internal Server Error"), False, id="server_error"
        ),
        pytest.param(TransportError("Timeout"), False, id="transport_error"),
        pytest.param(ProtocolError(-32603, "Internal error"), False, id="kodi_error"),
    ],
)
@pytest.mark.usefixtures("mock_connection")
async def test_failed_poll_starts_reauth_only_when_kodi_rejects_the_login(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    poll_error: Exception,
    reauth: bool,
) -> None:
    """Test a failed poll starts reauthentication only for a 401, without a ping."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_players.side_effect = poll_error

    await advance_time(hass, freezer, CREDENTIAL_CHECK_INTERVAL)

    assert mock_http_kodi.ping.await_count == 1
    assert bool(reauth_flows(hass, mock_config_entry)) is reauth
    assert hass.states.get("media_player.name").state == STATE_OFF
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_connection")
async def test_successful_poll_does_not_check_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a successful poll does not ping Kodi."""
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, CREDENTIAL_CHECK_INTERVAL)

    mock_kodi.get_players.assert_awaited()
    assert mock_http_kodi.ping.await_count == 1


@websocket
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_credential_check_at_most_once_a_minute(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the watchdog checks the credentials once a minute after the setup."""
    await setup_integration(hass, mock_config_entry)
    mock_http_kodi.ping.side_effect = CannotConnectError("Timeout")

    await advance_time(hass, freezer, timedelta(seconds=50))
    assert mock_http_kodi.ping.await_count == 1
    await advance_time(hass, freezer, timedelta(seconds=10))
    assert mock_http_kodi.ping.await_count == 2
    await advance_time(hass, freezer, timedelta(seconds=50))
    assert mock_http_kodi.ping.await_count == 2
    await advance_time(hass, freezer, timedelta(seconds=10))
    assert mock_http_kodi.ping.await_count == 3


@websocket
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_credential_check_runs_once_at_a_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the watchdog does not start a check while one is pending."""
    await setup_integration(hass, mock_config_entry)
    pinging = asyncio.Event()
    release = asyncio.Event()

    async def ping() -> bool:
        pinging.set()
        await release.wait()
        return True

    mock_http_kodi.ping.side_effect = ping
    freezer.tick(CREDENTIAL_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert pinging.is_set()

    freezer.tick(CREDENTIAL_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_http_kodi.ping.await_count == 2


@pytest.mark.usefixtures("mock_connection")
async def test_reauth_starts_again_after_abort(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rejected polls start one reauth flow at a time, also after an abort."""
    await setup_integration(hass, mock_config_entry)
    mock_kodi.get_players.side_effect = http_error(401, "Unauthorized")
    await advance_time(hass, freezer, POLL_INTERVAL)
    flow = reauth_flows(hass, mock_config_entry)[0]

    await advance_time(hass, freezer, POLL_INTERVAL)
    assert reauth_flows(hass, mock_config_entry) == [flow]

    hass.config_entries.flow.async_abort(flow["flow_id"])
    await advance_time(hass, freezer, POLL_INTERVAL)

    assert len(reauth_flows(hass, mock_config_entry)) == 1
    assert mock_http_kodi.ping.await_count == 1


@pytest.mark.parametrize(
    "stop",
    [
        pytest.param(
            lambda hass, entry: hass.config_entries.async_unload(entry.entry_id),
            id="unload",
        ),
        pytest.param(
            lambda hass, entry: hass.config_entries.async_reload(entry.entry_id),
            id="reload",
        ),
        pytest.param(lambda hass, entry: hass.async_stop(), id="stop"),
    ],
)
@websocket
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_pending_check_does_not_start_reauth_after_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    stop: Callable[[HomeAssistant, MockConfigEntry], Awaitable[Any]],
) -> None:
    """Test a check of the old load that is still pending starts nothing."""
    await setup_integration(hass, mock_config_entry)
    pinging = asyncio.Event()
    release = asyncio.Event()

    async def rejecting_ping() -> bool:
        pinging.set()
        await release.wait()
        raise InvalidAuthError

    async def accepting_ping() -> bool:
        return True

    # The setup after a reload pings again
    pings = iter([rejecting_ping, accepting_ping])

    async def ping() -> bool:
        return await next(pings)()

    mock_http_kodi.ping.side_effect = ping
    freezer.tick(CREDENTIAL_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert pinging.is_set()

    await stop(hass, mock_config_entry)
    await hass.async_block_till_done()
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not reauth_flows(hass, mock_config_entry)


@websocket
@pytest.mark.usefixtures("mock_connection", "mock_kodi")
async def test_check_finishing_during_unload_does_not_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a check that fails the login while the entry unloads starts nothing."""
    await setup_integration(hass, mock_config_entry)
    pinging = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def ping() -> bool:
        pinging.set()
        try:
            await release.wait()
            raise InvalidAuthError
        finally:
            finished.set()

    mock_http_kodi.ping.side_effect = ping
    freezer.tick(CREDENTIAL_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert pinging.is_set()

    unload_platforms = hass.config_entries.async_unload_platforms

    async def unload_platforms_after_check(*args: Any) -> bool:
        release.set()
        await finished.wait()
        return await unload_platforms(*args)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        side_effect=unload_platforms_after_check,
    ):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not reauth_flows(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_connection")
async def test_rejected_poll_finishing_during_unload_does_not_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll that Kodi rejects with 401 while the entry unloads starts nothing."""
    await setup_integration(hass, mock_config_entry)
    polling = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def get_players() -> list[dict[str, Any]]:
        polling.set()
        try:
            await release.wait()
            raise http_error(401, "Unauthorized")
        finally:
            finished.set()

    mock_kodi.get_players.side_effect = get_players
    freezer.tick(POLL_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert polling.is_set()

    unload_platforms = hass.config_entries.async_unload_platforms

    async def unload_platforms_after_poll(*args: Any) -> bool:
        release.set()
        await finished.wait()
        return await unload_platforms(*args)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms",
        side_effect=unload_platforms_after_poll,
    ):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not reauth_flows(hass, mock_config_entry)


@websocket
@pytest.mark.parametrize(
    ("version_failures", "pings_after_two_runs"),
    [
        pytest.param([], 1, id="connect"),
        pytest.param(
            [TransportError("Connection lost"), TransportError("Connection lost")],
            0,
            id="version_failed",
        ),
    ],
)
async def test_reconnect_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_kodi: MagicMock,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
    version_failures: list[Exception],
    pings_after_two_runs: int,
) -> None:
    """Test the watchdog checks the credentials once it connected again."""

    async def connect() -> None:
        mock_connection.connected = True

    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError("Timeout")
    await setup_integration(hass, mock_config_entry)
    mock_connection.connect.side_effect = connect
    mock_kodi.get_application_properties.side_effect = [
        *version_failures,
        {"version": {"major": 21, "minor": 2, "tag": "stable"}},
    ]
    mock_http_kodi.ping.side_effect = InvalidAuthError

    await advance_time(hass, freezer, WATCHDOG_INTERVAL * 2)
    assert mock_http_kodi.ping.await_count == pings_after_two_runs
    await advance_time(hass, freezer, WATCHDOG_INTERVAL)

    assert mock_connection.connected
    assert len(reauth_flows(hass, mock_config_entry)) == 1


@websocket
@pytest.mark.usefixtures("mock_kodi")
async def test_failed_reconnect_does_not_check_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_connection: MagicMock,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the watchdog leaves the credentials alone while Kodi is away."""
    mock_connection.connected = False
    mock_connection.connect.side_effect = CannotConnectError("Timeout")
    await setup_integration(hass, mock_config_entry)

    await advance_time(hass, freezer, CREDENTIAL_CHECK_INTERVAL * 2)

    mock_http_kodi.ping.assert_not_awaited()


@websocket
@pytest.mark.usefixtures("mock_connection")
async def test_failed_websocket_update_does_not_check_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    mock_http_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test only the watchdog checks the credentials of a websocket entry."""
    # The watchdog does not run before Home Assistant has started, so only the update could check
    hass.set_state(CoreState.not_running)
    await async_setup_component(hass, "homeassistant", {})
    await setup_integration(hass, mock_config_entry)
    freezer.tick(CREDENTIAL_CHECK_INTERVAL)
    mock_kodi.get_players.side_effect = TransportError("Connection lost")

    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": "media_player.name"},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_kodi.get_players.assert_awaited()
    assert mock_http_kodi.ping.await_count == 1


@pytest.mark.usefixtures("mock_connection")
async def test_rejected_update_finishing_after_reload_does_not_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
) -> None:
    """Test a rejected update of the old load leaves the reloaded entry alone."""
    await async_setup_component(hass, "homeassistant", {})
    await setup_integration(hass, mock_config_entry)
    updating = asyncio.Event()
    release = asyncio.Event()

    async def get_players() -> list[dict[str, Any]]:
        updating.set()
        await release.wait()
        raise http_error(401, "Unauthorized")

    mock_kodi.get_players.side_effect = get_players
    # Unlike a poll, an update from an action is not cancelled by the unload
    update = hass.async_create_task(
        hass.services.async_call(
            "homeassistant",
            "update_entity",
            {"entity_id": "media_player.name"},
            blocking=True,
        )
    )
    async with asyncio.timeout(5):
        await updating.wait()
        mock_kodi.get_players.side_effect = None
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        release.set()
        await update
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not reauth_flows(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_connection")
async def test_rejected_update_while_stopping_does_not_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
) -> None:
    """Test a rejected update that finishes while Home Assistant stops."""
    await async_setup_component(hass, "homeassistant", {})
    await setup_integration(hass, mock_config_entry)
    updating = asyncio.Event()
    release = asyncio.Event()

    async def get_players() -> list[dict[str, Any]]:
        updating.set()
        await release.wait()
        raise http_error(401, "Unauthorized")

    mock_kodi.get_players.side_effect = get_players
    update = hass.async_create_task(
        hass.services.async_call(
            "homeassistant",
            "update_entity",
            {"entity_id": "media_player.name"},
            blocking=True,
        )
    )
    async with asyncio.timeout(5):
        await updating.wait()
        hass.set_state(CoreState.stopping)
        release.set()
        await update
    await hass.async_block_till_done()

    assert not reauth_flows(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_connection")
async def test_rejected_poll_during_setup_does_not_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the poll after the setup starts reauth, not the one during it."""
    mock_kodi.get_players.side_effect = http_error(401, "Unauthorized")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not reauth_flows(hass, mock_config_entry)

    await advance_time(hass, freezer, POLL_INTERVAL)

    assert len(reauth_flows(hass, mock_config_entry)) == 1
