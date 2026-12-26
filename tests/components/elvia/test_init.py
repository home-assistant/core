"""Tests for the Elvia integration setup."""

from datetime import timedelta
from unittest.mock import patch

from elvia import error as ElviaError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from homeassistant.components.elvia.const import CONF_METERING_POINT_ID, DOMAIN
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("recorder_mock")
async def test_setup_import_failed(hass: HomeAssistant) -> None:
    """Test setup fails when the initial import of meter values fails."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_TOKEN: "token", CONF_METERING_POINT_ID: "1234"},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.elvia.importer.ElviaImporter.import_meter_values",
        side_effect=ElviaError.ElviaException("Boom"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == "Failed to import meter values from Elvia"


@pytest.mark.usefixtures("recorder_mock")
async def test_setup_auth_failed(hass: HomeAssistant) -> None:
    """Test setup starts a reauth flow on an authentication error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        data={CONF_API_TOKEN: "token", CONF_METERING_POINT_ID: "1234"},
    )
    entry.add_to_hass(hass)

    with patch(
        "elvia.meter_value.MeterValue.get_meter_values",
        side_effect=ElviaError.AuthError("Boom", 401, {}, ""),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


@pytest.mark.usefixtures("recorder_mock")
async def test_scheduled_import_auth_failed(hass: HomeAssistant) -> None:
    """Test a scheduled import starts a reauth flow on an authentication error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        data={CONF_API_TOKEN: "token", CONF_METERING_POINT_ID: "1234"},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.elvia.importer.ElviaImporter.import_meter_values",
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    with patch(
        "elvia.meter_value.MeterValue.get_meter_values",
        side_effect=ElviaError.AuthError("Boom", 401, {}, ""),
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=61))
        # The scheduled import runs as a background task.
        await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id


@pytest.mark.usefixtures("recorder_mock")
async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test the entry unloads and stops the scheduled import."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        data={CONF_API_TOKEN: "token", CONF_METERING_POINT_ID: "1234"},
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.elvia.importer.ElviaImporter.import_meter_values",
    ) as mock_import:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=61))
        await hass.async_block_till_done()

    assert mock_import.call_count == 1


@pytest.mark.parametrize(
    "contract_age",
    [
        timedelta(days=395),
        timedelta(days=2, hours=12),
        timedelta(hours=12),
        timedelta(0),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_setup_starts_history_at_contract_start(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, contract_age: timedelta
) -> None:
    """Test the first import keeps all history after the contract started."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        data={CONF_API_TOKEN: "token", CONF_METERING_POINT_ID: "1234"},
    )
    entry.add_to_hass(hass)

    contract_error = ElviaError.AuthError(
        "Query time range is outside of customer contract", 401, {}, ""
    )
    freezer.move_to("2026-06-15 10:23:45+00:00")
    contract_start = dt_util.utcnow().replace(minute=0, second=0) - contract_age

    async def get_meter_values(*, start_time, end_time, metering_point_ids):
        start = dt_util.parse_datetime(start_time)
        if start < contract_start:
            raise contract_error
        return {
            "meteringpoints": [
                {
                    "metervalue": {
                        "timeSeries": [
                            {
                                "startTime": start.isoformat(),
                                "value": 1.5,
                                "verified": True,
                            }
                        ]
                    }
                }
            ]
        }

    with patch(
        "elvia.meter_value.MeterValue.get_meter_values",
        side_effect=get_meter_values,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await async_wait_recording_done(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()

    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        contract_start - timedelta(days=2),
        None,
        {f"{DOMAIN}:1234_consumption"},
        "hour",
        None,
        {"sum"},
    )
    rows = stats[f"{DOMAIN}:1234_consumption"]
    # History starts at the first reading of the contract
    assert dt_util.utc_from_timestamp(rows[0]["start"]) == contract_start


@pytest.mark.usefixtures("recorder_mock")
async def test_setup_retries_when_a_year_fails(hass: HomeAssistant) -> None:
    """Test an unexpected error for one year retries the whole first import.

    Skipping the year would leave a gap that later imports never fill.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234",
        data={CONF_API_TOKEN: "token", CONF_METERING_POINT_ID: "1234"},
    )
    entry.add_to_hass(hass)

    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    meter_values = {
        "meteringpoints": [
            {
                "metervalue": {
                    "timeSeries": [
                        {
                            "startTime": (start - timedelta(hours=2)).isoformat(),
                            "value": 1.5,
                            "verified": True,
                        }
                    ]
                }
            }
        ]
    }

    with patch(
        "elvia.meter_value.MeterValue.get_meter_values",
        side_effect=[
            meter_values,
            ElviaError.ElviaException("Service unavailable"),
            meter_values,
        ],
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
