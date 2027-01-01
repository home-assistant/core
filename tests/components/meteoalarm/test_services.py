"""Tests for the MeteoAlarm services."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from meteoalarmapi import ServerError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.meteoalarm.const import DOMAIN
from homeassistant.components.meteoalarm.coordinator import (
    MIN_FETCH_INTERVAL,
    SCAN_INTERVAL,
)
from homeassistant.components.meteoalarm.services import MeteoAlarmService
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import ALERT

RAIN_ALERT = ALERT | {
    "event": "Minor rain warning",
    "awareness_level": "2; yellow; Moderate",
    "awareness_type": "10; Rain",
    "expires": "2026-01-01T15:00:00+00:00",
    "identifier": "2.49.0.0.528.0.TEST.20260101080000.2",
}

pytestmark = pytest.mark.freeze_time("2026-01-01T12:00:00+00:00")


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _get_warnings(hass: HomeAssistant, entry_id: str) -> ServiceResponse:
    return await hass.services.async_call(
        DOMAIN,
        MeteoAlarmService.GET_WARNINGS,
        {CommonServiceArgument.CONFIG_ENTRY_ID: entry_id},
        blocking=True,
        return_response=True,
    )


async def test_get_warnings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every warning is returned in order, without fetching them again."""
    api = mock_meteoalert.return_value
    api.async_get_alerts.return_value = [ALERT, RAIN_ALERT]
    await _setup(hass, mock_config_entry)
    api.async_get_alerts.reset_mock()

    assert await _get_warnings(hass, mock_config_entry.entry_id) == snapshot
    api.async_get_alerts.assert_not_called()


async def test_get_warnings_none(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
) -> None:
    """Test the list is empty when there is no warning."""
    mock_meteoalert.return_value.async_get_alerts.return_value = []
    await _setup(hass, mock_config_entry)

    assert await _get_warnings(hass, mock_config_entry.entry_id) == {"warnings": []}


async def test_get_warnings_leaves_out_expired(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a warning is left out once it expires, even before the next update."""
    expiring = RAIN_ALERT | {"expires": "2026-01-01T12:02:00+00:00"}
    mock_meteoalert.return_value.async_get_alerts.return_value = [ALERT, expiring]
    await _setup(hass, mock_config_entry)

    freezer.move_to("2026-01-01T12:02:00+00:00")

    assert await _get_warnings(hass, mock_config_entry.entry_id) == {
        "warnings": [ALERT]
    }


async def test_get_warnings_replaces_surrogates(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
) -> None:
    """Test characters that JSON can't encode are replaced."""
    mock_meteoalert.return_value.async_get_alerts.return_value = [
        ALERT | {"headline": "Wind \ud83c"}
    ]
    await _setup(hass, mock_config_entry)

    assert await _get_warnings(hass, mock_config_entry.entry_id) == {
        "warnings": [ALERT | {"headline": "Wind ?"}]
    }


async def test_get_warnings_updates_stale_data(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test stale warnings are updated first, as with the sensor disabled."""
    api = mock_meteoalert.return_value
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        mock_config_entry.entry_id,
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)

    api.async_get_alerts.reset_mock()
    api.async_get_alerts.return_value = [ALERT, RAIN_ALERT]
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    api.async_get_alerts.assert_not_called()

    # The second call uses the data from the first
    for _ in range(2):
        assert await _get_warnings(hass, mock_config_entry.entry_id) == {
            "warnings": [ALERT, RAIN_ALERT]
        }
    api.async_get_alerts.assert_called_once()


@pytest.mark.parametrize("cancel_first", [False, True])
async def test_get_warnings_overlapping_calls(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
    cancel_first: bool,
) -> None:
    """Test overlapping calls share an update, unless it's cancelled."""
    api = mock_meteoalert.return_value
    api.async_get_alerts.return_value = []
    await _setup(hass, mock_config_entry)

    started = asyncio.Event()
    release = asyncio.Event()

    async def _fetch() -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [ALERT]

    api.async_get_alerts.reset_mock()
    api.async_get_alerts.side_effect = _fetch
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))

    first = hass.async_create_task(_get_warnings(hass, mock_config_entry.entry_id))
    await started.wait()
    second = hass.async_create_task(_get_warnings(hass, mock_config_entry.entry_id))
    await asyncio.sleep(0)
    if cancel_first:
        first.cancel()
    release.set()

    assert await second == {"warnings": [ALERT]}
    assert api.async_get_alerts.call_count == (2 if cancel_first else 1)


async def test_get_warnings_during_scheduled_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a call during a scheduled update waits for it and uses its result."""
    api = mock_meteoalert.return_value
    api.async_get_alerts.return_value = []
    await _setup(hass, mock_config_entry)

    started = asyncio.Event()
    release = asyncio.Event()

    async def _fetch() -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [ALERT]

    api.async_get_alerts.reset_mock()
    api.async_get_alerts.side_effect = _fetch
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await started.wait()
    call = hass.async_create_task(_get_warnings(hass, mock_config_entry.entry_id))
    await asyncio.sleep(0)
    release.set()

    assert await call == {"warnings": [ALERT]}
    api.async_get_alerts.assert_called_once()


async def test_get_warnings_while_unreachable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the last known warnings are returned while MeteoAlarm is unreachable."""
    await _setup(hass, mock_config_entry)

    mock_meteoalert.return_value.async_get_alerts.side_effect = ServerError("500")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("binary_sensor.test_province").state == STATE_UNAVAILABLE

    assert await _get_warnings(hass, mock_config_entry.entry_id) == {
        "warnings": [ALERT]
    }


async def test_get_warnings_retries_after_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a call fetches again after a failed update, however recent."""
    api = mock_meteoalert.return_value
    await _setup(hass, mock_config_entry)

    api.async_get_alerts.side_effect = ServerError("500")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("binary_sensor.test_province").state == STATE_UNAVAILABLE

    api.async_get_alerts.side_effect = None
    api.async_get_alerts.return_value = [RAIN_ALERT]

    assert await _get_warnings(hass, mock_config_entry.entry_id) == {
        "warnings": [RAIN_ALERT]
    }
    assert hass.states.get("binary_sensor.test_province").state == STATE_ON


async def test_get_warnings_reuses_recent_data(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the warnings are only fetched again once they're a minute old."""
    api = mock_meteoalert.return_value
    await _setup(hass, mock_config_entry)
    api.async_get_alerts.reset_mock()

    freezer.tick(MIN_FETCH_INTERVAL - 1)
    await _get_warnings(hass, mock_config_entry.entry_id)
    api.async_get_alerts.assert_not_called()

    freezer.tick(1)
    await _get_warnings(hass, mock_config_entry.entry_id)
    api.async_get_alerts.assert_called_once()


async def test_get_warnings_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an error is raised if the known warnings expired while unreachable."""
    await _setup(hass, mock_config_entry)

    mock_meteoalert.return_value.async_get_alerts.side_effect = ServerError("500")
    freezer.move_to("2026-01-01T18:00:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    with pytest.raises(HomeAssistantError) as err:
        await _get_warnings(hass, mock_config_entry.entry_id)
    assert err.value.translation_key == "warnings_unknown"


@pytest.mark.usefixtures("mock_meteoalert")
async def test_get_warnings_entry_not_loaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an entry that is not loaded raises a validation error."""
    await _setup(hass, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    with pytest.raises(ServiceValidationError) as err:
        await _get_warnings(hass, mock_config_entry.entry_id)
    assert err.value.translation_key == "service_config_entry_not_loaded"


@pytest.mark.usefixtures("mock_meteoalert")
async def test_get_warnings_entry_not_found(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an unknown entry raises a validation error."""
    await _setup(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as err:
        await _get_warnings(hass, "unknown")
    assert err.value.translation_key == "service_config_entry_not_found"
