"""Test the Kostal Plenticore Solar Inverter sensor platform."""

from datetime import timedelta
from unittest.mock import Mock

from pykoplenti import ProcessData, ProcessDataCollection
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

INVERTER_STATE_ENTITY_ID = "sensor.scb_inverter_state"
ENERGY_MANAGER_STATE_ENTITY_ID = "sensor.scb_energy_manager_state"


async def _setup_state_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_plenticore_client: Mock,
    inverter_state: float,
    energy_manager_state: float,
) -> None:
    """Set up the integration with the inverter and energy manager state."""
    mock_plenticore_client.get_process_data.return_value = {
        "devices:local": ["Inverter:State", "EM_State"]
    }
    mock_plenticore_client.get_process_data_values.return_value = {
        "devices:local": ProcessDataCollection(
            [
                ProcessData(id="Inverter:State", unit="", value=inverter_state),
                ProcessData(id="EM_State", unit="", value=energy_manager_state),
            ]
        )
    }

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=300))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("inverter_state", "expected_state"),
    [
        (0, "off"),
        (6, "feed_in"),
        (18, "dc_check"),
        (5, STATE_UNKNOWN),
    ],
)
async def test_inverter_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_plenticore_client: Mock,
    inverter_state: float,
    expected_state: str,
) -> None:
    """Test the inverter state is mapped to an enum option."""
    await _setup_state_sensors(
        hass, mock_config_entry, mock_plenticore_client, inverter_state, 0
    )

    state = hass.states.get(INVERTER_STATE_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ENUM


@pytest.mark.parametrize(
    ("energy_manager_state", "expected_state"),
    [
        (0, "idle"),
        (2, "emergency_battery_charge"),
        (16, "winter_mode_step_2"),
        # Documented by Kostal as "n/a"
        (1, STATE_UNKNOWN),
        (4, STATE_UNKNOWN),
    ],
)
async def test_energy_manager_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_plenticore_client: Mock,
    energy_manager_state: float,
    expected_state: str,
) -> None:
    """Test the energy manager state is mapped to an enum option."""
    await _setup_state_sensors(
        hass, mock_config_entry, mock_plenticore_client, 6, energy_manager_state
    )

    state = hass.states.get(ENERGY_MANAGER_STATE_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.ENUM
