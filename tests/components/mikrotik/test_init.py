"""Test Mikrotik setup process."""

from collections.abc import Callable
from datetime import timedelta
import logging
import ssl
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from librouteros.exceptions import ConnectionClosed, LibRouterosError, TrapError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import mikrotik
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.mikrotik.const import (
    ARP,
    ATTR_SERIAL_NUMBER,
    CONF_ARP_PING,
    CONF_FORCE_DHCP,
    DHCP,
    DOMAIN,
    IDENTITY,
    INTERFACE,
    MIKROTIK_SERVICES,
    PING,
    RESOURCE,
    ROUTERBOARD,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_VERIFY_SSL, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import build_mock_command, setup_integration, setup_mikrotik_entry
from .conftest import MockConfigEntryFactory
from .const import (
    ARP_DATA,
    BRIDGE1_INTERFACE,
    DEVICE_1_WIRELESS,
    DEVICE_2_DHCP,
    DHCP_DATA,
    ETHER1_INTERFACE,
    INTERFACE_DATA,
    MOCK_DATA,
    ROUTERBOARD_DATA,
    SYSTEM_DATA,
    TEST_SERIAL_NUMBER,
    WLAN1_INTERFACE,
)

CPU_USAGE_ENTITY_ID = "sensor.mikrotik_cpu_usage"
API_COMMAND = "homeassistant.components.mikrotik.coordinator.MikrotikData.command"
ROUTEROS_CONNECT = "librouteros.connect"

_BASE_COMMAND_RESPONSES: dict[str, list[dict[str, Any]]] = {
    MIKROTIK_SERVICES[IDENTITY]: [{"name": "Mikrotik"}]
}


def _interface_identifier(interface: dict[str, Any]) -> tuple[str, str]:
    """Return the device registry identifier used for an interface."""
    return (DOMAIN, f"{TEST_SERIAL_NUMBER}_{interface['name']}")


def _command_side_effect(
    error_cmd: str, error: Exception
) -> Callable[..., list[dict[str, Any]]]:
    """Return minimal hub responses, except for one command that raises."""

    def side_effect(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == error_cmd:
            raise error
        return _BASE_COMMAND_RESPONSES.get(cmd, [])

    return side_effect


async def test_setup_certificate_failure_creates_and_clears_repair_issue(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test setup creates a certificate repair issue and recovery clears it."""
    responses = _BASE_COMMAND_RESPONSES | {MIKROTIK_SERVICES[RESOURCE]: SYSTEM_DATA}
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: True})
    entry.add_to_hass(hass)
    issue_id = f"invalid_certificate_{entry.entry_id}"

    with patch("librouteros.connect", side_effect=ssl.SSLCertVerificationError()):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    mock_api.side_effect = lambda cmd, **params: responses.get(cmd, [])
    with patch("librouteros.connect", return_value=mock_api):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_first_refresh_certificate_failure_creates_repair_issue(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test first-refresh certificate failure creates and then clears an issue."""
    responses = _BASE_COMMAND_RESPONSES | {
        MIKROTIK_SERVICES[ROUTERBOARD]: ROUTERBOARD_DATA,
        MIKROTIK_SERVICES[RESOURCE]: SYSTEM_DATA,
    }
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: True})
    entry.add_to_hass(hass)
    issue_id = f"invalid_certificate_{entry.entry_id}"
    connect_calls = 0

    def api_call(cmd: str, **params: Any) -> list[dict[str, Any]]:
        if cmd == MIKROTIK_SERVICES[DHCP]:
            raise ConnectionClosed
        return responses.get(cmd, [])

    def connect(*args: Any, **kwargs: Any) -> MagicMock:
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls == 1:
            return mock_api
        raise ssl.SSLCertVerificationError

    mock_api.side_effect = api_call
    with patch("librouteros.connect", side_effect=connect):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert connect_calls == 2
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    mock_api.side_effect = lambda cmd, **params: responses.get(cmd, [])
    with patch("librouteros.connect", return_value=mock_api):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_refresh_certificate_failure_creates_and_clears_repair_issue(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test refresh creates an issue, unload preserves it, and recovery clears it."""
    responses = _BASE_COMMAND_RESPONSES | {MIKROTIK_SERVICES[RESOURCE]: SYSTEM_DATA}
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: True})
    await setup_integration(hass, entry, command_responses=responses)
    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"
    issue_id = f"invalid_certificate_{entry.entry_id}"

    mock_api.side_effect = ConnectionClosed()
    with patch("librouteros.connect", side_effect=ssl.SSLCertVerificationError()):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    new_api = MagicMock(side_effect=lambda cmd, **params: responses.get(cmd, []))
    with patch("librouteros.connect", return_value=new_api):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_successful_config_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test config entry successful setup."""
    entry = mock_config_entry()
    await setup_integration(hass, entry, command_responses={})
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("verify_ssl", "wrapped"),
    [
        pytest.param(True, True, id="ssl"),
        pytest.param(False, False, id="plain"),
    ],
)
async def test_hub_connect_ssl_wrapper(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    verify_ssl: bool,
    wrapped: bool,
) -> None:
    """Test setup wraps the socket only when SSL is enabled."""
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: verify_ssl})

    with patch("librouteros.connect", return_value=MagicMock()) as mock_connect:
        await setup_integration(hass, entry, command_responses={})

    assert entry.state is ConfigEntryState.LOADED
    assert ("ssl_wrapper" in mock_connect.call_args.kwargs) is wrapped


async def test_hub_connect_invalid_certificate_fails_setup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test setup retries with a certificate-specific error."""
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: True})
    entry.add_to_hass(hass)

    with patch("librouteros.connect", side_effect=ssl.SSLCertVerificationError()):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "invalid_certificate"


@pytest.mark.parametrize(
    "error",
    [ConnectionClosed(), OSError(), TimeoutError()],
    ids=["connection_closed", "os_error", "timeout_error"],
)
async def test_hub_connection_error(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    error: Exception,
) -> None:
    """Test setup retries when the hub can't be reached after connecting."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    mock_api.side_effect = error

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "error",
    [
        LibRouterosError("no route to host"),
        OSError(),
        TimeoutError(),
        ConnectionClosed(),
    ],
    ids=["cannot_connect", "os_error", "timeout_error", "connection_closed"],
)
async def test_hub_connect_error_retries_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    error: Exception,
) -> None:
    """Test setup retries when the initial connection to the hub fails."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    with patch("librouteros.connect", side_effect=error):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_hub_connect_routeros_error_retries_setup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test an unclassified RouterOS API error retains setup retry behavior."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    with patch(
        "librouteros.connect",
        side_effect=LibRouterosError("API error: connection refused"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "routeros_api_error"


async def test_hub_login_error_starts_reauth(
    hass: HomeAssistant, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test setup starts a reauth flow when the hub rejects the credentials."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    with patch(
        "librouteros.connect",
        side_effect=LibRouterosError("invalid user name or password"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    "error",
    [ConnectionClosed(), OSError(), TimeoutError()],
    ids=["connection_closed", "os_error", "timeout_error"],
)
async def test_hub_connect_error_skips_token_login_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntryFactory,
    error: Exception,
) -> None:
    """Test a connection error on plain login doesn't fall back to token login."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    # Modern RouterOS rejects the legacy token login as invalid credentials
    with patch(
        "librouteros.connect",
        side_effect=[error, TrapError("invalid user name or password (6)")],
    ) as mock_connect:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert mock_connect.call_count == 1
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not any(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_optional_command_error_is_suppressed(
    hass: HomeAssistant, mock_api: MagicMock, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test setup succeeds when an optional command isn't supported by the hub."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    mock_api.side_effect = _command_side_effect(
        MIKROTIK_SERVICES[ROUTERBOARD], LibRouterosError("no such command prefix")
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED


async def test_optional_command_unexpected_error_fails_setup(
    hass: HomeAssistant, mock_api: MagicMock, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test setup fails when an optional command raises an unexpected error."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    mock_api.side_effect = _command_side_effect(
        MIKROTIK_SERVICES[ROUTERBOARD], LibRouterosError("permission denied")
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_required_command_error_fails_setup(
    hass: HomeAssistant, mock_api: MagicMock, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test setup fails on a required command even with a suppressible message."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    mock_api.side_effect = _command_side_effect(
        MIKROTIK_SERVICES[IDENTITY], LibRouterosError("no such command prefix")
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    (
        "patch_target",
        "errors",
        "exception_types",
        "translation_keys",
    ),
    [
        pytest.param(
            API_COMMAND,
            (OSError(), OSError()),
            (UpdateFailedUnreachable, UpdateFailedUnreachable),
            ("cannot_connect", "cannot_connect"),
            id="api_os_error",
        ),
        pytest.param(
            API_COMMAND,
            (TimeoutError(), TimeoutError()),
            (UpdateFailedUnreachable, UpdateFailedUnreachable),
            ("cannot_connect", "cannot_connect"),
            id="api_timeout",
        ),
        pytest.param(
            API_COMMAND,
            (ConnectionClosed(), ConnectionClosed()),
            (UpdateFailedUnreachable, UpdateFailedUnreachable),
            ("cannot_connect", "cannot_connect"),
            id="api_connection_closed",
        ),
        pytest.param(
            ROUTEROS_CONNECT,
            (OSError(), OSError()),
            (UpdateFailedUnreachable, UpdateFailedUnreachable),
            ("cannot_connect", "cannot_connect"),
            id="reconnect_os_error",
        ),
        pytest.param(
            ROUTEROS_CONNECT,
            (TimeoutError(), TimeoutError()),
            (UpdateFailedUnreachable, UpdateFailedUnreachable),
            ("cannot_connect", "cannot_connect"),
            id="reconnect_timeout",
        ),
        pytest.param(
            ROUTEROS_CONNECT,
            (ConnectionClosed(), ConnectionClosed()),
            (UpdateFailedUnreachable, UpdateFailedUnreachable),
            ("cannot_connect", "cannot_connect"),
            id="reconnect_connection_closed",
        ),
        pytest.param(
            ROUTEROS_CONNECT,
            (OSError(), ssl.SSLCertVerificationError(), ssl.SSLCertVerificationError()),
            (
                UpdateFailedUnreachable,
                UpdateFailedUnreachable,
                UpdateFailedUnreachable,
            ),
            ("cannot_connect", "invalid_certificate", "invalid_certificate"),
            id="reconnect_certificate",
        ),
    ],
)
async def test_refresh_connection_errors_raise_update_failed(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
    patch_target: str,
    errors: tuple[Exception, ...],
    exception_types: tuple[type[UpdateFailed], ...],
    translation_keys: tuple[str, ...],
) -> None:
    """Test refresh error types and translation keys."""
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: True})
    await setup_integration(hass, entry, command_responses={})
    assert entry.state is ConfigEntryState.LOADED

    coordinator = entry.runtime_data
    mock_api.side_effect = ConnectionClosed()

    async def _refresh() -> BaseException | None:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        return coordinator.last_exception

    with patch(patch_target, side_effect=list(errors)) as mock_call:
        for expected_type, translation_key in zip(
            exception_types, translation_keys, strict=True
        ):
            last_exception = await _refresh()
            assert isinstance(last_exception, UpdateFailed)
            assert type(last_exception) is expected_type
            assert last_exception.translation_key == translation_key

    assert mock_call.call_count == len(errors)


async def test_certificate_failure_and_recovery_through_home_assistant(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test certificate failure, repeated failure, and recovery through HA."""
    responses = _BASE_COMMAND_RESPONSES | {MIKROTIK_SERVICES[RESOURCE]: SYSTEM_DATA}
    entry = mock_config_entry(data={**MOCK_DATA, CONF_VERIFY_SSL: True})
    await setup_integration(hass, entry, command_responses=responses)
    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"
    mock_api.side_effect = ConnectionClosed()
    caplog.set_level(logging.INFO, logger="homeassistant.components.mikrotik")

    with patch(
        "librouteros.connect", side_effect=ssl.SSLCertVerificationError()
    ) as mock_connect:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(CPU_USAGE_ENTITY_ID).state == STATE_UNAVAILABLE

        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(CPU_USAGE_ENTITY_ID).state == STATE_UNAVAILABLE

    assert mock_connect.call_count == 2
    certificate_records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.components.mikrotik"
        and record.levelno >= logging.INFO
        and "certificate" in record.getMessage().lower()
    ]
    assert len(certificate_records) == 1
    assert certificate_records[0].levelno == logging.INFO

    new_api = MagicMock(side_effect=lambda cmd, **params: responses.get(cmd, []))
    with patch("librouteros.connect", return_value=new_api):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"
    assert any(
        record.name == "homeassistant.components.mikrotik"
        and record.levelno == logging.INFO
        and "recovered" in record.getMessage()
        for record in caplog.records
    )


async def test_routeros_api_error_is_not_an_unreachable_error(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unclassified API error remains an error-level update failure."""
    responses = _BASE_COMMAND_RESPONSES | {MIKROTIK_SERVICES[RESOURCE]: SYSTEM_DATA}
    entry = mock_config_entry()
    await setup_integration(hass, entry, command_responses=responses)
    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"
    mock_api.side_effect = ConnectionClosed()
    caplog.set_level(logging.INFO, logger="homeassistant.components.mikrotik")

    with patch(
        "librouteros.connect",
        side_effect=LibRouterosError("API error: connection refused"),
    ):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == STATE_UNAVAILABLE
    last_exception = entry.runtime_data.last_exception
    assert type(last_exception) is UpdateFailed
    assert last_exception.translation_key == "routeros_api_error"
    assert any(
        record.name == "homeassistant.components.mikrotik"
        and record.levelno == logging.ERROR
        and "Error fetching" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "reconnect",
    [
        pytest.param({"side_effect": OSError()}, id="reconnect_fails"),
        pytest.param(
            {"return_value": MagicMock(side_effect=ConnectionClosed())},
            id="retry_fails",
        ),
    ],
)
async def test_failed_reconnect_discards_dropped_connection(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
    reconnect: dict[str, Any],
) -> None:
    """Test a dropped connection is never reused once the reconnect fails.

    A reply cut off by the drop stays unread on the old socket, so reusing it
    would hand every following command the reply of an earlier one.
    """
    responses = _BASE_COMMAND_RESPONSES | {MIKROTIK_SERVICES[RESOURCE]: SYSTEM_DATA}
    entry = mock_config_entry()
    await setup_integration(hass, entry, command_responses=responses)
    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"

    mock_api.side_effect = ConnectionClosed()

    with patch("librouteros.connect", **reconnect):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == STATE_UNAVAILABLE
    mock_api.close.assert_called_once()

    new_api = MagicMock(side_effect=lambda cmd, **params: responses.get(cmd, []))
    with patch("librouteros.connect", return_value=new_api) as mock_connect:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CPU_USAGE_ENTITY_ID).state == "15"
    mock_connect.assert_called_once()
    mock_api.close.assert_called_once()


async def test_connection_dropped_during_refresh_reconnects_and_succeeds(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dropped connection triggers a single reconnect and the refresh succeeds."""
    entry = mock_config_entry()
    await setup_integration(hass, entry, command_responses={})
    assert entry.state is ConfigEntryState.LOADED

    calls = 0

    def flaky_call(cmd: str, **params: Any) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionClosed
        return []

    mock_api.side_effect = flaky_call

    with patch(
        "homeassistant.components.mikrotik.coordinator.get_api", return_value=mock_api
    ) as mock_get_api:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert mock_get_api.call_count == 1


async def test_connection_dropped_during_arp_ping_retries_with_params(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a dropped connection during an arp-ping reconnects and retries with params."""
    entry = mock_config_entry(options={CONF_ARP_PING: True, CONF_FORCE_DHCP: True})
    await setup_integration(hass, entry, command_responses={})
    assert entry.state is ConfigEntryState.LOADED

    ping_cmd = MIKROTIK_SERVICES[PING]
    # a single tracked device keeps the arp-ping call count deterministic
    responses = {
        MIKROTIK_SERVICES[DHCP]: DHCP_DATA[:1],
        MIKROTIK_SERVICES[ARP]: ARP_DATA[:1],
    }
    ping_calls = 0

    def flaky_call(cmd: str, **params: Any) -> list[dict[str, Any]]:
        nonlocal ping_calls
        if cmd == ping_cmd:
            ping_calls += 1
            if ping_calls == 1:
                raise ConnectionClosed
            return [{"seq": "0"}]
        return responses.get(cmd, [])

    mock_api.side_effect = flaky_call

    with patch(
        "homeassistant.components.mikrotik.coordinator.get_api", return_value=mock_api
    ) as mock_get_api:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.last_update_success is True
    # the arp-ping command carries params, so the reconnect retries it with them
    assert mock_get_api.call_count == 1
    assert ping_calls == 2


async def test_scheduled_refresh_reuses_persistent_connection(
    hass: HomeAssistant, mock_config_entry: MockConfigEntryFactory
) -> None:
    """Test scheduled refreshes reuse the open connection instead of reconnecting."""
    entry = mock_config_entry()
    await setup_integration(hass, entry, command_responses={})
    assert entry.state is ConfigEntryState.LOADED

    with patch("librouteros.connect") as mock_connect:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        await hass.async_block_till_done(wait_background_tasks=True)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    mock_connect.assert_not_called()


async def test_unload_entry(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test unloading an entry closes the persistent connection."""
    entry = mock_config_entry()
    await setup_integration(hass, entry, command_responses={})

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_api.close.assert_called_once()


async def test_stale_interface_devices_are_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test interface devices missing from the hub data are removed on setup."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    stale_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "0a_0b_0c_0d_0e_0f_wlan9")},
    )
    # a device-tracker client is linked by MAC connection only and must survive
    client_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:09")},
    )

    command = build_mock_command(
        {
            MIKROTIK_SERVICES[IDENTITY]: [{"name": "Mikrotik"}],
            MIKROTIK_SERVICES[ROUTERBOARD]: ROUTERBOARD_DATA,
            MIKROTIK_SERVICES[INTERFACE]: INTERFACE_DATA,
        }
    )

    with patch.object(mikrotik.coordinator.MikrotikData, "command", new=command):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert device_registry.async_get(stale_device.id) is None
    assert device_registry.async_get(client_device.id) is not None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, TEST_SERIAL_NUMBER), config_entry_id=entry.entry_id
        )
        is not None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            _interface_identifier(ETHER1_INTERFACE), config_entry_id=entry.entry_id
        )
        is not None
    )


async def test_stale_interface_device_removed_on_coordinator_update(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test an interface device is removed once the hub stops reporting it."""
    config_entry = await setup_mikrotik_entry(hass, interface_data=INTERFACE_DATA)

    wlan1_identifier = _interface_identifier(WLAN1_INTERFACE)
    assert device_registry.async_get_device_by_identifier(
        wlan1_identifier, config_entry_id=config_entry.entry_id
    )

    command = build_mock_command(
        {MIKROTIK_SERVICES[INTERFACE]: [ETHER1_INTERFACE, BRIDGE1_INTERFACE]}
    )

    with patch.object(mikrotik.coordinator.MikrotikData, "command", new=command):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        device_registry.async_get_device_by_identifier(
            wlan1_identifier, config_entry_id=config_entry.entry_id
        )
        is None
    )
    assert device_registry.async_get_device_by_identifier(
        _interface_identifier(ETHER1_INTERFACE), config_entry_id=config_entry.entry_id
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_SERIAL_NUMBER), config_entry_id=config_entry.entry_id
    )


WIREGUARD1_INTERFACE = {
    ".id": "*4",
    "name": "wireguard1",
    "type": "wg",
    "running": True,
    "disabled": False,
}


async def test_interface_without_mac_address_keeps_its_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an interface without a MAC address is not removed as stale."""
    config_entry = await setup_mikrotik_entry(
        hass, interface_data=[WIREGUARD1_INTERFACE]
    )

    command = build_mock_command({MIKROTIK_SERVICES[INTERFACE]: [WIREGUARD1_INTERFACE]})

    with patch.object(mikrotik.coordinator.MikrotikData, "command", new=command):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert device_registry.async_get_device_by_identifier(
        _interface_identifier(WIREGUARD1_INTERFACE),
        config_entry_id=config_entry.entry_id,
    )
    assert entity_registry.async_get_entity_id(
        BINARY_SENSOR_DOMAIN, DOMAIN, f"{TEST_SERIAL_NUMBER}_wireguard1"
    )


async def test_interfaces_of_different_routers_do_not_collide(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test two routers with the same interface names both get their entities."""
    other_serial_number = "XYZ789"
    interfaces = [ETHER1_INTERFACE, WIREGUARD1_INTERFACE]

    first_entry = await setup_mikrotik_entry(hass, interface_data=interfaces)
    second_entry = await setup_mikrotik_entry(
        hass,
        interface_data=interfaces,
        routerboard_data=[
            {**ROUTERBOARD_DATA[0], ATTR_SERIAL_NUMBER: other_serial_number}
        ],
    )

    for config_entry, serial_number in (
        (first_entry, TEST_SERIAL_NUMBER),
        (second_entry, other_serial_number),
    ):
        assert {
            entity_entry.unique_id
            for entity_entry in er.async_entries_for_config_entry(
                entity_registry, config_entry.entry_id
            )
            if entity_entry.domain == BINARY_SENSOR_DOMAIN
        } == {f"{serial_number}_ether1", f"{serial_number}_wireguard1"}


async def test_interfaces_of_routers_without_serial_number_do_not_collide(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test routers without a serial number scope interfaces by config entry."""
    routerboard_data = [{**ROUTERBOARD_DATA[0], ATTR_SERIAL_NUMBER: None}]

    config_entries = [
        await setup_mikrotik_entry(
            hass,
            interface_data=[WIREGUARD1_INTERFACE],
            routerboard_data=routerboard_data,
        )
        for _ in range(2)
    ]

    for config_entry in config_entries:
        assert entity_registry.async_get_entity_id(
            BINARY_SENSOR_DOMAIN, DOMAIN, f"{config_entry.entry_id}_wireguard1"
        )


async def test_interface_identifiers_are_migrated(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test MAC-based interface identifiers are moved to router-scoped ones."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    legacy_identifier = "00_0c_29_00_00_01_ether1"
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, legacy_identifier)}
    )
    entity = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        legacy_identifier,
        config_entry=entry,
        device_id=device.id,
    )

    command = build_mock_command(
        {
            MIKROTIK_SERVICES[IDENTITY]: [{"name": "Mikrotik"}],
            MIKROTIK_SERVICES[ROUTERBOARD]: ROUTERBOARD_DATA,
            MIKROTIK_SERVICES[INTERFACE]: [ETHER1_INTERFACE],
        }
    )

    with patch.object(mikrotik.coordinator.MikrotikData, "command", new=command):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    migrated_entity = entity_registry.async_get(entity.entity_id)
    assert migrated_entity is not None
    assert migrated_entity.unique_id == f"{TEST_SERIAL_NUMBER}_ether1"
    assert migrated_entity.device_id == device.id

    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{TEST_SERIAL_NUMBER}_ether1")}


async def test_removed_interface_entities_are_restored_and_migrated(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
    mock_config_entry: MockConfigEntryFactory,
) -> None:
    """Test entities removed by the old stale-device cleanup keep their settings."""
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "_wireguard1")}
    )
    entity = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        "_wireguard1",
        config_entry=entry,
        device_id=device.id,
    )
    entity_registry.async_update_entity(
        entity.entity_id, new_entity_id="binary_sensor.vpn", name="VPN"
    )
    label_registry.async_create("vpn")
    device_registry.async_update_device(
        device.id, name_by_user="Office VPN", labels={"vpn"}
    )
    device_registry.async_remove_device(device.id)
    await hass.async_block_till_done()
    assert entity_registry.async_get("binary_sensor.vpn") is None

    command = build_mock_command(
        {
            MIKROTIK_SERVICES[IDENTITY]: [{"name": "Mikrotik"}],
            MIKROTIK_SERVICES[ROUTERBOARD]: ROUTERBOARD_DATA,
            MIKROTIK_SERVICES[INTERFACE]: [WIREGUARD1_INTERFACE],
        }
    )

    with patch.object(mikrotik.coordinator.MikrotikData, "command", new=command):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    restored_entity = entity_registry.async_get("binary_sensor.vpn")
    assert restored_entity is not None
    assert restored_entity.id == entity.id
    assert restored_entity.unique_id == f"{TEST_SERIAL_NUMBER}_wireguard1"
    assert restored_entity.name == "VPN"
    assert restored_entity.device_id == device.id

    restored_device = device_registry.async_get(device.id)
    assert restored_device is not None
    assert restored_device.identifiers == {(DOMAIN, f"{TEST_SERIAL_NUMBER}_wireguard1")}
    assert restored_device.name_by_user == "Office VPN"
    assert restored_device.labels == {"vpn"}


# Upper-case hex digits, as reported by the hub, check the MAC normalization
CONNECTED_CLIENT_MAC = "0A:BB:CC:DD:EE:01"


async def _setup_entry_with_connected_client(hass: HomeAssistant) -> MockConfigEntry:
    """Set up an entry with interfaces and one connected wireless client."""
    config_entry = await setup_mikrotik_entry(
        hass,
        interface_data=INTERFACE_DATA,
        wireless_data=[{**DEVICE_1_WIRELESS, "mac-address": CONNECTED_CLIENT_MAC}],
    )
    assert await async_setup_component(hass, "config", {})
    return config_entry


@pytest.mark.parametrize(
    "lookup",
    [
        pytest.param(
            {"connections": {(dr.CONNECTION_NETWORK_MAC, CONNECTED_CLIENT_MAC)}},
            id="connected_client",
        ),
        pytest.param({"identifiers": {(DOMAIN, TEST_SERIAL_NUMBER)}}, id="hub"),
        pytest.param(
            {"identifiers": {_interface_identifier(ETHER1_INTERFACE)}},
            id="interface",
        ),
    ],
)
async def test_remove_config_entry_device_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    lookup: dict[str, set[tuple[str, str]]],
) -> None:
    """Test hub, interface and connected client devices cannot be removed."""
    config_entry = await _setup_entry_with_connected_client(hass)
    # The client device comes from the (disabled) tracker's device info
    [device_entry] = device_registry.async_get_devices(
        config_entry_id=config_entry.entry_id, **lookup
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)

    assert not response["success"]
    assert device_registry.async_get(device_entry.id) is not None


async def test_remove_config_entry_device_stale_client(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a client device unknown to the hub can be removed."""
    config_entry = await _setup_entry_with_connected_client(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "00:00:00:00:00:09")},
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)

    assert response["success"]
    assert device_registry.async_get(device_entry.id) is None


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a child device cannot be removed."""
    config_entry = await _setup_entry_with_connected_client(hass)
    hub_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_SERIAL_NUMBER), config_entry.entry_id
    )
    assert hub_device is not None
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_child_device")},
        parent_device_id=hub_device.id,
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(child_device.id)

    assert not response["success"]
    assert device_registry.async_get(child_device.id) is not None


@pytest.mark.parametrize(
    ("lookup", "removable"),
    [
        pytest.param(
            {"connections": {(dr.CONNECTION_NETWORK_MAC, CONNECTED_CLIENT_MAC)}},
            True,
            id="client",
        ),
        pytest.param({"identifiers": {(DOMAIN, TEST_SERIAL_NUMBER)}}, False, id="hub"),
        pytest.param(
            {"identifiers": {_interface_identifier(ETHER1_INTERFACE)}},
            False,
            id="interface",
        ),
    ],
)
async def test_remove_config_entry_device_entry_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    lookup: dict[str, set[tuple[str, str]]],
    removable: bool,
) -> None:
    """Test only client devices can be removed while the entry is unloaded."""
    config_entry = await _setup_entry_with_connected_client(hass)
    [device_entry] = device_registry.async_get_devices(
        config_entry_id=config_entry.entry_id, **lookup
    )
    await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)

    assert response["success"] is removable
    assert (device_registry.async_get(device_entry.id) is None) is removable


async def test_remove_departed_client_and_rediscover(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a departed client can be removed and is re-created when it returns."""
    mac = DEVICE_2_DHCP["mac-address"]
    connection = (dr.CONNECTION_NETWORK_MAC, mac)
    inactive_lease = {
        key: value for key, value in DEVICE_2_DHCP.items() if key != "active-address"
    }
    config_entry = await setup_mikrotik_entry(
        hass, force_dhcp=True, dhcp_data=[DEVICE_2_DHCP], wireless_data=[]
    )
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)

    def hub_command(dhcp_data: list[dict[str, Any]]) -> Callable[..., Any]:
        return build_mock_command(
            {
                MIKROTIK_SERVICES[IDENTITY]: [{"name": "Mikrotik"}],
                MIKROTIK_SERVICES[ROUTERBOARD]: ROUTERBOARD_DATA,
                MIKROTIK_SERVICES[DHCP]: dhcp_data,
            }
        )

    async def poll(dhcp_data: list[dict[str, Any]], delay: timedelta) -> None:
        with patch.object(
            mikrotik.coordinator.MikrotikData,
            "command",
            new=hub_command(dhcp_data),
        ):
            freezer.tick(delay)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    def client_entries() -> tuple[dr.DeviceEntry | None, str | None]:
        return (
            device_registry.async_get_device_by_connection(
                connection, config_entry.entry_id
            ),
            entity_registry.async_get_entity_id("device_tracker", DOMAIN, mac),
        )

    # The client left, but is still within the detection time
    await poll([inactive_lease], timedelta(minutes=4))
    device_entry, _ = client_entries()
    assert device_entry is not None
    response = await client.remove_device(device_entry.id)
    assert not response["success"]

    await poll([inactive_lease], timedelta(minutes=2))
    response = await client.remove_device(device_entry.id)
    assert response["success"]
    assert client_entries() == (None, None)

    # The inactive lease must not re-create the removed client
    await poll([inactive_lease], timedelta(seconds=10))
    assert client_entries() == (None, None)

    # Not even after a reload, which starts without any in-memory client state
    with patch.object(
        mikrotik.coordinator.MikrotikData,
        "command",
        new=hub_command([inactive_lease]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert client_entries() == (None, None)

    await poll([DEVICE_2_DHCP], timedelta(seconds=10))
    device_entry, entity_id = client_entries()
    assert device_entry is not None
    assert entity_id is not None
