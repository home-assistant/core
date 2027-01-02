"""Test the import of the energy Netatmo records for a gateway."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pyatmo
from pyatmo.modules.module import EnergyHistoryMixin
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import RecorderInstanceContextManager

from homeassistant.components.netatmo.energy_statistics import (
    async_import_energy_statistics,
)
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .common import selected_platforms

HOUR = 3600


@pytest.fixture(autouse=True)
async def mock_recorder_before_hass(
    async_test_recorder: RecorderInstanceContextManager,
) -> None:
    """Set up the recorder before Home Assistant."""


def _history(*hours: tuple[datetime, int]):
    """Stand in for the library call that reads the hourly energy."""

    async def _update(self: EnergyHistoryMixin, **kwargs) -> None:
        self.historical_data = [
            {
                "startTimeUnix": int(start.timestamp()),
                "endTimeUnix": int(start.timestamp()) + HOUR,
                "Wh": energy,
            }
            for start, energy in hours
        ]

    return patch.object(EnergyHistoryMixin, "async_update_measures", _update)


async def _stored(hass: HomeAssistant, since: datetime) -> dict[str, list]:
    await async_wait_recording_done(hass)
    return await hass.async_add_executor_job(
        statistics_during_period,
        hass,
        since,
        None,
        None,
        "hour",
        None,
        {"state", "sum"},
    )


async def test_gateway_energy_statistics(
    recorder_mock: Recorder,
    netatmo_auth: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Finished hours are stored, and a second import continues the sum."""
    now = datetime(2026, 1, 10, 12, 30, tzinfo=dt_util.UTC)
    freezer.move_to(now)
    ten = now.replace(hour=10, minute=0)
    eleven = ten + timedelta(hours=1)
    noon = eleven + timedelta(hours=1)

    with (
        selected_platforms([]),
        _history((ten, 500), (eleven, 250), (noon, 100)),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        first = await _stored(hass, ten)

    assert first
    for rows in first.values():
        # The hour that has not ended yet is left out.
        assert [row["state"] for row in rows] == [0.5, 0.25]
        assert [row["sum"] for row in rows] == [0.5, 0.75]

    freezer.move_to(now + timedelta(hours=1))
    with _history((ten, 500), (eleven, 250), (noon, 300)):
        await async_import_energy_statistics(hass, config_entry.runtime_data.account)
        second = await _stored(hass, ten)

    for rows in second.values():
        assert [row["sum"] for row in rows] == [0.5, 0.75, 1.05]


async def test_gateway_energy_api_error(
    recorder_mock: Recorder,
    netatmo_auth: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """A refused request leaves the integration loaded and stores nothing."""
    with (
        selected_platforms([]),
        patch.object(
            EnergyHistoryMixin,
            "async_update_measures",
            side_effect=pyatmo.ApiError("429"),
        ) as update,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    update.assert_called()

    assert not await _stored(hass, dt_util.utcnow() - timedelta(days=40))


@pytest.mark.freeze_time("2026-01-10 12:30:00+00:00")
async def test_gateway_energy_from_api_answer(
    recorder_mock: Recorder,
    netatmo_auth: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """An answer of the API, read by the library, ends up in the statistics."""
    ten = datetime(2026, 1, 10, 10, tzinfo=dt_util.UTC)
    with selected_platforms([]), _history():
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    account = config_entry.runtime_data.account
    # Netatmo reports the middle of each slot.
    body = [
        {
            "beg_time": int(ten.timestamp()) + HOUR // 2,
            "step_time": HOUR,
            "value": [[None, 500], [None, 250]],
        }
    ]
    answer = AsyncMock(json=AsyncMock(return_value={"body": body}))
    with patch.object(
        account.auth, "async_post_api_request", AsyncMock(return_value=answer)
    ) as request:
        await async_import_energy_statistics(hass, account)
        stored = await _stored(hass, ten)

    params = request.call_args.kwargs["params"]
    assert params["device_id"] == params["module_id"]
    assert stored
    for rows in stored.values():
        assert [row["sum"] for row in rows] == [0.5, 0.75]


async def test_gateway_energy_empty_answer(
    recorder_mock: Recorder,
    netatmo_auth: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An answer without values does not import the previous history again."""
    now = datetime(2026, 1, 10, 12, 30, tzinfo=dt_util.UTC)
    freezer.move_to(now)
    ten = now.replace(hour=10, minute=0)
    earlier = ten - timedelta(days=3)
    with selected_platforms([]), _history((earlier, 500), (ten, 500)):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await async_wait_recording_done(hass)

    # The library leaves historical_data as it was.
    with patch.object(EnergyHistoryMixin, "async_update_measures", AsyncMock()):
        await async_import_energy_statistics(hass, config_entry.runtime_data.account)
        stored = await _stored(hass, earlier)

    assert stored
    for rows in stored.values():
        assert [row["sum"] for row in rows] == [0.5, 1.0]


async def test_gateway_energy_after_long_gap(
    recorder_mock: Recorder,
    netatmo_auth: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The sum goes on after a gap longer than the longest import."""
    before = datetime(2026, 1, 10, 10, tzinfo=dt_util.UTC)
    freezer.move_to(before + timedelta(hours=2))
    with selected_platforms([]), _history((before, 100000)):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await async_wait_recording_done(hass)

    after = before + timedelta(days=90)
    freezer.move_to(after + timedelta(hours=2))
    account = config_entry.runtime_data.account
    with _history((after, 500)):
        await async_import_energy_statistics(hass, account)
        await async_wait_recording_done(hass)
        await async_import_energy_statistics(hass, account)
        stored = await _stored(hass, before)

    assert stored
    for rows in stored.values():
        assert [row["sum"] for row in rows] == [100.0, 100.5]


async def test_gateway_energy_hour_left_out(
    recorder_mock: Recorder,
    netatmo_auth: None,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A stored hour that a later answer leaves out stays in the sum."""
    now = datetime(2026, 1, 10, 13, 30, tzinfo=dt_util.UTC)
    freezer.move_to(now)
    ten = now.replace(hour=10, minute=0)
    eleven = ten + timedelta(hours=1)
    noon = eleven + timedelta(hours=1)
    with selected_platforms([]), _history((ten, 500), (eleven, 1000), (noon, 250)):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await async_wait_recording_done(hass)

    with _history((ten, 500), (noon, 350)):
        await async_import_energy_statistics(hass, config_entry.runtime_data.account)
        stored = await _stored(hass, ten)

    assert stored
    for rows in stored.values():
        assert [row["sum"] for row in rows] == [0.5, 1.5, 1.85]
