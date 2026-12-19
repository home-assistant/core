"""Tests for the Linux Battery sensor platform."""

from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.linux_battery.sensor import (
    CONF_BATTERY,
    CONF_SYSTEM,
    LinuxBatteryEntityStateAttribute,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SCAN_INTERVAL
from homeassistant.const import CONF_NAME, CONF_PLATFORM
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from . import ANDROID_BATTERY_STATS, LINUX_BATTERY_STATS, create_battery

DOMAIN = "linux_battery"
ENTITY_ID = "sensor.battery"


async def setup_platform(hass: HomeAssistant, config: dict[str, Any]) -> None:
    """Set up the Linux Battery sensor platform."""
    assert await async_setup_component(
        hass, SENSOR_DOMAIN, {SENSOR_DOMAIN: {CONF_PLATFORM: DOMAIN, **config}}
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("config", "battery_name", "stats", "entity_id"),
    [
        pytest.param({}, "BAT1", LINUX_BATTERY_STATS, ENTITY_ID, id="linux"),
        pytest.param(
            {CONF_NAME: "Laptop"},
            "BAT1",
            LINUX_BATTERY_STATS,
            "sensor.laptop",
            id="linux_custom_name",
        ),
        pytest.param(
            {CONF_SYSTEM: "android"},
            "battery",
            ANDROID_BATTERY_STATS,
            ENTITY_ID,
            id="android",
        ),
    ],
)
async def test_sensor(
    hass: HomeAssistant,
    power_supply_path: Path,
    snapshot: SnapshotAssertion,
    config: dict[str, Any],
    battery_name: str,
    stats: dict[str, str],
    entity_id: str,
) -> None:
    """Test the battery sensor state and attributes."""
    battery_path = create_battery(power_supply_path, battery_name, stats)

    await setup_platform(hass, config)

    state = hass.states.get(entity_id)
    assert state == snapshot(exclude=props("path"))
    assert state.attributes[LinuxBatteryEntityStateAttribute.PATH] == str(battery_path)


@pytest.mark.parametrize(
    ("config", "battery_name"),
    [
        pytest.param({}, "battery", id="linux"),
        pytest.param({CONF_BATTERY: 2}, "BAT1", id="linux_battery_2"),
        pytest.param({CONF_SYSTEM: "android"}, "BAT1", id="android"),
    ],
)
async def test_no_battery_found(
    hass: HomeAssistant,
    power_supply_path: Path,
    caplog: pytest.LogCaptureFixture,
    config: dict[str, Any],
    battery_name: str,
) -> None:
    """Test no entity is created when the configured battery does not exist."""
    create_battery(power_supply_path, battery_name, LINUX_BATTERY_STATS)

    await setup_platform(hass, config)

    assert hass.states.async_entity_ids(SENSOR_DOMAIN) == []
    assert "No battery found" in caplog.text


async def test_sensor_update(
    hass: HomeAssistant,
    power_supply_path: Path,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the battery sensor picks up a new capacity on the next poll."""
    battery_path = create_battery(power_supply_path, "BAT1", LINUX_BATTERY_STATS)

    await setup_platform(hass, {})

    assert hass.states.get(ENTITY_ID).state == "85"

    (battery_path / "capacity").write_text("84\n")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == "84"
