"""Fixtures for the aerosmart tests."""

from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aerosmart.const import (
    CONF_UNIT_HEAT_PUMP,
    CONF_UNIT_VENTILATION,
    DOMAIN,
    TYPE_TCP,
)
from homeassistant.components.modbus import async_get_temporary_unit, async_get_unit
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TYPE

UNIT_VENTILATION = 1
UNIT_HEAT_PUMP = 2


@dataclass
class MockModbusApi:
    """Mocks for the persistent and temporary Home Assistant Modbus APIs."""

    get_unit: MagicMock
    temporary_unit: MagicMock


# uint32 fields span 2 registers, big word order: [high_word, low_word].
VENTILATION_HOLDING: dict[int, list[int]] = {
    226: [0, 1],  # general.revisionstuer
    1174: [0, 3],  # general.wochentag
    1048: [0, 1],  # carbon_dioxide.co2_measurement
    1066: [0, 2],  # ventilation.aktive_luefterstufe
    202: [0, 123],  # outside_temperature.temp_aussenluft (scale 0.001 -> 0.123)
    1092: [0, 4175],  # supply fan output (41.75%)
    1094: [0, 6325],  # extract fan output (63.25%)
    5002: [0, 4],  # ventilation.betriebsart: Automatikbetrieb
    5016: [0, 21000],  # room_temperature.temp_raumluft_soll (-> 21.0)
    5038: [0, 7200],  # boost_functions_ventilation party duration (-> 120 min)
    5492: [0, 0],  # boost_functions_ventilation heating boost disabled
    5494: [0, 3600],  # boost_functions_ventilation heating boost duration (-> 60 min)
    5496: [0, 1000],  # boost_functions_ventilation temperature increase (-> 1 K)
}
HEAT_PUMP_HOLDING: dict[int, list[int]] = {
    222: [0, 1],  # heat_pump.wp_hochdruck
    224: [0, 0],  # heat_pump.wp_niederdruck
    910: [0, 60],  # compressor runtime in minutes (1 h)
    916: [0, 90],  # liquid refrigerant valve runtime (1.5 h)
    918: [0, 120],  # hot gas valve runtime (2 h)
    920: [0, 150],  # air condenser valve runtime (2.5 h)
    922: [0, 180],  # electric heater runtime (3 h)
    1044: [0, 1],  # heat_pump.waermepumpe
    1314: [0, 1],  # heat_pump.wp_status: Wärmepumpe aus
    212: [0, 45000],  # hot_water_heat_pump.warmwasser_speicher_oben (-> 45.0)
    1212: [0, 45],  # hot_water_heat_pump.wp_vorruebergehende_boilertemperatur
    5036: [0, 0],  # boost_functions_heat_pump bathroom boost disabled
    5064: [0, 50000],  # hot_water_heat_pump.wp_brauchwasser_soll_temp (-> 50.0)
}


@pytest.fixture
def mock_modbus_unit_ventilation(
    mock_modbus_connection: MockModbusConnection,
) -> MockModbusUnit:
    """A seeded aerosmart ventilation unit (Modbus unit 1)."""
    unit = mock_modbus_connection.for_unit(UNIT_VENTILATION)
    for address, words in VENTILATION_HOLDING.items():
        unit.holding[address] = words
    return unit


@pytest.fixture
def mock_modbus_unit_heat_pump(
    mock_modbus_connection: MockModbusConnection,
) -> MockModbusUnit:
    """A seeded aerosmart heat pump unit (Modbus unit 2)."""
    unit = mock_modbus_connection.for_unit(UNIT_HEAT_PUMP)
    for address, words in HEAT_PUMP_HOLDING.items():
        unit.holding[address] = words
    return unit


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Prevent the created entry from actually setting up during flow tests."""
    with patch(
        "homeassistant.components.aerosmart.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture(autouse=True)
async def mock_modbus_api(
    mock_modbus_connection: MockModbusConnection,
) -> AsyncGenerator[MockModbusApi]:
    """Route Home Assistant's shared Modbus API through the in-memory mock."""
    await mock_modbus_connection.connect()
    get_unit = MagicMock(wraps=async_get_unit)
    temporary_unit_factory = MagicMock(wraps=async_get_temporary_unit)
    with (
        patch("homeassistant.components.aerosmart.async_get_unit", get_unit),
        patch(
            "homeassistant.components.aerosmart.config_flow.async_get_temporary_unit",
            temporary_unit_factory,
        ),
        patch(
            "homeassistant.components.modbus.connection.ModbusConnection",
            return_value=mock_modbus_connection,
        ),
    ):
        yield MockModbusApi(get_unit=get_unit, temporary_unit=temporary_unit_factory)


@pytest.fixture
def mock_config_entry(
    mock_modbus_unit_ventilation: MockModbusUnit,
    mock_modbus_unit_heat_pump: MockModbusUnit,
) -> MockConfigEntry:
    """An aerosmart config entry using Home Assistant's shared connection."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="aerosmart",
        entry_id="01JZ8M2Q4T6Y9V3B5N7K1W0XAE",
        data={
            CONF_TYPE: TYPE_TCP,
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 502,
            CONF_UNIT_VENTILATION: UNIT_VENTILATION,
            CONF_UNIT_HEAT_PUMP: UNIT_HEAT_PUMP,
        },
    )
