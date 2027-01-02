"""Tests for the E3/DC binary_sensor platform."""

from datetime import timedelta

from e3dc_ess_modbus import WallboxControl
from e3dc_ess_modbus.wallbox import WALLBOX_0_CTRL
from freezegun.api import FrozenDateTimeFactory
from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.e3dc.const import SCAN_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import seed

# The binary sensors for the bits of the EMS status register, lowest bit first
EMS_STATUS_ENTITY_IDS = [
    "binary_sensor.e3_dc_s10_x_charging_locked",
    "binary_sensor.e3_dc_s10_x_discharging_locked",
    "binary_sensor.e3_dc_s10_x_emergency_power_ready",
    "binary_sensor.e3_dc_s10_x_charging_limited_by_forecast",
    "binary_sensor.e3_dc_s10_x_feed_in_limited",
    "binary_sensor.e3_dc_s10_x_charging_lockout_period",
    "binary_sensor.e3_dc_s10_x_discharging_lockout_period",
]
WALLBOX_CHARGING = "binary_sensor.wallbox_1_charging"
WALLBOX_TYPE2_PLUG = "binary_sensor.wallbox_1_type_2_plug"


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.BINARY_SENSOR]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test all entities match their snapshot."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    "bit",
    [
        pytest.param(bit, id=entity_id.removeprefix("binary_sensor.e3_dc_s10_x_"))
        for bit, entity_id in enumerate(EMS_STATUS_ENTITY_IDS)
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_ems_status_bit(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_unit: MockModbusUnit,
    bit: int,
) -> None:
    """Test each EMS status bit turns on its own binary sensor only."""
    seed(mock_unit, {40085: 1 << bit})  # EMS status
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    states = [hass.states.get(entity_id).state for entity_id in EMS_STATUS_ENTITY_IDS]
    expected = [STATE_OFF] * len(EMS_STATUS_ENTITY_IDS)
    expected[bit] = STATE_ON
    assert states == expected


@pytest.mark.parametrize(
    ("bit", "entity_id"),
    [
        pytest.param(WallboxControl.CHARGING, WALLBOX_CHARGING, id="charging"),
        pytest.param(
            WallboxControl.TYPE2_PLUGGED, WALLBOX_TYPE2_PLUG, id="type2_plugged"
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_wallbox_bit(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_unit: MockModbusUnit,
    bit: WallboxControl,
    entity_id: str,
) -> None:
    """Test a wallbox binary sensor follows its bit of the wallbox control word."""
    assert hass.states.get(entity_id).state == STATE_OFF

    seed(mock_unit, {WALLBOX_0_CTRL: WallboxControl.AVAILABLE | bit})
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.usefixtures("mock_get_unit")
async def test_wallbox_added_and_gone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_unit: MockModbusUnit,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a wallbox gets its binary sensors once reported, and they go unavailable with it."""
    seed(mock_unit, {WALLBOX_0_CTRL: 0})  # No wallbox available
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(WALLBOX_CHARGING) is None

    seed(mock_unit, {WALLBOX_0_CTRL: WallboxControl.AVAILABLE})
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(WALLBOX_CHARGING).state == STATE_OFF

    seed(mock_unit, {WALLBOX_0_CTRL: 0})  # No wallbox available
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(WALLBOX_CHARGING).state == STATE_UNAVAILABLE
