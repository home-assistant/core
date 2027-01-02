"""Configuration for Flexit Nordic (BACnet) tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from flexit_bacnet import FlexitBACnet
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.flexit_bacnet.const import DOMAIN
from homeassistant.const import CONF_DEVICE_ID, CONF_IP_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


@pytest.fixture
async def flow_id(hass: HomeAssistant) -> str:
    """Return initial ID for user-initiated configuration flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    return result["flow_id"]


@pytest.fixture
def mock_flexit_bacnet() -> Generator[AsyncMock]:
    """Mock data from the device."""
    flexit_bacnet = AsyncMock(spec=FlexitBACnet)
    with (
        patch(
            "homeassistant.components.flexit_bacnet.config_flow.FlexitBACnet",
            return_value=flexit_bacnet,
        ),
        patch(
            "homeassistant.components.flexit_bacnet.coordinator.FlexitBACnet",
            return_value=flexit_bacnet,
        ),
    ):
        flexit_bacnet.serial_number = "0000-0001"
        flexit_bacnet.device_name = "Device Name"
        flexit_bacnet.model = "S4 RER"
        flexit_bacnet.room_temperature = 19.0
        flexit_bacnet.air_temp_setpoint_away = 18.0
        flexit_bacnet.air_temp_setpoint_home = 22.0
        flexit_bacnet.ventilation_mode = 4
        flexit_bacnet.operation_mode = 4  # HIGH mode
        flexit_bacnet.air_filter_operating_time = 8000
        flexit_bacnet.outside_air_temperature = -8.6
        flexit_bacnet.supply_air_temperature = 19.1
        flexit_bacnet.exhaust_air_temperature = -3.3
        flexit_bacnet.extract_air_temperature = 19.0
        flexit_bacnet.extract_air_humidity = 38.5
        flexit_bacnet.fireplace_ventilation_remaining_duration = 10.0
        flexit_bacnet.rapid_ventilation_remaining_duration = 30.0
        flexit_bacnet.supply_air_fan_control_signal = 74
        flexit_bacnet.supply_air_fan_rpm = 2784
        flexit_bacnet.exhaust_air_fan_control_signal = 70
        flexit_bacnet.exhaust_air_fan_rpm = 2606
        flexit_bacnet.electric_heater_power = 0.39636585116386414
        flexit_bacnet.air_filter_operating_time = 8820.0
        flexit_bacnet.heat_exchanger_efficiency = 81
        flexit_bacnet.heat_exchanger_speed = 100
        flexit_bacnet.air_filter_polluted = False
        flexit_bacnet.air_filter_exchange_interval = 8784
        flexit_bacnet.electric_heater = True
        flexit_bacnet.fireplace_mode_runtime = 10
        flexit_bacnet.fireplace_ventilation_status = False
        flexit_bacnet.cooker_hood_status = False

        flexit_bacnet.plant_state = 6  # Dehumidification slope control
        flexit_bacnet.plant_operating_mode = 4  # Pre-comfort
        flexit_bacnet.free_cooling_active = False
        flexit_bacnet.free_cooling_enabled = True
        flexit_bacnet.free_cooling_extract_temp_setpoint = 22.0
        flexit_bacnet.free_cooling_outside_temp_limit = 18.0
        flexit_bacnet.free_cooling_dt_enable_start = 4.0
        flexit_bacnet.free_cooling_dt_disable = 2.0

        # Mock humidity control
        flexit_bacnet.humidity_setpoint_present = 70.0
        flexit_bacnet.dehumidification_fan_control = 25.0
        flexit_bacnet.dehumidification_slope = 1.2
        flexit_bacnet.dehumidification_by_slope = True
        flexit_bacnet.humidity_setpoint_home = 70.0
        flexit_bacnet.humidity_setpoint_away = 80.0
        flexit_bacnet.humidity_setpoint_high = 100.0
        flexit_bacnet.dehumidification_pid_control = True
        flexit_bacnet.dehumidification_slope_switch_on = 1.0
        flexit_bacnet.dehumidification_slope_switch_off = -0.3
        flexit_bacnet.dehumidification_slope_on_delay = 600
        flexit_bacnet.dehumidification_switch_off_delay = 30
        flexit_bacnet.dehumidification_max_runtime = 120

        # Mock fan setpoints
        flexit_bacnet.fan_setpoint_extract_air_fire = 56
        flexit_bacnet.fan_setpoint_supply_air_fire = 77
        flexit_bacnet.fan_setpoint_extract_air_away = 40
        flexit_bacnet.fan_setpoint_supply_air_away = 42
        flexit_bacnet.fan_setpoint_extract_air_home = 70
        flexit_bacnet.fan_setpoint_supply_air_home = 74
        flexit_bacnet.fan_setpoint_extract_air_high = 100
        flexit_bacnet.fan_setpoint_supply_air_high = 100
        flexit_bacnet.fan_setpoint_extract_air_cooker = 50
        flexit_bacnet.fan_setpoint_supply_air_cooker = 70

        yield flexit_bacnet


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.flexit_bacnet.async_setup_entry", return_value=None
    ) as setup_entry_mock:
        yield setup_entry_mock


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_IP_ADDRESS: "1.1.1.1",
            CONF_DEVICE_ID: 2,
        },
        unique_id="0000-0001",
    )
