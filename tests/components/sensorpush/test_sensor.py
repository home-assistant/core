"""Test the SensorPush sensors."""

from datetime import timedelta
import time
from unittest.mock import patch

from bluetooth_data_tools import monotonic_time_coarse
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.bluetooth import (
    inject_bluetooth_service_info,
    patch_all_discovered_devices,
    patch_bluetooth_time,
)

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
)
from homeassistant.components.sensor import ATTR_STATE_CLASS
from homeassistant.components.sensorpush.const import DOMAIN
from homeassistant.components.sensorpush.coordinator import (
    STALE_AFTER,
    STALE_CHECK_INTERVAL,
)
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import (
    HT1_SERVICE_INFO,
    HTPWX_EMPTY_NEW_RSSI_SERVICE_INFO,
    HTPWX_EMPTY_SERVICE_INFO,
    HTPWX_NEW_PRESSURE_SERVICE_INFO,
    HTPWX_SERVICE_INFO,
)


async def test_sensors(hass: HomeAssistant) -> None:
    """Test setting up creates the sensors."""
    start_monotonic = time.monotonic()
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="4125DDBA-2774-4851-9889-6AADDD4CAC3D",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info(hass, HTPWX_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 3

    temp_sensor = hass.states.get("sensor.htp_xw_f4d_temperature")
    temp_sensor_attributes = temp_sensor.attributes
    assert temp_sensor.state == "20.11"
    assert temp_sensor_attributes[ATTR_FRIENDLY_NAME] == "HTP.xw F4D Temperature"
    assert temp_sensor_attributes[ATTR_UNIT_OF_MEASUREMENT] == "°C"
    assert temp_sensor_attributes[ATTR_STATE_CLASS] == "measurement"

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

    temp_sensor = hass.states.get("sensor.htp_xw_f4d_temperature")
    assert temp_sensor.state == STATE_UNAVAILABLE
    inject_bluetooth_service_info(hass, HTPWX_EMPTY_SERVICE_INFO)
    await hass.async_block_till_done()

    temp_sensor = hass.states.get("sensor.htp_xw_f4d_temperature")
    assert temp_sensor.state == "20.11"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _advance_stale_check(hass: HomeAssistant, elapsed: timedelta) -> None:
    """Run the stale check as if elapsed had passed since setup.

    Only the coordinator's clock moves, so the device stays present to
    Bluetooth, as a frozen sensor does.
    """
    with patch(
        "homeassistant.components.sensorpush.coordinator.monotonic_time_coarse",
        return_value=monotonic_time_coarse() + elapsed.total_seconds(),
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + STALE_CHECK_INTERVAL)
        await hass.async_block_till_done()


async def test_stale_readings(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a device that advertises without new readings goes unavailable."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="4125DDBA-2774-4851-9889-6AADDD4CAC3D",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info(hass, HTPWX_SERVICE_INFO)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.htp_xw_f4d_temperature").state == "20.11"

    await _advance_stale_check(hass, STALE_AFTER - timedelta(minutes=1))
    assert hass.states.get("sensor.htp_xw_f4d_temperature").state == "20.11"

    await _advance_stale_check(hass, STALE_AFTER + timedelta(minutes=1))
    for key in ("temperature", "humidity", "pressure"):
        assert hass.states.get(f"sensor.htp_xw_f4d_{key}").state == STATE_UNAVAILABLE
    assert "HTP.xw F4D is still advertising" in caplog.text

    # An advertisement without readings only updates the signal strength
    inject_bluetooth_service_info(hass, HTPWX_EMPTY_NEW_RSSI_SERVICE_INFO)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.htp_xw_f4d_temperature").state == STATE_UNAVAILABLE

    # A new reading brings back every entity, not only the changed one
    inject_bluetooth_service_info(hass, HTPWX_NEW_PRESSURE_SERVICE_INFO)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.htp_xw_f4d_temperature").state == "20.11"
    assert hass.states.get("sensor.htp_xw_f4d_humidity").state == "46.94"
    assert hass.states.get("sensor.htp_xw_f4d_pressure").state == "1009.42"
    assert "HTP.xw F4D is sending readings again" in caplog.text

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_stale_log_uses_device_name(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the stale log names an HT1 by its device name, not its local name."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="AA:BB:CC:DD:26:20")
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info(hass, HT1_SERVICE_INFO)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ht1_2620_temperature").state == "15.84"

    await _advance_stale_check(hass, STALE_AFTER + timedelta(minutes=1))
    assert hass.states.get("sensor.ht1_2620_temperature").state == STATE_UNAVAILABLE
    assert "HT1 2620 is still advertising" in caplog.text

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_stale_not_checked_while_not_advertising(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the stale check leaves a device that hasn't been seen alone."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="4125DDBA-2774-4851-9889-6AADDD4CAC3D",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await _advance_stale_check(hass, STALE_AFTER + timedelta(minutes=1))
    assert "marking it unavailable" not in caplog.text

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
