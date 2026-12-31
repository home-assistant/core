"""Test Volvo coordinator."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from http import HTTPStatus
import logging
import time
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from volvocarsapi.api import VolvoCarsApi
from volvocarsapi.auth import VOLVOID_SERVER
from volvocarsapi.models import (
    VolvoApiException,
    VolvoAuthException,
    VolvoCarsValueField,
)
from yarl import URL

from homeassistant.components.volvo.const import DOMAIN
from homeassistant.components.volvo.coordinator import (
    FAST_INTERVAL,
    MEDIUM_INTERVAL,
    VERY_SLOW_INTERVAL,
    VolvoConfigEntry,
    schedule_location_update,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import configure_mock
from .const import SERVER_TOKEN_RESPONSE

FAST_ENTITY_ID = "binary_sensor.volvo_xc40_door_front_left"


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


def _mock_api_failure(mock_api: VolvoCarsApi) -> AsyncMock:
    """Mock the Volvo API so that it raises an exception for all calls."""

    mock_api.async_get_brakes_status.side_effect = VolvoApiException()
    mock_api.async_get_command_accessibility.side_effect = VolvoApiException()
    mock_api.async_get_commands.side_effect = VolvoApiException()
    mock_api.async_get_diagnostics.side_effect = VolvoApiException()
    mock_api.async_get_doors_status.side_effect = VolvoApiException()
    mock_api.async_get_energy_capabilities.side_effect = VolvoApiException()
    mock_api.async_get_energy_state.side_effect = VolvoApiException()
    mock_api.async_get_engine_status.side_effect = VolvoApiException()
    mock_api.async_get_engine_warnings.side_effect = VolvoApiException()
    mock_api.async_get_fuel_status.side_effect = VolvoApiException()
    mock_api.async_get_location.side_effect = VolvoApiException()
    mock_api.async_get_odometer.side_effect = VolvoApiException()
    mock_api.async_get_recharge_status.side_effect = VolvoApiException()
    mock_api.async_get_statistics.side_effect = VolvoApiException()
    mock_api.async_get_tyre_states.side_effect = VolvoApiException()
    mock_api.async_get_warnings.side_effect = VolvoApiException()
    mock_api.async_get_window_states.side_effect = VolvoApiException()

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


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
@pytest.mark.usefixtures("mock_api")
async def test_token_refresh_forbidden_is_retried(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test a forbidden token refresh is retried with backoff until the grace ends."""
    assert await setup_integration()

    async def _tick(minutes: int, **response: Any) -> None:
        aioclient_mock.clear_requests()
        aioclient_mock.post(VOLVOID_SERVER.token_url, **response)
        freezer.tick(timedelta(minutes=minutes))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    forbidden = {"status": HTTPStatus.FORBIDDEN}
    await _tick(FAST_INTERVAL, **forbidden)

    # One refresh attempt for the whole update, not one per API call
    assert aioclient_mock.call_count == 1
    assert hass.states.get(FAST_ENTITY_ID).state == STATE_UNAVAILABLE
    assert not hass.config_entries.flow.async_progress()

    # No refresh attempt before the first retry delay has passed
    await _tick(1, **forbidden)
    assert aioclient_mock.call_count == 0
    assert hass.states.get(FAST_ENTITY_ID).state == STATE_UNAVAILABLE

    await _tick(1, **forbidden)
    assert aioclient_mock.call_count == 1

    # A successful refresh resets the backoff
    await _tick(4, json=SERVER_TOKEN_RESPONSE)
    assert aioclient_mock.call_count == 1
    assert hass.states.get(FAST_ENTITY_ID).state == STATE_OFF
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await _tick(FAST_INTERVAL, **forbidden)
    assert hass.states.get(FAST_ENTITY_ID).state == STATE_UNAVAILABLE

    # Each retry doubles the delay, until the next one falls outside the grace
    for minutes in (2, 4, 8, 16):
        await _tick(minutes, **forbidden)
        assert aioclient_mock.call_count == 1
        assert not hass.config_entries.flow.async_progress()

    # Once the retries are used up, each coordinator due gets the 403 and stops
    await _tick(32, **forbidden)
    assert aioclient_mock.call_count == 4
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH

    # Once the retries are used up, a reload contacts Volvo again right away
    aioclient_mock.clear_requests()
    aioclient_mock.post(VOLVOID_SERVER.token_url, json=SERVER_TOKEN_RESPONSE)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
@pytest.mark.usefixtures("mock_api")
async def test_token_refresh_forbidden_slow_response(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test slow responses and late retries don't shorten the grace period."""
    assert await setup_integration()

    attempts: list[float] = []

    async def _slow_forbidden(
        method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        freezer.tick(timedelta(seconds=50))
        attempts.append(time.monotonic())
        return AiohttpClientMockResponse(method, url, status=HTTPStatus.FORBIDDEN)

    aioclient_mock.clear_requests()
    aioclient_mock.post(VOLVOID_SERVER.token_url, side_effect=_slow_forbidden)

    async def _poll(minutes: int) -> None:
        for _ in range(minutes):
            freezer.tick(timedelta(minutes=1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    # Each retry runs almost a minute late, which mustn't drop the last one
    await _poll(58)
    assert len(attempts) == 5
    assert not hass.config_entries.flow.async_progress()

    await _poll(5)
    assert attempts[5] - attempts[0] >= timedelta(minutes=62).total_seconds()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.freeze_time("2025-05-31T10:00:00+00:00")
@pytest.mark.usefixtures("mock_api")
async def test_token_refresh_failure_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test a failing token refresh starts reauth when it isn't transient."""
    assert await setup_integration()

    aioclient_mock.clear_requests()
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.BAD_REQUEST)
    freezer.tick(timedelta(minutes=FAST_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(FAST_ENTITY_ID).state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
