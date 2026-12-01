"""Tests for NEPViewer sensor platform."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock

from aionepviewer import (
    Device,
    DeviceStatisticsOverview,
    NepAuthError,
    NepConnectionError,
    NepSessionError,
    SiteModulesData,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.nepviewer.coordinator import SCAN_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import LAST_REPORTED, api_timestamp

pytestmark = pytest.mark.freeze_time(LAST_REPORTED)

SITE_ENTITY_ID = "sensor.test_site_current_power"
DEVICE_ENTITY_ID = "sensor.test_device_current_power"
LAST_REPORTED_ENTITY_ID = "sensor.test_device_last_reported"
PANEL_ENTITY_ID = "sensor.test_device_panel_1_current_power"


@pytest.mark.usefixtures("mock_nepviewer")
async def test_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test sensor entity registration and states."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_nepviewer")
async def test_sensor_names_unique_per_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that every sensor has its own name, so none falls back to its device class."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    names_by_device: dict[str | None, list[str | None]] = {}
    for entry in er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    ):
        assert entry.translation_key, entry.entity_id
        names_by_device.setdefault(entry.device_id, []).append(entry.original_name)
    for names in names_by_device.values():
        assert len(names) == len(set(names)), names


async def test_update_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that sensors become unavailable when the API cannot be reached."""
    caplog.set_level(logging.INFO)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"

    mock_nepviewer.get_site_overview.side_effect = NepConnectionError
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(SITE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert caplog.text.count("nepviewer is unavailable") == 1

    mock_nepviewer.get_site_overview.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"
    assert caplog.text.count("Fetching nepviewer data recovered") == 1


async def test_missing_panel(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that only the panel becomes unavailable when it is no longer reported."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == "750.0"

    mock_nepviewer.get_site_modules.return_value = SiteModulesData({"list": []})
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"


async def test_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that sensors become unavailable when the credentials are rejected."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_nepviewer.get_site_overview.side_effect = NepAuthError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SITE_ENTITY_ID).state == STATE_UNAVAILABLE


async def test_session_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that polling goes on when another client takes over the session."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_nepviewer.get_site_overview.side_effect = NepSessionError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_nepviewer.get_site_overview.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"


@pytest.mark.parametrize(
    ("power", "timeout"),
    [
        pytest.param(1500.0, timedelta(minutes=90), id="producing"),
        pytest.param(0.0, timedelta(days=1), id="idle"),
    ],
)
async def test_not_reporting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    power: float,
    timeout: timedelta,
) -> None:
    """Test that sensors are unavailable while the inverter does not report."""
    caplog.set_level(logging.INFO)
    overview = mock_nepviewer.get_device_statistics_overview.return_value
    overview.raw_data["totalNow"] = power
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.move_to(LAST_REPORTED + timeout - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"
    assert hass.states.get(DEVICE_ENTITY_ID).state == str(power)
    assert hass.states.get(PANEL_ENTITY_ID).state == "750.0"

    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(DEVICE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(PANEL_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get(LAST_REPORTED_ENTITY_ID).state == LAST_REPORTED.isoformat()
    assert caplog.text.count("Test Device stopped reporting to NEPViewer") == 1

    overview.raw_data["lastUpdateTime"] = api_timestamp(dt_util.utcnow())
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"
    assert hass.states.get(DEVICE_ENTITY_ID).state == str(power)
    assert hass.states.get(PANEL_ENTITY_ID).state == "750.0"
    assert caplog.text.count("Test Device is reporting to NEPViewer again") == 1


async def test_one_device_not_reporting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that the site stays available while another inverter reports."""
    freezer.move_to(LAST_REPORTED + timedelta(hours=2))
    stale = mock_nepviewer.get_device_statistics_overview.return_value
    fresh = DeviceStatisticsOverview(
        {**stale.raw_data, "lastUpdateTime": api_timestamp(dt_util.utcnow())}
    )
    mock_nepviewer.get_devices.return_value.append(
        Device({"sid": "test_sid", "sn": "FRESH_SN", "alias": "Fresh Device"})
    )
    mock_nepviewer.get_device_statistics_overview.side_effect = {
        "TEST_SN": stale,
        "FRESH_SN": fresh,
    }.get
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(DEVICE_ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.fresh_device_current_power").state == "1500.0"
    assert hass.states.get(SITE_ENTITY_ID).state == "1500.0"


@pytest.mark.parametrize(
    ("overview", "site_detail"),
    [
        pytest.param({"lastUpdateTime": 0}, {}, id="no_timestamp"),
        pytest.param({}, {"timezone": ""}, id="no_time_zone"),
    ],
)
async def test_unknown_last_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    overview: dict[str, int],
    site_detail: dict[str, str],
) -> None:
    """Test that values are kept when the report time is unknown."""
    mock_nepviewer.get_device_statistics_overview.return_value.raw_data.update(overview)
    mock_nepviewer.get_site_detail.return_value.raw_data.update(site_detail)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(LAST_REPORTED_ENTITY_ID).state == STATE_UNKNOWN
    assert hass.states.get(DEVICE_ENTITY_ID).state == "1500.0"


async def test_site_detail_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a site detail that failed to load is fetched on later updates."""
    mock_nepviewer.get_site_detail.side_effect = NepConnectionError
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(LAST_REPORTED_ENTITY_ID).state == STATE_UNKNOWN

    mock_nepviewer.get_site_detail.side_effect = None
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert hass.states.get(LAST_REPORTED_ENTITY_ID).state == LAST_REPORTED.isoformat()
    assert mock_nepviewer.get_site_detail.call_count == 2


async def test_reported_units(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nepviewer: MagicMock,
) -> None:
    """Test that values are converted from the units NEPViewer reports."""
    production = {
        "today": "0.005",
        "todayUnit": "MWh",
        "total": "0.1",
        "totalUnit": "MWh",
    }
    mock_nepviewer.get_site_overview.return_value.raw_data.update(
        statisticsProduction=production,
        energy={"PVPanel": {"power": 1.5, "powerUnit": "kW"}},
    )
    mock_nepviewer.get_device_statistics_overview.return_value.raw_data.update(
        totalNow=1.5, totalNowUnit="kW", production=production
    )
    (device,) = mock_nepviewer.get_site_modules.return_value.raw_data["list"]
    device["modules"][0].update(
        now=0.75, nowUnit="kW", todayPower=0.0025, todayPowerUnit="MWh"
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for entity_id, state in (
        (SITE_ENTITY_ID, "1500.0"),
        ("sensor.test_site_energy_today", "5.0"),
        ("sensor.test_site_lifetime_energy", "100.0"),
        (DEVICE_ENTITY_ID, "1500.0"),
        ("sensor.test_device_energy_today", "5.0"),
        ("sensor.test_device_lifetime_energy", "100.0"),
        (PANEL_ENTITY_ID, "750.0"),
        ("sensor.test_device_panel_1_energy_today", "2.5"),
    ):
        assert hass.states.get(entity_id).state == state, entity_id
