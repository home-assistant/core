"""The tests for the evohome coordinator."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
import logging
from typing import Any, Final
from unittest.mock import AsyncMock, MagicMock, PropertyMock, call, patch

import evohomeasync as ec1
from evohomeasync2 import (
    CommTask,
    CommTaskState,
    ControlSystem,
    HotWater,
    Zone,
    exceptions as evo_exc,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_NONE,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.evohome.const import (
    DOMAIN,
    SCAN_INTERVAL_DEFAULT,
    SCHEDULE_MAX_AGE,
)
from homeassistant.components.evohome.coordinator import EvoAccountCoordinator
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.components.water_heater import (
    DOMAIN as WATER_HEATER_DOMAIN,
    WaterHeaterService,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.setup import async_setup_component

from .conftest import get_evo_data, setup_evohome
from .const import TEST_INSTALLS


@pytest.mark.parametrize("install", ["minimal"])
@pytest.mark.usefixtures("evohome")
async def test_setup_platform(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entities and their states after setup of evohome."""

    # confirm initial state after coordinator.async_first_refresh()...
    state = hass.states.get("climate.my_home")
    assert state is not None and state.state != STATE_UNAVAILABLE

    with patch(
        "evohomeasync2.location.Location.get_status",
        side_effect=evo_exc.ApiCallFailedError("API call failed"),
    ):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # confirm appropriate response to loss of state...
    state = hass.states.get("climate.my_home")
    assert state is not None and state.state == STATE_UNAVAILABLE

    freezer.tick(SCAN_INTERVAL_DEFAULT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # if coordinator is working, the state will be restored
    state = hass.states.get("climate.my_home")
    assert state is not None and state.state != STATE_UNAVAILABLE


_MSG_HP_TEMPS_AVAILABLE: Final = "High-precision temperatures are available again"
_MSG_HP_TEMPS_UNAVAILABLE: Final = (
    "Standard-precision temperatures will be used until they are available again"
)


def _v1_location_by_id(
    *temps: dict[str, float],
) -> AbstractContextManager[PropertyMock]:
    """Patch the v1 client's locations, each with a TCS that has these temps."""

    return patch(
        "evohomeasync.EvohomeClient.location_by_id",
        new_callable=PropertyMock,
        return_value={
            f"loc_{idx}": MagicMock(
                tcs=MagicMock(get_temperatures=AsyncMock(return_value=t))
            )
            for idx, t in enumerate(temps)
        },
    )


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Advance time by one scan interval, so the coordinators refresh."""

    freezer.tick(SCAN_INTERVAL_DEFAULT)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("v1_tcs", "expected"),
    [
        pytest.param(
            MagicMock(get_temperatures=AsyncMock(return_value={"3432521": 19.8})),
            19.8,
            id="with_tcs",
        ),
        pytest.param(None, None, id="without_tcs"),  # zone has no v2 temperature
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_high_precision_temps(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    tcs: ControlSystem,
    zone_id: str,
    v1_tcs: MagicMock | None,
    expected: float | None,
) -> None:
    """Test a zone uses the v1 API's temperature, if its location has a TCS."""

    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        _v1_location_by_id({"3432521": 99.9}),
    ):
        await _poll(hass, freezer)

    state = hass.states.get(zone_id)
    assert state is not None
    assert state.attributes["current_temperature"] == 99.9  # stale, so must be replaced

    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        patch(
            "evohomeasync.EvohomeClient.location_by_id",
            new_callable=PropertyMock,
            return_value={tcs.location.id: MagicMock(tcs=v1_tcs)},
        ),
    ):
        await _poll(hass, freezer)

    state = hass.states.get(zone_id)
    assert state is not None
    assert state.attributes["current_temperature"] == expected


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("pref_disable_polling", "refreshed"),
    [
        pytest.param(True, True, id="polling_disabled"),
        pytest.param(False, False, id="polling_enabled"),  # the account polls itself
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_high_precision_temps_without_polling(
    hass: HomeAssistant,
    zone_id: str,
    pref_disable_polling: bool,
    refreshed: bool,
) -> None:
    """Test a manual update refreshes the high-precision temps if polling is off."""

    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        entry, pref_disable_polling=pref_disable_polling
    )

    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        _v1_location_by_id({"3432521": 99.9}),
    ):
        await hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {ATTR_ENTITY_ID: zone_id},
            blocking=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get(zone_id)
    assert state is not None
    assert (state.attributes["current_temperature"] == 99.9) is refreshed


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_update_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the location and the high-precision temps are both polled every 300 s."""

    with (
        patch("evohomeasync2.location.Location.get_status") as mock_v2,
        patch("evohomeasync.EvohomeClient.get_status") as mock_v1,
        _v1_location_by_id(),
    ):
        await _poll(hass, freezer)  # 300 seconds

        mock_v2.assert_awaited_once_with()
        mock_v1.assert_awaited_once_with()


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_high_precision_temps_multiple_locations(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    zone_id: str,
) -> None:
    """Test high-precision temps from all of an account's locations are retained."""

    # the zone's temp is from the first location, so a later one must not drop it
    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        _v1_location_by_id({"3432521": 19.8}, {"9999999": 21.3}),
    ):
        await _poll(hass, freezer)

    state = hass.states.get(zone_id)
    assert state is not None
    assert state.attributes["current_temperature"] == 19.8


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(ec1.ApiCallFailedError("API call failed"), id="api_error"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_high_precision_temps_grace_period(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    zone_id: str,
    exception: Exception,
) -> None:
    """Test failed v1 polls keep the high-precision temps, but only for 10 minutes."""

    def current_temperature() -> float | None:
        state = hass.states.get(zone_id)
        assert state is not None
        assert state.state != STATE_UNAVAILABLE
        return state.attributes["current_temperature"]

    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        _v1_location_by_id({"3432521": 99.9}),
    ):
        await _poll(hass, freezer)

    assert current_temperature() == 99.9

    with patch("evohomeasync.EvohomeClient.get_status", side_effect=exception):
        for _ in range(2):  # 10 minutes
            await _poll(hass, freezer)
            assert current_temperature() == 99.9

        assert _MSG_HP_TEMPS_UNAVAILABLE not in caplog.text

        await _poll(hass, freezer)
        assert current_temperature() is None
        await _poll(hass, freezer)

    # the zone uses its v2 temperature (it has none in this fixture), warned only once
    assert current_temperature() is None
    assert caplog.text.count(_MSG_HP_TEMPS_UNAVAILABLE) == 1

    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        _v1_location_by_id({"3432521": 19.8}),
    ):
        await _poll(hass, freezer)

    assert current_temperature() == 19.8
    assert _MSG_HP_TEMPS_AVAILABLE in caplog.text


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_high_precision_temps_bad_credentials(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    zone_id: str,
) -> None:
    """Test the v1 API refusing the credentials drops the high-precision temps."""

    with (
        patch("evohomeasync.EvohomeClient.get_status"),
        _v1_location_by_id({"3432521": 99.9}),
    ):
        await _poll(hass, freezer)

    state = hass.states.get(zone_id)
    assert state is not None
    assert state.attributes["current_temperature"] == 99.9

    with patch(
        "evohomeasync.EvohomeClient.get_status",
        side_effect=ec1.BadUserCredentialsError("Authentication failed"),
    ):
        await _poll(hass, freezer)

    assert "The feature will be disabled until the next reload" in caplog.text
    assert get_evo_data(hass).account.client_v1 is None

    # there is no grace period, the zone uses its v2 temperature straight away
    state = hass.states.get(zone_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE
    assert state.attributes["current_temperature"] is None

    with patch("evohomeasync.EvohomeClient.get_status") as mock_get_status:
        await _poll(hass, freezer)

    mock_get_status.assert_not_awaited()  # until the next reload


@pytest.mark.parametrize("install", TEST_INSTALLS)
@pytest.mark.usefixtures("evohome")
async def test_schedules_fetched_only_when_stale(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test schedules are re-fetched only after SCHEDULE_MAX_AGE, not every poll."""

    update_interval = SCAN_INTERVAL_DEFAULT

    num_children = sum(
        len(loc.tcs.zones) + (loc.tcs.hotwater is not None)
        for loc in get_evo_data(hass).locations
    )

    async def poll() -> None:
        freezer.tick(update_interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    with (
        patch.object(Zone, "get_schedule") as mock_zon,
        patch.object(HotWater, "get_schedule") as mock_dhw,
    ):
        # the first poll after setup fetches every schedule
        await poll()
        assert mock_zon.await_count + mock_dhw.await_count == num_children

        # subsequent polls within SCHEDULE_MAX_AGE fetch none
        for _ in range(SCHEDULE_MAX_AGE // update_interval - 1):
            await poll()
        assert mock_zon.await_count + mock_dhw.await_count == num_children

        # once SCHEDULE_MAX_AGE has elapsed, every schedule is fetched again
        await poll()
        assert mock_zon.await_count + mock_dhw.await_count == num_children * 2


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("domain", "service", "service_data", "entity_fixture", "client_api"),
    [
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {},
            "ctl_id",
            "evohomeasync2.control_system.ControlSystem.set_mode",
            id="controller",
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 19.1},
            "zone_id",
            "evohomeasync2.zone.Zone.set_temperature",
            id="zone",
        ),
        pytest.param(
            WATER_HEATER_DOMAIN,
            WaterHeaterService.TURN_ON,
            {},
            "dhw_id",
            "evohomeasync2.hotwater.HotWater.set_on",
            id="dhw",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_action_api_call_failed(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    domain: str,
    service: str,
    service_data: dict[str, float],
    entity_fixture: str,
    client_api: str,
) -> None:
    """Test an action raises HomeAssistantError if the vendor's API call fails."""

    entity_id: str = request.getfixturevalue(entity_fixture)

    with (
        patch(client_api, side_effect=evo_exc.ApiCallFailedError("API call failed")),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            domain,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )

    assert exc_info.value.translation_key == "api_request_failed"


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("reason", "translation_key"),
    [
        pytest.param(
            evo_exc.ApiCallErrorReason.CALL_FAILED,
            "api_request_failed",
            id="call_failed",
        ),
        pytest.param(
            evo_exc.ApiCallErrorReason.CONNECTION_FAILED,
            "api_connection_failed",
            id="connection_failed",
        ),
        pytest.param(
            evo_exc.ApiCallErrorReason.CREDENTIALS_INVALID,
            "api_credentials_invalid",
            id="credentials_invalid",
        ),
        pytest.param(
            evo_exc.ApiCallErrorReason.RATE_LIMITED,
            "api_rate_limited",
            id="rate_limited",
        ),
        pytest.param(
            evo_exc.ApiCallErrorReason.REQUEST_REJECTED,
            "api_request_rejected",
            id="request_rejected",
        ),
        pytest.param(
            evo_exc.ApiCallErrorReason.SERVER_ERROR,
            "api_server_error",
            id="server_error",
        ),
        pytest.param(
            evo_exc.ApiCallErrorReason.RESPONSE_NOT_JSON,
            "api_request_failed",
            id="fallback",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_action_api_call_failed_reason(
    hass: HomeAssistant,
    zone_id: str,
    reason: evo_exc.ApiCallErrorReason,
    translation_key: str,
) -> None:
    """Test the translation key of a failed action depends on the error's reason."""

    with (
        patch(
            "evohomeasync2.zone.Zone.set_temperature",
            side_effect=evo_exc.ApiCallFailedError("API call failed", reason=reason),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: zone_id, ClimateServiceArgument.TEMPERATURE: 19.1},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key


# a failed API call, at account setup or a location poll
_API_CALL_FAILED_TESTS: Final = [
    pytest.param(
        evo_exc.ApiConnectionFailedError("API call failed"),
        UpdateFailedUnreachable,
        "api_connection_failed",
        None,
        id="connection_failed",
    ),
    pytest.param(
        evo_exc.ApiRateLimitExceededError("Rate limit exceeded", retry_after=900),
        UpdateFailed,
        "api_rate_limited",
        900,
        id="rate_limited",
    ),
    pytest.param(
        evo_exc.ApiCallFailedError(
            "API call failed",
            reason=evo_exc.ApiCallErrorReason.SERVER_ERROR,
        ),
        UpdateFailed,
        "api_server_error",
        None,
        id="server_error",
    ),
    pytest.param(
        evo_exc.ApiCallFailedError(
            "API call failed",
            status=503,
            reason=evo_exc.ApiCallErrorReason.SERVER_ERROR,
            retry_after=120,
        ),
        UpdateFailed,
        "api_server_error",
        120,
        id="server_error_retry_after",
    ),
]


@pytest.mark.parametrize(
    ("exception", "error_type", "translation_key", "retry_after"),
    [
        *_API_CALL_FAILED_TESTS,
        pytest.param(
            evo_exc.BadApiResponseError("Invalid response"),
            UpdateFailed,
            "api_response_invalid",
            None,
            id="response_invalid",
        ),
    ],
)
async def test_setup_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: evo_exc.EvohomeError,
    error_type: type[UpdateFailed],
    translation_key: str,
    retry_after: float | None,
) -> None:
    """Test a failed setup of the account is retried, after a translated UpdateFailed."""

    coordinators: list[EvoAccountCoordinator] = []

    def account_coordinator(*args: Any, **kwargs: Any) -> EvoAccountCoordinator:
        coordinators.append(EvoAccountCoordinator(*args, **kwargs))
        return coordinators[0]

    with (
        patch(
            "homeassistant.components.evohome.EvoAccountCoordinator",
            side_effect=account_coordinator,
        ),
        patch("evohomeasync2.EvohomeClient.setup", side_effect=exception),
    ):
        mock_config_entry.add_to_hass(hass)
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    assert isinstance(coordinators[0].last_exception, error_type)
    assert type(coordinators[0].last_exception) is error_type
    assert coordinators[0].last_exception.translation_key == translation_key
    assert coordinators[0].last_exception.retry_after == retry_after


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("exception", "error_type", "translation_key", "retry_after"),
    [
        *_API_CALL_FAILED_TESTS,
        pytest.param(
            evo_exc.BadApiResponseError("Invalid response"),
            UpdateFailed,
            "api_response_invalid",
            None,
            id="response_invalid",
        ),
        pytest.param(
            evo_exc.StaleConfigError("Location is no longer accessible"),
            UpdateFailed,
            "config_stale",
            None,
            id="config_stale",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_poll_failed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    exception: evo_exc.EvohomeError,
    error_type: type[UpdateFailed],
    translation_key: str,
    retry_after: float | None,
) -> None:
    """Test a failed poll of a location raises a translated UpdateFailed."""

    coordinator = get_evo_data(hass).locations[0]

    with patch("evohomeasync2.location.Location.get_status", side_effect=exception):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, error_type)
    assert type(coordinator.last_exception) is error_type
    assert coordinator.last_exception.translation_key == translation_key
    assert coordinator.last_exception.retry_after == retry_after


async def test_no_schedule_fetch_at_setup(
    hass: HomeAssistant,
    config: dict[str, str],
) -> None:
    """Test no schedule is fetched during setup (only config & status are)."""

    with (
        patch.object(Zone, "get_schedule") as mock_zon,
        patch.object(HotWater, "get_schedule") as mock_dhw,
    ):
        async for _ in setup_evohome(hass, config, install="default"):
            assert hass.states.async_entity_ids(CLIMATE_DOMAIN)
            assert hass.states.async_entity_ids(WATER_HEATER_DOMAIN)

    mock_zon.assert_not_awaited()
    mock_dhw.assert_not_awaited()


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(evo_exc.ApiCallFailedError("API call failed"), id="call_failed"),
        pytest.param(
            evo_exc.BadUserCredentialsError("Authentication failed"),
            id="authentication_failed",
        ),
    ],
)
async def test_failed_schedule_poll_keeps_entities_available(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    zone_id: str,
    caplog: pytest.LogCaptureFixture,
    exception: evo_exc.ApiCallFailedError,
) -> None:
    """Test a failed background schedule GET is logged (and retried), not a failure."""

    coordinator = get_evo_data(hass).locations[0]
    update_interval = SCAN_INTERVAL_DEFAULT

    with patch.object(Zone, "get_schedule", side_effect=exception) as mock_fcn:
        freezer.tick(update_interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_fcn.assert_awaited()  # the schedules were due to be fetched
    assert "Failed to update the schedule (keeping any previous one)" in caplog.text
    assert "Unexpected error fetching" not in caplog.text
    assert coordinator.last_update_success

    state = hass.states.get(zone_id)
    assert state is not None and state.state != STATE_UNAVAILABLE

    # a failed GET is retried at the next poll, rather than after SCHEDULE_MAX_AGE
    with patch.object(Zone, "get_schedule") as mock_fcn:
        freezer.tick(update_interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_fcn.assert_awaited()


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("exception", "translation_key", "placeholders"),
    [
        pytest.param(
            evo_exc.InvalidSetModeError(
                "Invalid mode",
                reason=evo_exc.RequestErrorReason.MODE_UNSUPPORTED,
                mode="heating_off",
            ),
            "mode_not_supported",
            {"mode": "HeatingOff"},
            id="mode_unsupported",
        ),
        pytest.param(
            evo_exc.InvalidSetModeError(
                "Invalid mode",
                reason=evo_exc.RequestErrorReason.TIMESPAN_REQUIRED,
                mode="away",
                required_timing_mode="period",
            ),
            "mode_timespan_required",
            {"mode": "Away"},
            id="timespan_required",
        ),
        pytest.param(
            evo_exc.InvalidSetModeError(
                "Invalid mode",
                reason=evo_exc.RequestErrorReason.TIMESPAN_NOT_IN_FUTURE,
                mode="auto_with_eco",
                timing_mode="duration",
            ),
            "mode_timespan_not_in_future",
            {"mode": "AutoWithEco"},
            id="timespan_not_in_future",
        ),
        pytest.param(
            evo_exc.InvalidSetModeError(
                "Invalid mode",
                reason=evo_exc.RequestErrorReason.TIMESPAN_UNSUPPORTED,
                mode="away",
                timing_mode="duration",
                required_timing_mode="period",
            ),
            "mode_cant_have_duration",
            {"mode": "Away"},
            id="timespan_unsupported",
        ),
        pytest.param(
            evo_exc.InvalidSetModeError(
                "Invalid mode",
                reason=evo_exc.RequestErrorReason.TIMESPAN_OUT_OF_RANGE,
                mode="away",
                timing_mode="period",
            ),
            "mode_request_invalid",
            {"mode": "Away"},
            id="fallback",
        ),
        pytest.param(
            evo_exc.InvalidSetModeError(
                "Invalid mode", reason=evo_exc.RequestErrorReason.TIMESPAN_CONFLICTING
            ),
            "request_invalid",
            None,
            id="no_mode",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_action_request_rejected_by_client(
    hass: HomeAssistant,
    ctl_id: str,
    caplog: pytest.LogCaptureFixture,
    exception: evo_exc.BadApiRequestError,
    translation_key: str,
    placeholders: dict[str, str] | None,
) -> None:
    """Test a request the client rejects raises a translated ServiceValidationError.

    The client's error is chained to it, and logged (only) as debug.
    """

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.evohome")

    with (
        patch(
            "evohomeasync2.control_system.ControlSystem.set_mode",
            side_effect=exception,
        ),
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: ctl_id},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == placeholders
    assert exc_info.value.__cause__ is exception

    records = [
        r
        for r in caplog.records
        if r.name.startswith("homeassistant.components.evohome")
    ]
    assert any(f"reason={exception.reason}" in r.getMessage() for r in records)
    assert all(r.levelno == logging.DEBUG for r in records)


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("num_tasks", "states"),
    [
        pytest.param(1, [CommTaskState.RUNNING, CommTaskState.SUCCEEDED], id="one"),
        pytest.param(
            2,
            [CommTaskState.SUCCEEDED, CommTaskState.RUNNING, CommTaskState.SUCCEEDED],
            id="several",
        ),
    ],
)
async def test_action_waits_for_comm_tasks(
    hass: HomeAssistant,
    tcs: ControlSystem,
    entity_id: Callable[[Platform, str], str],
    num_tasks: int,
    states: list[CommTaskState],
) -> None:
    """Test an action refreshes the state only once its comm tasks have succeeded."""

    calls = MagicMock()

    with (
        patch("homeassistant.components.evohome.coordinator._COMM_TASK_INTERVAL", 0),
        patch.object(
            ControlSystem,
            "reset",
            return_value=[CommTask(MagicMock(), str(i)) for i in range(num_tasks)],
        ),
        patch.object(CommTask, "get_state", side_effect=states) as get_state,
        patch("evohomeasync2.location.Location.get_status") as get_status,
    ):
        calls.attach_mock(get_state, "get_state")
        calls.attach_mock(get_status, "get_status")

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id(Platform.BUTTON, f"{tcs.id}_reset")},
            blocking=True,
        )

    assert calls.mock_calls == [call.get_state()] * len(states) + [call.get_status()]


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_action_comm_task_failed(hass: HomeAssistant, ctl_id: str) -> None:
    """Test an action raises a translated error if its comm task fails."""

    with (
        patch.object(
            ControlSystem, "set_mode", return_value=CommTask(MagicMock(), "1")
        ),
        patch.object(CommTask, "get_state", return_value=CommTaskState.FAILED),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: ctl_id},
            blocking=True,
        )

    assert exc_info.value.translation_key == "comm_task_failed"


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    "get_state",
    [
        pytest.param({"return_value": CommTaskState.RUNNING}, id="timeout"),
        pytest.param(
            {"side_effect": evo_exc.ApiRateLimitExceededError("Rate limit exceeded")},
            id="api_call_failed",
        ),
        pytest.param(
            {"side_effect": evo_exc.BadApiResponseError("Invalid response")},
            id="response_invalid",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_action_comm_task_not_followed(
    hass: HomeAssistant,
    ctl_id: str,
    get_state: dict[str, Any],
) -> None:
    """Test an action succeeds (and refreshes) if its comm task can't be followed."""

    with (
        patch("homeassistant.components.evohome.coordinator._COMM_TASK_TIMEOUT", 0),
        patch.object(
            ControlSystem, "set_mode", return_value=CommTask(MagicMock(), "1")
        ),
        patch.object(CommTask, "get_state", **get_state),
        patch("evohomeasync2.location.Location.get_status") as get_status,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_OFF,
            {TargetKey.ENTITY_ID: ctl_id},
            blocking=True,
        )

    get_status.assert_awaited_once_with()


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_invalid_schedule_poll_keeps_entities_available(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    zone_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an invalid schedule is logged, and not retried until it is stale."""

    update_interval = SCAN_INTERVAL_DEFAULT

    with patch.object(
        Zone,
        "get_schedule",
        side_effect=evo_exc.InvalidGetScheduleError("Invalid schedule"),
    ) as mock_fcn:
        freezer.tick(update_interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_fcn.assert_awaited()  # the schedules were due to be fetched
    assert "Failed to update the schedule (keeping any previous one)" in caplog.text

    state = hass.states.get(zone_id)
    assert state is not None and state.state != STATE_UNAVAILABLE

    # unlike a failed GET, an invalid schedule is not retried at the next poll
    with patch.object(Zone, "get_schedule") as mock_fcn:
        freezer.tick(update_interval)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    mock_fcn.assert_not_awaited()


async def test_setup_credentials_invalid(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a setup that the vendor refuses the credentials for starts a reauth."""

    mock_config_entry.add_to_hass(hass)

    with patch(
        "evohomeasync2.EvohomeClient.setup",
        side_effect=evo_exc.BadUserCredentialsError("Bad credentials"),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_poll_credentials_invalid(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll that the vendor refuses the credentials for starts a reauth."""

    with patch(
        "evohomeasync2.location.Location.get_status",
        side_effect=evo_exc.BadUserCredentialsError("Bad credentials"),
    ):
        await _poll(hass, freezer)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("evohome")
async def test_action_credentials_invalid(
    hass: HomeAssistant,
    ctl_id: str,
) -> None:
    """Test an action that the vendor refuses the credentials for starts a reauth."""

    with (
        patch(
            "evohomeasync2.control_system.ControlSystem.set_mode",
            side_effect=evo_exc.BadUserCredentialsError("Bad credentials"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: ctl_id, ClimateServiceArgument.HVAC_MODE: "off"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "api_credentials_invalid"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.parametrize("install", ["default"])
async def test_changes_made_one_at_a_time(
    hass: HomeAssistant,
    tcs: ControlSystem,
    entity_id: Callable[[Platform, str], str],
) -> None:
    """Test a change is made only once the last is done, whatever its platform."""

    events: list[str] = []

    async def reset() -> CommTask:
        events.append("requested")
        return CommTask(MagicMock(), "1")

    async def get_state() -> CommTaskState:
        await asyncio.sleep(0)
        events.append("done")
        return CommTaskState.SUCCEEDED

    zones = tcs.zones[:2]

    with (
        patch.object(Zone, "reset", side_effect=reset),
        patch.object(CommTask, "get_state", side_effect=get_state),
    ):
        await asyncio.gather(
            hass.services.async_call(
                CLIMATE_DOMAIN,
                ClimateService.SET_PRESET_MODE,
                {
                    TargetKey.ENTITY_ID: [
                        entity_id(Platform.CLIMATE, zone.id) for zone in zones
                    ],
                    ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
                },
                blocking=True,
            ),
            hass.services.async_call(
                BUTTON_DOMAIN,
                ButtonService.PRESS,
                {
                    TargetKey.ENTITY_ID: [
                        entity_id(Platform.BUTTON, f"{zone.id}_reset") for zone in zones
                    ]
                },
                blocking=True,
            ),
        )

    assert events == ["requested", "done"] * 4
