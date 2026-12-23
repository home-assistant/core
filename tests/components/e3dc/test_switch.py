"""Tests for the E3/DC switch platform."""

from datetime import timedelta

from e3dc_ess_modbus.model import register
from freezegun.api import FrozenDateTimeFactory
from modbus_connection import ModbusTimeoutError
from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.e3dc.const import SCAN_INTERVAL
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import seed

ALLOW_CHARGING = "switch.wallbox_1_allow_charging"
SOLAR_MODE = "switch.wallbox_1_solar_mode"
ONE_PHASE = "switch.wallbox_1_single_phase_charging"

WALLBOX_CONTROL = 40088  # Wallbox 0 control word
CONNECTED = 0b101001  # Available, charging, Type 2 plug connected


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.SWITCH]


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test all entities match their snapshot."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "service", "before", "after", "expected_state"),
    [
        pytest.param(
            ALLOW_CHARGING, SERVICE_TURN_OFF, 0, 1 << 2, STATE_OFF, id="abort_charging"
        ),
        pytest.param(
            ALLOW_CHARGING, SERVICE_TURN_ON, 1 << 2, 0, STATE_ON, id="allow_charging"
        ),
        pytest.param(
            SOLAR_MODE, SERVICE_TURN_ON, 0, 1 << 1, STATE_ON, id="solar_mode_on"
        ),
        pytest.param(
            SOLAR_MODE, SERVICE_TURN_OFF, 1 << 1, 0, STATE_OFF, id="solar_mode_off"
        ),
        pytest.param(
            ONE_PHASE, SERVICE_TURN_ON, 0, 1 << 12, STATE_ON, id="one_phase_on"
        ),
        pytest.param(
            ONE_PHASE, SERVICE_TURN_OFF, 1 << 12, 0, STATE_OFF, id="one_phase_off"
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_turn_on_off(
    hass: HomeAssistant,
    mock_unit: MockModbusUnit,
    entity_id: str,
    service: str,
    before: int,
    after: int,
    expected_state: str,
) -> None:
    """Test a switch changes only its own bit, and shows the state it reads back."""
    seed(mock_unit, {WALLBOX_CONTROL: CONNECTED | before})

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )

    assert mock_unit.holding[register(WALLBOX_CONTROL)] == CONNECTED | after
    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.usefixtures("init_integration")
async def test_write_undone_by_power_station(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, mock_unit: MockModbusUnit
) -> None:
    """Test a switch follows the power station when it changes the bit back."""
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: ONE_PHASE}, blocking=True
    )
    assert hass.states.get(ONE_PHASE).state == STATE_ON

    seed(mock_unit, {WALLBOX_CONTROL: CONNECTED})
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ONE_PHASE).state == STATE_OFF


@pytest.mark.usefixtures("init_integration")
async def test_write_fails(hass: HomeAssistant, mock_unit: MockModbusUnit) -> None:
    """Test a failed write raises and leaves the state alone."""
    mock_unit.fail_write(register(WALLBOX_CONTROL), ModbusTimeoutError())

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: SOLAR_MODE}, blocking=True
        )

    assert exc_info.value.translation_key == "write_failed"
    assert hass.states.get(SOLAR_MODE).state == STATE_OFF


@pytest.mark.usefixtures("init_integration")
async def test_wallbox_gone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, mock_unit: MockModbusUnit
) -> None:
    """Test the switches go unavailable when the power station no longer reaches the wallbox."""
    seed(mock_unit, {WALLBOX_CONTROL: 0})
    freezer.tick(timedelta(seconds=SCAN_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for entity_id in (ALLOW_CHARGING, SOLAR_MODE, ONE_PHASE):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
