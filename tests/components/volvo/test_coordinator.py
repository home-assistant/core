"""Test Volvo coordinator."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from http import HTTPStatus
import logging
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from volvocarsapi.api import VolvoCarsApi
from volvocarsapi.models import (
    VolvoApiException,
    VolvoAuthException,
    VolvoCarsValueField,
)

from homeassistant.components.volvo.const import DOMAIN
from homeassistant.components.volvo.coordinator import (
    FAST_INTERVAL,
    MEDIUM_INTERVAL,
    TOKEN_REFRESH_FORBIDDEN_GRACE,
    VERY_SLOW_INTERVAL,
    VolvoConfigEntry,
    schedule_location_update,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import configure_mock


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_coordinator_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test coordinator update."""
    assert await setup_integration()

    sensor_id = "sensor.volvo_xc40_odometer"
    interval = timedelta(minutes=VERY_SLOW_INTERVAL)
    value = {"odometer": VolvoCarsValueField(value=30000, unit="km")}
    mock_method: AsyncMock = mock_api.async_get_odometer

    state = hass.states.get(sensor_id)
    assert state.state == "30000"

    value["odometer"].value = 30001
    configure_mock(mock_method, return_value=value)
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_method.call_count == 1
    state = hass.states.get(sensor_id)
    assert state.state == "30001"


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_coordinator_with_errors(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test coordinator with errors."""
    assert await setup_integration()

    sensor_id = "sensor.volvo_xc40_odometer"
    interval = timedelta(minutes=VERY_SLOW_INTERVAL)
    value = {"odometer": VolvoCarsValueField(value=30000, unit="km")}
    mock_method: AsyncMock = mock_api.async_get_odometer

    state = hass.states.get(sensor_id)
    assert state.state == "30000"

    configure_mock(mock_method, side_effect=VolvoApiException())
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_method.call_count == 1
    state = hass.states.get(sensor_id)
    assert state.state == STATE_UNAVAILABLE

    configure_mock(mock_method, return_value=value)
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_method.call_count == 1
    state = hass.states.get(sensor_id)
    assert state.state == "30000"

    configure_mock(mock_method, side_effect=Exception())
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_method.call_count == 1
    state = hass.states.get(sensor_id)
    assert state.state == STATE_UNAVAILABLE

    configure_mock(mock_method, return_value=value)
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_method.call_count == 1
    state = hass.states.get(sensor_id)
    assert state.state == "30000"

    configure_mock(mock_method, side_effect=VolvoAuthException())
    freezer.tick(interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_method.call_count == 1
    state = hass.states.get(sensor_id)
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_update_coordinator_all_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test API returning error for all calls during coordinator update."""
    assert await setup_integration()

    _mock_api_failure(mock_api)
    freezer.tick(timedelta(minutes=VERY_SLOW_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for state in hass.states.async_all(domain_filter=DOMAIN):
        if state.domain != "button":
            assert state.state == STATE_UNAVAILABLE


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_coordinator_location_exception(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test coordinator setup when location returns an exception."""
    configure_mock(
        mock_api.async_get_location, side_effect=VolvoAuthException(403, "Forbidden")
    )
    assert await setup_integration()

    # Verify no reauthentication flow is started
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert not flows

    # Verify integration loads without location entity
    device_tracker_states = hass.states.async_all(domain_filter="device_tracker")
    assert len(device_tracker_states) == 0

    # Verify other entities still work
    sensor_id = "sensor.volvo_xc40_odometer"
    state = hass.states.get(sensor_id)
    assert state.state == "30000"


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_engine_off_triggers_location_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test that engine turning off triggers a location update."""
    # Start with engine RUNNING
    configure_mock(
        mock_api.async_get_engine_status,
        return_value={"engineStatus": VolvoCarsValueField(value="RUNNING")},
    )
    assert await setup_integration()

    location_call_count_before: int = mock_api.async_get_location.call_count

    # Engine turns off on next poll
    configure_mock(
        mock_api.async_get_engine_status,
        return_value={"engineStatus": VolvoCarsValueField(value="STOPPED")},
    )
    freezer.tick(timedelta(minutes=MEDIUM_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_api.async_get_location.call_count > location_call_count_before


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_engine_stays_running_no_extra_location(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test that engine staying RUNNING does not trigger extra location update."""
    configure_mock(
        mock_api.async_get_engine_status,
        return_value={"engineStatus": VolvoCarsValueField(value="RUNNING")},
    )
    assert await setup_integration()

    location_call_count_before: int = mock_api.async_get_location.call_count

    # Engine stays RUNNING on next poll
    freezer.tick(timedelta(minutes=MEDIUM_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_api.async_get_location.call_count == location_call_count_before


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_physical_lock_triggers_location_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test that physical lock (key fob) triggers a location update."""
    # Start with car unlocked
    doors_unlocked = _get_doors_data(mock_api, "UNLOCKED")
    configure_mock(mock_api.async_get_doors_status, return_value=doors_unlocked)
    assert await setup_integration()

    location_call_count_before: int = mock_api.async_get_location.call_count

    # Car gets locked physically on next poll
    doors_locked = _get_doors_data(mock_api, "LOCKED")
    configure_mock(mock_api.async_get_doors_status, return_value=doors_locked)
    freezer.tick(timedelta(minutes=FAST_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_api.async_get_location.call_count > location_call_count_before


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_physical_unlock_does_not_trigger_location_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test that unlocking does not trigger a location update."""
    assert await setup_integration()

    location_call_count_before: int = mock_api.async_get_location.call_count

    # Car gets unlocked on next poll
    doors_unlocked = _get_doors_data(mock_api, "UNLOCKED")
    configure_mock(mock_api.async_get_doors_status, return_value=doors_unlocked)
    freezer.tick(timedelta(minutes=FAST_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_api.async_get_location.call_count == location_call_count_before


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_location_update_not_supported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test that async_update_location is a no-op when location is unsupported."""
    configure_mock(
        mock_api.async_get_location, side_effect=VolvoAuthException(403, "Forbidden")
    )
    configure_mock(
        mock_api.async_get_engine_status,
        return_value={"engineStatus": VolvoCarsValueField(value="RUNNING")},
    )
    assert await setup_integration()
    mock_api.async_get_location.reset_mock()

    configure_mock(
        mock_api.async_get_engine_status,
        return_value={"engineStatus": VolvoCarsValueField(value="STOPPED")},
    )
    freezer.tick(timedelta(minutes=MEDIUM_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.async_get_location.assert_not_called()


async def test_coordinator_setup_auth_exception(
    hass: HomeAssistant,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_config_entry: MockConfigEntry,
    mock_api: VolvoCarsApi,
) -> None:
    """Test coordinator setup when determine API calls raises auth exception."""
    configure_mock(
        mock_api.async_get_energy_capabilities,
        side_effect=VolvoAuthException(401, "Unauthorized"),
    )

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_coordinator_setup_not_ready_exception(
    hass: HomeAssistant,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_config_entry: MockConfigEntry,
    mock_api: VolvoCarsApi,
) -> None:
    """Test coordinator setup when determine API calls raises API exception."""
    configure_mock(
        mock_api.async_get_energy_capabilities, side_effect=VolvoApiException
    )

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "exception",
    [
        VolvoApiException("Location failed"),
        VolvoAuthException(401, "Unauthorized"),
    ],
)
async def test_update_location_exception_logs_debug(
    hass: HomeAssistant,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
    caplog: pytest.LogCaptureFixture,
    exception: VolvoApiException | VolvoAuthException,
) -> None:
    """Test async_update_location logs debug when location call fails."""
    assert await setup_integration()

    entry: VolvoConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    configure_mock(mock_api.async_get_location, side_effect=exception)

    with caplog.at_level(
        logging.DEBUG, logger="homeassistant.components.volvo.coordinator"
    ):
        await entry.runtime_data.slow_coordinator._async_update_location()

    assert "Location update failed" in caplog.text


async def test_schedule_location_update_is_coalesced(
    hass: HomeAssistant,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test location update scheduling coalesces in-flight updates."""
    assert await setup_integration()

    entry: VolvoConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    coordinator = entry.runtime_data.interval_coordinators[0]

    location_data = mock_api.async_get_location.return_value
    started = asyncio.Event()
    release = asyncio.Event()

    async def _delayed_location_update() -> dict[str, VolvoCarsValueField]:
        started.set()
        await release.wait()
        return location_data

    configure_mock(mock_api.async_get_location, side_effect=_delayed_location_update)

    schedule_location_update(coordinator)
    schedule_location_update(coordinator)
    schedule_location_update(coordinator)

    await started.wait()

    # Only one in-flight background task should be allowed.
    assert mock_api.async_get_location.call_count == 1

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    schedule_location_update(coordinator)
    await hass.async_block_till_done(wait_background_tasks=True)

    # A new schedule should run after the previous task has finished.
    assert mock_api.async_get_location.call_count == 2


def _mock_api_failure(
    mock_api: VolvoCarsApi, exception: Exception | None = None
) -> AsyncMock:
    """Mock the Volvo API so that it raises an exception for all calls."""

    exception = exception or VolvoApiException()

    mock_api.async_get_brakes_status.side_effect = exception
    mock_api.async_get_command_accessibility.side_effect = exception
    mock_api.async_get_commands.side_effect = exception
    mock_api.async_get_diagnostics.side_effect = exception
    mock_api.async_get_doors_status.side_effect = exception
    mock_api.async_get_energy_capabilities.side_effect = exception
    mock_api.async_get_energy_state.side_effect = exception
    mock_api.async_get_engine_status.side_effect = exception
    mock_api.async_get_engine_warnings.side_effect = exception
    mock_api.async_get_fuel_status.side_effect = exception
    mock_api.async_get_location.side_effect = exception
    mock_api.async_get_odometer.side_effect = exception
    mock_api.async_get_recharge_status.side_effect = exception
    mock_api.async_get_statistics.side_effect = exception
    mock_api.async_get_tyre_states.side_effect = exception
    mock_api.async_get_warnings.side_effect = exception
    mock_api.async_get_window_states.side_effect = exception

    return mock_api


def _get_doors_data(
    mock_api: VolvoCarsApi, lock_value: str
) -> dict[str, VolvoCarsValueField]:
    """Build doors data with a specific centralLock value."""
    # Reuse the structure from the original mock but override centralLock
    original = mock_api.async_get_doors_status.return_value
    result = dict(original)
    result["centralLock"] = VolvoCarsValueField(value=lock_value)
    return result


def _token_refresh_error(status: HTTPStatus) -> VolvoAuthException:
    return VolvoAuthException(status.phrase, "token refresh", status=status)


def _mock_fast_calls(mock_api: VolvoCarsApi, **kwargs: Any) -> list[AsyncMock]:
    mocks: list[AsyncMock] = [
        mock_api.async_get_doors_status,
        mock_api.async_get_window_states,
    ]
    for mock in mocks:
        configure_mock(mock, **kwargs)
    return mocks


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int
) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _reauth_flows(hass: HomeAssistant) -> list:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["handler"] == DOMAIN and flow["step_id"] == "reauth_confirm"
    ]


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_token_refresh_forbidden_is_retried(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a token refresh rejected with 403 is retried instead of reauthenticating."""
    assert await setup_integration()

    entity_id = "lock.volvo_xc40_lock"
    assert hass.states.get(entity_id).state == "locked"
    doors_status = mock_api.async_get_doors_status.return_value
    window_states = mock_api.async_get_window_states.return_value

    _mock_fast_calls(mock_api, side_effect=_token_refresh_error(HTTPStatus.FORBIDDEN))
    await _tick(hass, freezer, FAST_INTERVAL)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not _reauth_flows(hass)

    # The next refresh succeeds, and the coordinator carries on polling
    configure_mock(mock_api.async_get_doors_status, return_value=doors_status)
    configure_mock(mock_api.async_get_window_states, return_value=window_states)
    await _tick(hass, freezer, FAST_INTERVAL)

    assert hass.states.get(entity_id).state == "locked"
    assert not _reauth_flows(hass)


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_token_refresh_forbidden_reauth_after_grace(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test a token refresh still rejected with 403 after the grace period reauthenticates."""
    assert await setup_integration()

    # A rejected token refresh fails every call, in every coordinator
    _mock_api_failure(mock_api, _token_refresh_error(HTTPStatus.FORBIDDEN))
    mocks: list[AsyncMock] = [
        mock_api.async_get_doors_status,
        mock_api.async_get_window_states,
    ]
    grace_minutes = int(TOKEN_REFRESH_FORBIDDEN_GRACE.total_seconds() // 60)

    for _ in range(grace_minutes):
        await _tick(hass, freezer, FAST_INTERVAL)
        assert not _reauth_flows(hass)

    await _tick(hass, freezer, FAST_INTERVAL)
    assert _reauth_flows(hass)

    # The coordinator stops polling once reauthentication is requested
    for mock in mocks:
        mock.reset_mock()
    await _tick(hass, freezer, FAST_INTERVAL)
    for mock in mocks:
        mock.assert_not_called()


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
async def test_token_refresh_forbidden_grace_resets_on_success(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test a successful update restarts the grace period for the next 403."""
    assert await setup_integration()

    doors_status = mock_api.async_get_doors_status.return_value
    window_states = mock_api.async_get_window_states.return_value
    grace_minutes = int(TOKEN_REFRESH_FORBIDDEN_GRACE.total_seconds() // 60)

    _mock_fast_calls(mock_api, side_effect=_token_refresh_error(HTTPStatus.FORBIDDEN))
    for _ in range(grace_minutes - 1):
        await _tick(hass, freezer, FAST_INTERVAL)

    configure_mock(mock_api.async_get_doors_status, return_value=doors_status)
    configure_mock(mock_api.async_get_window_states, return_value=window_states)
    await _tick(hass, freezer, FAST_INTERVAL)

    _mock_fast_calls(mock_api, side_effect=_token_refresh_error(HTTPStatus.FORBIDDEN))
    for _ in range(grace_minutes - 1):
        await _tick(hass, freezer, FAST_INTERVAL)
        assert not _reauth_flows(hass)


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
@pytest.mark.parametrize(
    "exception",
    [
        _token_refresh_error(HTTPStatus.BAD_REQUEST),
        _token_refresh_error(HTTPStatus.UNAUTHORIZED),
        VolvoAuthException("Forbidden", "doors", status=HTTPStatus.FORBIDDEN),
    ],
)
async def test_other_auth_errors_reauth_immediately(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
    exception: VolvoAuthException,
) -> None:
    """Test a stale refresh token or a rejected API call reauthenticates at once."""
    assert await setup_integration()

    _mock_fast_calls(mock_api, side_effect=exception)
    await _tick(hass, freezer, FAST_INTERVAL)

    assert _reauth_flows(hass)
