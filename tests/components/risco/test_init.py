"""Tests for the Risco integration."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyrisco import (
    CannotConnectError,
    ConnectionLostError,
    OperationError,
    UnauthorizedError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.risco.const import (
    CONF_COMMUNICATION_DELAY,
    DEFAULT_CONCURRENCY,
    DOMAIN,
    TYPE_LOCAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PIN,
    CONF_PORT,
    CONF_TYPE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CoreState, HomeAssistant

from .test_sensor import TEST_EVENTS
from .util import TEST_SITE_UUID


@pytest.fixture
def mock_error_handler() -> MagicMock:
    """Create a mock for add_error_handler."""
    with patch("homeassistant.components.risco.RiscoLocal.add_error_handler") as mock:
        yield mock


async def test_connection_reset(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that ConnectionResetError triggers a reload but generic errors do not."""
    callback = mock_error_handler.call_args.args[0]
    assert callback is not None

    local_data = setup_risco_local.runtime_data.local_data
    disconnect_mock = cast(AsyncMock, local_data.system.disconnect)
    connect_mock = cast(AsyncMock, local_data.system.connect)

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.risco")

    # Generic error should not trigger reload — unload/setup not invoked again
    await callback(Exception())
    await hass.async_block_till_done()
    disconnect_mock.assert_not_called()
    assert connect_mock.call_count == 1

    # ConnectionResetError should trigger a reload
    await callback(ConnectionResetError())
    await hass.async_block_till_done()
    disconnect_mock.assert_awaited_once()
    assert connect_mock.call_count == 2
    assert "Disconnected from panel. Reloading integration" in caplog.text


async def test_unload_handles_disconnect_error(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    setup_risco_local: MockConfigEntry,
) -> None:
    """Test unload succeeds when local disconnect errors out."""
    with patch(
        "homeassistant.components.risco.RiscoLocal.disconnect",
        side_effect=RuntimeError("disconnect failed"),
    ) as disconnect_mock:
        assert await hass.config_entries.async_unload(setup_risco_local.entry_id)
        disconnect_mock.assert_awaited_once()


async def test_local_setup_uses_stored_communication_delay(
    hass: HomeAssistant,
) -> None:
    """Test local setup passes stored communication delay to the client."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_TYPE: TYPE_LOCAL,
            CONF_HOST: "test-host",
            CONF_PORT: 5004,
            CONF_PIN: "1234",
            CONF_COMMUNICATION_DELAY: 2,
        },
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.risco.RiscoLocal", autospec=True
        ) as risco_local,
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            AsyncMock(return_value=True),
        ),
    ):
        risco_local.return_value.connect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        risco_local.assert_called_once_with(
            "test-host",
            5004,
            "1234",
            communication_delay=2,
            concurrency=DEFAULT_CONCURRENCY,
        )


async def test_clock_operation_error_is_downgraded(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test CLOCK keep-alive operation errors warn without triggering reload."""
    callback = mock_error_handler.call_args.args[0]
    assert callback is not None

    local_data = setup_risco_local.runtime_data.local_data
    disconnect_mock = cast(AsyncMock, local_data.system.disconnect)

    caplog.set_level(logging.WARNING, logger="homeassistant.components.risco")
    await callback(OperationError("Timeout in command: CLOCK"))

    disconnect_mock.assert_not_awaited()
    assert "Error in Risco library" not in caplog.text

    expected_warning = (
        "Risco keep-alive timeout for entry "
        f"{setup_risco_local.title} (host: "
        f"{setup_risco_local.data.get(CONF_HOST, 'unknown')})"
    )
    assert expected_warning in caplog.text


async def test_local_setup_unauthorized(
    hass: HomeAssistant, local_config_entry: MockConfigEntry
) -> None:
    """Test local setup fails when the panel rejects the PIN."""
    with patch(
        "homeassistant.components.risco.RiscoLocal.connect",
        side_effect=UnauthorizedError,
    ):
        await hass.config_entries.async_setup(local_config_entry.entry_id)
        await hass.async_block_till_done()

    assert local_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        local_config_entry.reason == "Failed to authenticate with the local Risco panel"
    )


@pytest.mark.parametrize("events", [TEST_EVENTS])
@pytest.mark.usefixtures("two_zone_cloud")
async def test_remove_entry_removes_last_event_store(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    setup_risco_cloud: MockConfigEntry,
) -> None:
    """Test removing the entry removes the stored last event timestamp."""
    store_key = f"risco_{setup_risco_cloud.entry_id}_last_event_timestamp"
    assert store_key in hass_storage

    await hass.config_entries.async_remove(setup_risco_cloud.entry_id)
    await hass.async_block_till_done()

    assert store_key not in hass_storage


LOST = ConnectionLostError("Connection lost: ConnectionResetError")


async def test_connection_lost_reloads_with_a_warning(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a lost connection is logged once as a warning and reloads the entry."""
    callback = mock_error_handler.call_args.args[0]
    connect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.connect
    )
    caplog.set_level(logging.WARNING, logger="homeassistant.components.risco")

    await callback(LOST)
    await hass.async_block_till_done()

    assert connect_mock.call_count == 2
    records = [r for r in caplog.records if "Lost connection" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert str(LOST) in records[0].getMessage()
    assert "Error in Risco library" not in caplog.text


async def test_connection_lost_during_setup_reloads_after_setup(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    local_config_entry: MockConfigEntry,
) -> None:
    """Test a connection lost while the entry is set up reloads it afterwards."""
    reported = False

    def _add_zone_handler(handler: Callable[..., Any]) -> Callable[[], None]:
        # pyrisco reports errors from a task, so the loss arrives mid-setup.
        nonlocal reported
        if not reported:
            reported = True
            callback = mock_error_handler.call_args.args[0]
            hass.async_create_task(callback(LOST))
        return MagicMock()

    with (
        patch(
            "homeassistant.components.risco.RiscoLocal.connect", return_value=True
        ) as connect_mock,
        patch(
            "homeassistant.components.risco.RiscoLocal.id",
            new_callable=PropertyMock(return_value=TEST_SITE_UUID),
        ),
        patch("homeassistant.components.risco.RiscoLocal.disconnect"),
        patch(
            "homeassistant.components.risco.RiscoLocal.add_zone_handler",
            side_effect=_add_zone_handler,
        ),
    ):
        assert await hass.config_entries.async_setup(local_config_entry.entry_id)
        await hass.async_block_till_done()

        assert local_config_entry.state is ConfigEntryState.LOADED
        assert connect_mock.call_count == 2


async def test_connection_lost_during_reload_does_not_reload_again(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
) -> None:
    """Test a connection lost while the entry unloads does not reload it twice."""
    callback = mock_error_handler.call_args.args[0]
    local_data = setup_risco_local.runtime_data.local_data
    connect_mock = cast(AsyncMock, local_data.system.connect)
    disconnect_mock = cast(AsyncMock, local_data.system.disconnect)
    reported = False

    async def _disconnect() -> None:
        nonlocal reported
        if not reported:
            reported = True
            await callback(LOST)

    disconnect_mock.side_effect = _disconnect
    assert await hass.config_entries.async_reload(setup_risco_local.entry_id)
    await hass.async_block_till_done()

    assert connect_mock.call_count == 2
    assert setup_risco_local.state is ConfigEntryState.LOADED


async def test_connection_lost_after_failed_unload_is_ignored(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a connection loss reported after an unload failed does not reload."""
    callback = mock_error_handler.call_args.args[0]
    connect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.connect
    )
    setup_risco_local.mock_state(hass, ConfigEntryState.FAILED_UNLOAD)
    caplog.set_level(logging.WARNING, logger="homeassistant.components.risco")

    await callback(LOST)
    await hass.async_block_till_done()

    assert connect_mock.call_count == 1
    assert "Lost connection" not in caplog.text


async def test_connection_lost_after_removal_is_ignored(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
) -> None:
    """Test a connection loss reported after the entry was removed is ignored."""
    callback = mock_error_handler.call_args.args[0]
    connect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.connect
    )

    assert await hass.config_entries.async_remove(setup_risco_local.entry_id) == {
        "require_restart": False
    }
    await hass.async_block_till_done()
    await callback(LOST)
    await hass.async_block_till_done()

    assert connect_mock.call_count == 1


async def test_connection_lost_while_stopping_is_ignored(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a connection lost during shutdown is neither logged nor reloaded."""
    callback = mock_error_handler.call_args.args[0]
    connect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.connect
    )
    caplog.set_level(logging.WARNING, logger="homeassistant.components.risco")

    hass.set_state(CoreState.stopping)
    try:
        await callback(LOST)
        await hass.async_block_till_done()
    finally:
        hass.set_state(CoreState.running)

    assert connect_mock.call_count == 1
    assert not [
        r for r in caplog.records if r.name.startswith("homeassistant.components.risco")
    ]


async def test_panel_problem_warns_without_reloading(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    mock_error_handler: MagicMock,
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a refused command is logged as a warning and does not reload."""
    callback = mock_error_handler.call_args.args[0]
    connect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.connect
    )
    caplog.set_level(logging.WARNING, logger="homeassistant.components.risco")
    error = OperationError("cmd_id: 3, Risco error: N05")

    await callback(error)
    await hass.async_block_till_done()

    assert connect_mock.call_count == 1
    records = [r for r in caplog.records if "Risco panel problem" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert str(error) in records[0].getMessage()
    assert "Error in Risco library" not in caplog.text


async def test_stop_disconnects_from_panel(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    setup_risco_local: MockConfigEntry,
) -> None:
    """Test stopping Home Assistant closes the panel session."""
    disconnect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.disconnect
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    disconnect_mock.assert_awaited_once()


async def test_stop_after_unload_does_not_disconnect_again(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    setup_risco_local: MockConfigEntry,
) -> None:
    """Test stopping Home Assistant after an unload does not disconnect again."""
    disconnect_mock = cast(
        AsyncMock, setup_risco_local.runtime_data.local_data.system.disconnect
    )

    assert await hass.config_entries.async_unload(setup_risco_local.entry_id)
    await hass.async_block_till_done()
    disconnect_mock.assert_awaited_once()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    disconnect_mock.assert_awaited_once()


async def test_unload_after_stop_logs_no_error(
    hass: HomeAssistant,
    two_zone_local: dict[int, Any],
    setup_risco_local: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unloading after Home Assistant stopped removes the listener cleanly."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(setup_risco_local.entry_id)
    await hass.async_block_till_done()

    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_stop_during_connect_disconnects_from_panel(
    hass: HomeAssistant, local_config_entry: MockConfigEntry
) -> None:
    """Test stopping Home Assistant while connecting stops the connection."""
    connecting = asyncio.Event()
    stopped = asyncio.Event()

    async def _connect() -> None:
        connecting.set()
        await stopped.wait()
        raise CannotConnectError("disconnect() was called while connecting")

    async def _disconnect() -> None:
        stopped.set()

    with (
        patch(
            "homeassistant.components.risco.RiscoLocal.connect", side_effect=_connect
        ),
        patch(
            "homeassistant.components.risco.RiscoLocal.disconnect",
            side_effect=_disconnect,
        ) as disconnect_mock,
    ):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(local_config_entry.entry_id)
        )
        await connecting.wait()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await setup
        await hass.async_block_till_done()

        disconnect_mock.assert_awaited_once()
        assert local_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_stop_cancelling_setup_retry_disconnects_from_panel(
    hass: HomeAssistant,
    local_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stop that cancels a setup retry still disconnects from the panel."""
    forwarding = asyncio.Event()

    async def _forward(*args: Any) -> None:
        forwarding.set()
        await asyncio.Event().wait()

    with (
        patch(
            "homeassistant.components.risco.RiscoLocal.connect",
            side_effect=[CannotConnectError, None],
        ),
        patch(
            "homeassistant.components.risco.RiscoLocal.disconnect"
        ) as disconnect_mock,
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=_forward,
        ),
    ):
        await hass.config_entries.async_setup(local_config_entry.entry_id)
        assert local_config_entry.state is ConfigEntryState.SETUP_RETRY

        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await forwarding.wait()
        disconnect_mock.assert_not_called()

        await hass.async_stop()

        disconnect_mock.assert_awaited_once()
        assert local_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_while_stopping_does_not_connect(
    hass: HomeAssistant, local_config_entry: MockConfigEntry
) -> None:
    """Test a setup started while Home Assistant stops does not connect."""
    with patch("homeassistant.components.risco.RiscoLocal.connect") as connect_mock:
        hass.set_state(CoreState.stopping)
        try:
            await hass.config_entries.async_setup(local_config_entry.entry_id)
            await hass.async_block_till_done()
        finally:
            hass.set_state(CoreState.running)

        connect_mock.assert_not_called()
        assert local_config_entry.state is ConfigEntryState.SETUP_RETRY
