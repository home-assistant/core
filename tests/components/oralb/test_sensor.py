"""Test the OralB sensors."""

from datetime import timedelta
import time

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.bluetooth import (
    inject_bluetooth_service_info,
    inject_bluetooth_service_info_bleak,
    patch_all_discovered_devices,
    patch_bluetooth_time,
)

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
    async_address_present,
)
from homeassistant.components.oralb.const import DOMAIN
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import (
    ORALB_IO_POST_BRUSHING_SMART_ADAPT_SERVICE_INFO,
    ORALB_IO_SERIES_4_SERVICE_INFO,
    ORALB_IO_SERIES_6_SERVICE_INFO,
    ORALB_IO_SIX_SECTORS_LAST_SECTOR_SERVICE_INFO,
    ORALB_IO_SIX_SECTORS_SECTOR_5_SERVICE_INFO,
    ORALB_SERVICE_INFO,
)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(hass: HomeAssistant) -> None:
    """Test setting up creates the sensors."""
    start_monotonic = time.monotonic()
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ORALB_SERVICE_INFO.address,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all("sensor")) == 0
    inject_bluetooth_service_info(hass, ORALB_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all("sensor")) == 9

    toothbrush_sensor = hass.states.get("sensor.triumph_d36_48be")
    toothbrush_sensor_attrs = toothbrush_sensor.attributes
    assert toothbrush_sensor.state == "running"
    assert (
        toothbrush_sensor_attrs[EntityStateAttribute.FRIENDLY_NAME]
        == "Triumph D36 48BE"
    )
    assert EntityStateAttribute.ASSUMED_STATE not in toothbrush_sensor_attrs

    # The duration is the elapsed time of the current session and the brush
    # resets it shortly after the session ends, so it is a measurement.
    duration_sensor = hass.states.get("sensor.triumph_d36_48be_duration")
    assert (
        duration_sensor.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.MEASUREMENT
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Fastforward time without BLE advertisements
    monotonic_now = start_monotonic + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1

    with (
        patch_bluetooth_time(
            monotonic_now,
        ),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass,
            dt_util.utcnow()
            + timedelta(seconds=FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1),
        )
        await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # All of these devices are sleepy so we should still be available
    toothbrush_sensor = hass.states.get("sensor.triumph_d36_48be")
    assert toothbrush_sensor.state == "running"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_io_series_4(hass: HomeAssistant) -> None:
    """Test setting up creates the sensors with an io series 4."""
    start_monotonic = time.monotonic()

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ORALB_IO_SERIES_4_SERVICE_INFO.address,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all("sensor")) == 0
    inject_bluetooth_service_info(hass, ORALB_IO_SERIES_4_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all("sensor")) == 9

    toothbrush_sensor = hass.states.get("sensor.io_series_4_48be_brushing_mode")
    toothbrush_sensor_attrs = toothbrush_sensor.attributes
    assert toothbrush_sensor.state == "gum_care"
    assert (
        toothbrush_sensor_attrs[EntityStateAttribute.FRIENDLY_NAME]
        == "IO Series 4 48BE Brushing mode"
    )
    assert EntityStateAttribute.ASSUMED_STATE not in toothbrush_sensor_attrs

    # Fast-forward time without BLE advertisements
    monotonic_now = start_monotonic + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1

    with (
        patch_bluetooth_time(
            monotonic_now,
        ),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass,
            dt_util.utcnow()
            + timedelta(seconds=FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1),
        )
        await hass.async_block_till_done()
        assert (
            async_address_present(hass, ORALB_IO_SERIES_4_SERVICE_INFO.address) is False
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    toothbrush_sensor = hass.states.get("sensor.io_series_4_48be_brushing_mode")
    # Sleepy devices should keep their state over time
    assert toothbrush_sensor.state == "gum_care"
    toothbrush_sensor_attrs = toothbrush_sensor.attributes
    assert toothbrush_sensor_attrs[EntityStateAttribute.ASSUMED_STATE] is True

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sector_sensor_six_sectors(hass: HomeAssistant) -> None:
    """Test the sector sensor while brushing with a six sector routine."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ORALB_IO_SIX_SECTORS_SECTOR_5_SERVICE_INFO.address,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info(hass, ORALB_IO_SIX_SECTORS_SECTOR_5_SERVICE_INFO)
    await hass.async_block_till_done()

    sector_sensor = hass.states.get("sensor.io_series_48be_sector")
    assert sector_sensor.state == "sector_5"
    assert sector_sensor.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "no_sector",
        "sector_1",
        "sector_2",
        "sector_3",
        "sector_4",
        "sector_5",
        "sector_6",
        "sector_7",
    ]

    number_of_sectors_sensor = hass.states.get(
        "sensor.io_series_48be_number_of_sectors"
    )
    assert number_of_sectors_sensor.state == "6"

    # The "last sector" sentinel resolves to the sector count (sector 6)
    inject_bluetooth_service_info(hass, ORALB_IO_SIX_SECTORS_LAST_SECTOR_SERVICE_INFO)
    await hass.async_block_till_done()

    sector_sensor = hass.states.get("sensor.io_series_48be_sector")
    assert sector_sensor.state == "sector_6"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_post_brushing_smart_adapt(hass: HomeAssistant) -> None:
    """Test the post-brushing statistics state and the Smart Adapt mode."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ORALB_IO_POST_BRUSHING_SMART_ADAPT_SERVICE_INFO.address,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info(hass, ORALB_IO_POST_BRUSHING_SMART_ADAPT_SERVICE_INFO)
    await hass.async_block_till_done()

    toothbrush_sensor = hass.states.get("sensor.io_series_48be")
    assert toothbrush_sensor.state == "post_brushing_statistics"
    assert (
        "post_brushing_statistics"
        in toothbrush_sensor.attributes[SensorEntityCapabilityAttribute.OPTIONS]
    )

    mode_sensor = hass.states.get("sensor.io_series_48be_brushing_mode")
    assert mode_sensor.state == "smart_adapt"
    assert (
        "smart_adapt" in mode_sensor.attributes[SensorEntityCapabilityAttribute.OPTIONS]
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_sensors_battery(hass: HomeAssistant) -> None:
    """Test receiving battery percentage."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ORALB_IO_SERIES_6_SERVICE_INFO.address,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info_bleak(hass, ORALB_IO_SERIES_6_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 7

    bat_sensor = hass.states.get("sensor.io_series_1dcf_battery")
    assert bat_sensor.state == "49"
    assert bat_sensor.name == "IO Series 1DCF Battery"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
