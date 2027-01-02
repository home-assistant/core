"""Tests for the Opower coordinator."""

import dataclasses
from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from opower import Account, AggregateType, CostRead, ReadResolution, UsageRead
from opower.exceptions import ApiException, CannotConnect, InvalidAuth, MfaChallenge
from opower.utilities.coned import ConEd
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.opower.const import DOMAIN
from homeassistant.components.opower.coordinator import (
    OpowerCoordinator,
    OpowerStatisticsCoordinator,
)
from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

CONSUMPTION_ID = "opower:pge_elec_111111_energy_consumption"
RETURN_ID = "opower:pge_elec_111111_energy_return"
COST_ID = "opower:pge_elec_111111_energy_cost"
COMPENSATION_ID = "opower:pge_elec_111111_energy_compensation"
CNED_CONSUMPTION_ID = "opower:cned_elec_111111_energy_consumption"
CNED_RETURN_ID = "opower:cned_elec_111111_energy_return"
CNED_COST_ID = "opower:cned_elec_111111_energy_cost"


async def test_coordinator_first_run(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the coordinator on its first run with no existing statistics."""
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=1.5,
            provided_cost=0.5,
        ),
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            consumption=-0.5,  # Grid return
            provided_cost=-0.1,  # Compensation
        ),
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    await async_wait_recording_done(hass)

    # Check stats for electric account '111111'
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {
            CONSUMPTION_ID,
            RETURN_ID,
            COST_ID,
            COMPENSATION_ID,
        },
        "hour",
        None,
        {"state", "sum"},
    )
    assert stats == snapshot


async def test_coordinator_subsequent_run(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the coordinator correctly updates statistics on subsequent runs."""
    # First run
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=1.5,
            provided_cost=0.5,
        ),
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            consumption=-0.5,
            provided_cost=-0.1,
        ),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Second run with updated data for one hour and new data for the next hour
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),  # Updated data
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            consumption=-1.0,  # Was -0.5
            provided_cost=-0.2,  # Was -0.1
        ),
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),  # New data
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 11)),
            consumption=2.0,
            provided_cost=0.7,
        ),
    ]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Check all stats
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {
            CONSUMPTION_ID,
            RETURN_ID,
            COST_ID,
            COMPENSATION_ID,
        },
        "hour",
        None,
        {"state", "sum"},
    )
    assert stats == snapshot


async def test_coordinator_uses_import_export_registers(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test the meter's own import/export registers are preferred over the net.

    An interval that is net-export can still contain real grid import, so
    splitting the net on its sign undercounts both directions. When the utility
    publishes the registers we use them verbatim.
    """
    mock_opower_api.async_get_cost_reads.return_value = [
        # Net export, but 0.25 kWh really was taken from the grid in that hour.
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=-3.9,
            provided_cost=-1.2,
            imported=0.25,
            exported=4.15,
        ),
        # Net import, with a little export in the same hour.
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            consumption=1.5,
            provided_cost=0.5,
            imported=1.75,
            exported=0.25,
        ),
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {
            CONSUMPTION_ID,
            RETURN_ID,
        },
        "hour",
        None,
        {"state", "sum"},
    )

    consumption = stats[CONSUMPTION_ID]
    grid_return = stats[RETURN_ID]
    # Sign splitting would have recorded 0 and 1.5 for consumption
    # and 3.9 and 0 for return.
    assert [s["state"] for s in consumption] == [0.25, 1.75]
    assert [s["sum"] for s in consumption] == [0.25, 2.0]
    assert [s["state"] for s in grid_return] == [4.15, 0.25]
    assert [s["sum"] for s in grid_return] == [4.15, 4.4]


async def test_coordinator_falls_back_to_sign_split(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test reads without registers still split the net on its sign.

    Utilities that do not publish the registers leave both fields None, and even
    those that do can leave gaps (PG&E publishes none for the hours around a DST
    transition), so both paths have to coexist within a single update.
    """
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=-3.9,
            provided_cost=-1.2,
        ),
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            consumption=1.5,
            provided_cost=0.5,
            imported=1.75,
            exported=0.25,
        ),
        # Only one of the two registers came back; not enough to use either.
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 11)),
            consumption=2.0,
            provided_cost=0.7,
            imported=2.0,
        ),
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {
            CONSUMPTION_ID,
            RETURN_ID,
        },
        "hour",
        None,
        {"state", "sum"},
    )

    assert [s["state"] for s in stats[CONSUMPTION_ID]] == [
        0.0,
        1.75,
        2.0,
    ]
    assert [s["state"] for s in stats[RETURN_ID]] == [
        3.9,
        0.25,
        0.0,
    ]


async def test_coordinator_subsequent_run_no_energy_data(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the coordinator handles no recent usage/cost data."""
    # First run
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=1.5,
            provided_cost=0.5,
        ),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Second run with no data
    mock_opower_api.async_get_cost_reads.return_value = []

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    assert "No recent usage/cost data. Skipping update" in caplog.text

    # Verify no new stats were added by checking the sum remains 1.5
    statistic_id = CONSUMPTION_ID
    stats = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, True, {"sum"}
    )
    assert stats[statistic_id][0]["sum"] == 1.5


async def test_coordinator_migration(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the one-time migration for return-to-grid statistics."""
    # Setup: Create old-style consumption data with negative values
    statistic_id = CONSUMPTION_ID
    metadata = StatisticMetaData(
        has_sum=True,
        mean_type=StatisticMeanType.NONE,
        name="Opower pge elec 111111 consumption",
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_class=EnergyConverter.UNIT_CLASS,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )
    statistics_to_add = [
        StatisticData(
            start=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            state=1.5,
            sum=1.5,
        ),
        StatisticData(
            start=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            state=-0.5,  # This should be migrated
            sum=1.0,
        ),
    ]
    async_add_external_statistics(hass, metadata, statistics_to_add)
    await async_wait_recording_done(hass)

    # When the coordinator runs, it should trigger the migration
    # Don't need new cost reads for this test
    mock_opower_api.async_get_cost_reads.return_value = []

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Check that the stats have been migrated
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {
            CONSUMPTION_ID,
            RETURN_ID,
        },
        "hour",
        None,
        {"state", "sum"},
    )
    assert stats == snapshot

    # Check that an issue was created
    issue_id = f"return_to_grid_migration_{mock_config_entry.entry_id}_111111"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.config_entry_id == mock_config_entry.entry_id

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("coordinator_cls", "method", "aggregate_type"),
    [
        (OpowerCoordinator, "async_get_accounts", None),
        (OpowerCoordinator, "async_get_forecast", None),
        (OpowerStatisticsCoordinator, "async_get_accounts", None),
        (OpowerStatisticsCoordinator, "async_get_cost_reads", AggregateType.BILL),
        (OpowerStatisticsCoordinator, "async_get_cost_reads", AggregateType.DAY),
        (OpowerStatisticsCoordinator, "async_get_cost_reads", AggregateType.HOUR),
    ],
)
async def test_coordinator_api_exceptions(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    coordinator_cls: type[OpowerCoordinator | OpowerStatisticsCoordinator],
    method: str,
    aggregate_type: AggregateType | None,
) -> None:
    """Test the coordinator handles API exceptions during data fetching."""
    coordinator: OpowerCoordinator | OpowerStatisticsCoordinator = (
        OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
        if coordinator_cls is OpowerStatisticsCoordinator
        else OpowerCoordinator(hass, mock_config_entry)
    )

    if method == "async_get_cost_reads":

        async def side_effect(account, agg_type, start, end):
            if agg_type == aggregate_type:
                raise ApiException(message="Error", url="http://example.com")
            # For other calls, return some dummy data to proceed if needed
            return [
                CostRead(
                    start_time=dt_util.utcnow() - timedelta(days=1),
                    end_time=dt_util.utcnow(),
                    consumption=1.0,
                    provided_cost=0.1,
                )
            ]

        mock_opower_api.async_get_cost_reads.side_effect = side_effect
    else:
        getattr(mock_opower_api, method).side_effect = ApiException(
            message="Error", url="http://example.com"
        )

    with pytest.raises(ApiException):
        await coordinator._async_update_data()


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_setup_cannot_connect_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test CannotConnect during login translates to UpdateFailed with login_error."""
    mock_opower_api.async_login.side_effect = CannotConnect("connection lost")

    coordinator = OpowerCoordinator(hass, mock_config_entry)
    await coordinator.async_shutdown()

    with pytest.raises(UpdateFailed) as exc_info:
        await coordinator._async_setup()

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "login_error"
    assert exc_info.value.translation_placeholders is None
    assert isinstance(exc_info.value.__cause__, CannotConnect)


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("coordinator_cls", "method"),
    [
        (OpowerCoordinator, "async_get_accounts"),
        (OpowerCoordinator, "async_get_forecast"),
        (OpowerStatisticsCoordinator, "async_get_accounts"),
        (OpowerStatisticsCoordinator, "async_get_cost_reads"),
        (OpowerStatisticsCoordinator, "async_get_realtime_usage_reads"),
    ],
)
async def test_coordinator_cannot_connect_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    coordinator_cls: type[OpowerCoordinator | OpowerStatisticsCoordinator],
    method: str,
) -> None:
    """Test CannotConnect translates to UpdateFailed with api_error."""
    _setup_coned_elec(mock_opower_api)
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.1)]
    getattr(mock_opower_api, method).side_effect = CannotConnect("connection lost")

    coordinator: OpowerCoordinator | OpowerStatisticsCoordinator = (
        OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
        if coordinator_cls is OpowerStatisticsCoordinator
        else OpowerCoordinator(hass, mock_config_entry)
    )
    await coordinator.async_shutdown()

    with pytest.raises(UpdateFailed) as exc_info:
        await coordinator._async_update_data()

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "api_error"
    assert exc_info.value.translation_placeholders is None
    assert isinstance(exc_info.value.__cause__, CannotConnect)


async def test_coordinator_updates_with_finer_grained_data(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test that coarse data is updated when finer-grained data becomes available."""
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)

    # Mock accounts to return only one account to simplify
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    t1 = dt_util.as_utc(datetime(2023, 1, 1, 0))
    t2 = dt_util.as_utc(datetime(2023, 1, 2, 0))

    def mock_get_cost_reads(acc, aggregate_type, start, end):
        if aggregate_type == AggregateType.BILL:
            # Coarse bill data
            return [
                CostRead(
                    start_time=t1, end_time=t2, consumption=10.0, provided_cost=2.0
                )
            ]
        if aggregate_type == AggregateType.DAY:
            # Finer day data starting at the same time
            return [
                CostRead(
                    start_time=t1,
                    end_time=t1 + timedelta(hours=12),
                    consumption=5.0,
                    provided_cost=1.0,
                )
            ]
        if aggregate_type == AggregateType.HOUR:
            # Even finer hour data starting later
            return [
                CostRead(
                    start_time=t1 + timedelta(hours=12),
                    end_time=t1 + timedelta(hours=13),
                    consumption=1.0,
                    provided_cost=0.2,
                )
            ]
        return []

    mock_opower_api.async_get_cost_reads.side_effect = mock_get_cost_reads

    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Verify that we have statistics for the electric account
    statistic_id = CONSUMPTION_ID
    # Check the last statistic to ensure data was written at all
    last_stats = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, True, {"sum"}
    )
    assert statistic_id in last_stats
    assert last_stats[statistic_id][0]["sum"] > 0
    # Check statistics over the full period to ensure finer-grained data was stored
    period_stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        t1,
        t2,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    assert statistic_id in period_stats
    # If only a single coarse (e.g., monthly) point were stored for this 1-day
    # interval, we would see at most one data point here. More than one point
    # indicates that finer-grained reads have been merged into the statistics.
    assert len(period_stats[statistic_id]) > 1


@pytest.mark.parametrize(
    "existing_stats",
    [
        pytest.param({CONSUMPTION_ID: []}, id="empty"),
        # What the recorder returns for a statistic without rows
        pytest.param({}, id="left_out"),
    ],
)
async def test_coordinator_migration_empty_source_stats(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    existing_stats: dict[str, list],
) -> None:
    """Test migration logic when source statistics are unexpectedly missing."""
    statistic_id = CONSUMPTION_ID
    target_id = RETURN_ID

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)

    with patch(
        "homeassistant.components.opower.coordinator.statistics_during_period",
        return_value=existing_stats,
    ):
        migrated = await coordinator._async_maybe_migrate_statistics(
            "111111",
            {statistic_id: target_id},
            {
                statistic_id: StatisticMetaData(
                    has_sum=True,
                    mean_type=StatisticMeanType.NONE,
                    name="c",
                    source=DOMAIN,
                    statistic_id=statistic_id,
                    unit_class=EnergyConverter.UNIT_CLASS,
                    unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                ),
                target_id: StatisticMetaData(
                    has_sum=True,
                    mean_type=StatisticMeanType.NONE,
                    name="r",
                    source=DOMAIN,
                    statistic_id=target_id,
                    unit_class=EnergyConverter.UNIT_CLASS,
                    unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                ),
            },
        )

    # Migration should return False and not create an issue if
    # no individual stats were found
    assert migrated is False

    assert not issue_registry.issues


async def test_coordinator_migration_negative_state(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test negative consumption migrated to return-to-grid stats."""
    statistic_id = CONSUMPTION_ID
    target_id = RETURN_ID
    metadata = StatisticMetaData(
        has_sum=True,
        mean_type=StatisticMeanType.NONE,
        name="Opower pge elec 111111 consumption",
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_class=EnergyConverter.UNIT_CLASS,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )
    statistics_to_add = [
        StatisticData(
            start=dt_util.as_utc(datetime(2023, 1, 1, 8)), state=1.5, sum=1.5
        ),
        StatisticData(
            start=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            state=-0.5,
            sum=1.0,  # Negative consumption state
        ),
    ]
    async_add_external_statistics(hass, metadata, statistics_to_add)
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = []
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Check that the return-to-grid stat was created with the
    # absolute value of the negative consumption
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.as_utc(datetime(2023, 1, 1, 9)),
        dt_util.as_utc(datetime(2023, 1, 1, 10)),
        {target_id},
        "hour",
        None,
        {"state"},
    )
    assert stats[target_id][0]["state"] == 0.5


async def test_coordinator_no_new_cost_reads_after_initial_load(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test that the coordinator correctly identifies when no new data is available."""
    # First run to get some stats
    t1 = dt_util.as_utc(datetime(2023, 1, 1, 8))
    t2 = dt_util.as_utc(datetime(2023, 1, 1, 9))
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=t1,
            end_time=t2,
            consumption=1.5,
            provided_cost=0.5,
        ),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Second run: API returns data that has already been recorded
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=t1,
            end_time=t2,
            consumption=1.5,
            provided_cost=0.5,
        ),
    ]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Sum should still be 1.5
    statistic_id = CONSUMPTION_ID
    stats = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, True, {"sum"}
    )
    assert stats[statistic_id][0]["sum"] == 1.5


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_initial_import_keeps_older_billing_history(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test that an account with only history older than the finer windows imports.

    The daily reads are fetched for the last three years and the hourly ones for
    the last two months, so an account whose data ends before those windows
    returns nothing for both. There are no statistics to overwrite on the first
    import, so the bill reads it does return must still be stored.
    """
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    statistic_id = CONSUMPTION_ID
    old = dt_util.as_utc(datetime(2015, 1, 1, 8))

    async def only_bills(acc, aggregate_type, start, end):
        if aggregate_type is not AggregateType.BILL:
            return []
        return [
            CostRead(
                start_time=old + timedelta(days=31 * month),
                end_time=old + timedelta(days=31 * (month + 1)),
                consumption=100.0,
                provided_cost=20.0,
            )
            for month in range(3)
        ]

    mock_opower_api.async_get_cost_reads.side_effect = only_bills
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        old,
        None,
        {statistic_id},
        "hour",
        None,
        {"start", "state", "sum"},
    )
    # The first read starts the series, so it is stored along with the rest.
    assert len(stats[statistic_id]) == 3
    assert stats[statistic_id][-1]["sum"] == pytest.approx(300.0)


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("read_resolution", "expected_aggregate_type"),
    [
        pytest.param(ReadResolution.BILLING, AggregateType.BILL, id="billing"),
        pytest.param(ReadResolution.DAY, AggregateType.DAY, id="day"),
        pytest.param(ReadResolution.HOUR, AggregateType.HOUR, id="hour"),
    ],
)
async def test_coordinator_subsequent_run_fetches_only_account_resolution(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    read_resolution: ReadResolution,
    expected_aggregate_type: AggregateType,
) -> None:
    """Test subsequent updates only fetch reads at the account's resolution."""
    account = dataclasses.replace(
        mock_opower_api.async_get_accounts.return_value[0],
        read_resolution=read_resolution,
    )
    mock_opower_api.async_get_accounts.return_value = [account]

    t1 = dt_util.as_utc(datetime(2023, 1, 1, 8))
    t2 = dt_util.as_utc(datetime(2023, 1, 1, 9))
    t3 = dt_util.as_utc(datetime(2023, 1, 1, 10))
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(start_time=t1, end_time=t2, consumption=1.5, provided_cost=0.5),
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.reset_mock()
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(start_time=t1, end_time=t2, consumption=1.5, provided_cost=0.5),
        CostRead(start_time=t2, end_time=t3, consumption=2.0, provided_cost=0.7),
    ]

    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.assert_awaited_once()
    assert (
        mock_opower_api.async_get_cost_reads.await_args.args[1]
        is expected_aggregate_type
    )


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "second_run_hours",
    [
        pytest.param(
            [(9, 9.0, 1.0), (10, 2.0, 0.5), (11, 3.0, 0.8)], id="gap_before_last_stat"
        ),
        pytest.param([(11, 3.0, 0.8)], id="gap_after_last_stat"),
    ],
)
async def test_coordinator_subsequent_run_time_gaps(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    second_run_hours: list[tuple[int, float, float]],
) -> None:
    """Test subsequent updates handle time gaps before and after the last statistic."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=1.5,
            provided_cost=0.3,
        ),
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 10)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 11)),
            consumption=2.0,
            provided_cost=0.5,
        ),
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, hour)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, hour + 1)),
            consumption=consumption,
            provided_cost=cost,
        )
        for hour, consumption, cost in second_run_hours
    ]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    statistic_id = CONSUMPTION_ID
    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {statistic_id},
        "hour",
        None,
        {"state", "sum"},
    )
    assert [s["state"] for s in stats[statistic_id]] == [1.5, 2.0, 3.0]
    assert [s["sum"] for s in stats[statistic_id]] == [1.5, 3.5, 6.5]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_unpriced_reads_get_their_cost_later(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test usage is recorded before it's priced and the cost is filled in once it is."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    def read(hour: int, consumption: float, cost: float | None) -> CostRead:
        return CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, hour)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, hour + 1)),
            consumption=consumption,
            provided_cost=cost,
        )

    mock_opower_api.async_get_cost_reads.return_value = [
        read(8, 1.0, 0.5),
        read(9, 2.0, None),
        read(10, 3.0, None),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {CONSUMPTION_ID, COST_ID},
        "hour",
        None,
        {"state", "sum"},
    )
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [1.0, 3.0, 6.0]
    # No $0 for the hours the utility hasn't priced yet
    assert [s["sum"] for s in stats[COST_ID]] == [0.5]

    mock_opower_api.async_get_cost_reads.return_value = [
        read(8, 1.0, 0.5),
        read(9, 2.0, 0.6),
        read(10, 3.0, 0.7),
        read(11, 4.0, None),
    ]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {CONSUMPTION_ID, COST_ID},
        "hour",
        None,
        {"state", "sum"},
    )
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [1.0, 3.0, 6.0, 10.0]
    assert [s["state"] for s in stats[COST_ID]] == [0.5, 0.6, 0.7]
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.5, 1.1, 1.8])


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("resolution", "first_run_reads", "expected_days_back"),
    [
        pytest.param(
            ReadResolution.DAY, [(40, 1.0), (0, None)], 40 + 30, id="cost_lags_40_days"
        ),
        # Further back than MAX_COST_LAG: left, to bound the refetch
        pytest.param(
            ReadResolution.DAY, [(100, 1.0), (0, None)], 30, id="cost_lag_beyond_bound"
        ),
        # Within MAX_COST_LAG of the last usage but not of now: left, as above
        pytest.param(
            ReadResolution.HOUR,
            [(59, 1.0), (0, None)],
            30,
            id="hourly_cost_lag_beyond_hourly_reads",
        ),
        pytest.param(
            ReadResolution.DAY, [(1, 1.0), (0, 1.0)], 30, id="cost_up_to_date"
        ),
        pytest.param(ReadResolution.DAY, [(0, None)], 30, id="no_cost_at_all"),
        # Bill-spaced costs come from bills, so they don't lag
        pytest.param(
            ReadResolution.DAY,
            [(70, 1.0), (40, 1.0), (0, None)],
            30,
            id="bill_costs",
        ),
        # Bills are the reads on billing accounts, so their cost can lag
        pytest.param(
            ReadResolution.BILLING,
            [(70, 1.0), (40, 1.0), (0, None)],
            40 + 30,
            id="billing_cost_lags",
        ),
    ],
)
async def test_coordinator_reaches_back_for_lagging_cost(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    resolution: ReadResolution,
    first_run_reads: list[tuple[int, float | None]],
    expected_days_back: int,
) -> None:
    """Test updates re-read far enough back for cost the utility publishes late, within a bound."""
    account = dataclasses.replace(
        mock_opower_api.async_get_accounts.return_value[0],
        read_resolution=resolution,
    )
    mock_opower_api.async_get_accounts.return_value = [account]
    # In the utility's time zone, where the fetch window is computed
    tz = await dt_util.async_get_time_zone("America/Los_Angeles")
    last_day = datetime.combine(
        dt_util.now(tz).date() - timedelta(days=2), time(), tzinfo=tz
    )

    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=last_day - timedelta(days=days_back),
            end_time=last_day - timedelta(days=days_back - 1),
            consumption=1.0,
            provided_cost=cost,
        )
        for days_back, cost in first_run_reads
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.reset_mock()
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # The account's own reads come first; bills for bill costs follow them
    read_call = mock_opower_api.async_get_cost_reads.await_args_list[0]
    assert read_call.args[2] == last_day - timedelta(days=expected_days_back)


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_usage_without_cost_is_not_migrated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an initial import with usage but no cost doesn't stall later updates in migration."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    def read(hour: int) -> CostRead:
        return CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, hour)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, hour + 1)),
            consumption=1.0,
            provided_cost=None,
        )

    mock_opower_api.async_get_cost_reads.return_value = [read(8)]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [read(8), read(9)]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {CONSUMPTION_ID},
        "hour",
        None,
        {"sum"},
    )
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [1.0, 2.0]
    assert not issue_registry.issues


def _hour_read(hour: int, consumption: float, cost: float | None) -> CostRead:
    return CostRead(
        start_time=dt_util.as_utc(datetime(2023, 1, 1, hour)),
        end_time=dt_util.as_utc(datetime(2023, 1, 1, hour + 1)),
        consumption=consumption,
        provided_cost=cost,
    )


async def _get_stats(hass: HomeAssistant, statistic_ids: set[str]) -> dict[str, list]:
    await async_wait_recording_done(hass)
    return await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        statistic_ids,
        "hour",
        None,
        {"state", "sum"},
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_priced_reads_ending_early_leave_cost_alone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a response whose priced reads end before the last cost statistic leaves cost and last_changed as they are."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 2.0, 0.6),
        _hour_read(10, 3.0, 0.7),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Transiently, the utility prices only the first hour, with a changed amount,
    # and returns usage up to hour 9 only.
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.9),
        _hour_read(9, 2.0, None),
    ]
    data = await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, COST_ID})
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.5, 1.1, 1.8])
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [1.0, 3.0, 6.0]
    assert data[account.utility_account_id].last_changed == dt_util.as_utc(
        datetime(2023, 1, 1, 10)
    )


def _metadata(statistic_id: str, unit: str | None = None) -> StatisticMetaData:
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=statistic_id,
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_class=EnergyConverter.UNIT_CLASS if unit else None,
        unit_of_measurement=unit,
    )


def _stat(hour: int, state: float, total: float) -> StatisticData:
    return StatisticData(
        start=dt_util.as_utc(datetime(2023, 1, 1, hour)), state=state, sum=total
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_resumes_when_only_the_opposite_statistic_has_a_row_at_start(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a compensation row at the start time doesn't make cost resume from zero."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    kwh = UnitOfEnergy.KILO_WATT_HOUR
    async_add_external_statistics(
        hass,
        _metadata(CONSUMPTION_ID, kwh),
        [_stat(8, 1.0, 1.0), _stat(9, 1.0, 2.0), _stat(10, 1.0, 3.0)],
    )
    async_add_external_statistics(
        hass,
        _metadata(RETURN_ID, kwh),
        [_stat(8, 0.0, 0.0), _stat(9, 0.0, 0.0), _stat(10, 0.0, 0.0)],
    )
    # Compensation has a row at hour 8; cost starts at hour 9.
    async_add_external_statistics(
        hass,
        _metadata(COMPENSATION_ID),
        [_stat(8, 0.25, 0.25), _stat(9, 0.0, 0.25)],
    )
    async_add_external_statistics(hass, _metadata(COST_ID), [_stat(9, 1.0, 5.0)])
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.7),
        _hour_read(9, 1.0, 0.7),
        _hour_read(10, 1.0, 0.7),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COST_ID, COMPENSATION_ID})
    # Resumes from cost at hour 9, with compensation at the same hour
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([5.0, 5.7])
    assert [s["sum"] for s in stats[COMPENSATION_ID]] == [0.25, 0.25, 0.25]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_cleared_cost_keeps_compensation_sums(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test clearing cost alone rewrites it without restarting compensation's sum."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, -0.5),
        _hour_read(9, 1.0, 0.3),
        _hour_read(10, 1.0, -0.2),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([COST_ID])
    await async_wait_recording_done(hass)
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(10, 1.0, -0.2),
        _hour_read(11, 1.0, 0.4),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COST_ID, COMPENSATION_ID})
    assert [s["sum"] for s in stats[COMPENSATION_ID]] == pytest.approx(
        [0.5, 0.5, 0.7, 0.7]
    )
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.0, 0.4])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_withdrawn_price_keeps_stored_cost(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a stored cost hour that comes back unpriced keeps its cost, and later hours are added."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 1.0, 0.6),
        _hour_read(10, 1.0, 0.7),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 1.0, None),
        _hour_read(10, 1.0, 0.7),
        _hour_read(11, 1.0, 0.8),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COST_ID, CONSUMPTION_ID})
    assert [s["state"] for s in stats[COST_ID]] == pytest.approx([0.5, 0.6, 0.7, 0.8])
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.5, 1.1, 1.8, 2.6])
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [1.0, 2.0, 3.0, 4.0]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_statistics_removed_during_update(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test statistics cleared while reads are fetched skip that update instead of failing it."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, None)]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    async def clear_while_fetching(*args: object) -> list[CostRead]:
        recorder_mock.async_clear_statistics([CONSUMPTION_ID, RETURN_ID])
        await async_wait_recording_done(hass)
        return [_hour_read(8, 1.0, None), _hour_read(9, 2.0, None)]

    mock_opower_api.async_get_cost_reads.side_effect = clear_while_fetching
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID})
    assert CONSUMPTION_ID not in stats


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_empty_response_keeps_last_changed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test an update without reads keeps last_changed instead of clearing it."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.5)]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = []
    data = await coordinator._async_update_data()

    assert data[account.utility_account_id].last_changed == dt_util.as_utc(
        datetime(2023, 1, 1, 8)
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_consumption_backfill_leaves_cost_alone(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test re-importing consumption after it was cleared doesn't rewrite existing cost."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 2.0, 0.6),
        _hour_read(10, 3.0, 0.7),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([CONSUMPTION_ID])
    await async_wait_recording_done(hass)
    # The full-history fetch comes back coarser (two reads for the three hours),
    # with costs that don't match the hourly ones
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 3.0, 1.1),
        _hour_read(10, 3.0, 9.9),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, COST_ID})
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [3.0, 6.0]
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.5, 1.1, 1.8])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_usage_only_account_creates_no_cost_statistics(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test an account without priced reads doesn't register empty cost statistics."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, None),
        _hour_read(9, 2.0, None),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    metadata = await hass.async_add_executor_job(get_metadata, hass)
    assert CONSUMPTION_ID in metadata
    assert COST_ID not in metadata
    assert COMPENSATION_ID not in metadata


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_recorder_jobs_per_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test an incremental update reads the recorder in two executor jobs, with one query for both pairs."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 2.0, None),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 2.0, 0.6),
        _hour_read(10, 3.0, None),
    ]
    instance = get_instance(hass)
    with (
        patch.object(
            instance,
            "async_add_executor_job",
            wraps=instance.async_add_executor_job,
        ) as mock_add_executor_job,
        patch(
            "homeassistant.components.opower.coordinator.statistics_during_period",
            wraps=statistics_during_period,
        ) as mock_statistics_during_period,
    ):
        await coordinator._async_update_data()
    # Last statistics, then baselines; no migration check, as every target exists
    assert mock_add_executor_job.call_count == 2
    # Both pairs resume from the same time: one query for all four statistics
    assert mock_statistics_during_period.call_count == 1


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_never_priced_hour_does_not_stall_cost(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test an hour the utility never prices doesn't stop the priced hours after it."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    for last_hour in (9, 10, 11, 12):
        mock_opower_api.async_get_cost_reads.return_value = [
            _hour_read(hour, 1.0, None if hour == 9 else 0.5)
            for hour in range(8, last_hour + 1)
        ]
        await coordinator._async_update_data()
        await async_wait_recording_done(hass)

    stats = await _get_stats(hass, {COST_ID})
    # No row for hour 9; the hours after it are added
    assert [(s["start"], s["sum"]) for s in stats[COST_ID]] == [
        (dt_util.as_utc(datetime(2023, 1, 1, hour)).timestamp(), total)
        for hour, total in ((8, 0.5), (10, 1.0), (11, 1.5), (12, 2.0))
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_cleared_return_is_rewritten_for_the_whole_window(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test clearing return alone rewrites it from the window's first read, keeping consumption."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, -1.0, None),
        _hour_read(9, 2.0, None),
        _hour_read(10, -1.0, None),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([RETURN_ID])
    await async_wait_recording_done(hass)
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(9, 2.0, None),
        _hour_read(10, -1.0, None),
        _hour_read(11, -2.0, None),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, RETURN_ID})
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [0.0, 2.0, 2.0, 2.0]
    assert [s["sum"] for s in stats[RETURN_ID]] == [0.0, 1.0, 3.0]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_consumption_removed_during_update_waits(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test consumption cleared while reads are fetched isn't rewritten for that window alone."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, None)]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    async def clear_while_fetching(*args: object) -> list[CostRead]:
        recorder_mock.async_clear_statistics([CONSUMPTION_ID])
        await async_wait_recording_done(hass)
        return [_hour_read(9, 2.0, None)]

    mock_opower_api.async_get_cost_reads.side_effect = clear_while_fetching
    data = await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID})
    assert CONSUMPTION_ID not in stats
    # Nothing was written, so last_changed stays at the last statistic
    assert data[account.utility_account_id].last_changed == dt_util.as_utc(
        datetime(2023, 1, 1, 8)
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_consumption_backfill_leaves_return_alone(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test re-importing cleared consumption doesn't rewrite the finer return statistics kept."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, None),
        _hour_read(9, -1.0, None),
        _hour_read(10, 1.0, None),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([CONSUMPTION_ID])
    await async_wait_recording_done(hass)
    # The full-history fetch comes back coarser, with other export figures
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 2.0, None),
        _hour_read(10, -3.0, None),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, RETURN_ID})
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [2.0, 2.0]
    assert [s["sum"] for s in stats[RETURN_ID]] == [0.0, 1.0, 1.0]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_consumption_backfill_continues_return(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test return continues its sums through a consumption backfill and the updates after it."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, -1.0, None) for hour in (1, 2, 3)
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([CONSUMPTION_ID])
    await async_wait_recording_done(hass)
    # The backfill reaches past return's last statistic
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, 1.0, None) for hour in range(1, 23)
    ]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    # The next update's window starts after return's last statistic before the backfill
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, -1.0, None) for hour in (20, 21, 22)
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {RETURN_ID})
    # Return carries on from 3.0 (hour 20 is the window's first read, already stored)
    assert [s["sum"] for s in stats[RETURN_ID]] == [1.0, 2.0, 3.0] + [3.0] * 17 + [
        4.0,
        5.0,
    ]


@pytest.mark.parametrize(
    ("costs", "cleared", "later_costs", "expected"),
    [
        # Compensation keeps its stored row at the unpriced hour 9
        pytest.param(
            [-0.5, -0.1, -0.2],
            COST_ID,
            [(8, -0.5), (9, None), (10, -0.2), (11, 0.4)],
            {
                COST_ID: [(8, 0.0), (10, 0.0), (11, 0.4)],
                COMPENSATION_ID: [(8, 0.5), (9, 0.6), (10, 0.8), (11, 0.8)],
            },
            id="cost_cleared",
        ),
        # Compensation gets no made-up row at the unpriced hour 9
        pytest.param(
            [0.5, 0.6, 0.7],
            COMPENSATION_ID,
            [(8, 0.5), (9, None), (10, 0.7), (11, 0.8)],
            {
                COST_ID: [(8, 0.5), (9, 1.1), (10, 1.8), (11, 2.6)],
                COMPENSATION_ID: [(8, 0.0), (10, 0.0), (11, 0.0)],
            },
            id="compensation_cleared",
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_cleared_statistic_at_an_unpriced_hour(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    costs: list[float],
    cleared: str,
    later_costs: list[tuple[int, float | None]],
    expected: dict[str, list[tuple[int, float]]],
) -> None:
    """Test one statistic of the cost pair cleared, then an hour coming back unpriced."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, 1.0, cost)
        for hour, cost in zip((8, 9, 10), costs, strict=True)
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([cleared])
    await async_wait_recording_done(hass)
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, 1.0, cost) for hour, cost in later_costs
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COST_ID, COMPENSATION_ID})
    for statistic_id, rows in expected.items():
        assert [(s["start"], s["sum"]) for s in stats[statistic_id]] == [
            (
                dt_util.as_utc(datetime(2023, 1, 1, hour)).timestamp(),
                pytest.approx(total),
            )
            for hour, total in rows
        ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_opposite_without_a_row_at_the_resume_hour(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test compensation without a row at the hour the window starts resumes from its next row."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, -0.5),
        _hour_read(9, 1.0, -0.6),
        _hour_read(10, 1.0, -0.7),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([COMPENSATION_ID])
    await async_wait_recording_done(hass)
    # Hour 9 comes back unpriced, so compensation gets no row there
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, -0.5),
        _hour_read(9, 1.0, None),
        _hour_read(10, 1.0, -0.7),
        _hour_read(11, 1.0, -0.8),
    ]
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    # The next window starts at hour 9, now priced
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(9, 1.0, -0.6),
        _hour_read(10, 1.0, -0.7),
        _hour_read(11, 1.0, -0.8),
        _hour_read(12, 1.0, -0.9),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COMPENSATION_ID})
    assert [(s["start"], s["sum"]) for s in stats[COMPENSATION_ID]] == [
        (dt_util.as_utc(datetime(2023, 1, 1, hour)).timestamp(), pytest.approx(total))
        # Like consumption and cost (gap_before_last_stat), the window's first
        # read is the baseline: no row at hour 9, and the sums carry on from 10
        for hour, total in ((8, 0.5), (10, 1.2), (11, 2.0), (12, 2.9))
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_backfill_rebuilds_cleared_cost_with_compensation_kept(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test clearing consumption and cost re-imports the full cost history even though compensation has rows."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    # Compensation gets rows (of 0) for every priced read
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, 1.0, 0.5) for hour in (8, 9, 10)
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([CONSUMPTION_ID, COST_ID])
    await async_wait_recording_done(hass)
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, 1.0, 0.5) for hour in range(5, 11)
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COST_ID, COMPENSATION_ID})
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx(
        [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
    )
    assert [s["sum"] for s in stats[COMPENSATION_ID]] == [0.0, 0.0, 0.0]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_backfill_with_a_newer_kept_statistic(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test cleared consumption is re-imported even when the reads end before return's last row."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(hour, -1.0, None) for hour in (8, 9, 10)
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    recorder_mock.async_clear_statistics([CONSUMPTION_ID])
    await async_wait_recording_done(hass)
    # The full history ends with a coarse read that starts before return's last row
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(7, 5.0, None)]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, RETURN_ID})
    assert [(s["start"], s["sum"]) for s in stats[CONSUMPTION_ID]] == [
        (dt_util.as_utc(datetime(2023, 1, 1, 7)).timestamp(), 5.0)
    ]
    assert [s["sum"] for s in stats[RETURN_ID]] == [1.0, 2.0, 3.0]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_compensation_newer_than_cost(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test cost and compensation each resume from their own last row when compensation is newer."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    kwh = UnitOfEnergy.KILO_WATT_HOUR
    async_add_external_statistics(
        hass,
        _metadata(CONSUMPTION_ID, kwh),
        [_stat(hour, 1.0, hour - 7.0) for hour in range(8, 11)],
    )
    async_add_external_statistics(
        hass,
        _metadata(RETURN_ID, kwh),
        [_stat(hour, 0.0, 0.0) for hour in range(8, 11)],
    )
    async_add_external_statistics(hass, _metadata(COST_ID), [_stat(8, 0.5, 0.5)])
    async_add_external_statistics(
        hass,
        _metadata(COMPENSATION_ID),
        [_stat(hour, 0.0, 0.0) for hour in range(8, 11)],
    )
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(11, 1.0, 0.7),
        _hour_read(12, 1.0, 0.8),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COST_ID, COMPENSATION_ID})
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.5, 1.2, 2.0])
    assert [s["sum"] for s in stats[COMPENSATION_ID]] == [0.0] * 5


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_reaches_back_for_lagging_hourly_cost(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test an hourly account reaches back for lagging cost no further than the hourly reads go."""
    freezer.move_to("2023-06-15 12:00:00-07:00")
    account = dataclasses.replace(
        mock_opower_api.async_get_accounts.return_value[0],
        read_resolution=ReadResolution.HOUR,
    )
    mock_opower_api.async_get_accounts.return_value = [account]
    tz = await dt_util.async_get_time_zone("America/Los_Angeles")
    last_day = datetime(2023, 6, 13, tzinfo=tz)
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=last_day - timedelta(days=days_back),
            end_time=last_day - timedelta(days=days_back - 1),
            consumption=1.0,
            provided_cost=cost,
        )
        for days_back, cost in ((40, 1.0), (0, None))
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.reset_mock()
    await coordinator._async_update_data()

    mock_opower_api.async_get_cost_reads.assert_awaited_once()
    # Reaching back 30 days before the last cost would start before the hourly reads
    assert mock_opower_api.async_get_cost_reads.await_args.args[2] == datetime(
        2023, 4, 16, 12, tzinfo=tz
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_resumes_from_a_far_back_row(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test compensation whose last row is long before the window continues its sum instead of restarting."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    kwh = UnitOfEnergy.KILO_WATT_HOUR
    far_back = dt_util.as_utc(datetime(2023, 1, 1, 8)) - timedelta(days=70)
    async_add_external_statistics(
        hass, _metadata(CONSUMPTION_ID, kwh), [_stat(8, 1.0, 1.0)]
    )
    async_add_external_statistics(hass, _metadata(RETURN_ID, kwh), [_stat(8, 0.0, 0.0)])
    async_add_external_statistics(hass, _metadata(COST_ID), [_stat(8, 0.5, 0.5)])
    async_add_external_statistics(
        hass,
        _metadata(COMPENSATION_ID),
        [StatisticData(start=far_back, state=5.0, sum=5.0)],
    )
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.5),
        _hour_read(9, 1.0, -0.3),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {COMPENSATION_ID})
    assert [s["sum"] for s in stats[COMPENSATION_ID]] == pytest.approx([5.0, 5.0, 5.3])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_migrates_cost_before_a_consumption_backfill(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test cost stored before compensation existed is migrated when consumption is missing too."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]

    # A credit a month and more before the latest reads, beyond the refetch window
    credit_start = dt_util.as_utc(datetime(2022, 11, 20, 8))
    reads = [
        CostRead(
            start_time=credit_start,
            end_time=credit_start + timedelta(hours=1),
            consumption=-2.0,
            provided_cost=-0.3,
        ),
        _hour_read(8, 1.0, 0.5),
        _hour_read(10, 3.0, 0.7),
    ]

    async def reads_since(
        account: Account,
        aggregate_type: AggregateType,
        start: datetime | None,
        end: datetime | None,
    ) -> list[CostRead]:
        return [read for read in reads if start is None or read.end_time > start]

    mock_opower_api.async_get_cost_reads.side_effect = reads_since
    # Cost as releases before the compensation statistic stored it: a credit is
    # a negative state. Consumption was cleared, so the next update is a backfill.
    async_add_external_statistics(
        hass,
        _metadata(COST_ID),
        [
            StatisticData(start=credit_start, state=-0.3, sum=-0.3),
            _stat(8, 0.5, 0.2),
            _stat(10, 0.7, 0.9),
        ],
    )
    await async_wait_recording_done(hass)

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    instance = get_instance(hass)
    with patch.object(
        instance, "async_add_executor_job", wraps=instance.async_add_executor_job
    ) as mock_add_executor_job:
        await coordinator._async_update_data()
    # Last statistics, then the cost history to migrate
    assert mock_add_executor_job.call_count == 2
    await async_wait_recording_done(hass)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, COST_ID, COMPENSATION_ID})
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0, 0.5, 1.2])
    assert [s["sum"] for s in stats[COMPENSATION_ID]] == pytest.approx([0.3] * 3)
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [0, 1.0, 4.0]
    assert issue_registry.async_get_issue(
        DOMAIN, f"return_to_grid_migration_{mock_config_entry.entry_id}_111111"
    )


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("statistic_id", "sums"),
    [
        pytest.param(CONSUMPTION_ID, [1.0, 3.0, 6.0, 10.0], id="consumption"),
        pytest.param(COST_ID, [0.1, 0.3, 0.6, 1.0], id="cost"),
    ],
)
async def test_coordinator_read_missing_from_a_later_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    statistic_id: str,
    sums: list[float],
) -> None:
    """Test a stored hour missing from a later response keeps its row, and the sums after it stay right."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.1),
        _hour_read(9, 2.0, 0.2),
        _hour_read(10, 3.0, 0.3),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.1),
        _hour_read(10, 3.0, 0.3),
        _hour_read(11, 4.0, 0.4),
    ]
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {statistic_id})
    assert [s["sum"] for s in stats[statistic_id]] == pytest.approx(sums)


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_duplicate_read_in_a_response(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a read repeated in one response is counted once."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.1),
        _hour_read(9, 2.0, 0.2),
        _hour_read(9, 2.0, 0.2),
        _hour_read(10, 3.0, 0.3),
    ]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CONSUMPTION_ID, COST_ID})
    assert [s["sum"] for s in stats[CONSUMPTION_ID]] == [1.0, 3.0, 6.0]
    assert [s["sum"] for s in stats[COST_ID]] == pytest.approx([0.1, 0.3, 0.6])


UTILITY_TZ = ZoneInfo("America/Los_Angeles")
type StatRow = tuple[datetime, float, float]


def _la(month: int, day: int = 1, hour: int = 0) -> datetime:
    return datetime(2023, month, day, hour, tzinfo=UTILITY_TZ)


def _bill(month: int, cost: float | None) -> CostRead:
    return CostRead(
        start_time=_la(month),
        end_time=_la(month + 1),
        consumption=100.0,
        provided_cost=cost,
    )


def _hours(
    month: int, day: int, count: int, cost: float | None = None
) -> list[CostRead]:
    """Return hourly reads with usage and, by default, no cost, as with ConEd."""
    return [
        CostRead(
            start_time=_la(month, day, hour),
            end_time=_la(month, day, hour + 1),
            consumption=1.0,
            provided_cost=cost,
        )
        for hour in range(count)
    ]


def _mock_reads(
    mock_opower_api: AsyncMock, bills: list[CostRead], fine: list[CostRead]
) -> None:
    async def get_cost_reads(
        account: Account,
        aggregate_type: AggregateType,
        start: datetime | None,
        end: datetime,
    ) -> list[CostRead]:
        if aggregate_type is not AggregateType.BILL:
            return fine
        return [read for read in bills if start is None or read.end_time > start]

    mock_opower_api.async_get_cost_reads.reset_mock()
    mock_opower_api.async_get_cost_reads.side_effect = get_cost_reads


def _bill_fetches(mock_opower_api: AsyncMock) -> list[tuple[datetime | None, datetime]]:
    return [
        (call.args[2], call.args[3])
        for call in mock_opower_api.async_get_cost_reads.await_args_list
        if call.args[1] is AggregateType.BILL
    ]


def _seed(hass: HomeAssistant, statistic_id: str, rows: list[StatRow]) -> None:
    unit = (
        UnitOfEnergy.KILO_WATT_HOUR
        if statistic_id in (CONSUMPTION_ID, RETURN_ID)
        else None
    )
    async_add_external_statistics(
        hass,
        _metadata(statistic_id, unit),
        [
            StatisticData(start=start, state=state, sum=total)
            for start, state, total in rows
        ],
    )


def _seed_usage(hass: HomeAssistant, starts: list[datetime]) -> None:
    _seed(
        hass,
        CONSUMPTION_ID,
        [(start, 1.0, index + 1.0) for index, start in enumerate(starts)],
    )
    _seed(hass, RETURN_ID, [(start, 0.0, 0.0) for start in starts])


async def _rows(hass: HomeAssistant, statistic_id: str) -> list[StatRow]:
    stats = await _get_stats(hass, {statistic_id})
    return [
        (dt_util.utc_from_timestamp(row["start"]), row["state"], row["sum"])
        for row in stats.get(statistic_id, [])
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_bill_costs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test costs come from bills when the hourly reads have none."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    # March has a net metering credit and April isn't rated yet
    bills = [_bill(1, 50.0), _bill(2, 60.0), _bill(3, -10.0), _bill(4, None)]
    _mock_reads(mock_opower_api, bills, _hours(4, 1, 3))
    await coordinator._async_update_data()

    assert [start for start, _ in _bill_fetches(mock_opower_api)] == [None]
    assert await _rows(hass, COST_ID) == [
        (_la(1), 50.0, 50.0),
        (_la(2), 60.0, 110.0),
        (_la(3), 0.0, 110.0),
    ]
    assert await _rows(hass, COMPENSATION_ID) == [
        (_la(1), 0.0, 0.0),
        (_la(2), 0.0, 0.0),
        (_la(3), 10.0, 10.0),
    ]

    await async_wait_recording_done(hass)

    # An unrated bill can also come back as $0
    bills[3:] = [_bill(4, 70.0), _bill(5, 0.0)]
    _mock_reads(mock_opower_api, bills, _hours(4, 1, 6))
    await coordinator._async_update_data()

    # From the last bill, in the utility's time zone
    [(start, end)] = _bill_fetches(mock_opower_api)
    assert start == _la(3)
    assert str(start.tzinfo) == str(end.tzinfo) == "America/Los_Angeles"

    # The hourly reads stop, but the next bill is still added
    await async_wait_recording_done(hass)

    bills[4:] = [_bill(5, 80.0)]
    _mock_reads(mock_opower_api, bills, [])
    await coordinator._async_update_data()

    assert await _rows(hass, COST_ID) == [
        (_la(1), 50.0, 50.0),
        (_la(2), 60.0, 110.0),
        (_la(3), 0.0, 110.0),
        (_la(4), 70.0, 180.0),
        (_la(5), 80.0, 260.0),
    ]
    assert (await _rows(hass, COMPENSATION_ID))[-2:] == [
        (_la(4), 0.0, 10.0),
        (_la(5), 0.0, 10.0),
    ]
    assert (await _rows(hass, CONSUMPTION_ID))[-1] == (_la(4, 1, 5), 1.0, 306.0)


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "fine_cost",
    [pytest.param(None, id="no_cost"), pytest.param(0.0, id="zero_cost")],
)
async def test_coordinator_bill_costs_after_zero_interval_costs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    fine_cost: float | None,
) -> None:
    """Test an install with $0 hourly costs switches to bills going forward.

    Bills older than the hourly reads are still in the sum.
    """
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    usage = [_la(4, 15, hour) for hour in range(3)]
    _seed_usage(hass, usage)
    _seed(hass, COST_ID, [(start, 0.0, 40.0) for start in usage])
    _seed(hass, COMPENSATION_ID, [(start, 0.0, 0.0) for start in usage])
    await async_wait_recording_done(hass)

    _mock_reads(
        mock_opower_api,
        [_bill(3, 60.0), _bill(4, 70.0), _bill(5, 80.0)],
        _hours(4, 15, 5, fine_cost),
    )
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    assert [start for start, _ in _bill_fetches(mock_opower_api)] == [_la(4, 15, 2)]
    # The April bill started before the last $0 cost, so it's left out
    assert (await _rows(hass, COST_ID))[-2:] == [
        (_la(4, 15, 2), 0.0, 40.0),
        (_la(5), 80.0, 120.0),
    ]
    assert (await _rows(hass, COMPENSATION_ID))[-1] == (_la(5), 0.0, 0.0)
    assert (await _rows(hass, CONSUMPTION_ID))[-1] == (_la(4, 15, 4), 1.0, 5.0)


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "idle_reads",
    [
        pytest.param([], id="usage_only"),
        pytest.param(
            [
                CostRead(
                    start_time=_la(4, 15, 5),
                    end_time=_la(4, 15, 6),
                    consumption=0.0,
                    provided_cost=0.0,
                )
            ],
            id="priced_idle_hour",
        ),
    ],
)
@pytest.mark.parametrize(
    "costs",
    [
        pytest.param([0.5, 0.5, 0.5], id="all_priced"),
        pytest.param([0.5, 0.0, 0.0], id="only_first_priced"),
    ],
)
async def test_coordinator_cost_outage_keeps_interval_costs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    idle_reads: list[CostRead],
    costs: list[float],
) -> None:
    """Test usage without cost, as when /cost fails, doesn't switch priced interval costs to bills."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    usage = [_la(4, 15, hour) for hour in range(3)]
    _seed_usage(hass, usage)
    cost = [
        (start, state, sum(costs[: index + 1]))
        for index, (start, state) in enumerate(zip(usage, costs, strict=True))
    ]
    _seed(hass, COST_ID, cost)
    _seed(hass, COMPENSATION_ID, [(start, 0.0, 0.0) for start in usage])
    await async_wait_recording_done(hass)

    _mock_reads(mock_opower_api, [_bill(4, 70.0)], [*_hours(4, 15, 5), *idle_reads])
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    # The idle hour is now the last stored cost, and it cost $0
    await coordinator._async_update_data()

    assert _bill_fetches(mock_opower_api) == []
    assert (await _rows(hass, COST_ID))[:3] == cost


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_lagging_interval_costs_without_new_reads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test interval costs that lag usage aren't taken for bills when there are no reads."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    usage = [_la(4, 15, hour) for hour in range(6)]
    _seed_usage(hass, usage)
    _seed(
        hass,
        COST_ID,
        [(start, 0.5, 0.5 * (index + 1)) for index, start in enumerate(usage[:3])],
    )
    _seed(hass, COMPENSATION_ID, [(start, 0.0, 0.0) for start in usage[:3]])
    await async_wait_recording_done(hass)

    _mock_reads(mock_opower_api, [_bill(4, 70.0)], [])
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    assert _bill_fetches(mock_opower_api) == []


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_interval_costs_continue_after_last_bill(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test interval costs that replace bill costs start after the last bill.

    The reads reach back to an earlier bill row, which must not become the
    point the cost resumes from.
    """
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    _seed_usage(hass, [_la(3, 9), _la(3, 9, 1)])
    _seed(hass, COST_ID, [(_la(3), 60.0, 60.0), (_la(3, 9), 70.0, 130.0)])
    _seed(hass, COMPENSATION_ID, [(_la(3), 0.0, 0.0), (_la(3, 9), 0.0, 0.0)])
    await async_wait_recording_done(hass)

    _mock_reads(
        mock_opower_api,
        [],
        [*_hours(3, 1, 1, 0.5), *_hours(3, 9, 3, 0.5)],
    )
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # The stored costs now end with interval rows
    _mock_reads(
        mock_opower_api,
        [],
        [*_hours(3, 1, 1, 0.5), *_hours(3, 9, 4, 0.5)],
    )
    await coordinator._async_update_data()

    assert _bill_fetches(mock_opower_api) == []
    assert await _rows(hass, COST_ID) == [
        (_la(3), 60.0, 60.0),
        (_la(3, 9), 70.0, 130.0),
        (_la(3, 9, 1), 0.5, 130.5),
        (_la(3, 9, 2), 0.5, 131.0),
        (_la(3, 9, 3), 0.5, 131.5),
    ]


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("stored", "days"),
    [
        pytest.param(
            [_la(3, 31), _la(4, 1), _la(4, 15), _la(4, 16)],
            [_la(3, 31), *(_la(4, day) for day in range(1, 18))],
            id="after_a_day",
        ),
        pytest.param(
            [_la(4, 1), _la(4, 8), _la(4, 22), _la(4, 23)],
            [_la(4, day) for day in range(1, 25)],
            id="after_exactly_bill_spacing",
        ),
    ],
)
async def test_coordinator_interval_cost_gap_filled_in(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    stored: list[datetime],
    days: list[datetime],
) -> None:
    """Test a gap in interval costs isn't taken for a bill, so it's filled in later."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    _seed_usage(hass, stored)
    _seed(
        hass,
        COST_ID,
        [(start, 1.0, index + 1.0) for index, start in enumerate(stored)],
    )
    _seed(hass, COMPENSATION_ID, [(start, 0.0, 0.0) for start in stored])
    await async_wait_recording_done(hass)

    _mock_reads(
        mock_opower_api,
        [],
        [
            CostRead(
                start_time=start,
                end_time=start + timedelta(days=1),
                consumption=1.0,
                provided_cost=1.0,
            )
            for start in days
        ],
    )
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    assert await _rows(hass, COST_ID) == [
        (start, 1.0, index + 1.0) for index, start in enumerate(days)
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_initial_import_with_only_bills_defers_unrated_bill(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test an initial import without day/hour reads leaves out a bill that isn't rated yet."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    bills = [_bill(1, 50.0), _bill(2, 0.0)]
    _mock_reads(mock_opower_api, bills, [])
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    assert await _rows(hass, COST_ID) == [(_la(1), 50.0, 50.0)]
    assert (await _rows(hass, CONSUMPTION_ID))[-1] == (_la(2), 100.0, 200.0)

    bills[1:] = [_bill(2, 60.0)]
    _mock_reads(mock_opower_api, bills, [])
    await coordinator._async_update_data()

    assert await _rows(hass, COST_ID) == [
        (_la(1), 50.0, 50.0),
        (_la(2), 60.0, 110.0),
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_bill_right_after_zero_interval_costs_skipped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a first bill right after $0 hourly costs is skipped, so later bills are still found."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    usage = [_la(4, 30, hour) for hour in range(21, 24)]
    _seed_usage(hass, usage)
    _seed(hass, COST_ID, [(start, 0.0, 0.0) for start in usage])
    _seed(hass, COMPENSATION_ID, [(start, 0.0, 0.0) for start in usage])
    await async_wait_recording_done(hass)

    bills = [_bill(4, 70.0), _bill(5, 80.0)]
    _mock_reads(mock_opower_api, bills, _hours(5, 1, 3))
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    assert (await _rows(hass, COST_ID))[-1] == (_la(4, 30, 23), 0.0, 0.0)

    # Without usage it can't tell bills are needed
    bills.append(_bill(6, 90.0))
    _mock_reads(mock_opower_api, bills, [])
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    assert _bill_fetches(mock_opower_api) == []

    _mock_reads(mock_opower_api, bills, _hours(5, 1, 6))
    await coordinator._async_update_data()

    assert (await _rows(hass, COST_ID))[-2:] == [
        (_la(4, 30, 23), 0.0, 0.0),
        (_la(6), 90.0, 90.0),
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_bill_right_after_single_zero_cost_row_skipped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a single $0 cost row, which looks like a bill, doesn't let a close bill in."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    _seed_usage(hass, [_la(4, 30, 22), _la(4, 30, 23)])
    _seed(hass, COST_ID, [(_la(4, 30, 23), 0.0, 0.0)])
    _seed(hass, COMPENSATION_ID, [(_la(4, 30, 23), 0.0, 0.0)])
    await async_wait_recording_done(hass)

    bills = [_bill(4, 70.0), _bill(5, 80.0)]
    _mock_reads(mock_opower_api, bills, _hours(5, 1, 3))
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    bills.append(_bill(6, 90.0))
    _mock_reads(mock_opower_api, bills, _hours(5, 1, 6))
    await coordinator._async_update_data()

    assert await _rows(hass, COST_ID) == [
        (_la(4, 30, 23), 0.0, 0.0),
        (_la(6), 90.0, 90.0),
    ]


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("cleared_id", "cleared_rows", "kept_id", "kept_rows"),
    [
        pytest.param(
            COST_ID,
            [
                (_la(1), 50.0, 50.0),
                (_la(2), 60.0, 110.0),
                (_la(3), 70.0, 180.0),
                (_la(4), 80.0, 260.0),
            ],
            COMPENSATION_ID,
            [(_la(2), 0.0, 0.0), (_la(3), 0.0, 0.0), (_la(4), 0.0, 0.0)],
            id="cost",
        ),
        pytest.param(
            COMPENSATION_ID,
            [(_la(month), 0.0, 0.0) for month in range(1, 5)],
            COST_ID,
            [(_la(2), 60.0, 110.0), (_la(3), 70.0, 180.0), (_la(4), 80.0, 260.0)],
            id="compensation",
        ),
    ],
)
async def test_coordinator_bill_costs_backfill_cleared_statistic(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    cleared_id: str,
    cleared_rows: list[StatRow],
    kept_id: str,
    kept_rows: list[StatRow],
) -> None:
    """Test clearing either bill-cost statistic backfills it from the full bill history."""
    account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    _seed_usage(hass, [_la(4, 15), _la(4, 15, 1)])
    _seed(hass, kept_id, kept_rows[:2])
    await async_wait_recording_done(hass)

    bills = [_bill(1, 50.0), _bill(2, 60.0), _bill(3, 70.0), _bill(4, 80.0)]
    _mock_reads(mock_opower_api, bills, _hours(4, 15, 3))
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    assert [start for start, _ in _bill_fetches(mock_opower_api)] == [None]
    assert await _rows(hass, kept_id) == kept_rows
    assert await _rows(hass, cleared_id) == cleared_rows


def _setup_coned_elec(mock_opower_api: AsyncMock) -> Account:
    """Configure mock_opower_api for a single hourly ConEd electric account."""
    mock_opower_api.utility = ConEd()
    account: Account = mock_opower_api.async_get_accounts.return_value[0]
    mock_opower_api.async_get_accounts.return_value = [account]
    return account


def _quarter_hour_reads(hour: int | datetime, per_quarter: float) -> list[UsageRead]:
    """Build four 15-minute realtime UsageReads for one UTC hour."""
    start = (
        dt_util.as_utc(datetime(2023, 1, 1, hour)) if isinstance(hour, int) else hour
    )
    return [
        UsageRead(
            start_time=start + timedelta(minutes=15 * q),
            end_time=start + timedelta(minutes=15 * (q + 1)),
            consumption=per_quarter,
        )
        for q in range(4)
    ]


async def test_coordinator_realtime_update_interval(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test polling interval is 1h for realtime-capable utilities and 12h otherwise."""
    assert OpowerStatisticsCoordinator(
        hass, mock_config_entry, mock_opower_api
    ).update_interval == timedelta(hours=12)
    mock_opower_api.utility = ConEd()
    assert OpowerStatisticsCoordinator(
        hass, mock_config_entry, mock_opower_api
    ).update_interval == timedelta(hours=1)


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_usage_merges_and_fills_gaps(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test realtime reads fill internal/trailing gaps, skip partial hours, and leave cost unpriced."""
    _setup_coned_elec(mock_opower_api)

    # Verified reads have an internal hole at hour 9; realtime covers 8, 9, 11 and partial 12
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.1),
        _hour_read(10, 3.0, 0.3),
    ]
    partial_hour_12 = [
        UsageRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 12, 0)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 12, 15)),
            consumption=0.9,
        ),
        UsageRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 12, 15)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 12, 30)),
            consumption=0.9,
        ),
    ]
    mock_opower_api.async_get_realtime_usage_reads.return_value = (
        _quarter_hour_reads(8, 0.99)  # Must not overwrite verified hour 8
        + _quarter_hour_reads(9, 0.5)  # Fills internal hole (2.0 kWh)
        + _quarter_hour_reads(11, 1.0)  # Appends trailing hour (4.0 kWh)
        + partial_hour_12  # Incomplete hour skipped
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 2.0, 3.0, 4.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.0, 6.0, 10.0]
    )
    # Cost only records verified priced hours (8 and 10)
    assert [s["state"] for s in stats[CNED_COST_ID]] == pytest.approx([0.1, 0.3])
    assert [s["sum"] for s in stats[CNED_COST_ID]] == pytest.approx([0.1, 0.4])

    # Next 12h full refresh: verified reads backfill 9 and 11 with updated usage and pricing
    freezer.tick(timedelta(hours=12))
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.1),
        _hour_read(9, 2.1, 0.21),
        _hour_read(10, 3.0, 0.3),
        _hour_read(11, 4.0, 0.4),
    ]
    mock_opower_api.async_get_realtime_usage_reads.return_value = []
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.1, 6.1, 10.1]
    )
    assert [s["sum"] for s in stats[CNED_COST_ID]] == pytest.approx(
        [0.1, 0.31, 0.61, 1.01]
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_usage_api_error_falls_back(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test a realtime API error falls back to historical reads."""
    _setup_coned_elec(mock_opower_api)
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.5, 0.2)]
    mock_opower_api.async_get_realtime_usage_reads.side_effect = ApiException(
        status=503, url="https://cned.opower.com", message="unavailable"
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.5])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_skipped_for_day_resolution(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test realtime usage is not queried for accounts with DAY read resolution."""
    mock_opower_api.utility = ConEd()
    day_account = mock_opower_api.async_get_accounts.return_value[1]
    assert day_account.read_resolution is ReadResolution.DAY
    mock_opower_api.async_get_accounts.return_value = [day_account]
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 0)),
            end_time=dt_util.as_utc(datetime(2023, 1, 2, 0)),
            consumption=5.0,
            provided_cost=1.0,
        )
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    assert coordinator.update_interval == timedelta(hours=1)
    await coordinator._async_update_data()
    mock_opower_api.async_get_realtime_usage_reads.assert_not_called()
    assert coordinator.update_interval == timedelta(hours=12)

    # A manual refresh within 12h still runs a full refresh for DAY-only entries
    mock_opower_api.async_get_cost_reads.reset_mock()
    await coordinator._async_update_data()
    assert mock_opower_api.async_get_cost_reads.await_count > 0
    mock_opower_api.async_get_realtime_usage_reads.assert_not_called()


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("historical_reads", "expected_consumption", "expected_cost"),
    [
        pytest.param(
            [
                CostRead(
                    start_time=datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
                    end_time=datetime(2026, 11, 1, 5, 0, tzinfo=UTC),
                    consumption=0.5,
                    provided_cost=0.05,
                )
            ],
            [(0.5, 0.5), (1.0, 1.5), (2.0, 3.5)],
            [(datetime(2026, 11, 1, 4, 0, tzinfo=UTC).timestamp(), 0.05, 0.05)],
            id="both_fallback_hours_from_realtime",
        ),
        pytest.param(
            [
                CostRead(
                    start_time=datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
                    end_time=datetime(2026, 11, 1, 5, 0, tzinfo=UTC),
                    consumption=0.5,
                    provided_cost=0.05,
                ),
                CostRead(
                    start_time=datetime(2026, 11, 1, 5, 0, tzinfo=UTC).astimezone(
                        ZoneInfo("America/New_York")
                    ),
                    end_time=datetime(2026, 11, 1, 6, 0, tzinfo=UTC).astimezone(
                        ZoneInfo("America/New_York")
                    ),
                    consumption=1.2,
                    provided_cost=0.12,
                ),
            ],
            [(0.5, 0.5), (1.2, 1.7), (2.0, 3.7)],
            [
                (datetime(2026, 11, 1, 4, 0, tzinfo=UTC).timestamp(), 0.05, 0.05),
                (datetime(2026, 11, 1, 5, 0, tzinfo=UTC).timestamp(), 0.12, 0.17),
            ],
            id="first_hour_from_zoneinfo_cost_read",
        ),
    ],
)
async def test_coordinator_realtime_usage_dst_fallback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    historical_reads: list[CostRead],
    expected_consumption: list[tuple[float, float]],
    expected_cost: list[tuple[float, float, float]],
) -> None:
    """Test both DST fall-back 01:00 hours persist without collapsing or suppressing each other."""
    _setup_coned_elec(mock_opower_api)

    # 2026-11-01 05:00 UTC = 01:00 EDT (fold=0), 06:00 UTC = 01:00 EST (fold=1)
    hour_0 = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)
    hour_1 = datetime(2026, 11, 1, 5, 0, tzinfo=UTC)
    hour_2 = datetime(2026, 11, 1, 6, 0, tzinfo=UTC)
    mock_opower_api.async_get_cost_reads.return_value = historical_reads
    realtime_reads = _quarter_hour_reads(hour_1, 0.25) + _quarter_hour_reads(
        hour_2, 0.5
    )
    # Add a duplicate interval
    realtime_reads.append(realtime_reads[0])
    mock_opower_api.async_get_realtime_usage_reads.return_value = realtime_reads

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
    assert [(s["start"], s["state"], s["sum"]) for s in stats[CNED_CONSUMPTION_ID]] == [
        (
            ts,
            pytest.approx(state),
            pytest.approx(total),
        )
        for ts, (state, total) in zip(
            (hour_0.timestamp(), hour_1.timestamp(), hour_2.timestamp()),
            expected_consumption,
            strict=True,
        )
    ]
    assert [
        (s["start"], s["state"], s["sum"]) for s in stats.get(CNED_COST_ID, [])
    ] == [
        (ts, pytest.approx(state), pytest.approx(total))
        for ts, state, total in expected_cost
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_excludes_reads_inside_daily_interval(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test realtime hours overlapping a daily historical read are excluded on initial import."""
    _setup_coned_elec(mock_opower_api)

    day_start = datetime(2023, 1, 1, 5, 0, tzinfo=UTC)
    day_end = day_start + timedelta(days=1)

    async def reads_by_agg(
        acc: Account,
        aggregate_type: AggregateType,
        start: datetime | None,
        end: datetime | None,
    ) -> list[CostRead]:
        if aggregate_type is AggregateType.DAY:
            return [
                CostRead(
                    start_time=day_start,
                    end_time=day_end,
                    consumption=10.0,
                    provided_cost=2.0,
                )
            ]
        return []

    mock_opower_api.async_get_cost_reads.side_effect = reads_by_agg
    inside_hour = day_start + timedelta(hours=5)
    after_hour = day_end
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        inside_hour, 0.5
    ) + _quarter_hour_reads(after_hour, 0.25)

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
    assert [(s["start"], s["state"], s["sum"]) for s in stats[CNED_CONSUMPTION_ID]] == [
        (day_start.timestamp(), pytest.approx(10.0), pytest.approx(10.0)),
        (after_hour.timestamp(), pytest.approx(1.0), pytest.approx(11.0)),
    ]
    assert [(s["start"], s["state"], s["sum"]) for s in stats[CNED_COST_ID]] == [
        (day_start.timestamp(), pytest.approx(2.0), pytest.approx(2.0)),
    ]

    # Follow-up hourly tick (+1h) and 12h full refresh with empty hourly reads must not double-count inside_hour
    for delta in (timedelta(hours=1), timedelta(hours=11)):
        freezer.tick(delta)
        coordinator.data = await coordinator._async_update_data()
        await async_wait_recording_done(hass)
        stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
        assert [
            (s["start"], s["state"], s["sum"]) for s in stats[CNED_CONSUMPTION_ID]
        ] == [
            (day_start.timestamp(), pytest.approx(10.0), pytest.approx(10.0)),
            (after_hour.timestamp(), pytest.approx(1.0), pytest.approx(11.0)),
        ]


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("quarter_specs", "expected_consumption", "expected_return"),
    [
        pytest.param(
            [
                (1.0, None, None),
                (1.0, None, None),
                (-1.0, None, None),
                (-1.0, None, None),
            ],
            [0.5, 2.0],
            [0.0, 2.0],
            id="mixed_sign_intervals",
        ),
        pytest.param(
            [(0.0, 0.5, 0.25)] * 4,
            [0.5, 2.0],
            [0.0, 1.0],
            id="explicit_imported_exported_registers",
        ),
    ],
)
async def test_coordinator_realtime_import_export_aggregation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    quarter_specs: list[tuple[float, float | None, float | None]],
    expected_consumption: list[float],
    expected_return: list[float],
) -> None:
    """Test realtime aggregation preserves import/export from mixed signs or explicit registers."""
    _setup_coned_elec(mock_opower_api)
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 0.5, 0.05)]
    hour_9 = dt_util.as_utc(datetime(2023, 1, 1, 9))
    mock_opower_api.async_get_realtime_usage_reads.return_value = [
        UsageRead(
            start_time=hour_9 + timedelta(minutes=15 * q),
            end_time=hour_9 + timedelta(minutes=15 * (q + 1)),
            consumption=consumption,
            imported=imported,
            exported=exported,
        )
        for q, (consumption, imported, exported) in enumerate(quarter_specs)
    ]

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_RETURN_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        expected_consumption
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [expected_consumption[0], sum(expected_consumption)]
    )
    assert [s["state"] for s in stats[CNED_RETURN_ID]] == pytest.approx(expected_return)
    assert [s["sum"] for s in stats[CNED_RETURN_ID]] == pytest.approx(
        [expected_return[0], sum(expected_return)]
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_skips_empty_initial_import_and_retries_history(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty initial historical response does not let realtime suppress future backfill."""
    _setup_coned_elec(mock_opower_api)

    # First run: historical queries return empty, realtime has data -> skipped
    mock_opower_api.async_get_cost_reads.return_value = []
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        10, 0.5
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    assert await _get_stats(hass, {CNED_CONSUMPTION_ID}) == {}

    # Intermediate hourly tick (+1h) also skips realtime while initial history is empty
    freezer.tick(timedelta(hours=1))
    coordinator.data = await coordinator._async_update_data()
    assert await _get_stats(hass, {CNED_CONSUMPTION_ID}) == {}

    # Next 12h full refresh: full historical import (BILL/DAY/HOUR) runs and realtime appends after it
    agg_types_seen: list[AggregateType] = []

    async def reads_by_agg(
        acc: Account,
        aggregate_type: AggregateType,
        start: datetime | None,
        end: datetime | None,
    ) -> list[CostRead]:
        agg_types_seen.append(aggregate_type)
        if aggregate_type is AggregateType.HOUR:
            return [_hour_read(8, 1.0, 0.1)]
        return []

    freezer.tick(timedelta(hours=11))
    mock_opower_api.async_get_cost_reads.side_effect = reads_by_agg
    coordinator.data = await coordinator._async_update_data()

    assert agg_types_seen == [
        AggregateType.BILL,
        AggregateType.DAY,
        AggregateType.HOUR,
    ]
    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0, 2.0])
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0, 3.0])


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "has_gas_reads",
    [
        pytest.param(True, id="populated_gas_account"),
        pytest.param(False, id="empty_gas_account"),
    ],
)
async def test_coordinator_realtime_hourly_tick_skips_historical_and_reuses_forecasts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    has_gas_reads: bool,
) -> None:
    """Test intermediate hourly ticks skip forecasts/historical/DAY accounts and resume full refresh at 12h."""
    mock_opower_api.utility = ConEd()
    elec_account, gas_account = mock_opower_api.async_get_accounts.return_value
    assert elec_account.read_resolution is ReadResolution.HOUR
    assert gas_account.read_resolution is ReadResolution.DAY

    async def reads_by_account(
        acc: Account,
        aggregate_type: AggregateType,
        start: datetime | None,
        end: datetime | None,
    ) -> list[CostRead]:
        if acc.utility_account_id == elec_account.utility_account_id:
            return (
                [_hour_read(8, 1.0, 0.1)]
                if aggregate_type is AggregateType.HOUR
                else []
            )
        if has_gas_reads and aggregate_type is AggregateType.DAY:
            return [
                CostRead(
                    start_time=dt_util.as_utc(datetime(2023, 1, 1, 0)),
                    end_time=dt_util.as_utc(datetime(2023, 1, 2, 0)),
                    consumption=5.0,
                    provided_cost=1.0,
                )
            ]
        return []

    mock_opower_api.async_get_cost_reads.side_effect = reads_by_account
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        9, 0.5
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    first_data = coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    expected_gas_last_changed = (
        dt_util.as_utc(datetime(2023, 1, 1, 0)) if has_gas_reads else None
    )
    assert coordinator.update_interval == timedelta(hours=1)
    assert mock_opower_api.async_get_cost_reads.await_count > 0
    assert (
        first_data[gas_account.utility_account_id].last_changed
        == expected_gas_last_changed
    )

    # Intermediate hourly tick (+1h): no historical reads, realtime only for elec
    mock_opower_api.async_get_cost_reads.reset_mock()
    mock_opower_api.async_get_realtime_usage_reads.reset_mock()
    mock_opower_api.async_get_realtime_usage_reads.return_value = (
        _quarter_hour_reads(8, 9.99)  # Must not overwrite verified hour 8
        + _quarter_hour_reads(9, 0.5)
        + _quarter_hour_reads(10, 0.75)  # Appends new trailing hour (3.0 kWh)
    )
    freezer.tick(timedelta(hours=1))
    hourly_data = coordinator.data = await coordinator._async_update_data()

    mock_opower_api.async_get_cost_reads.assert_not_called()
    mock_opower_api.async_get_realtime_usage_reads.assert_awaited_once_with(
        elec_account
    )
    assert (
        hourly_data[gas_account.utility_account_id].last_changed
        == expected_gas_last_changed
    )
    assert (
        hourly_data[gas_account.utility_account_id].last_updated
        == first_data[gas_account.utility_account_id].last_updated
    )
    assert hourly_data[elec_account.utility_account_id].last_changed == dt_util.as_utc(
        datetime(2023, 1, 1, 10)
    )
    assert (
        hourly_data[elec_account.utility_account_id].last_updated
        > first_data[elec_account.utility_account_id].last_updated
    )

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 2.0, 3.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.0, 6.0]
    )

    # Full refresh resumes at 12h after the initial full refresh
    freezer.tick(timedelta(hours=11))
    await coordinator._async_update_data()
    assert mock_opower_api.async_get_cost_reads.await_count > 0


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_hourly_tick_fills_gaps_and_revises(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test intermediate hourly ticks backfill gaps and apply realtime revisions."""
    _setup_coned_elec(mock_opower_api)

    # Full refresh: verified 8 and 10 (hole at 9), realtime has 11 only
    mock_opower_api.async_get_cost_reads.return_value = [
        _hour_read(8, 1.0, 0.1),
        _hour_read(10, 3.0, 0.3),
    ]
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        11, 1.0
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.0, 4.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 4.0, 8.0]
    )

    # +1h: realtime covers 8..10 (ends before last_start 11); fills 9 without overwriting 8, 10, or 11
    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_cost_reads.reset_mock()
    mock_opower_api.async_get_realtime_usage_reads.return_value = (
        _quarter_hour_reads(8, 9.99)
        + _quarter_hour_reads(9, 0.5)  # 2.0 kWh gap fill
        + _quarter_hour_reads(10, 9.99)
    )
    coordinator.data = await coordinator._async_update_data()
    mock_opower_api.async_get_cost_reads.assert_not_called()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 2.0, 3.0, 4.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.0, 6.0, 10.0]
    )

    # +1h: realtime revises 9 (to 2.5 kWh) and 11 (to 4.5 kWh)
    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        9, 0.625
    ) + _quarter_hour_reads(11, 1.125)
    coordinator.data = await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 2.5, 3.0, 4.5]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.5, 6.5, 11.0]
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_hourly_tick_api_error_skips_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test realtime API errors on hourly ticks skip only the failed account and preserve cached data."""
    mock_opower_api.utility = ConEd()
    first_account: Account = mock_opower_api.async_get_accounts.return_value[0]
    second_account = dataclasses.replace(
        first_account,
        uuid="333333-uuid",
        utility_account_id="333333",
        id="333333",
    )
    second_consumption_id = "opower:cned_elec_333333_energy_consumption"
    mock_opower_api.async_get_accounts.return_value = [first_account, second_account]
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.5, 0.2)]
    mock_opower_api.async_get_realtime_usage_reads.return_value = []

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    first_data = coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    async def realtime_by_account(acc: Account) -> list[UsageRead]:
        if acc.utility_account_id == first_account.utility_account_id:
            raise ApiException(
                status=503, url="https://cned.opower.com", message="unavailable"
            )
        return _quarter_hour_reads(9, 0.5)

    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_realtime_usage_reads.side_effect = realtime_by_account
    hourly_data = coordinator.data = await coordinator._async_update_data()

    # Cached last_updated for the failed account is preserved; second account updates
    assert (
        hourly_data[first_account.utility_account_id].last_updated
        == first_data[first_account.utility_account_id].last_updated
    )
    assert (
        hourly_data[second_account.utility_account_id].last_updated
        > first_data[second_account.utility_account_id].last_updated
    )
    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, second_consumption_id})
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.5])
    assert [s["sum"] for s in stats[second_consumption_id]] == pytest.approx([1.5, 3.5])


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("error", "expected_exception"),
    [
        pytest.param(
            InvalidAuth("bad credentials"), ConfigEntryAuthFailed, id="invalid_auth"
        ),
        pytest.param(
            MfaChallenge("MFA required", Mock()),
            ConfigEntryAuthFailed,
            id="mfa_challenge",
        ),
        pytest.param(
            CannotConnect("connection reset"), UpdateFailed, id="cannot_connect"
        ),
    ],
)
async def test_coordinator_realtime_hourly_tick_errors_raise(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
    error: Exception,
    expected_exception: type[ConfigEntryAuthFailed | UpdateFailed],
) -> None:
    """Test auth, MFA, and connection errors on hourly ticks propagate out of refresh."""
    _setup_coned_elec(mock_opower_api)
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.5, 0.2)]
    mock_opower_api.async_get_realtime_usage_reads.return_value = []

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_realtime_usage_reads.side_effect = error

    with pytest.raises(expected_exception):
        await coordinator._async_update_data()


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_post_advance_full_refresh_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a full-refresh realtime error after realtime advanced ahead keeps consumption monotonic and updates cost."""
    _setup_coned_elec(mock_opower_api)

    # Run 1: historical hour 8 is unpriced; realtime advances consumption to hour 9
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=dt_util.as_utc(datetime(2023, 1, 1, 8)),
            end_time=dt_util.as_utc(datetime(2023, 1, 1, 9)),
            consumption=1.0,
            provided_cost=None,
        )
    ]
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        9, 0.5
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Run 2 (+12h): hour 8 is now priced, historical still stops before hour 9, realtime errors
    freezer.tick(timedelta(hours=12))
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.15)]
    mock_opower_api.async_get_realtime_usage_reads.side_effect = ApiException(
        status=503, url="https://cned.opower.com", message="unavailable"
    )
    await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
    # Consumption stays monotonic (skipped because historical ends before last_start 9)
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0, 3.0])
    # Cost still updates with the newly priced hour 8
    assert [s["sum"] for s in stats[CNED_COST_ID]] == pytest.approx([0.15])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_extra_not_in_fine_reads_for_bill_costs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unpriced realtime extra reads stay out of fine_reads for bill-cost detection."""
    _setup_coned_elec(mock_opower_api)

    # Run 1: 1 stored interval-cost row (fewer than 2, so _has_interval_costs is False)
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.1)]
    mock_opower_api.async_get_realtime_usage_reads.return_value = []

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Run 2 (+12h): zero-usage historical hourly read + unpriced realtime read.
    # If realtime extra leaked into fine_reads, _async_costs_only_on_bills would
    # return True and trigger an AggregateType.BILL fetch.
    freezer.tick(timedelta(hours=12))
    mock_opower_api.async_get_cost_reads.reset_mock()
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 0.0, 0.0)]
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        9, 0.5
    )
    coordinator.data = await coordinator._async_update_data()

    assert _bill_fetches(mock_opower_api) == []
    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID, CNED_COST_ID})
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0, 3.0])
    assert [s["sum"] for s in stats[CNED_COST_ID]] == pytest.approx([0.1])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_established_account_empty_full_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty 12h refresh on an established account still completes and preserves verified intervals."""
    _setup_coned_elec(mock_opower_api)

    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.1)]
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        9, 0.5
    )

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # +12h full refresh gets transient empty historical reads
    freezer.tick(timedelta(hours=12))
    mock_opower_api.async_get_cost_reads.return_value = []
    mock_opower_api.async_get_realtime_usage_reads.reset_mock()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)
    mock_opower_api.async_get_realtime_usage_reads.assert_not_called()

    # +1h intermediate tick runs realtime-only (does not retry full refresh) and keeps hour 8 verified
    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_cost_reads.reset_mock()
    mock_opower_api.async_get_realtime_usage_reads.return_value = (
        _quarter_hour_reads(8, 9.99)
        + _quarter_hour_reads(9, 0.5)
        + _quarter_hour_reads(10, 0.75)
    )
    coordinator.data = await coordinator._async_update_data()

    mock_opower_api.async_get_cost_reads.assert_not_called()
    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 2.0, 3.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [1.0, 3.0, 6.0]
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_restart_empty_full_refresh_waits_for_verified_intervals(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test hourly ticks skip realtime after restart until a full refresh rebuilds verified intervals."""
    _setup_coned_elec(mock_opower_api)

    # Seed stored verified hour 8 before restart
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.1)]
    mock_opower_api.async_get_realtime_usage_reads.return_value = []
    initial_coordinator = OpowerStatisticsCoordinator(
        hass, mock_config_entry, mock_opower_api
    )
    await initial_coordinator.async_shutdown()
    await initial_coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # Restart: new coordinator has empty in-memory caches; first full refresh gets empty history
    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    mock_opower_api.async_get_cost_reads.return_value = []
    restart_data = coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # +1h: realtime is skipped until verified intervals are rebuilt, so billed hour 8 is not overwritten
    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_realtime_usage_reads.reset_mock()
    mock_opower_api.async_get_realtime_usage_reads.return_value = _quarter_hour_reads(
        8, 9.99
    ) + _quarter_hour_reads(9, 0.5)
    hourly_data = coordinator.data = await coordinator._async_update_data()

    mock_opower_api.async_get_realtime_usage_reads.assert_not_called()
    assert hourly_data["111111"].last_updated == restart_data["111111"].last_updated
    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0])
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0])

    # +12h: full refresh rebuilds verified intervals and admits unverified hour 9 only
    freezer.tick(timedelta(hours=11))
    mock_opower_api.async_get_cost_reads.return_value = [_hour_read(8, 1.0, 0.1)]
    coordinator.data = await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0, 2.0])
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx([1.0, 3.0])


@pytest.mark.usefixtures("recorder_mock")
async def test_coordinator_realtime_hourly_tick_revises_without_preceding_baseline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test hourly backfill and revision preserve sums and trailing hours when no row precedes the 7d window."""
    _setup_coned_elec(mock_opower_api)

    day_1 = dt_util.as_utc(datetime(2023, 1, 1, 0))
    day_10_h9 = dt_util.as_utc(datetime(2023, 1, 10, 9))
    day_10_h10 = dt_util.as_utc(datetime(2023, 1, 10, 10))
    day_10_h11 = dt_util.as_utc(datetime(2023, 1, 10, 11))
    day_10_h12 = dt_util.as_utc(datetime(2023, 1, 10, 12))

    # Full refresh: verified day 1 (50 kWh) and verified day 10 hour 10 (3 kWh) separated by >7 days
    mock_opower_api.async_get_cost_reads.return_value = [
        CostRead(
            start_time=day_1,
            end_time=day_1 + timedelta(hours=1),
            consumption=50.0,
            provided_cost=5.0,
        ),
        CostRead(
            start_time=day_10_h10,
            end_time=day_10_h11,
            consumption=3.0,
            provided_cost=0.3,
        ),
    ]
    mock_opower_api.async_get_realtime_usage_reads.return_value = []

    coordinator = OpowerStatisticsCoordinator(hass, mock_config_entry, mock_opower_api)
    await coordinator.async_shutdown()
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    # +1h: backfill hour 9 (no predecessor within 7d) + append trailing hour 11 while keeping hour 10
    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_realtime_usage_reads.return_value = (
        _quarter_hour_reads(day_10_h9, 0.5)  # 2.0 kWh
        + _quarter_hour_reads(day_10_h10, 9.99)  # verified, filtered
        + _quarter_hour_reads(day_10_h11, 1.0)  # 4.0 kWh
    )
    coordinator.data = await coordinator._async_update_data()
    await async_wait_recording_done(hass)

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [50.0, 2.0, 3.0, 4.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [50.0, 52.0, 55.0, 59.0]
    )

    # +1h: revise hour 9 itself (still no predecessor within 7d) + append trailing hour 12
    freezer.tick(timedelta(hours=1))
    mock_opower_api.async_get_realtime_usage_reads.return_value = (
        _quarter_hour_reads(day_10_h9, 0.625)  # 2.5 kWh revision
        + _quarter_hour_reads(day_10_h11, 1.0)
        + _quarter_hour_reads(day_10_h12, 0.25)  # 1.0 kWh
    )
    coordinator.data = await coordinator._async_update_data()

    stats = await _get_stats(hass, {CNED_CONSUMPTION_ID})
    assert [s["state"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [50.0, 2.5, 3.0, 4.0, 1.0]
    )
    assert [s["sum"] for s in stats[CNED_CONSUMPTION_ID]] == pytest.approx(
        [50.0, 52.5, 55.5, 59.5, 60.5]
    )
