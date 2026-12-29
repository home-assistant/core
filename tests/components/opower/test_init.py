"""Tests for the Opower integration."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

from freezegun.api import FrozenDateTimeFactory
from opower import CostRead
from opower.exceptions import ApiException, CannotConnect, InvalidAuth, MfaChallenge
from opower.utilities.coned import ConEd
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.opower.const import DOMAIN
from homeassistant.components.recorder import Recorder
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util


async def test_setup_unload_entry(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test successful setup and unload of a config entry."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_opower_api.async_login.assert_awaited_once_with(force=False)
    mock_opower_api.async_get_forecast.assert_awaited_once()
    assert mock_opower_api.async_get_accounts.await_count == 2

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


@pytest.mark.parametrize(
    ("login_side_effect", "expected_state"),
    [
        (
            CannotConnect(),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            InvalidAuth(),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            MfaChallenge("MFA required", Mock()),
            ConfigEntryState.SETUP_ERROR,
        ),
    ],
)
async def test_login_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    login_side_effect: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test for login error."""
    mock_opower_api.async_login.side_effect = login_side_effect

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state


async def test_get_forecast_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test for API error when getting forecast."""
    mock_opower_api.async_get_forecast.side_effect = ApiException(
        message="forecast error", url=""
    )

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_get_accounts_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test for API error when getting accounts."""
    mock_opower_api.async_get_accounts.side_effect = ApiException(
        message="accounts error", url=""
    )

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_does_not_wait_for_statistics(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test setup finishes while statistics fetch is still pending in the background."""
    release_stats = asyncio.Event()

    async def slow_cost_reads(*args, **kwargs):
        await release_stats.wait()
        return [
            CostRead(
                start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
                end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
                consumption=1.5,
                provided_cost=0.5,
            )
        ]

    mock_opower_api.async_get_cost_reads.side_effect = slow_cost_reads

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Forecast sensor is immediately available while statistics sensor is still pending
    forecast_state = hass.states.get(
        "sensor.elec_account_111111_current_bill_electric_usage_to_date"
    )
    assert forecast_state is not None
    assert forecast_state.state == "100"

    last_changed_state = hass.states.get("sensor.elec_account_111111_last_changed")
    assert last_changed_state is not None
    assert last_changed_state.state == STATE_UNAVAILABLE

    release_stats.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    last_changed_state = hass.states.get("sensor.elec_account_111111_last_changed")
    assert last_changed_state is not None
    assert last_changed_state.state == "2023-01-01T16:00:00+00:00"


async def test_get_cost_reads_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test API error during background statistics leaves entry loaded and diagnostic sensors unavailable."""
    mock_opower_api.async_get_cost_reads.side_effect = ApiException(
        message="cost reads error", url=""
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    last_changed_state = hass.states.get("sensor.elec_account_111111_last_changed")
    assert last_changed_state is not None
    assert last_changed_state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize("method", ["async_get_accounts", "async_get_forecast"])
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(InvalidAuth(), id="invalid_auth"),
        pytest.param(MfaChallenge("MFA required", Mock()), id="mfa_challenge"),
    ],
)
async def test_mid_refresh_auth_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    method: str,
    error: Exception,
) -> None:
    """Test foreground auth and MFA errors trigger reauth during config entry setup."""
    getattr(mock_opower_api, method).side_effect = error

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


@pytest.mark.parametrize(
    ("error", "triggers_reauth", "expected_exception", "expected_translation_key"),
    [
        (InvalidAuth(), True, ConfigEntryAuthFailed, None),
        (MfaChallenge("mfa", AsyncMock()), True, ConfigEntryAuthFailed, None),
        (CannotConnect(), False, UpdateFailed, "api_error"),
    ],
)
async def test_periodic_refresh_reuses_shared_api_and_maps_errors(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    error: Exception,
    triggers_reauth: bool,
    expected_exception: type[ConfigEntryAuthFailed | UpdateFailed],
    expected_translation_key: str | None,
) -> None:
    """Test periodic refreshes reuse the shared API client and map auth/connect errors."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    runtime = mock_config_entry.runtime_data
    assert runtime.coordinator.api is runtime.statistics_coordinator.api

    mock_opower_api.async_login.reset_mock()
    mock_opower_api.async_get_forecast.side_effect = error

    freezer.tick(timedelta(hours=12))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_opower_api.async_login.assert_not_called()
    flows = hass.config_entries.flow.async_progress()
    assert bool(flows) is triggers_reauth
    assert isinstance(runtime.coordinator.last_exception, expected_exception)
    assert (
        runtime.coordinator.last_exception.translation_key == expected_translation_key
    )


@pytest.mark.parametrize(
    (
        "method",
        "error",
        "triggers_reauth",
        "expected_exception",
        "expected_translation_key",
    ),
    [
        ("async_get_cost_reads", InvalidAuth(), True, ConfigEntryAuthFailed, None),
        (
            "async_get_cost_reads",
            MfaChallenge("mfa", AsyncMock()),
            True,
            ConfigEntryAuthFailed,
            None,
        ),
        ("async_get_cost_reads", CannotConnect(), False, UpdateFailed, "api_error"),
        (
            "async_get_realtime_usage_reads",
            InvalidAuth(),
            True,
            ConfigEntryAuthFailed,
            None,
        ),
        (
            "async_get_realtime_usage_reads",
            MfaChallenge("mfa", AsyncMock()),
            True,
            ConfigEntryAuthFailed,
            None,
        ),
        (
            "async_get_realtime_usage_reads",
            CannotConnect(),
            False,
            UpdateFailed,
            "api_error",
        ),
    ],
)
async def test_statistics_background_refresh_maps_errors(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    method: str,
    error: Exception,
    triggers_reauth: bool,
    expected_exception: type[ConfigEntryAuthFailed | UpdateFailed],
    expected_translation_key: str | None,
) -> None:
    """Test background statistics errors map independently of foreground setup."""
    mock_opower_api.utility = ConEd()
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=1.5,
            provided_cost=0.5,
        )
    ]
    getattr(mock_opower_api, method).side_effect = error

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    forecast_state = hass.states.get(
        "sensor.elec_account_111111_current_bill_electric_usage_to_date"
    )
    assert forecast_state is not None
    assert forecast_state.state == "100"

    last_changed_state = hass.states.get("sensor.elec_account_111111_last_changed")
    assert last_changed_state is not None
    assert last_changed_state.state == STATE_UNAVAILABLE

    flows = hass.config_entries.flow.async_progress()
    assert bool(flows) is triggers_reauth
    stats_exc = mock_config_entry.runtime_data.statistics_coordinator.last_exception
    assert isinstance(stats_exc, expected_exception)
    assert stats_exc.translation_key == expected_translation_key
