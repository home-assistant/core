"""Tests for Islamic Prayer Times init."""

from unittest.mock import MagicMock, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.islamic_prayer_times.const import (
    CONF_ASR_OFFSET,
    CONF_CALC_METHOD,
    CONF_DHUHR_OFFSET,
    CONF_FAJR_ANGLE,
    CONF_ISHA_ANGLE,
    CONF_MAGHRIB_ANGLE,
    CONF_MAGHRIB_OFFSET,
    CONF_OFFSETS,
    CONF_SUNRISE_OFFSET,
    DOMAIN,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import NOW, PRAYER_TIMES


@pytest.fixture(autouse=True)
async def set_utc(hass: HomeAssistant) -> None:
    """Set timezone to UTC."""
    await hass.config.async_set_time_zone("UTC")


async def test_successful_config_entry(hass: HomeAssistant) -> None:
    """Test that Islamic Prayer Times is configured successfully."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
    )
    entry.add_to_hass(hass)

    with patch(
        "prayer_times_calculator_offline.PrayerTimesCalculator.fetch_prayer_times",
        return_value=PRAYER_TIMES,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test removing Islamic Prayer Times."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
    )
    entry.add_to_hass(hass)

    with patch(
        "prayer_times_calculator_offline.PrayerTimesCalculator.fetch_prayer_times",
        return_value=PRAYER_TIMES,
    ):
        await hass.config_entries.async_setup(entry.entry_id)

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED


async def test_options_listener(
    hass: HomeAssistant,
    prayer_entry: MockConfigEntry,
    schedules: dict[str, dict[str, str | int | None]],
) -> None:
    """Ensure updating options triggers a coordinator refresh."""
    assert (
        hass.states.get("sensor.islamic_prayer_times_isha_prayer").state
        == "2019-12-31T18:52:00+00:00"
    )
    schedules["2019-12-31"]["Isha"] = "2019-12-31T19:00:00+00:00"

    hass.config_entries.async_update_entry(
        prayer_entry, options={CONF_CALC_METHOD: "makkah"}
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.islamic_prayer_times_isha_prayer").state
        == "2019-12-31T19:00:00+00:00"
    )


@pytest.mark.parametrize(
    ("object_id", "old_unique_id"),
    [
        (
            "fajer_prayer",
            "Fajr",
        ),
        (
            "dhuhr_prayer",
            "Dhuhr",
        ),
    ],
)
async def test_migrate_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    object_id: str,
    old_unique_id: str,
) -> None:
    """Test unique id migration."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)

    entity: er.RegistryEntry = entity_registry.async_get_or_create(
        suggested_object_id=object_id,
        domain=SENSOR_DOMAIN,
        platform=DOMAIN,
        unique_id=old_unique_id,
        config_entry=entry,
    )
    assert entity.unique_id == old_unique_id

    with (
        patch(
            "prayer_times_calculator_offline.PrayerTimesCalculator.fetch_prayer_times",
            return_value=PRAYER_TIMES,
        ),
        freeze_time(NOW),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_migrated = entity_registry.async_get(entity.entity_id)
    assert entity_migrated
    assert entity_migrated.unique_id == f"{entry.entry_id}-{old_unique_id}"


async def test_migration_from_1_1_to_1_2(hass: HomeAssistant) -> None:
    """Test migrating from version 1.1 to 1.2."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "prayer_times_calculator_offline.PrayerTimesCalculator.fetch_prayer_times",
            return_value=PRAYER_TIMES,
        ),
        freeze_time(NOW),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.data == {
        CONF_LATITUDE: hass.config.latitude,
        CONF_LONGITUDE: hass.config.longitude,
    }
    assert entry.minor_version == 2


@pytest.mark.usefixtures("prayer_entry")
async def test_update_scheduling(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that integration schedules update immediately after Islamic midnight."""
    freezer.move_to("2020-01-01T00:44:00Z")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.islamic_prayer_times_fajr_prayer").state
        == "2019-12-31T06:09:00+00:00"
    )

    freezer.move_to("2020-01-01T00:44:01Z")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.islamic_prayer_times_fajr_prayer").state
        == "2020-01-01T06:10:00+00:00"
    )


async def test_custom_angles_and_offsets_passed_to_calculator(
    hass: HomeAssistant,
    prayer_entry: MockConfigEntry,
    mock_calculator: MagicMock,
) -> None:
    """Test custom angles and minute offsets are forwarded to PrayerTimesCalculator."""
    mock_calculator.reset_mock()
    hass.config_entries.async_update_entry(
        prayer_entry,
        options={
            CONF_CALC_METHOD: "custom",
            CONF_FAJR_ANGLE: 18.0,
            CONF_MAGHRIB_ANGLE: 0.0,
            CONF_ISHA_ANGLE: 16.0,
            CONF_OFFSETS: {
                CONF_SUNRISE_OFFSET: -7,
                CONF_DHUHR_OFFSET: 5,
                CONF_ASR_OFFSET: 4,
                CONF_MAGHRIB_OFFSET: 7,
            },
        },
    )
    await hass.async_block_till_done()

    assert mock_calculator.called
    for call in mock_calculator.call_args_list:
        kwargs = call.kwargs
        assert kwargs["calculation_method"] == "custom"
        assert kwargs["fajr_angle"] == 18.0
        assert kwargs["maghrib_angle"] == 0.0
        assert kwargs["isha_angle"] == 16.0
        assert kwargs["tune"] is True
        assert kwargs["sunrise_tune"] == -7
        assert kwargs["dhuhr_tune"] == 5
        assert kwargs["asr_tune"] == 4
        assert kwargs["maghrib_tune"] == 7
        assert kwargs["sunset_tune"] == 7
        assert kwargs["fajr_tune"] == 0
        assert kwargs["isha_tune"] == 0
        assert kwargs["midnight_tune"] == 0
