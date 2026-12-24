"""Test Withings weight statistics backfill."""

import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from functools import partial
import threading
from typing import Any, override
from unittest.mock import AsyncMock, patch

from aiowithings import Measurement, MeasurementAttribution, MeasurementType
from aiowithings.models import MeasurementGroup, MeasurementGroupCategory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import RecorderInstanceGenerator

from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.models import (
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.components.recorder.tasks import RecorderTask
from homeassistant.components.withings.const import DOMAIN
from homeassistant.const import (
    ATTR_CONFIG_ENTRY_ID,
    EVENT_HOMEASSISTANT_STARTED,
    UnitOfMass,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import load_measurements_fixture, setup_integration

ENTITY_ID = "sensor.henk_weight"
RENAMED_ENTITY_ID = "sensor.renamed_weight"
ACTION = "backfill_weight_statistics"
START = datetime(2020, 1, 1, 10, tzinfo=UTC)

pytestmark = pytest.mark.freeze_time("2023-10-21 12:30:00+00:00")


@pytest.fixture
def enable_missing_statistics() -> bool:
    """Run Recorder's startup statistics recovery."""
    return True


@pytest.fixture
def recorder_config() -> dict[str, Any]:
    """Record only the weight sensor, not every sensor Withings creates."""
    return {"include": {"entities": [ENTITY_ID, RENAMED_ENTITY_ID]}}


@pytest.fixture
def hass(recorder_db_url: str, hass: HomeAssistant) -> HomeAssistant:
    """Prepare the database before the credentials fixture creates Home Assistant."""
    return hass


@pytest.mark.parametrize(
    ("unit", "expected_mean"),
    [(UnitOfMass.KILOGRAMS, 71), (UnitOfMass.POUNDS, 156.52820615126308)],
)
async def test_backfill_preserves_statistics(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    unit: str,
    expected_mean: float,
) -> None:
    """Import missing hours once using the current entity ID and statistics unit."""
    await setup_integration(hass, polling_config_entry, False)
    entity_registry.async_update_entity(ENTITY_ID, new_entity_id=RENAMED_ENTITY_ID)
    await hass.async_block_till_done()
    state_before = hass.states.get(RENAMED_ENTITY_ID)
    assert state_before is not None

    metadata = StatisticMetaData(
        statistic_id=RENAMED_ENTITY_ID,
        source="recorder",
        name=None,
        mean_type=StatisticMeanType.ARITHMETIC,
        has_sum=False,
        unit_class="mass",
        unit_of_measurement=unit,
    )
    existing_hour = START + timedelta(days=1)
    async_import_statistics(
        hass,
        metadata,
        [{"start": existing_hour, "mean": 80, "min": 79, "max": 81}],
    )
    await async_wait_recording_done(hass)
    original_metadata = await recorder_mock.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={RENAMED_ENTITY_ID})
    )

    group = load_measurements_fixture()[0]
    withings.get_measurement_in_period.return_value = [
        replace(
            group,
            taken_at=START + timedelta(minutes=15),
            measurements=[Measurement(MeasurementType.WEIGHT, 70)],
        ),
        replace(
            group,
            group_id=2,
            taken_at=datetime(2020, 1, 1, 11, 45, tzinfo=timezone(timedelta(hours=1))),
            measurements=[Measurement(MeasurementType.WEIGHT, 72)],
        ),
        replace(group, group_id=3, taken_at=existing_hour),
        replace(
            group,
            group_id=4,
            taken_at=START - timedelta(hours=1),
            attribution=MeasurementAttribution.DEVICE_ENTRY_FOR_USER_AMBIGUOUS,
        ),
        replace(
            group,
            group_id=5,
            taken_at=START - timedelta(hours=2),
            category=MeasurementGroupCategory.USER_OBJECTIVES,
        ),
        replace(group, group_id=6, taken_at=datetime(2023, 10, 21, 11, tzinfo=UTC)),
        replace(group, group_id=7, taken_at=datetime(2023, 10, 21, 12, tzinfo=UTC)),
    ]
    withings.get_measurement_in_period.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        ACTION,
        {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
        blocking=True,
    )
    await async_wait_recording_done(hass)
    withings.get_measurement_in_period.assert_awaited_once_with(
        dt_util.utc_from_timestamp(0),
        datetime(2023, 10, 21, 11, tzinfo=UTC),
        [MeasurementType.WEIGHT],
    )
    before_repeat = await recorder_mock.async_add_executor_job(
        statistics_during_period,
        hass,
        START - timedelta(days=1),
        None,
        {RENAMED_ENTITY_ID},
        "hour",
        {"mass": unit},
        {"mean", "min", "max"},
    )
    rows = before_repeat[RENAMED_ENTITY_ID]
    assert [row["start"] for row in rows] == [
        START.timestamp(),
        existing_hour.timestamp(),
    ]
    assert rows[0]["mean"] == pytest.approx(expected_mean)
    assert rows[0]["min"] == pytest.approx(expected_mean * 70 / 71)
    assert rows[0]["max"] == pytest.approx(expected_mean * 72 / 71)
    assert (rows[1]["mean"], rows[1]["min"], rows[1]["max"]) == (80, 79, 81)

    await hass.services.async_call(
        DOMAIN,
        ACTION,
        {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
        blocking=True,
    )
    await async_wait_recording_done(hass)
    assert (
        await recorder_mock.async_add_executor_job(
            statistics_during_period,
            hass,
            START - timedelta(days=1),
            None,
            {RENAMED_ENTITY_ID},
            "hour",
            {"mass": unit},
            {"mean", "min", "max"},
        )
        == before_repeat
    )
    stored_metadata = await recorder_mock.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={RENAMED_ENTITY_ID})
    )
    assert stored_metadata == original_metadata
    assert hass.states.get(RENAMED_ENTITY_ID) == state_before
    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize(
    ("sensor_options", "unit", "expected_mean"),
    [
        ({}, UnitOfMass.KILOGRAMS, 70),
        (
            {"unit_of_measurement": UnitOfMass.POUNDS},
            UnitOfMass.POUNDS,
            154.32358352941432,
        ),
    ],
)
async def test_backfill_without_existing_statistics(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    sensor_options: dict[str, str],
    unit: str,
    expected_mean: float,
) -> None:
    """Create native weight statistics in the sensor's unit without another sensor."""
    await setup_integration(hass, polling_config_entry, False)
    entity_registry.async_update_entity_options(ENTITY_ID, "sensor", sensor_options)
    await hass.async_block_till_done()
    withings.get_measurement_in_period.return_value = [
        replace(load_measurements_fixture()[0], taken_at=START)
    ]
    await hass.services.async_call(
        DOMAIN,
        ACTION,
        {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
        blocking=True,
    )
    await async_wait_recording_done(hass)
    rows = await recorder_mock.async_add_executor_job(
        statistics_during_period, hass, START, None, {ENTITY_ID}, "hour", None, {"mean"}
    )
    assert len(rows[ENTITY_ID]) == 1
    assert rows[ENTITY_ID][0]["mean"] == pytest.approx(expected_mean)
    metadata = await recorder_mock.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={ENTITY_ID})
    )
    assert metadata[ENTITY_ID][1]["unit_of_measurement"] == unit
    assert metadata[ENTITY_ID][1]["source"] == "recorder"


async def test_backfill_before_recorder_ready(
    hass: HomeAssistant,
    async_setup_recorder_instance: RecorderInstanceGenerator,
    recorder_config: dict[str, Any],
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Reject the request before Recorder queues its missing statistics."""
    hass.set_state(CoreState.not_running)
    await async_setup_recorder_instance(hass, recorder_config)
    await setup_integration(hass, polling_config_entry, False)
    withings.get_measurement_in_period.reset_mock()
    withings.get_measurement_in_period.return_value = []

    try:
        with pytest.raises(HomeAssistantError, match="Recorder is not ready"):
            await hass.services.async_call(
                DOMAIN,
                ACTION,
                {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
                blocking=True,
            )
        withings.get_measurement_in_period.assert_not_awaited()
    finally:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await async_wait_recording_done(hass)


@dataclass
class BlockRecorderTask(RecorderTask):
    """Hold queued statistics until the test releases Recorder."""

    release: threading.Event

    @override
    def run(self, instance: Recorder) -> None:
        """Wait for the action to reach the queue."""
        self.release.wait(10)


async def test_backfill_during_recorder_retry(
    hass: HomeAssistant,
    async_setup_recorder_instance: RecorderInstanceGenerator,
    recorder_config: dict[str, Any],
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Reject an import until Recorder finishes retrying missing statistics."""
    retry_queued = asyncio.Event()
    release = threading.Event()

    def retry_later(instance: Recorder) -> bool:
        instance.queue_task(BlockRecorderTask(release))
        hass.loop.call_soon_threadsafe(retry_queued.set)
        return False

    with patch(
        "homeassistant.components.recorder.tasks.statistics.compile_missing_statistics",
        retry_later,
    ):
        recorder = await async_setup_recorder_instance(
            hass, recorder_config, wait_recorder=False
        )
        await recorder.async_recorder_ready.wait()
        await retry_queued.wait()

    try:
        await setup_integration(hass, polling_config_entry, False)
        withings.get_measurement_in_period.reset_mock()
        withings.get_measurement_in_period.return_value = []
        with pytest.raises(HomeAssistantError, match="Recorder is not ready"):
            await hass.services.async_call(
                DOMAIN,
                ACTION,
                {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
                blocking=True,
            )
        withings.get_measurement_in_period.assert_not_awaited()
    finally:
        release.set()
        await async_wait_recording_done(hass)

    withings.get_measurement_in_period.return_value = [
        replace(load_measurements_fixture()[0], taken_at=START)
    ]
    await hass.services.async_call(
        DOMAIN,
        ACTION,
        {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
        blocking=True,
    )
    await async_wait_recording_done(hass)
    rows = await recorder.async_add_executor_job(
        statistics_during_period, hass, START, None, {ENTITY_ID}, "hour", None, {"mean"}
    )
    assert [row["mean"] for row in rows[ENTITY_ID]] == [70]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(None, id="permanent_database_error"),
        pytest.param(RuntimeError("Recovery failed"), id="unexpected_error"),
    ],
)
async def test_backfill_after_recorder_recovery_failure(
    hass: HomeAssistant,
    async_setup_recorder_instance: RecorderInstanceGenerator,
    recorder_config: dict[str, Any],
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    error: Exception | None,
) -> None:
    """Explain how to recover after a terminal statistics error."""
    # The database retry wrapper returns True on a permanent error.
    with patch(
        "homeassistant.components.recorder.tasks.statistics.compile_missing_statistics",
        return_value=True,
        side_effect=error,
    ):
        recorder = await async_setup_recorder_instance(hass, recorder_config)
        await recorder.async_recorder_ready.wait()
        await async_wait_recording_done(hass)

    await setup_integration(hass, polling_config_entry, False)
    withings.get_measurement_in_period.reset_mock()
    with pytest.raises(HomeAssistantError, match="restart Home Assistant"):
        await hass.services.async_call(
            DOMAIN,
            ACTION,
            {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
            blocking=True,
        )
    withings.get_measurement_in_period.assert_not_awaited()


async def test_backfill_preserves_queued_statistics(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Hours Recorder has queued but not stored yet are preserved."""
    await setup_integration(hass, polling_config_entry, False)
    group = load_measurements_fixture()[0]
    measurements = [Measurement(MeasurementType.WEIGHT, 70)]
    withings.get_measurement_in_period.return_value = [
        replace(group, taken_at=START, measurements=measurements),
        replace(
            group,
            group_id=2,
            taken_at=START + timedelta(hours=1),
            measurements=measurements,
        ),
    ]
    release = threading.Event()
    recorder_mock.queue_task(BlockRecorderTask(release))
    async_import_statistics(
        hass,
        StatisticMetaData(
            statistic_id=ENTITY_ID,
            source="recorder",
            name=None,
            mean_type=StatisticMeanType.ARITHMETIC,
            has_sum=False,
            unit_class="mass",
            unit_of_measurement=UnitOfMass.KILOGRAMS,
        ),
        [{"start": START, "mean": 80, "min": 79, "max": 81}],
    )

    get_commit_future = recorder_mock.async_get_commit_future

    def release_after_sync_queued() -> asyncio.Future[None] | None:
        future = get_commit_future()
        release.set()
        return future

    try:
        with patch.object(
            recorder_mock, "async_get_commit_future", release_after_sync_queued
        ):
            await hass.services.async_call(
                DOMAIN,
                ACTION,
                {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
                blocking=True,
            )
    finally:
        release.set()
    await async_wait_recording_done(hass)
    rows = await recorder_mock.async_add_executor_job(
        statistics_during_period, hass, START, None, {ENTITY_ID}, "hour", None, {"mean"}
    )
    assert [row["mean"] for row in rows[ENTITY_ID]] == [80, 70]


async def test_backfill_preserves_late_statistics(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Preserve an hour Recorder writes after the action reads the database."""
    await setup_integration(hass, polling_config_entry, False)
    group = load_measurements_fixture()[0]
    withings.get_measurement_in_period.return_value = [
        replace(group, taken_at=START),
        replace(group, group_id=2, taken_at=START + timedelta(hours=1)),
    ]

    def import_after_retry(
        hass: HomeAssistant, metadata: StatisticMetaData, *args: Any, **kwargs: Any
    ) -> None:
        # A delayed live statistics task can finish ahead of the queued import.
        async_import_statistics(
            hass, metadata, [{"start": START, "mean": 80, "min": 79, "max": 81}]
        )
        async_import_statistics(hass, metadata, *args, **kwargs)

    with patch(
        "homeassistant.components.withings.services.async_import_statistics",
        import_after_retry,
    ):
        await hass.services.async_call(
            DOMAIN,
            ACTION,
            {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
            blocking=True,
        )
    await async_wait_recording_done(hass)
    rows = await recorder_mock.async_add_executor_job(
        statistics_during_period,
        hass,
        START,
        None,
        {ENTITY_ID},
        "hour",
        None,
        {"mean", "min", "max"},
    )
    assert [(row["mean"], row["min"], row["max"]) for row in rows[ENTITY_ID]] == [
        (80, 79, 81),
        (70, 70, 70),
    ]


async def test_backfill_recorder_timeout(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """A stalled Recorder must not leave an import queued after a timeout."""
    await setup_integration(hass, polling_config_entry, False)
    withings.get_measurement_in_period.return_value = [
        replace(load_measurements_fixture()[0], taken_at=START)
    ]
    with (
        patch.object(
            recorder_mock,
            "async_get_commit_future",
            return_value=hass.loop.create_future(),
        ),
        patch("homeassistant.components.withings.services.RECORDER_TIMEOUT", 0),
        pytest.raises(HomeAssistantError, match="Recorder is not ready"),
    ):
        await hass.services.async_call(
            DOMAIN,
            ACTION,
            {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
            blocking=True,
        )
    await async_wait_recording_done(hass)
    assert (
        await recorder_mock.async_add_executor_job(
            partial(get_metadata, hass, statistic_ids={ENTITY_ID})
        )
        == {}
    )


async def test_backfill_api_failure(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """A failed history request does not import partial statistics."""
    await setup_integration(hass, polling_config_entry, False)
    withings.get_measurement_in_period.side_effect = TimeoutError
    with pytest.raises(HomeAssistantError, match="Could not retrieve weight history"):
        await hass.services.async_call(
            DOMAIN,
            ACTION,
            {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
            blocking=True,
        )
    assert (
        await recorder_mock.async_add_executor_job(
            partial(get_metadata, hass, statistic_ids={ENTITY_ID})
        )
        == {}
    )


async def test_backfill_sensor_renamed_during_fetch(
    hass: HomeAssistant,
    recorder_mock: Recorder,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Do not import under the old ID when the sensor is renamed during a fetch."""
    await setup_integration(hass, polling_config_entry, False)

    async def rename_during_fetch(*args: object) -> list[MeasurementGroup]:
        entity_registry.async_update_entity(ENTITY_ID, new_entity_id=RENAMED_ENTITY_ID)
        return [replace(load_measurements_fixture()[0], taken_at=START)]

    withings.get_measurement_in_period.side_effect = rename_during_fetch
    with pytest.raises(ServiceValidationError, match="weight sensor changed"):
        await hass.services.async_call(
            DOMAIN,
            ACTION,
            {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
            blocking=True,
        )
    await async_wait_recording_done(hass)
    assert (
        await recorder_mock.async_add_executor_job(
            partial(get_metadata, hass, statistic_ids={ENTITY_ID, RENAMED_ENTITY_ID})
        )
        == {}
    )


async def test_backfill_requires_recorder(
    hass: HomeAssistant,
    withings: AsyncMock,
    polling_config_entry: MockConfigEntry,
) -> None:
    """Explain the missing Recorder prerequisite before fetching history."""
    await setup_integration(hass, polling_config_entry, False)
    withings.get_measurement_in_period.reset_mock()
    with pytest.raises(
        ServiceValidationError, match="Recorder integration must be enabled"
    ):
        await hass.services.async_call(
            DOMAIN,
            ACTION,
            {ATTR_CONFIG_ENTRY_ID: polling_config_entry.entry_id},
            blocking=True,
        )
    withings.get_measurement_in_period.assert_not_awaited()
