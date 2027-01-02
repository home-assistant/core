"""Tests for the update coordinator."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import math
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
import urllib.error
import weakref

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
import requests

from homeassistant import config_entries
from homeassistant.const import (
    EVENT_HOMEASSISTANT_CLOSE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
    UnsupportedStorageVersionError,
)
from homeassistant.helpers import frame, restore_state, update_coordinator
from homeassistant.helpers.debounce import Debouncer
from homeassistant.util.dt import utcnow
from homeassistant.util.file import WriteError

_LOGGER = logging.getLogger(__name__)

KNOWN_ERRORS: list[tuple[Exception, type[Exception], str]] = [
    (TimeoutError(), TimeoutError, "Timeout fetching test data"),
    (
        requests.exceptions.Timeout(),
        requests.exceptions.Timeout,
        "Timeout fetching test data",
    ),
    (
        urllib.error.URLError("timed out"),
        urllib.error.URLError,
        "Timeout fetching test data",
    ),
    (aiohttp.ClientError(), aiohttp.ClientError, "Error requesting test data"),
    (
        requests.exceptions.RequestException(),
        requests.exceptions.RequestException,
        "Error requesting test data",
    ),
    (
        urllib.error.URLError("something"),
        urllib.error.URLError,
        "Error requesting test data",
    ),
    (
        update_coordinator.UpdateFailed(),
        update_coordinator.UpdateFailed,
        "Error fetching test data",
    ),
    (
        update_coordinator.UpdateFailedUnreachable(),
        update_coordinator.UpdateFailedUnreachable,
        "test is unavailable",
    ),
    (
        ConfigEntryNotReady(),
        ConfigEntryNotReady,
        "Error fetching test data",
    ),
]


def get_crd(
    hass: HomeAssistant,
    update_interval: timedelta | None,
    config_entry: config_entries.ConfigEntry | None = None,
) -> update_coordinator.DataUpdateCoordinator[int]:
    """Make coordinator mocks."""
    calls = 0

    async def refresh() -> int:
        nonlocal calls
        calls += 1
        return calls

    return update_coordinator.DataUpdateCoordinator[int](
        hass,
        _LOGGER,
        config_entry=config_entry,
        name="test",
        update_method=refresh,
        update_interval=update_interval,
    )


DEFAULT_UPDATE_INTERVAL = timedelta(seconds=10)


@pytest.fixture
def crd(hass: HomeAssistant) -> update_coordinator.DataUpdateCoordinator[int]:
    """Coordinator mock with default update interval."""
    return get_crd(hass, DEFAULT_UPDATE_INTERVAL)


@pytest.fixture
def crd_without_update_interval(
    hass: HomeAssistant,
) -> update_coordinator.DataUpdateCoordinator[int]:
    """Coordinator mock that never automatically updates."""
    return get_crd(hass, None)


async def test_async_refresh(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test async_refresh for update coordinator."""
    assert crd.data is None
    await crd.async_refresh()
    assert crd.data == 1
    assert crd.last_update_success is True
    # Make sure we didn't schedule a refresh because we have 0 listeners
    assert crd._unsub_refresh is None

    updates = []

    def update_callback():
        updates.append(crd.data)

    unsub = crd.async_add_listener(update_callback)
    await crd.async_refresh()
    assert updates == [2]
    assert crd._unsub_refresh is not None

    # Test unsubscribing through function
    unsub()
    await crd.async_refresh()
    assert updates == [2]


async def test_shutdown(
    hass: HomeAssistant, crd: update_coordinator.DataUpdateCoordinator[int]
) -> None:
    """Test async_shutdown for update coordinator."""
    assert crd.data is None
    await crd.async_refresh()
    assert crd.data == 1
    assert crd.last_update_success is True
    # Make sure we didn't schedule a refresh because we have 0 listeners
    assert crd._unsub_refresh is None

    updates = []

    def update_callback():
        updates.append(crd.data)

    _ = crd.async_add_listener(update_callback)
    await crd.async_refresh()
    assert updates == [2]
    assert crd._unsub_refresh is not None

    # Test shutdown through function
    with patch.object(crd._debounced_refresh, "async_shutdown") as mock_shutdown:
        await crd.async_shutdown()

    async_fire_time_changed(hass, utcnow() + crd.update_interval)
    await hass.async_block_till_done()

    # Test we shutdown the debouncer and cleared the subscriptions
    assert len(mock_shutdown.mock_calls) == 1
    assert crd._unsub_refresh is None

    await crd.async_refresh()
    assert updates == [2]


async def test_shutdown_on_entry_unload(
    hass: HomeAssistant, crd: update_coordinator.DataUpdateCoordinator[int]
) -> None:
    """Test shutdown is requested on entry unload."""
    entry = MockConfigEntry()
    calls = 0

    async def _refresh() -> int:
        nonlocal calls
        calls += 1
        return calls

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass,
        _LOGGER,
        config_entry=entry,
        name="test",
        update_method=_refresh,
        update_interval=DEFAULT_UPDATE_INTERVAL,
    )

    crd.async_add_listener(lambda: None)
    assert crd._unsub_refresh is not None
    assert not crd._shutdown_requested

    await entry._async_process_on_unload(hass)

    assert crd._shutdown_requested
    assert crd._unsub_refresh is None


async def test_shutdown_on_hass_stop(
    hass: HomeAssistant, crd: update_coordinator.DataUpdateCoordinator[int]
) -> None:
    """Test shutdown can be shutdown on STOP event."""
    calls = 0

    async def _refresh() -> int:
        nonlocal calls
        calls += 1
        return calls

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass,
        _LOGGER,
        config_entry=None,
        name="test",
        update_method=_refresh,
        update_interval=DEFAULT_UPDATE_INTERVAL,
    )
    await crd.async_register_shutdown()

    crd.async_add_listener(lambda: None)
    assert crd._unsub_refresh is not None
    assert not crd._shutdown_requested

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert crd._shutdown_requested
    assert crd._unsub_refresh is None


async def test_update_context(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test update contexts for the update coordinator."""
    await crd.async_refresh()
    assert not set(crd.async_contexts())

    def update_callback1():
        pass

    def update_callback2():
        pass

    unsub1 = crd.async_add_listener(update_callback1, 1)
    assert set(crd.async_contexts()) == {1}

    unsub2 = crd.async_add_listener(update_callback2, 2)
    assert set(crd.async_contexts()) == {1, 2}

    unsub1()
    assert set(crd.async_contexts()) == {2}

    unsub2()
    assert not set(crd.async_contexts())


async def test_request_refresh(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test request refresh for update coordinator."""
    assert crd.data is None
    await crd.async_request_refresh()
    assert crd.data == 1
    assert crd.last_update_success is True

    # Second time we hit the debonuce
    await crd.async_request_refresh()
    assert crd.data == 1
    assert crd.last_update_success is True

    # Cleanup to avoid lingering timer
    crd._unschedule_refresh()


async def test_request_refresh_no_auto_update(
    crd_without_update_interval: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test request refresh for update coordinator without automatic update."""
    crd = crd_without_update_interval
    assert crd.data is None
    await crd.async_request_refresh()
    assert crd.data == 1
    assert crd.last_update_success is True

    # Second time we hit the debonuce
    await crd.async_request_refresh()
    assert crd.data == 1
    assert crd.last_update_success is True

    # Cleanup to avoid lingering timer
    crd._unschedule_refresh()


@pytest.mark.parametrize(
    "err_msg",
    KNOWN_ERRORS,
)
async def test_refresh_known_errors(
    err_msg: tuple[Exception, type[Exception], str],
    crd: update_coordinator.DataUpdateCoordinator[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test raising known errors."""
    crd.update_method = AsyncMock(side_effect=err_msg[0])

    await crd.async_refresh()

    assert crd.data is None
    assert crd.last_update_success is False
    assert isinstance(crd.last_exception, err_msg[1])
    assert err_msg[2] in caplog.text


async def test_refresh_update_failed_unreachable(
    crd: update_coordinator.DataUpdateCoordinator[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test UpdateFailedUnreachable is logged once at info level."""
    await crd.async_refresh()
    caplog.clear()

    crd.update_method = AsyncMock(
        side_effect=update_coordinator.UpdateFailedUnreachable("Device is off")
    )
    await crd.async_refresh()

    assert crd.last_update_success is False
    assert [
        (r.levelno, r.message) for r in caplog.records if r.levelno >= logging.INFO
    ] == [(logging.INFO, "test is unavailable: Device is off")]

    # Not logged again while still unavailable
    caplog.clear()
    await crd.async_refresh()

    assert crd.last_update_success is False
    assert "test is unavailable" not in caplog.text


async def test_refresh_fail_unknown(
    crd: update_coordinator.DataUpdateCoordinator[int], caplog: pytest.LogCaptureFixture
) -> None:
    """Test raising unknown error."""
    await crd.async_refresh()

    crd.update_method = AsyncMock(side_effect=ValueError)

    await crd.async_refresh()

    assert crd.data == 1  # value from previous fetch
    assert crd.last_update_success is False
    assert "Unexpected error fetching test data" in caplog.text


@pytest.mark.parametrize(
    ("exception", "expected_exception"),
    [(OAuth2TokenRequestReauthError, ConfigEntryAuthFailed)],
)
async def test_oauth_token_request_refresh_errors(
    crd: update_coordinator.DataUpdateCoordinator[int],
    exception: type[OAuth2TokenRequestError],
    expected_exception: type[Exception],
) -> None:
    """Test OAuth2 token request errors are mapped during refresh."""
    request_info = Mock()
    request_info.real_url = "http://example.com/token"
    request_info.method = "POST"

    oauth_exception = exception(
        request_info=request_info,
        history=(),
        status=400,
        message="OAuth 2.0 token refresh failed",
        domain="domain",
    )

    crd.update_method = AsyncMock(side_effect=oauth_exception)

    with pytest.raises(expected_exception) as err:
        # Raise on auth failed, needs to be set
        await crd._async_refresh(raise_on_auth_failed=True)

    # Check thoroughly the chain
    assert isinstance(err.value, expected_exception)
    assert isinstance(err.value.__cause__, exception)
    assert isinstance(err.value.__cause__, OAuth2TokenRequestError)


@pytest.mark.parametrize(
    ("exception", "expected_exception"),
    [
        (OAuth2TokenRequestReauthError, ConfigEntryAuthFailed),
        (OAuth2TokenRequestError, ConfigEntryNotReady),
    ],
)
async def test_token_request_setup_errors(
    hass: HomeAssistant,
    exception: type[OAuth2TokenRequestError],
    expected_exception: type[Exception],
) -> None:
    """Test OAuth2 token request errors raised from setup."""
    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, "For testing, duh"
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)

    # Patch the underlying request info to raise ClientResponseError
    request_info = Mock()
    request_info.real_url = "http://example.com/token"
    request_info.method = "POST"
    oauth_exception = exception(
        request_info=request_info,
        history=(),
        status=400,
        message="OAuth 2.0 token refresh failed",
        domain="domain",
    )

    crd.setup_method = AsyncMock(side_effect=oauth_exception)

    with pytest.raises(expected_exception) as err:
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is False

    # Check thoroughly the chain
    assert isinstance(err.value, expected_exception)
    assert isinstance(err.value.__cause__, exception)
    assert isinstance(err.value.__cause__, OAuth2TokenRequestError)


async def test_refresh_no_update_method(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test raising error is no update method is provided."""
    await crd.async_refresh()

    crd.update_method = None

    with pytest.raises(NotImplementedError):
        await crd.async_refresh()


async def test_refresh_cancelled(
    hass: HomeAssistant,
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test that we don't swallow cancellation."""
    await crd.async_refresh()

    start = asyncio.Event()
    abort = asyncio.Event()

    async def _update() -> bool:
        start.set()
        await abort.wait()
        return True

    crd.update_method = _update
    crd.last_update_success = True

    task = hass.async_create_task(crd.async_refresh())
    await start.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    abort.set()
    assert crd.last_update_success is False


async def test_update_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test update interval works."""
    # Test we don't update without subscriber
    freezer.tick(crd.update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert crd.data is None

    # Add subscriber
    update_callback = Mock()
    unsub = crd.async_add_listener(update_callback)

    # Test twice we update with subscriber
    freezer.tick(crd.update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert crd.data == 1

    freezer.tick(crd.update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert crd.data == 2

    # Test removing listener
    unsub()

    freezer.tick(crd.update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Test we stop updating after we lose last subscriber
    assert crd.data == 2


async def test_update_interval_not_present(
    hass: HomeAssistant,
    crd_without_update_interval: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test update never happens with no update interval."""
    crd = crd_without_update_interval
    # Test we don't update without subscriber with no update interval
    async_fire_time_changed(hass, utcnow() + DEFAULT_UPDATE_INTERVAL)
    await hass.async_block_till_done()
    assert crd.data is None

    # Add subscriber
    update_callback = Mock()
    unsub = crd.async_add_listener(update_callback)

    # Test twice we don't update with subscriber with no update interval
    async_fire_time_changed(hass, utcnow() + DEFAULT_UPDATE_INTERVAL)
    await hass.async_block_till_done()
    assert crd.data is None

    async_fire_time_changed(hass, utcnow() + DEFAULT_UPDATE_INTERVAL)
    await hass.async_block_till_done()
    assert crd.data is None

    # Test removing listener
    unsub()

    async_fire_time_changed(hass, utcnow() + DEFAULT_UPDATE_INTERVAL)
    await hass.async_block_till_done()

    # Test we stop don't update after we lose last subscriber
    assert crd.data is None


async def test_update_locks(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test update interval works."""
    start = asyncio.Event()
    block = asyncio.Event()

    async def _update_method() -> int:
        start.set()
        await block.wait()
        block.clear()
        return 0

    crd.update_method = _update_method

    # Add subscriber
    update_callback = Mock()
    remove_callbacks = crd.async_add_listener(update_callback)

    assert crd.update_interval

    # Trigger timed update, ensure it is started
    freezer.tick(crd.update_interval)
    async_fire_time_changed(hass)
    await start.wait()
    start.clear()

    # Trigger direct update
    task = hass.async_create_background_task(crd.async_refresh(), "", eager_start=True)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)

    # Ensure it has not started
    assert not start.is_set()

    # Unblock interval update
    block.set()

    # Check that direct update starts
    await start.wait()
    start.clear()

    # Request update. This should not be blocking
    # since the lock is held, it should be queued
    await crd.async_request_refresh()
    assert not start.is_set()

    # Unblock second update
    block.set()
    # Check that task finishes
    await task

    # Check that queued update starts
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await start.wait()
    start.clear()

    # Unblock queued update
    block.set()

    # Remove callbacks to avoid lingering timers
    remove_callbacks()
    await crd.async_shutdown()


async def test_data_or_none(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test data_or_none before and after the first successful update."""
    assert crd.data_or_none is None

    await crd.async_refresh()
    assert crd.data_or_none == 1

    crd.update_method = AsyncMock(side_effect=update_coordinator.UpdateFailed)
    await crd.async_refresh()
    assert crd.last_update_success is False
    assert crd.data_or_none == 1


async def test_refresh_recover(
    crd: update_coordinator.DataUpdateCoordinator[int], caplog: pytest.LogCaptureFixture
) -> None:
    """Test recovery of freshing data."""
    crd.last_update_success = False

    await crd.async_refresh()

    assert crd.last_update_success is True
    assert "Fetching test data recovered" in caplog.text


async def test_coordinator_entity(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test the CoordinatorEntity class."""
    context = object()
    entity = update_coordinator.CoordinatorEntity(crd, context)

    assert entity.should_poll is False

    crd.last_update_success = False
    assert entity.available is False

    await entity.async_update()
    assert entity.available is True

    with patch(
        "homeassistant.helpers.entity.Entity.async_on_remove"
    ) as mock_async_on_remove:
        await entity.async_added_to_hass()

    mock_async_on_remove.assert_called_once()
    _on_remove_callback = mock_async_on_remove.call_args[0][0]

    # Verify we do not update if the entity is disabled
    crd.last_update_success = False
    with patch("homeassistant.helpers.entity.Entity.enabled", False):
        await entity.async_update()
    assert entity.available is False

    assert list(crd.async_contexts()) == [context]

    # Call remove callback to cleanup debouncer and avoid lingering timer
    assert len(crd._listeners) == 1
    _on_remove_callback()
    assert len(crd._listeners) == 0


async def test_async_set_updated_data(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test async_set_updated_data for update coordinator."""
    assert crd.data is None

    with patch.object(crd._debounced_refresh, "async_cancel") as mock_cancel:
        crd.async_set_updated_data(100)

        # Test we cancel any pending refresh
        assert len(mock_cancel.mock_calls) == 1

    # Test data got updated
    assert crd.data == 100
    assert crd.last_update_success is True

    # Make sure we didn't schedule a refresh because we have 0 listeners
    assert crd._unsub_refresh is None

    updates = []

    def update_callback():
        updates.append(crd.data)

    remove_callbacks = crd.async_add_listener(update_callback)
    crd.async_set_updated_data(200)
    assert updates == [200]
    assert crd._unsub_refresh is not None

    old_refresh = crd._unsub_refresh

    crd.async_set_updated_data(300)
    # We have created a new refresh listener
    assert crd._unsub_refresh is not old_refresh

    # Remove callbacks to avoid lingering timers
    remove_callbacks()


async def test_stop_refresh_on_ha_stop(
    hass: HomeAssistant, crd: update_coordinator.DataUpdateCoordinator[int]
) -> None:
    """Test no update interval refresh when Home Assistant is stopping."""
    # Add subscriber
    update_callback = Mock()
    crd.async_add_listener(update_callback)

    update_interval = crd.update_interval

    # Test we update with subscriber
    async_fire_time_changed(hass, utcnow() + update_interval)
    await hass.async_block_till_done()
    assert crd.data == 1

    # Fire Home Assistant stop event
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    hass.set_state(CoreState.stopping)
    await hass.async_block_till_done()

    # Make sure no update with subscriber after stop event
    async_fire_time_changed(hass, utcnow() + update_interval)
    await hass.async_block_till_done()
    assert crd.data == 1

    # Ensure we can still manually refresh after stop
    await crd.async_refresh()
    assert crd.data == 2

    # ...and that the manual refresh doesn't setup another scheduled refresh
    async_fire_time_changed(hass, utcnow() + update_interval)
    await hass.async_block_till_done()
    assert crd.data == 2


async def test_no_refresh_after_ha_close(
    hass: HomeAssistant, crd: update_coordinator.DataUpdateCoordinator[int]
) -> None:
    """Test a pending refresh does not fire once Home Assistant has closed."""
    crd.async_add_listener(Mock())

    async_fire_time_changed(hass, utcnow() + crd.update_interval)
    await hass.async_block_till_done()
    assert crd.data == 1

    await hass.async_stop()

    # Shared resources like the aiohttp session are closed at this point
    async_fire_time_changed(hass, utcnow() + crd.update_interval * 2)
    await hass.async_block_till_done()
    assert crd.data == 1


@pytest.mark.parametrize(
    ("debouncer_factory", "calls_at_stop"),
    [
        pytest.param(
            lambda hass: Debouncer(hass, _LOGGER, cooldown=0.35, immediate=False),
            0,
            id="delayed",
        ),
        pytest.param(lambda hass: None, 1, id="default"),
    ],
)
async def test_no_requested_refresh_after_ha_close(
    hass: HomeAssistant,
    debouncer_factory: Callable[
        [HomeAssistant], Debouncer[Coroutine[Any, Any, None]] | None
    ],
    calls_at_stop: int,
) -> None:
    """Test a debounced refresh request does not fire once Home Assistant closed."""
    calls = 0

    async def refresh() -> int:
        nonlocal calls
        calls += 1
        return calls

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass,
        _LOGGER,
        config_entry=None,
        name="test",
        update_method=refresh,
        update_interval=DEFAULT_UPDATE_INTERVAL,
        request_refresh_debouncer=debouncer_factory(hass),
    )
    crd.async_add_listener(Mock())

    await crd.async_request_refresh()
    await crd.async_request_refresh()
    await hass.async_stop()
    assert calls == calls_at_stop

    async_fire_time_changed(hass, utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert calls == calls_at_stop


async def test_no_refresh_rescheduled_after_ha_close(hass: HomeAssistant) -> None:
    """Test a refresh cancelled at close doesn't poll during or after close."""
    calls = 0
    update_started = asyncio.Event()

    async def refresh() -> int:
        nonlocal calls
        calls += 1
        update_started.set()
        await asyncio.Event().wait()
        return calls

    async def slow_close(_: Event) -> None:
        await asyncio.sleep(0.05)
        async_fire_time_changed(hass, utcnow() + DEFAULT_UPDATE_INTERVAL * 2)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, slow_close)

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass,
        _LOGGER,
        config_entry=None,
        name="test",
        update_method=refresh,
        update_interval=DEFAULT_UPDATE_INTERVAL,
        request_refresh_debouncer=Debouncer(
            hass, _LOGGER, cooldown=0.35, immediate=False
        ),
    )
    crd.async_add_listener(Mock())

    await crd.async_request_refresh()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=1))
    await update_started.wait()
    assert calls == 1

    await hass.async_stop()

    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert calls == 1


@pytest.mark.parametrize(
    "err_msg",
    [
        *KNOWN_ERRORS,
        (Exception(), Exception, "Unknown exception"),
    ],
)
@pytest.mark.parametrize(
    "method",
    ["update_method", "setup_method"],
)
async def test_async_config_entry_first_refresh_failure(
    hass: HomeAssistant,
    err_msg: tuple[Exception, type[Exception], str],
    method: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_config_entry_first_refresh raises ConfigEntryNotReady on failure.

    Verify we do not log the exception since raising ConfigEntryNotReady
    will be caught by config_entries.async_setup which will log it with
    a decreasing level of logging once the first message is logged.
    """
    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, None
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    setattr(crd, method, AsyncMock(side_effect=err_msg[0]))

    with pytest.raises(ConfigEntryNotReady):
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is False
    assert isinstance(crd.last_exception, err_msg[1])
    assert err_msg[2] not in caplog.text


@pytest.mark.parametrize(
    "err_msg",
    [
        (ConfigEntryError(), ConfigEntryError, "Config entry error"),
        (ConfigEntryAuthFailed(), ConfigEntryAuthFailed, "Config entry error"),
    ],
)
@pytest.mark.parametrize(
    "method",
    ["update_method", "setup_method"],
)
async def test_async_config_entry_first_refresh_failure_passed_through(
    hass: HomeAssistant,
    err_msg: tuple[Exception, type[Exception], str],
    method: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test first refresh passes through ConfigEntryError and ConfigEntryAuthFailed.

    Verify we do not log the exception since it
    will be caught by config_entries.async_setup which will log it with
    a decreasing level of logging once the first message is logged.
    """
    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, None
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    setattr(crd, method, AsyncMock(side_effect=err_msg[0]))

    with pytest.raises(err_msg[1]):
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is False
    assert isinstance(crd.last_exception, err_msg[1])
    assert err_msg[2] not in caplog.text


@pytest.mark.parametrize(
    "method",
    ["update_method", "setup_method"],
)
async def test_async_config_entry_first_refresh_not_ready(
    hass: HomeAssistant,
    method: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test ConfigEntryNotReady is treated as a recoverable error."""

    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, None
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    setattr(crd, method, AsyncMock(side_effect=ConfigEntryNotReady("Not ready")))

    with pytest.raises(ConfigEntryNotReady):
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is False
    assert isinstance(crd.last_exception, ConfigEntryNotReady)
    assert "Unexpected error fetching test data" not in caplog.text


@pytest.mark.parametrize(
    (
        "cause",
        "expected_translation_domain",
        "expected_translation_key",
        "expected_translation_placeholders",
    ),
    [
        pytest.param(
            update_coordinator.UpdateFailed(
                translation_domain="test",
                translation_key="update_failed_key",
                translation_placeholders={"key": "value"},
            ),
            "test",
            "update_failed_key",
            {"key": "value"},
            id="update_failed_with_translation_attrs",
        ),
        pytest.param(
            Exception("boom"),
            None,
            None,
            None,
            id="plain_exception_no_translation_attrs",
        ),
        pytest.param(
            update_coordinator.UpdateFailed("boom"),
            None,
            None,
            None,
            id="update_failed_without_translation_attrs",
        ),
        pytest.param(
            TimeoutError(),
            "homeassistant",
            "update_failed_timeout",
            None,
            id="timeout",
        ),
        pytest.param(
            requests.exceptions.Timeout(),
            "homeassistant",
            "update_failed_timeout",
            None,
            id="requests_timeout",
        ),
        pytest.param(
            urllib.error.URLError("timed out"),
            "homeassistant",
            "update_failed_timeout",
            None,
            id="urllib_timeout",
        ),
        pytest.param(
            urllib.error.URLError(TimeoutError("timed out")),
            "homeassistant",
            "update_failed_timeout",
            None,
            id="urllib_wrapped_timeout",
        ),
        pytest.param(
            aiohttp.ServerTimeoutError(),
            "homeassistant",
            "update_failed_timeout",
            None,
            id="aiohttp_timeout",
        ),
        pytest.param(
            aiohttp.ClientError(),
            "homeassistant",
            "update_failed",
            None,
            id="aiohttp_client_error",
        ),
        pytest.param(
            requests.exceptions.RequestException(),
            "homeassistant",
            "update_failed",
            None,
            id="requests_error",
        ),
        pytest.param(
            urllib.error.URLError("something"),
            "homeassistant",
            "update_failed",
            None,
            id="urllib_error",
        ),
    ],
)
@pytest.mark.parametrize(
    "method",
    ["update_method", "setup_method"],
)
async def test_async_config_entry_first_refresh_translation_key_propagation(
    hass: HomeAssistant,
    cause: Exception,
    expected_translation_domain: str | None,
    expected_translation_key: str | None,
    expected_translation_placeholders: dict[str, str] | None,
    method: str,
) -> None:
    """Test the translation attributes of the ConfigEntryNotReady raised on failure.

    They come from the cause, or from core for errors the coordinator handles.
    """
    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, None
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    setattr(crd, method, AsyncMock(side_effect=cause))

    with pytest.raises(ConfigEntryNotReady) as exc_info:
        await crd.async_config_entry_first_refresh()

    assert exc_info.value.translation_domain == expected_translation_domain
    assert exc_info.value.translation_key == expected_translation_key
    assert exc_info.value.translation_placeholders == expected_translation_placeholders


@pytest.mark.parametrize(
    ("cause", "expected_retry_after"),
    [
        pytest.param(
            update_coordinator.UpdateFailed(retry_after=60),
            60,
            id="update_failed",
        ),
        pytest.param(
            ConfigEntryNotReady(retry_after=120),
            120,
            id="config_entry_not_ready",
        ),
        pytest.param(
            update_coordinator.UpdateFailed(),
            None,
            id="update_failed_without_retry_after",
        ),
        pytest.param(Exception("boom"), None, id="plain_exception"),
    ],
)
@pytest.mark.parametrize(
    "method",
    ["update_method", "setup_method"],
)
async def test_async_config_entry_first_refresh_retry_after_propagation(
    hass: HomeAssistant,
    cause: Exception,
    expected_retry_after: float | None,
    method: str,
) -> None:
    """Test that retry_after from the cause is propagated to ConfigEntryNotReady."""
    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, None
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    setattr(crd, method, AsyncMock(side_effect=cause))

    with pytest.raises(ConfigEntryNotReady) as exc_info:
        await crd.async_config_entry_first_refresh()

    assert exc_info.value.retry_after == expected_retry_after


async def test_async_config_entry_first_refresh_success(hass: HomeAssistant) -> None:
    """Test first refresh successfully."""
    entry = MockConfigEntry()
    entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, None
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    crd.setup_method = AsyncMock()
    await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is True
    crd.setup_method.assert_called_once()


async def test_async_config_entry_first_refresh_invalid_state(
    hass: HomeAssistant,
) -> None:
    """Test first refresh fails due to invalid state."""
    entry = MockConfigEntry()
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    crd.setup_method = AsyncMock()
    with pytest.raises(
        config_entries.ConfigEntryError,
        match=(
            "`async_config_entry_first_refresh` called when"
            " config entry state is"
            " ConfigEntryState.NOT_LOADED, but should only"
            " be called in state"
            " ConfigEntryState.SETUP_IN_PROGRESS"
        ),
    ):
        await crd.async_config_entry_first_refresh()

    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED

    assert crd.last_update_success is True
    crd.setup_method.assert_not_called()


@pytest.mark.usefixtures("mock_integration_frame")
async def test_async_config_entry_first_refresh_invalid_state_in_integration(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test first refresh fails, because of wrong state."""
    entry = MockConfigEntry()
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    crd.setup_method = AsyncMock()

    with pytest.raises(
        config_entries.ConfigEntryError,
        match=(
            "`async_config_entry_first_refresh` called when"
            " config entry state is"
            " ConfigEntryState.NOT_LOADED, but should only"
            " be called in state"
            " ConfigEntryState.SETUP_IN_PROGRESS"
        ),
    ):
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is True
    crd.setup_method.assert_not_called()


async def test_async_config_entry_first_refresh_no_entry(hass: HomeAssistant) -> None:
    """Test first refresh successfully."""
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, None)
    crd.setup_method = AsyncMock()
    with pytest.raises(
        ConfigEntryError,
        match="Detected code that uses `async_config_entry_first_refresh`,"
        " which is only supported for coordinators with a config entry",
    ):
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is True
    crd.setup_method.assert_not_called()


async def test_not_schedule_refresh_if_system_option_disable_polling(
    hass: HomeAssistant,
) -> None:
    """Test we do not schedule a refresh if disable polling in config entry."""
    entry = MockConfigEntry(pref_disable_polling=True)
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    crd.async_add_listener(lambda: None)
    assert crd._unsub_refresh is None


async def test_async_set_update_error(
    crd: update_coordinator.DataUpdateCoordinator[int], caplog: pytest.LogCaptureFixture
) -> None:
    """Test manually setting an update failure."""
    update_callback = Mock()
    remove_callbacks = crd.async_add_listener(update_callback)

    crd.async_set_update_error(aiohttp.ClientError("Client Failure #1"))
    assert crd.last_update_success is False
    assert "Client Failure #1" in caplog.text
    update_callback.assert_called_once()
    update_callback.reset_mock()

    # Additional failure does not log or change state
    crd.async_set_update_error(aiohttp.ClientError("Client Failure #2"))
    assert crd.last_update_success is False
    assert "Client Failure #2" not in caplog.text
    update_callback.assert_not_called()
    update_callback.reset_mock()

    crd.async_set_updated_data(200)
    assert crd.last_update_success is True
    update_callback.assert_called_once()
    update_callback.reset_mock()

    crd.async_set_update_error(aiohttp.ClientError("Client Failure #3"))
    assert crd.last_update_success is False
    assert "Client Failure #2" not in caplog.text
    update_callback.assert_called_once()

    # Remove callbacks to avoid lingering timers
    remove_callbacks()


async def test_only_callback_on_change_when_always_update_is_false(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test no callback unless data actually changed (always_update=False)."""
    update_callback = Mock()
    crd.always_update = False
    remove_callbacks = crd.async_add_listener(update_callback)
    mocked_data = None
    mocked_exception = None

    async def _update_method() -> int:
        nonlocal mocked_data
        nonlocal mocked_exception
        if mocked_exception is not None:
            raise mocked_exception
        return mocked_data

    crd.update_method = _update_method

    mocked_data = {"a": 1}
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    mocked_data = {"a": 1}
    await crd.async_refresh()
    update_callback.assert_not_called()
    update_callback.reset_mock()

    mocked_data = None
    mocked_exception = aiohttp.ClientError("Client Failure #1")
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    mocked_data = None
    mocked_exception = aiohttp.ClientError("Client Failure #1")
    await crd.async_refresh()
    update_callback.assert_not_called()
    update_callback.reset_mock()

    mocked_exception = None
    mocked_data = {"a": 1}
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    mocked_data = {"a": 1}
    await crd.async_refresh()
    update_callback.assert_not_called()
    update_callback.reset_mock()

    mocked_data = {"a": 2}
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    mocked_data = {"a": 2}
    await crd.async_refresh()
    update_callback.assert_not_called()
    update_callback.reset_mock()

    mocked_data = {"a": 2, "b": 3}
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    remove_callbacks()


async def test_always_callback_when_always_update_is_true(
    crd: update_coordinator.DataUpdateCoordinator[int],
) -> None:
    """Test we callback listeners even with same data (always_update=True)."""
    update_callback = Mock()
    remove_callbacks = crd.async_add_listener(update_callback)
    mocked_data = None
    mocked_exception = None

    async def _update_method() -> int:
        nonlocal mocked_data
        nonlocal mocked_exception
        if mocked_exception is not None:
            raise mocked_exception
        return mocked_data

    crd.update_method = _update_method

    mocked_data = {"a": 1}
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    mocked_data = {"a": 1}
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    # But still don't fire it if we are only getting
    # failure over and over
    mocked_data = None
    mocked_exception = aiohttp.ClientError("Client Failure #1")
    await crd.async_refresh()
    update_callback.assert_called_once()
    update_callback.reset_mock()

    mocked_data = None
    mocked_exception = aiohttp.ClientError("Client Failure #1")
    await crd.async_refresh()
    update_callback.assert_not_called()
    update_callback.reset_mock()

    remove_callbacks()


async def test_timestamp_date_update_coordinator(hass: HomeAssistant) -> None:
    """Test last_update_success_time is set before calling listeners."""
    last_update_success_times: list[datetime | None] = []

    async def refresh() -> int:
        return 1

    crd = update_coordinator.TimestampDataUpdateCoordinator[int](
        hass,
        _LOGGER,
        config_entry=None,
        name="test",
        update_method=refresh,
        update_interval=timedelta(seconds=10),
    )

    @callback
    def listener():
        last_update_success_times.append(crd.last_update_success_time)

    unsub = crd.async_add_listener(listener)

    await crd.async_refresh()

    assert len(last_update_success_times) == 1
    # Ensure the time is set before the listener is called
    assert last_update_success_times != [None]

    unsub()
    await crd.async_refresh()
    assert len(last_update_success_times) == 1


@pytest.mark.parametrize(
    "integration_frame_path", ["homeassistant/components/my_integration"]
)
@pytest.mark.usefixtures("mock_integration_frame")
async def test_config_entry(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test behavior of coordinator.entry."""
    entry = MockConfigEntry()

    # Explicit None is OK
    crd = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, name="test", config_entry=None
    )
    assert crd.config_entry is None
    assert (
        "Detected that integration 'my_integration' relies on ContextVar"
        not in caplog.text
    )

    # Explicit entry is OK
    caplog.clear()
    crd = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, name="test", config_entry=entry
    )
    assert crd.config_entry is entry
    assert (
        "Detected that integration 'my_integration' relies on ContextVar"
        not in caplog.text
    )

    # Explicit entry different from ContextVar not recommended, but should work
    another_entry = MockConfigEntry()
    caplog.clear()
    crd = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, name="test", config_entry=another_entry
    )
    assert crd.config_entry is another_entry
    assert (
        "Detected that integration 'my_integration' relies on ContextVar"
        not in caplog.text
    )

    # Default without context should raise
    caplog.clear()
    crd = None
    with pytest.raises(
        RuntimeError,
        match=(
            "Detected that integration 'my_integration' relies on ContextVar, "
            "but should pass the config entry explicitly."
        ),
    ):
        crd = update_coordinator.DataUpdateCoordinator[int](hass, _LOGGER, name="test")
    assert crd is None

    # Default with context should raise
    caplog.clear()
    frame._REPORTED_INTEGRATIONS.clear()
    config_entries.current_entry.set(entry)
    with pytest.raises(
        RuntimeError,
        match=(
            "Detected that integration 'my_integration' relies on ContextVar, "
            "but should pass the config entry explicitly."
        ),
    ):
        crd = update_coordinator.DataUpdateCoordinator[int](hass, _LOGGER, name="test")
    assert crd is None


@pytest.mark.parametrize("integration_frame_path", ["custom_components/my_integration"])
@pytest.mark.usefixtures("hass", "mock_integration_frame")
async def test_config_entry_custom_integration(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test behavior of coordinator.entry for custom integrations."""
    entry = MockConfigEntry(domain="custom_integration")

    # Default without context should be None
    crd = update_coordinator.DataUpdateCoordinator[int](hass, _LOGGER, name="test")

    assert crd.config_entry is None
    # Should not log any warnings about ContextVar usage for custom integrations
    frame_records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.helpers.frame"
        and record.levelno >= logging.WARNING
    ]
    assert len(frame_records) == 0

    # Explicit None is OK
    caplog.clear()

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, name="test", config_entry=None
    )

    assert crd.config_entry is None
    assert (
        "Detected that integration 'my_integration' relies on ContextVar"
        not in caplog.text
    )

    # Explicit entry is OK
    caplog.clear()

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, name="test", config_entry=entry
    )

    assert crd.config_entry is entry
    frame_records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.helpers.frame"
        and record.levelno >= logging.WARNING
    ]
    assert len(frame_records) == 0

    # set ContextVar
    config_entries.current_entry.set(entry)

    # Default with ContextVar should match the ContextVar
    caplog.clear()

    crd = update_coordinator.DataUpdateCoordinator[int](hass, _LOGGER, name="test")

    assert crd.config_entry is entry
    frame_records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.helpers.frame"
        and record.levelno >= logging.WARNING
    ]
    assert len(frame_records) == 0

    # Explicit entry different from ContextVar not recommended, but should work
    another_entry = MockConfigEntry()
    caplog.clear()

    crd = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, name="test", config_entry=another_entry
    )

    assert crd.config_entry is another_entry
    frame_records = [
        record
        for record in caplog.records
        if record.name == "homeassistant.helpers.frame"
        and record.levelno >= logging.WARNING
    ]
    assert len(frame_records) == 0


async def test_listener_unsubscribe_releases_coordinator(hass: HomeAssistant) -> None:
    """Test listener subscribe/unsubscribe releases parent class.

    See https://github.com/home-assistant/core/issues/137237
    And https://github.com/home-assistant/core/pull/137338
    """

    class Subscriber:
        _unsub: CALLBACK_TYPE | None = None

        def start_listen(
            self, coordinator: update_coordinator.DataUpdateCoordinator
        ) -> None:
            self._unsub = coordinator.async_add_listener(lambda: None)

        def stop_listen(self) -> None:
            self._unsub()
            self._unsub = None

    coordinator = update_coordinator.DataUpdateCoordinator[int](
        hass, _LOGGER, config_entry=None, name="test"
    )
    subscriber = Subscriber()
    subscriber.start_listen(coordinator)

    # Keep weak reference to the coordinator
    weak_ref = weakref.ref(coordinator)
    assert weak_ref() is not None

    # Unload the subscriber, then shutdown the coordinator
    subscriber.stop_listen()
    await coordinator.async_shutdown()
    del coordinator

    # Ensure the coordinator is released
    assert weak_ref() is None


@pytest.mark.parametrize(
    ("exc", "expected_exception", "message"),
    [
        *KNOWN_ERRORS,
        (Exception(), Exception, "Unknown exception"),
        (
            update_coordinator.UpdateFailed(retry_after=60),
            update_coordinator.UpdateFailed,
            "Error fetching test data",
        ),
    ],
)
@pytest.mark.parametrize(
    "method",
    ["update_method", "setup_method"],
)
async def test_update_failed_retry_after(
    hass: HomeAssistant,
    exc: Exception,
    expected_exception: type[Exception],
    message: str,
    method: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_config_entry_first_refresh raises ConfigEntryNotReady on failure.

    Verify we do not log the exception since raising ConfigEntryNotReady
    will be caught by config_entries.async_setup which will log it with
    a decreasing level of logging once the first message is logged.
    """
    entry = MockConfigEntry()
    entry.mock_state(
        hass,
        config_entries.ConfigEntryState.SETUP_IN_PROGRESS,
    )
    crd = get_crd(hass, DEFAULT_UPDATE_INTERVAL, entry)
    setattr(crd, method, AsyncMock(side_effect=exc))

    with pytest.raises(ConfigEntryNotReady):
        await crd.async_config_entry_first_refresh()

    assert crd.last_update_success is False
    assert isinstance(crd.last_exception, expected_exception)
    assert message not in caplog.text

    # Only to check the retry_after wasn't hit
    assert crd._retry_after is None


@pytest.mark.parametrize(
    ("exc", "expected_exception", "message"),
    [
        (
            update_coordinator.UpdateFailed(retry_after=60),
            update_coordinator.UpdateFailed,
            "Error fetching test data",
        ),
    ],
)
async def test_refresh_known_errors_retry_after(
    exc: update_coordinator.UpdateFailed,
    expected_exception: type[Exception],
    message: str,
    crd: update_coordinator.DataUpdateCoordinator[int],
    caplog: pytest.LogCaptureFixture,
    hass: HomeAssistant,
) -> None:
    """Test raising known errors, this time with retry_after."""
    unsub = crd.async_add_listener(lambda: None)

    crd.update_method = AsyncMock(side_effect=exc)

    with (
        patch.object(hass.loop, "time", return_value=1_000.0),
        patch.object(hass.loop, "call_at") as mock_call_at,
    ):
        await crd.async_refresh()

        assert crd.data is None
        assert crd.last_update_success is False
        assert isinstance(crd.last_exception, expected_exception)
        assert message in caplog.text

        when = mock_call_at.call_args[0][0]

        expected = 1_000.0 + crd._microsecond + exc.retry_after
        assert abs(when - expected) < 0.005, (when, expected)

        assert crd._retry_after is None

        # Next schedule should fall back to regular update_interval
        mock_call_at.reset_mock()
        crd._schedule_refresh()
        when2 = mock_call_at.call_args[0][0]
        expected_cancelled = (
            1_000.0 + crd._microsecond + crd.update_interval.total_seconds()
        )
        assert abs(when2 - expected_cancelled) < 0.005, (when2, expected_cancelled)

    unsub()
    crd._unschedule_refresh()


async def test_callbacks_does_not_stop_coordinator(
    crd: update_coordinator.DataUpdateCoordinator[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test async_refresh for update coordinator."""

    update_1 = Mock()
    update_2 = Mock()

    crd.async_add_listener(update_1)
    crd.async_add_listener(update_2)
    await crd.async_refresh()
    assert update_1.call_count == 1
    assert update_2.call_count == 1
    assert crd.last_update_success is True

    # Trigger exception in callback
    update_1.side_effect = Exception("Failure in callback")
    caplog.clear()
    await crd.async_refresh()
    assert any(
        message.startswith("Unexpected error updating listener ")
        for message in caplog.messages
    )

    # All callbacks should still have been called
    assert update_1.call_count == 2
    assert update_2.call_count == 2
    assert crd.last_update_success is True

    await crd.async_shutdown()


RESTORE_KEY = "test_restore_coordinator"
# Scope used for coordinators created without a config entry
RESTORE_DOMAIN = "test_domain"


@pytest.fixture
def restore_entry() -> MockConfigEntry:
    """Config entry for the restore coordinator under test."""
    return MockConfigEntry()


async def set_stored_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entry: MockConfigEntry | None,
    data: Any,
    version: int = 1,
) -> None:
    """Seed the restore coordinator store and load it, as bootstrap would."""
    if entry is not None:
        store_data = make_store_data(
            entries={entry.entry_id: {RESTORE_KEY: data}},
            version=version,
            last_seen=utcnow().timestamp(),
        )
    else:
        store_data = make_store_data(
            domains={RESTORE_DOMAIN: {RESTORE_KEY: data}},
            version=version,
            last_seen=utcnow().timestamp(),
        )
    hass_storage[restore_state.RESTORE_STORAGE_KEY] = {
        "version": 1,
        "data": store_data,
    }
    await restore_state.async_load(hass)


def make_store_data(
    *,
    entries: dict[str, dict[str, Any]] | None = None,
    domains: dict[str, dict[str, Any]] | None = None,
    version: int = 1,
    last_seen: float | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Return the restore coordinator store data for the given scopes.

    Each scope maps a storage key to the data, which is stored under version.
    last_seen is left out unless given, to compare with get_saved_store_data.
    """
    item: dict[str, Any] = {"version": version}
    if last_seen is not None:
        item["last_seen"] = last_seen
    return {
        bucket: {
            scope_id: {
                storage_key: {**item, "data": data}
                for storage_key, data in scope_data.items()
            }
            for scope_id, scope_data in (scopes or {}).items()
        }
        for bucket, scopes in (
            (restore_state.RESTORE_SCOPE_CONFIG_ENTRIES, entries),
            (restore_state.RESTORE_SCOPE_DOMAINS, domains),
        )
    }


def get_saved_store_data(
    hass_storage: dict[str, Any],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Return the saved restore coordinator store data, without last seen times."""
    return {
        bucket: {
            scope_id: {
                storage_key: {
                    key: value for key, value in item.items() if key != "last_seen"
                }
                for storage_key, item in scope_data.items()
            }
            for scope_id, scope_data in scopes.items()
        }
        for bucket, scopes in hass_storage[restore_state.RESTORE_STORAGE_KEY][
            "data"
        ].items()
    }


def get_stored_item(
    hass_storage: dict[str, Any], entry: MockConfigEntry
) -> dict[str, Any]:
    """Return the stored version and data of the coordinator under test."""
    return get_saved_store_data(hass_storage)[
        restore_state.RESTORE_SCOPE_CONFIG_ENTRIES
    ][entry.entry_id][RESTORE_KEY]


def get_stored_data(hass_storage: dict[str, Any], entry: MockConfigEntry) -> Any:
    """Return the stored data of the coordinator under test."""
    return get_stored_item(hass_storage, entry)["data"]


async def flush_restore_store(hass: HomeAssistant) -> None:
    """Save the data of all restore coordinators that changed."""
    await restore_state._async_get_restore_store_manager(hass).async_dump()
    # A dump scheduled by a removal may still be writing
    await hass.async_block_till_done()


def get_restore_crd(
    hass: HomeAssistant,
    *,
    config_entry: config_entries.ConfigEntry | None,
    domain: str | None = None,
    storage_key: str = RESTORE_KEY,
    update_method: Callable[[], Awaitable[Any]] | None = None,
) -> update_coordinator.RestoreDataUpdateCoordinator[Any]:
    """Make a restore coordinator with its config entry ready for first refresh."""
    if config_entry is not None:
        config_entry._async_set_state(
            hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, "For testing"
        )
    return update_coordinator.RestoreDataUpdateCoordinator[Any](
        hass,
        _LOGGER,
        config_entry=config_entry,
        domain=domain,
        name="test",
        storage_key=storage_key,
        update_method=update_method,
    )


async def test_restore_on_first_refresh(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test stored data is restored on creation, before the first fetch runs."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    seen: list[Any] = []

    async def update_method() -> dict[str, Any]:
        seen.append(crd.data)
        return {"value": "fetched"}

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)
    await crd.async_config_entry_first_refresh()

    # Data was restored on creation, so it was already available to the first fetch
    assert seen == [{"value": "stored"}]
    # The fetch result overlays the restored data
    assert crd.data == {"value": "fetched"}

    await flush_restore_store(hass)


async def test_setup_method_data_not_overwritten_by_restore(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test data loaded by setup_method is not clobbered by restored data."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    seen: list[Any] = []

    async def setup_method() -> None:
        crd.data = {"value": "setup"}

    async def update_method() -> dict[str, Any]:
        seen.append(crd.data)
        return crd.data

    crd: update_coordinator.RestoreDataUpdateCoordinator[Any] = (
        update_coordinator.RestoreDataUpdateCoordinator(
            hass,
            _LOGGER,
            config_entry=restore_entry,
            name="test",
            storage_key=RESTORE_KEY,
            setup_method=setup_method,
            update_method=update_method,
        )
    )
    restore_entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, "For testing"
    )
    await crd.async_config_entry_first_refresh()

    # setup_method's data was available to the first fetch, unclobbered by restore
    assert seen == [{"value": "setup"}]
    assert crd.data == {"value": "setup"}

    await flush_restore_store(hass)


async def test_no_stored_data(hass: HomeAssistant) -> None:
    """Test the first refresh works when nothing was stored."""

    async def update_method() -> dict[str, Any]:
        return {"value": "fetched"}

    crd = get_restore_crd(
        hass, config_entry=MockConfigEntry(), update_method=update_method
    )
    await crd.async_config_entry_first_refresh()

    assert crd.data == {"value": "fetched"}
    assert crd.last_update_success is True

    await flush_restore_store(hass)


async def test_persist_after_successful_refresh(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test data is written to storage after a successful refresh."""

    async def update_method() -> dict[str, Any]:
        return {"value": "fetched"}

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)
    await crd.async_config_entry_first_refresh()
    await flush_restore_store(hass)

    assert get_stored_data(hass_storage, restore_entry) == {"value": "fetched"}


async def test_no_persist_on_failed_refresh(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a failed refresh does not overwrite previously stored good data."""
    fail = False

    async def update_method() -> dict[str, Any]:
        if fail:
            raise update_coordinator.UpdateFailed("boom")
        return {"value": "good"}

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)
    await crd.async_config_entry_first_refresh()
    await flush_restore_store(hass)
    assert get_stored_data(hass_storage, restore_entry) == {"value": "good"}

    fail = True
    await crd.async_refresh()
    assert crd.last_update_success is False
    await flush_restore_store(hass)

    # The previous good payload is still on disk, not overwritten or deleted
    assert get_stored_data(hass_storage, restore_entry) == {"value": "good"}


async def test_persist_on_async_set_updated_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test pushing data via async_set_updated_data persists it."""
    crd = get_restore_crd(hass, config_entry=restore_entry)

    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)

    assert get_stored_data(hass_storage, restore_entry) == {"value": "pushed"}


async def test_save_preserves_other_stored_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test saving does not lose data stored for other config entries."""
    other_entry = MockConfigEntry()
    await set_stored_data(hass, hass_storage, other_entry, {"value": "other"})

    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={
            other_entry.entry_id: {RESTORE_KEY: {"value": "other"}},
            restore_entry.entry_id: {RESTORE_KEY: {"value": "pushed"}},
        }
    )


@pytest.mark.parametrize(
    "stored",
    [[], {}],
    ids=["empty_list", "empty_dict"],
)
async def test_restore_falsy_but_valid(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
    stored: list[Any] | dict[str, Any],
) -> None:
    """Test falsy-but-valid stored payloads are restored."""
    await set_stored_data(hass, hass_storage, restore_entry, stored)
    seen: list[Any] = []

    async def update_method() -> dict[str, Any]:
        seen.append(crd.data)
        return {"value": "fetched"}

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)
    await crd.async_config_entry_first_refresh()

    assert seen == [stored]

    await flush_restore_store(hass)


async def test_generic_non_dict_roundtrip(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a coordinator with a non-dict generic data type round-trips."""
    payload = [{"id": 1, "temperature": 21.5, "on": True, "note": None}, {"id": 2}]

    crd1: update_coordinator.RestoreDataUpdateCoordinator[list[dict[str, Any]]] = (
        update_coordinator.RestoreDataUpdateCoordinator(
            hass,
            _LOGGER,
            config_entry=restore_entry,
            name="test",
            storage_key=RESTORE_KEY,
        )
    )
    crd1.async_set_updated_data(payload)
    await flush_restore_store(hass)
    assert get_stored_data(hass_storage, restore_entry) == payload

    # Simulate a reload: the old coordinator is shut down, freeing its storage
    # key, before a new coordinator for the same config entry and storage key
    # restores the stored list
    await crd1.async_shutdown()
    seen: list[Any] = []

    async def update_method() -> list[dict[str, Any]]:
        seen.append(crd2.data)
        return [{"id": 3}]

    crd2 = get_restore_crd(
        hass, config_entry=restore_entry, update_method=update_method
    )
    await crd2.async_config_entry_first_refresh()

    assert seen == [payload]

    await flush_restore_store(hass)


async def test_load_error_not_fatal(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failure to load the store is logged and starts with no stored data."""
    with patch(
        "homeassistant.helpers.restore_state.Store.async_load",
        side_effect=HomeAssistantError,
    ):
        await restore_state.async_load(hass)

    assert "Error loading restore coordinator data" in caplog.text
    assert get_restore_crd(hass, config_entry=restore_entry).data is None


async def test_load_unsupported_version_raises(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a store written by a newer version is not discarded on load."""
    hass_storage[restore_state.RESTORE_STORAGE_KEY] = {
        "version": restore_state.RESTORE_STORAGE_VERSION + 1,
        "data": make_store_data(),
    }

    with pytest.raises(UnsupportedStorageVersionError):
        await restore_state.async_load(hass)


async def test_coordinators_share_single_store(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test multiple coordinators persist into the single shared store."""
    other_entry = MockConfigEntry()

    async def update_method_1() -> dict[str, Any]:
        return {"value": "first"}

    async def update_method_2() -> dict[str, Any]:
        return {"value": "second"}

    async def update_method_3() -> dict[str, Any]:
        return {"value": "third"}

    crd1 = get_restore_crd(
        hass, config_entry=restore_entry, update_method=update_method_1
    )
    crd2 = get_restore_crd(
        hass,
        config_entry=restore_entry,
        storage_key="other_key",
        update_method=update_method_2,
    )
    crd3 = get_restore_crd(
        hass, config_entry=other_entry, update_method=update_method_3
    )
    await crd1.async_config_entry_first_refresh()
    await crd2.async_config_entry_first_refresh()
    await crd3.async_config_entry_first_refresh()
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={
            restore_entry.entry_id: {
                RESTORE_KEY: {"value": "first"},
                "other_key": {"value": "second"},
            },
            other_entry.entry_id: {RESTORE_KEY: {"value": "third"}},
        }
    )


async def test_config_entry_and_domain_scopes_disjoint(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test an entry id equal to a domain does not share that domain's scope."""
    entry = MockConfigEntry(entry_id=RESTORE_DOMAIN)
    entry_crd = get_restore_crd(hass, config_entry=entry)
    # Does not raise, the domain scope is separate from the config entry scope
    domain_crd = get_restore_crd(hass, config_entry=None, domain=RESTORE_DOMAIN)

    entry_crd.async_set_updated_data({"value": "entry"})
    domain_crd.async_set_updated_data({"value": "domain"})
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "entry"}}},
        domains={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "domain"}}},
    )


async def test_duplicate_storage_key_raises(
    hass: HomeAssistant, restore_entry: MockConfigEntry
) -> None:
    """Test creating a second coordinator with the same key raises."""
    crd = get_restore_crd(hass, config_entry=restore_entry)

    with pytest.raises(ValueError, match="already in use"):
        get_restore_crd(hass, config_entry=restore_entry)

    # A different storage key or config entry is not a conflict
    get_restore_crd(hass, config_entry=restore_entry, storage_key="other_key")
    get_restore_crd(hass, config_entry=MockConfigEntry())

    await crd.async_shutdown()


async def test_duplicate_storage_key_without_config_entry_raises(
    hass: HomeAssistant,
) -> None:
    """Test the duplicate storage key guard also applies to domain scoping."""
    crd = get_restore_crd(hass, config_entry=None, domain=RESTORE_DOMAIN)

    with pytest.raises(ValueError, match="already in use"):
        get_restore_crd(hass, config_entry=None, domain=RESTORE_DOMAIN)

    await crd.async_shutdown()


@pytest.mark.parametrize(
    ("config_entry", "domain"),
    [
        pytest.param(MockConfigEntry(), None, id="config_entry"),
        pytest.param(None, RESTORE_DOMAIN, id="domain"),
    ],
)
async def test_storage_key_reusable_after_shutdown(
    hass: HomeAssistant,
    config_entry: MockConfigEntry | None,
    domain: str | None,
) -> None:
    """Test a storage key is freed for reuse once its coordinator shuts down."""
    crd1 = get_restore_crd(hass, config_entry=config_entry, domain=domain)
    await crd1.async_shutdown()

    # Does not raise now that crd1 released the key
    get_restore_crd(hass, config_entry=config_entry, domain=domain)


async def test_storage_removed_on_entry_removal(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test stored data is removed when the config entry is removed.

    Cleanup must not rely on the coordinator existing, so it also covers config
    entries that were never set up, e.g. disabled ones; no coordinator is created
    here.
    """
    entry = MockConfigEntry()
    other_entry = MockConfigEntry()
    entry.add_to_hass(hass)
    other_entry.add_to_hass(hass)

    hass_storage[restore_state.RESTORE_STORAGE_KEY] = {
        "version": 1,
        "data": make_store_data(
            entries={
                entry.entry_id: {RESTORE_KEY: {"value": "stored"}},
                other_entry.entry_id: {RESTORE_KEY: {"value": "other"}},
            },
            last_seen=utcnow().timestamp(),
        ),
    }
    await restore_state.async_load(hass)

    await hass.config_entries.async_remove(entry.entry_id)
    # The removal is written right away, not with the next periodic dump
    await hass.async_block_till_done()

    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={other_entry.entry_id: {RESTORE_KEY: {"value": "other"}}}
    )


async def test_storage_kept_on_entry_update(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test updating or reloading the config entry does not remove stored data."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    await set_stored_data(hass, hass_storage, entry, {"value": "stored"})

    hass.config_entries.async_update_entry(entry, title="new title")
    await hass.async_block_till_done()
    await flush_restore_store(hass)

    assert get_stored_data(hass_storage, entry) == {"value": "stored"}


async def test_no_persist_initial_none(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a failed first refresh with no data writes nothing to storage."""

    async def update_method() -> dict[str, Any]:
        raise update_coordinator.UpdateFailed("boom")

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)

    with pytest.raises(ConfigEntryNotReady):
        await crd.async_config_entry_first_refresh()

    assert crd.data is None
    await flush_restore_store(hass)
    assert restore_state.RESTORE_STORAGE_KEY not in hass_storage


async def test_async_remove_stored_data_helper(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test async_remove_stored_data removes only this coordinator's data."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    crd = get_restore_crd(hass, config_entry=restore_entry)

    crd.async_remove_stored_data()
    # The removal is written right away, not with the next periodic dump
    await hass.async_block_till_done()
    assert get_saved_store_data(hass_storage) == make_store_data()

    # Harmless to call again
    crd.async_remove_stored_data()
    await flush_restore_store(hass)


async def test_restore_on_creation(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test stored data is restored without async_config_entry_first_refresh."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    crd = get_restore_crd(hass, config_entry=restore_entry)

    assert crd.data == {"value": "stored"}


async def test_restore_with_overridden_async_setup(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a subclass overriding _async_setup without super still restores."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    seen: list[Any] = []

    class SubclassCoordinator(update_coordinator.RestoreDataUpdateCoordinator[Any]):
        """Coordinator overriding _async_setup like most core subclasses."""

        async def _async_setup(self) -> None:
            """Record the data available at setup."""
            seen.append(self.data)

        async def _async_update_data(self) -> dict[str, Any]:
            """Fetch data."""
            return {"value": "fetched"}

    crd = SubclassCoordinator(
        hass,
        _LOGGER,
        config_entry=restore_entry,
        name="test",
        storage_key=RESTORE_KEY,
    )
    restore_entry._async_set_state(
        hass, config_entries.ConfigEntryState.SETUP_IN_PROGRESS, "For testing"
    )
    await crd.async_config_entry_first_refresh()

    assert seen == [{"value": "stored"}]

    await flush_restore_store(hass)


async def test_restore_without_config_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test stored data is restored for a coordinator without a config entry."""
    await set_stored_data(hass, hass_storage, None, {"value": "stored"})
    crd = get_restore_crd(hass, config_entry=None, domain=RESTORE_DOMAIN)

    assert crd.data == {"value": "stored"}


async def test_persist_without_config_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test a coordinator without a config entry persists refreshed data."""

    async def update_method() -> dict[str, Any]:
        return {"value": "fetched"}

    crd = get_restore_crd(
        hass, config_entry=None, domain=RESTORE_DOMAIN, update_method=update_method
    )
    await crd.async_refresh()
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data(
        domains={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "fetched"}}}
    )


async def test_entry_removal_keeps_data_without_config_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test removing a config entry keeps data stored without a config entry."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)

    hass_storage[restore_state.RESTORE_STORAGE_KEY] = {
        "version": 1,
        "data": make_store_data(
            entries={entry.entry_id: {RESTORE_KEY: {"value": "entry"}}},
            domains={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "no entry"}}},
            last_seen=utcnow().timestamp(),
        ),
    }
    await restore_state.async_load(hass)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data(
        domains={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "no entry"}}}
    )


async def test_remove_stored_data_without_config_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test async_remove_stored_data for a coordinator without a config entry."""
    await set_stored_data(hass, hass_storage, None, {"value": "stored"})
    crd = get_restore_crd(hass, config_entry=None, domain=RESTORE_DOMAIN)

    crd.async_remove_stored_data()
    await flush_restore_store(hass)
    assert get_saved_store_data(hass_storage) == make_store_data()


async def test_no_config_entry_requires_domain(hass: HomeAssistant) -> None:
    """Test a coordinator without a config entry must be given a domain."""
    with pytest.raises(ValueError, match="config_entry or domain is required"):
        get_restore_crd(hass, config_entry=None)


async def test_recovery_mode_preserves_stored_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a save in recovery mode does not overwrite the on-disk data."""
    stored = make_store_data(
        entries={restore_entry.entry_id: {RESTORE_KEY: {"value": "stored"}}},
        last_seen=utcnow().timestamp(),
    )
    hass_storage[restore_state.RESTORE_STORAGE_KEY] = {"version": 1, "data": stored}
    # Recovery mode loads empty and leaves the store read-only
    await restore_state.async_load(hass, load_empty=True)

    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)

    # The on-disk payload recovery mode must preserve is untouched
    assert hass_storage[restore_state.RESTORE_STORAGE_KEY]["data"] == stored


async def test_persist_successful_none_refresh(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a successful refresh returning None clears previously stored data."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})

    async def update_method() -> None:
        return None

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)
    await crd.async_refresh()
    assert crd.last_update_success is True
    assert crd.data is None
    await flush_restore_store(hass)

    # The successful None result is persisted, so old data cannot resurrect
    assert get_stored_data(hass_storage, restore_entry) is None


async def test_no_save_after_entry_removed_without_unload(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a coordinator that outlives its removed entry does not recreate data."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    crd = get_restore_crd(hass, config_entry=entry)
    crd.async_set_updated_data({"value": "saved"})
    entry._async_set_state(hass, config_entries.ConfigEntryState.FAILED_UNLOAD, "Test")

    await hass.config_entries.async_remove(entry.entry_id)
    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)

    assert restore_state.RESTORE_STORAGE_KEY not in hass_storage


async def test_refresh_finishing_after_shutdown_not_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a refresh in flight during shutdown cannot replace a new coordinator."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    fetching = asyncio.Event()
    finish_fetch = asyncio.Event()

    async def update_method() -> dict[str, Any]:
        fetching.set()
        await finish_fetch.wait()
        return {"value": "late"}

    crd = get_restore_crd(hass, config_entry=restore_entry, update_method=update_method)
    refresh = hass.async_create_task(crd.async_refresh())
    await fetching.wait()

    await crd.async_shutdown()
    replacement = get_restore_crd(hass, config_entry=restore_entry)
    replacement.async_set_updated_data({"value": "replacement"})
    finish_fetch.set()
    await refresh
    await flush_restore_store(hass)

    assert get_stored_data(hass_storage, restore_entry) == {"value": "replacement"}


async def test_push_after_shutdown_not_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test data pushed to a shut down coordinator cannot replace a new coordinator."""
    crd = get_restore_crd(hass, config_entry=restore_entry)
    await crd.async_shutdown()
    replacement = get_restore_crd(hass, config_entry=restore_entry)
    replacement.async_set_updated_data({"value": "replacement"})

    crd.async_set_updated_data({"value": "late"})
    await flush_restore_store(hass)

    assert get_stored_data(hass_storage, restore_entry) == {"value": "replacement"}


async def test_remove_after_shutdown_keeps_replacement_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a shut down coordinator cannot remove the data of a new coordinator."""
    crd = get_restore_crd(hass, config_entry=restore_entry)
    await crd.async_shutdown()
    replacement = get_restore_crd(hass, config_entry=restore_entry)
    replacement.async_set_updated_data({"value": "replacement"})

    crd.async_remove_stored_data()
    await flush_restore_store(hass)

    assert get_stored_data(hass_storage, restore_entry) == {"value": "replacement"}


async def test_repeated_shutdown_keeps_new_registration(
    hass: HomeAssistant, restore_entry: MockConfigEntry
) -> None:
    """Test a second shutdown does not free a key reused by a new coordinator."""
    crd = get_restore_crd(hass, config_entry=restore_entry)
    await crd.async_shutdown()
    get_restore_crd(hass, config_entry=restore_entry)

    await crd.async_shutdown()

    with pytest.raises(ValueError, match="already in use"):
        get_restore_crd(hass, config_entry=restore_entry)


async def test_save_does_not_outlive_entry_removal(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test data pushed but not yet saved is not written back after entry removal."""
    entry = MockConfigEntry()
    entry.add_to_hass(hass)
    crd = get_restore_crd(hass, config_entry=entry)
    crd.async_set_updated_data({"value": "saved"})
    await flush_restore_store(hass)

    crd.async_set_updated_data({"value": "pushed"})
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data()


async def test_dump_periodically(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    restore_entry: MockConfigEntry,
) -> None:
    """Test data is saved with the periodic dump, not on every update."""
    # Emulate a fresh load, so the dump interval starts on the frozen clock
    hass.data.pop(restore_state.DATA_RESTORE_STORE)
    await restore_state.async_load(hass)
    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data({"value": "pushed"})
    await hass.async_block_till_done()

    assert restore_state.RESTORE_STORAGE_KEY not in hass_storage

    freezer.tick(restore_state.STATE_DUMP_INTERVAL)
    async_fire_time_changed(hass)
    # Time interval jobs run as background tasks
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_stored_data(hass_storage, restore_entry) == {"value": "pushed"}


async def test_dump_at_final_write(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test data pushed until the final write of a shutdown is saved."""
    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data({"value": "pushed"})

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    assert get_stored_data(hass_storage, restore_entry) == {"value": "pushed"}


async def test_no_write_when_data_unchanged(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a dump writes nothing when no coordinator's data changed."""
    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)
    del hass_storage[restore_state.RESTORE_STORAGE_KEY]

    # Refreshing to equal data, or not updating at all, does not write the store
    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)
    await flush_restore_store(hass)

    assert restore_state.RESTORE_STORAGE_KEY not in hass_storage


@dataclass
class ZoneState:
    """State of a zone, which JSON does not restore without help."""

    name: str
    temperature: float
    updated: datetime


ZONES = {
    17: ZoneState("Kitchen", 21.5, datetime(2026, 11, 9, 8, 0, tzinfo=UTC)),
    42: ZoneState("Bedroom", 19.0, datetime(2026, 11, 9, 8, 0, tzinfo=UTC)),
}


@pytest.mark.parametrize(
    "bad_data",
    [
        pytest.param(ZONES, id="non_str_key"),
        pytest.param({"value": (1, 2)}, id="tuple"),
        pytest.param({"value": ZONES[17]}, id="dataclass"),
        pytest.param({"value": ZONES[17].updated}, id="datetime"),
        pytest.param({"value": math.nan}, id="nan"),
        pytest.param({"value": {1, 2}}, id="set"),
        pytest.param({"value": object()}, id="object"),
        pytest.param({"value": 2**64}, id="int_out_of_range"),
        pytest.param({"value": "\ud800"}, id="lone_surrogate"),
    ],
)
async def test_non_json_data_not_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    bad_data: Any,
) -> None:
    """Test data JSON would not restore unchanged is not saved.

    The error is contained to that coordinator: it keeps its last good data, and
    other coordinators are still saved.
    """
    crd = get_restore_crd(hass, config_entry=restore_entry)
    other_crd = get_restore_crd(hass, config_entry=restore_entry, storage_key="other")
    crd.async_set_updated_data({"value": "good"})
    await flush_restore_store(hass)

    crd.async_set_updated_data(bad_data)
    other_crd.async_set_updated_data({"value": "other"})
    await flush_restore_store(hass)

    assert (
        f"Error serializing restore coordinator data for {RESTORE_KEY}" in caplog.text
    )
    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={
            restore_entry.entry_id: {
                RESTORE_KEY: {"value": "good"},
                "other": {"value": "other"},
            }
        }
    )


async def test_serialize_and_restore_data_hooks(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test a subclass converts data JSON cannot represent across a restart."""

    class ZoneCoordinator(
        update_coordinator.RestoreDataUpdateCoordinator[dict[int, ZoneState]]
    ):
        """Coordinator storing zones keyed by int id."""

        def _serialize_data(self, data: dict[int, ZoneState]) -> dict[str, Any]:
            """Convert zones to JSON types."""
            return {
                str(zone_id): {
                    "name": zone.name,
                    "temperature": zone.temperature,
                    "updated": zone.updated.isoformat(),
                }
                for zone_id, zone in data.items()
            }

        def _restore_data(
            self, data: dict[str, Any], version: int
        ) -> dict[int, ZoneState]:
            """Convert stored zones back."""
            return {
                int(zone_id): ZoneState(
                    zone["name"],
                    zone["temperature"],
                    datetime.fromisoformat(zone["updated"]),
                )
                for zone_id, zone in data.items()
            }

    crd = ZoneCoordinator(
        hass,
        _LOGGER,
        config_entry=restore_entry,
        name="test",
        storage_key=RESTORE_KEY,
    )
    crd.async_set_updated_data(ZONES)
    await flush_restore_store(hass)
    await crd.async_shutdown()

    # Load what was written to disk, as a restart would
    await restore_state.async_load(hass)
    restored = ZoneCoordinator(
        hass,
        _LOGGER,
        config_entry=restore_entry,
        name="test",
        storage_key=RESTORE_KEY,
    )

    assert restored.data == ZONES


async def test_restore_without_dump_after_reload(
    hass: HomeAssistant, restore_entry: MockConfigEntry
) -> None:
    """Test a reloaded coordinator restores data that was not dumped yet.

    It gets a fresh copy decoded from JSON, as it would after a restart.
    """
    pushed = {"value": ["pushed"]}
    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data(pushed)
    await crd.async_shutdown()

    replacement = get_restore_crd(hass, config_entry=restore_entry)

    assert replacement.data == pushed
    assert replacement.data["value"] is not pushed["value"]


async def test_other_storage_version_not_restored(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test data stored under another version is not restored by default."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})

    crd: update_coordinator.RestoreDataUpdateCoordinator[Any] = (
        update_coordinator.RestoreDataUpdateCoordinator(
            hass,
            _LOGGER,
            config_entry=restore_entry,
            name="test",
            storage_key=RESTORE_KEY,
            storage_version=2,
        )
    )

    assert crd.data is None

    crd.async_set_updated_data({"value": "pushed"})
    await flush_restore_store(hass)

    assert get_stored_item(hass_storage, restore_entry) == {
        "version": 2,
        "data": {"value": "pushed"},
    }


async def test_restore_data_migrates_older_version(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test _restore_data can migrate data stored under an older version."""
    await set_stored_data(hass, hass_storage, restore_entry, {"old": "stored"})

    class MigratingCoordinator(
        update_coordinator.RestoreDataUpdateCoordinator[dict[str, Any]]
    ):
        """Coordinator that renamed a key in version 2."""

        def _restore_data(
            self, data: dict[str, Any], version: int
        ) -> dict[str, Any] | None:
            """Migrate version 1 data."""
            if version == 1:
                return {"value": data["old"]}
            return super()._restore_data(data, version)

    crd = MigratingCoordinator(
        hass,
        _LOGGER,
        config_entry=restore_entry,
        name="test",
        storage_key=RESTORE_KEY,
        storage_version=2,
    )

    assert crd.data == {"value": "stored"}


async def test_update_during_write_is_saved(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test data that changes while a write is in progress is saved after it."""
    manager = restore_state._async_get_restore_store_manager(hass)
    store = manager._store
    write_started = asyncio.Event()
    finish_write = asyncio.Event()
    original_write = store._async_write_data

    async def slow_write(data: dict[str, Any]) -> None:
        write_started.set()
        await finish_write.wait()
        await original_write(data)

    crd = get_restore_crd(hass, config_entry=restore_entry)
    with patch.object(store, "_async_write_data", slow_write):
        crd.async_set_updated_data({"value": "first"})
        first_dump = hass.async_create_task(manager.async_dump())
        await write_started.wait()

        crd.async_set_updated_data({"value": "second"})
        second_dump = hass.async_create_task(manager.async_dump())
        finish_write.set()
        await first_dump
        await second_dump

    assert get_stored_data(hass_storage, restore_entry) == {"value": "second"}


async def test_restore_data_error_drops_stored_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a _restore_data that raises restores nothing and removes the data."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})

    class BrokenRestoreCoordinator(
        update_coordinator.RestoreDataUpdateCoordinator[dict[str, Any]]
    ):
        """Coordinator that cannot restore what it stored."""

        def _restore_data(self, data: dict[str, Any], version: int) -> dict[str, Any]:
            """Fail to convert the stored data."""
            raise KeyError("missing")

    crd = BrokenRestoreCoordinator(
        hass,
        _LOGGER,
        config_entry=restore_entry,
        name="test",
        storage_key=RESTORE_KEY,
    )

    assert crd.data is None
    assert "Error restoring stored data of test" in caplog.text

    await flush_restore_store(hass)
    assert get_saved_store_data(hass_storage) == make_store_data()


async def test_storage_key_free_after_failed_init(
    hass: HomeAssistant, restore_entry: MockConfigEntry
) -> None:
    """Test a coordinator that fails to initialize does not keep its storage key."""
    with (
        patch.object(
            update_coordinator.DataUpdateCoordinator,
            "__init__",
            side_effect=RuntimeError("boom"),
        ),
        pytest.raises(RuntimeError),
    ):
        get_restore_crd(hass, config_entry=restore_entry)

    # Does not raise, the key was never claimed
    get_restore_crd(hass, config_entry=restore_entry)


async def test_serialize_error_logged_once(
    hass: HomeAssistant,
    restore_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a coordinator that keeps failing to serialize is logged only once."""
    message = f"Error serializing restore coordinator data for {RESTORE_KEY}"
    crd = get_restore_crd(hass, config_entry=restore_entry)

    for _ in range(2):
        crd.async_set_updated_data({"value": (1, 2)})
        await flush_restore_store(hass)
    assert caplog.text.count(message) == 1

    # A success resets it, so a later failure is logged again
    crd.async_set_updated_data({"value": "good"})
    await flush_restore_store(hass)
    crd.async_set_updated_data({"value": (1, 2)})
    await flush_restore_store(hass)
    assert caplog.text.count(message) == 2


async def test_final_write_retries_failed_write(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the final write saves data whose periodic write failed."""
    store = restore_state._async_get_restore_store_manager(hass)._store
    crd = get_restore_crd(hass, config_entry=restore_entry)
    crd.async_set_updated_data({"value": "pushed"})
    with patch.object(store, "_async_write_data", side_effect=WriteError("disk full")):
        await flush_restore_store(hass)

    assert "disk full" in caplog.text
    assert restore_state.RESTORE_STORAGE_KEY not in hass_storage

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    assert get_stored_data(hass_storage, restore_entry) == {"value": "pushed"}


async def test_unowned_data_expires(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    restore_entry: MockConfigEntry,
) -> None:
    """Test data no live coordinator owns is removed after STATE_EXPIRATION.

    This covers data nothing else removes, e.g. for a removed YAML integration,
    a renamed storage key, or a config entry removed in recovery mode.
    """
    hass_storage[restore_state.RESTORE_STORAGE_KEY] = {
        "version": 1,
        "data": make_store_data(
            entries={
                restore_entry.entry_id: {
                    RESTORE_KEY: {"value": "owned"},
                    "renamed": {"value": "renamed"},
                },
                "removed_in_recovery": {RESTORE_KEY: {"value": "removed"}},
            },
            domains={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "removed yaml"}}},
            last_seen=utcnow().timestamp(),
        ),
    }
    await restore_state.async_load(hass)
    get_restore_crd(hass, config_entry=restore_entry)

    # Owned data has its last seen time refreshed once a day
    freezer.tick(restore_state.RESTORE_LAST_SEEN_REFRESH + timedelta(seconds=1))
    await flush_restore_store(hass)
    store_data = hass_storage[restore_state.RESTORE_STORAGE_KEY]["data"]
    assert (
        store_data[restore_state.RESTORE_SCOPE_CONFIG_ENTRIES][restore_entry.entry_id][
            RESTORE_KEY
        ]["last_seen"]
        == utcnow().timestamp()
    )
    # Unowned data is kept until it expires
    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={
            restore_entry.entry_id: {
                RESTORE_KEY: {"value": "owned"},
                "renamed": {"value": "renamed"},
            },
            "removed_in_recovery": {RESTORE_KEY: {"value": "removed"}},
        },
        domains={RESTORE_DOMAIN: {RESTORE_KEY: {"value": "removed yaml"}}},
    )

    freezer.tick(
        restore_state.STATE_EXPIRATION - restore_state.RESTORE_LAST_SEEN_REFRESH
    )
    await flush_restore_store(hass)

    assert get_saved_store_data(hass_storage) == make_store_data(
        entries={restore_entry.entry_id: {RESTORE_KEY: {"value": "owned"}}}
    )


async def test_final_write_without_stored_data_writes_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test the final write does not create the store when nothing is stored."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    assert restore_state.RESTORE_STORAGE_KEY not in hass_storage


async def test_duplicate_storage_key_unload_cleanup(
    hass: HomeAssistant,
    restore_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unloading after a duplicate storage key error shuts down cleanly."""
    get_restore_crd(hass, config_entry=restore_entry)
    with pytest.raises(ValueError, match="already in use"):
        get_restore_crd(hass, config_entry=restore_entry)

    # Runs async_shutdown of both, including the one that failed to initialize
    await restore_entry._async_process_on_unload(hass)
    await hass.async_block_till_done()

    assert "AttributeError" not in caplog.text
    # The key was freed by the coordinator that owned it
    get_restore_crd(hass, config_entry=restore_entry)


async def test_final_write_retries_failed_removal_of_last_data(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    restore_entry: MockConfigEntry,
) -> None:
    """Test the final write retries a failed write that removed the last data."""
    await set_stored_data(hass, hass_storage, restore_entry, {"value": "stored"})
    store = restore_state._async_get_restore_store_manager(hass)._store
    crd = get_restore_crd(hass, config_entry=restore_entry)
    with patch.object(store, "_async_write_data", side_effect=WriteError("disk full")):
        crd.async_remove_stored_data()
        await hass.async_block_till_done()

    assert get_stored_data(hass_storage, restore_entry) == {"value": "stored"}

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    assert get_saved_store_data(hass_storage) == make_store_data()
