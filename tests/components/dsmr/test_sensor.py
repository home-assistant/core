"""Test for DSMR components.

Tests setup of the DSMR component and ensure incoming telegrams cause
Entity to be updated with new values.

"""

import asyncio
from collections.abc import Callable
import datetime as dt
from decimal import Decimal
from itertools import chain, repeat
from unittest.mock import DEFAULT, MagicMock

from dsmr_parser import obis_references, telegram_specifications
from dsmr_parser.obis_references import (
    BELGIUM_CURRENT_AVERAGE_DEMAND,
    BELGIUM_MAXIMUM_DEMAND_13_MONTHS,
    BELGIUM_MAXIMUM_DEMAND_MONTH,
    CURRENT_ELECTRICITY_USAGE,
    ELECTRICITY_ACTIVE_TARIFF,
    ELECTRICITY_DELIVERED_TARIFF_1,
    ELECTRICITY_DELIVERED_TARIFF_2,
    ELECTRICITY_DELIVERED_TARIFF_3,
    ELECTRICITY_DELIVERED_TARIFF_4,
    ELECTRICITY_EXPORTED_TOTAL,
    ELECTRICITY_IMPORTED_TOTAL,
    ELECTRICITY_USED_TARIFF_1,
    ELECTRICITY_USED_TARIFF_2,
    ELECTRICITY_USED_TARIFF_3,
    ELECTRICITY_USED_TARIFF_4,
    GAS_METER_READING,
    HOURLY_GAS_METER_READING,
    INSTANTANEOUS_CURRENT_L1,
    INSTANTANEOUS_VOLTAGE_L1,
    MBUS_DEVICE_TYPE,
    MBUS_EQUIPMENT_IDENTIFIER,
    MBUS_METER_READING,
    VOLTAGE_SWELL_L2_COUNT,
)
from dsmr_parser.objects import CosemObject, MBusObject, MBusObjectPeak, Telegram
from dsmr_parser.parsers import TelegramParser
import pytest
from pytest_homeassistant.common import MockConfigEntry, patch, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.dsmr.sensor import (
    SENSORS,
    SENSORS_MBUS_DEVICE_TYPE,
    DSMRBelgiumDemandHistory,
    DSMREntity,
    get_eso_profile,
)
from homeassistant.components.sensor import (
    DATA_COMPONENT as SENSOR_DATA_COMPONENT,
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity


async def test_default_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the default setup."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        CURRENT_ELECTRICITY_USAGE,
        CosemObject(
            (1, 0),
            [{"value": Decimal("0.0"), "unit": UnitOfPower.WATT}],
        ),
        "CURRENT_ELECTRICITY_USAGE",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )
    telegram.add(
        GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": UnitOfVolume.CUBIC_METERS},
            ],
        ),
        "GAS_METER_READING",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)

    telegram = Telegram()
    telegram.add(
        CURRENT_ELECTRICITY_USAGE,
        CosemObject(
            (0, 0),
            [{"value": Decimal("35.0"), "unit": UnitOfPower.WATT}],
        ),
        "CURRENT_ELECTRICITY_USAGE",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )
    telegram.add(
        GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642214)},
                {"value": Decimal("745.701"), "unit": UnitOfVolume.CUBIC_METERS},
            ],
        ),
        "GAS_METER_READING",
    )

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    # ensure entities have new state value after incoming telegram
    power_consumption = hass.states.get("sensor.electricity_meter_power_consumption")
    assert power_consumption.state == "35.0"
    assert power_consumption.attributes.get("unit_of_measurement") == UnitOfPower.WATT

    # tariff should be translated in human readable and have no unit
    active_tariff = hass.states.get("sensor.electricity_meter_active_tariff")
    assert active_tariff.state == "low"
    assert (
        active_tariff.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.ENUM
    )
    assert (
        active_tariff.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "Electricity Meter Active tariff"
    )
    assert active_tariff.attributes.get(SensorEntityCapabilityAttribute.OPTIONS) == [
        "low",
        "normal",
    ]
    assert (
        active_tariff.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        is None
    )
    assert (
        active_tariff.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) is None
    )

    # check if gas consumption is parsed correctly
    gas_consumption = hass.states.get("sensor.gas_meter_gas_consumption")
    assert gas_consumption.state == "745.701"
    assert (
        gas_consumption.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.GAS
    )
    assert (
        gas_consumption.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "Gas Meter Gas consumption"
    )
    assert (
        gas_consumption.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == SensorStateClass.TOTAL_INCREASING
    )
    assert (
        gas_consumption.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfVolume.CUBIC_METERS
    )


POWER_CONSUMPTION = "sensor.electricity_meter_power_consumption"


def _power_telegram(value: str) -> Telegram:
    """Return a telegram with only the current electricity usage."""
    telegram = Telegram()
    telegram.add(
        CURRENT_ELECTRICITY_USAGE,
        CosemObject((0, 0), [{"value": Decimal(value), "unit": UnitOfPower.WATT}]),
        "CURRENT_ELECTRICITY_USAGE",
    )
    return telegram


async def _async_setup_power_entry(
    hass: HomeAssistant, connection_factory: MagicMock
) -> Callable[[Telegram], None]:
    """Set up an entry with electricity sensors and return its telegram callback."""
    mock_entry = MockConfigEntry(
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data={"port": "/dev/ttyUSB0", "dsmr_version": "2.2", "serial_id": "1234"},
        options={"time_between_update": 0},
    )
    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    return connection_factory.call_args_list[0][0][2]


async def test_entity_added_after_newer_telegram(
    hass: HomeAssistant,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test an entity added after a newer telegram arrived uses that telegram."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture
    telegram_callback = await _async_setup_power_entry(hass, connection_factory)

    original_added_to_hass = Entity.async_added_to_hass
    added = asyncio.Event()

    async def _wait_while_adding(entity: Entity) -> None:
        await added.wait()
        await original_added_to_hass(entity)

    # Hold the entities in async_added_to_hass, so the second telegram arrives
    # after they were created from the first one, but before they subscribe.
    with patch.object(Entity, "async_added_to_hass", _wait_while_adding):
        telegram_callback(_power_telegram("10.0"))
        telegram_callback(_power_telegram("35.0"))
        added.set()
        await hass.async_block_till_done()

    assert hass.states.get(POWER_CONSUMPTION).state == "35.0"


async def test_removed_entity_stops_receiving_telegrams(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test a removed entity is no longer updated by new telegrams."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture
    telegram_callback = await _async_setup_power_entry(hass, connection_factory)

    telegram_callback(_power_telegram("10.0"))
    await hass.async_block_till_done()
    entity = hass.data[SENSOR_DATA_COMPONENT].get_entity(POWER_CONSUMPTION)
    assert entity is not None

    entity_registry.async_remove(POWER_CONSUMPTION)
    await hass.async_block_till_done()
    assert hass.states.get(POWER_CONSUMPTION) is None

    telegram_callback(_power_telegram("35.0"))
    await hass.async_block_till_done()

    assert entity.native_value == Decimal("10.0")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_zero_total_increasing_values(
    hass: HomeAssistant,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test a zero meter reading is unknown, while a zero event counter is kept."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture
    telegram_callback = await _async_setup_power_entry(hass, connection_factory)

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_USED_TARIFF_1,
        CosemObject(
            (0, 0),
            [{"value": Decimal("0.000"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_USED_TARIFF_1",
    )
    telegram.add(
        VOLTAGE_SWELL_L2_COUNT,
        CosemObject((0, 0), [{"value": 0, "unit": None}]),
        "VOLTAGE_SWELL_L2_COUNT",
    )
    telegram_callback(telegram)
    await hass.async_block_till_done()

    assert (
        hass.states.get("sensor.electricity_meter_energy_consumption_tarif_1").state
        == STATE_UNKNOWN
    )
    assert (
        hass.states.get("sensor.electricity_meter_voltage_swells_phase_l2").state
        == "0.0"
    )


async def test_setup_only_energy(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test the default setup."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
        "serial_id": "1234",
    }

    telegram = Telegram()
    telegram.add(
        CURRENT_ELECTRICITY_USAGE,
        CosemObject(
            (0, 0),
            [{"value": Decimal("35.0"), "unit": UnitOfPower.WATT}],
        ),
        "CURRENT_ELECTRICITY_USAGE",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_v4_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if v4 meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "4",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        HOURLY_GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": "m3"},
            ],
        ),
        "HOURLY_GAS_METER_READING",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(Decimal("745.690"), id="745.69"),
        pytest.param(Decimal("745.695"), id="745.695"),
        pytest.param(Decimal("0.000"), id="unknown"),
    ],
)
async def test_v5_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    value: Decimal,
    snapshot: SnapshotAssertion,
) -> None:
    """Test if v5 meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        HOURLY_GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": value, "unit": "m3"},
            ],
        ),
        "HOURLY_GAS_METER_READING",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_luxembourg_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if v5 meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5L",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        HOURLY_GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": "m3"},
            ],
        ),
        "HOURLY_GAS_METER_READING",
    )
    telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("123.456"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("654.321"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_luxembourg_smarty_encrypted_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if an encrypted Luxembourg Smarty (MSn) meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "MSn",
        "serial_id": "1234",
        "serial_id_gas": "5678",
        "encryption_key": "aabbccddeeff00112233445566778899",
    }

    telegram = Telegram()
    telegram.add(
        HOURLY_GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": "m3"},
            ],
        ),
        "HOURLY_GAS_METER_READING",
    )
    telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("123.456"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("654.321"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    # The key is decrypted without verifying the GCM authentication tag
    assert (
        connection_factory.call_args.kwargs["encryption_key"]
        == "aabbccddeeff00112233445566778899"
    )
    assert connection_factory.call_args.kwargs["authentication_key"] is None

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_austrian_sagemcom_encrypted_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if an encrypted Austrian Sagemcom (T210-D-R) meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "SAGEMCOM_T210_D_R",
        "serial_id": None,
        "serial_id_gas": None,
        "encryption_key": "aabbccddeeff00112233445566778899",
    }

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("123.456"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("654.321"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )
    telegram.add(
        obis_references.ELECTRICITY_USED_TARIFF_1,
        CosemObject(
            (0, 0),
            [{"value": Decimal("11.111"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_USED_TARIFF_1",
    )

    mock_entry = MockConfigEntry(
        entry_id="01JF0000000000000000000000",
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data=entry_data,
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    # The key is decrypted without verifying the GCM authentication tag
    assert (
        connection_factory.call_args.kwargs["encryption_key"]
        == "aabbccddeeff00112233445566778899"
    )
    assert connection_factory.call_args.kwargs["authentication_key"] is None

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_eonhu_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if v5 meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5EONHU",
        "serial_id": "1234",
    }

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("123.456"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("654.321"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_belgian_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if Belgian meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5B",
        "serial_id": "1234",
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        BELGIUM_CURRENT_AVERAGE_DEMAND,
        CosemObject(
            (0, 0),
            [{"value": Decimal("1.75"), "unit": "kW"}],
        ),
        "BELGIUM_CURRENT_AVERAGE_DEMAND",
    )
    telegram.add(
        BELGIUM_MAXIMUM_DEMAND_MONTH,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642218)},
                {"value": Decimal("4.11"), "unit": "kW"},
            ],
        ),
        "BELGIUM_MAXIMUM_DEMAND_MONTH",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 1), [{"value": "003", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 1),
            [{"value": "37464C4F32313139303333373331", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 1),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 2), [{"value": "007", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 2),
            [{"value": "37464C4F32313139303333373332", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 2),
            [
                {"value": dt.datetime.fromtimestamp(1551642214)},
                {"value": Decimal("678.695"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 3), [{"value": "003", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 3),
            [{"value": "37464C4F32313139303333373333", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 3),
            [
                {"value": dt.datetime.fromtimestamp(1551642215)},
                {"value": Decimal("12.12"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 4), [{"value": "007", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 4),
            [{"value": "37464C4F32313139303333373334", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 4),
            [
                {"value": dt.datetime.fromtimestamp(1551642216)},
                {"value": Decimal("13.13"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_belgian_meter_alt(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if Belgian meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5B",
        "serial_id": "1234",
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 1), [{"value": "007", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 1),
            [{"value": "37464C4F32313139303333373331", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 1),
            [
                {"value": dt.datetime.fromtimestamp(1551642215)},
                {"value": Decimal("123.456"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 2), [{"value": "003", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 2),
            [{"value": "37464C4F32313139303333373332", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 2),
            [
                {"value": dt.datetime.fromtimestamp(1551642216)},
                {"value": Decimal("678.901"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 3), [{"value": "007", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 3),
            [{"value": "37464C4F32313139303333373333", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 3),
            [
                {"value": dt.datetime.fromtimestamp(1551642217)},
                {"value": Decimal("12.12"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 4), [{"value": "003", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 4),
            [{"value": "37464C4F32313139303333373334", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 4),
            [
                {"value": dt.datetime.fromtimestamp(1551642218)},
                {"value": Decimal("13.13"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_belgian_meter_mbus(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if Belgian meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5B",
        "serial_id": "1234",
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0003", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 1), [{"value": "006", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 1),
            [{"value": "37464C4F32313139303333373331", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 2), [{"value": "003", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 2),
            [{"value": "37464C4F32313139303333373332", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 3), [{"value": "007", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_EQUIPMENT_IDENTIFIER,
        CosemObject(
            (0, 3),
            [{"value": "37464C4F32313139303333373333", "unit": ""}],
        ),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 3),
            [
                {"value": dt.datetime.fromtimestamp(1551642217)},
                {"value": Decimal("12.12"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 4), [{"value": "007", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 4),
            [
                {"value": dt.datetime.fromtimestamp(1551642218)},
                {"value": Decimal("13.13"), "unit": "m3"},
            ],
        ),
        "MBUS_METER_READING",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_belgian_meter_low(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if Belgian meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5B",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0002", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_swedish_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if v5 meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5S",
        "serial_id": None,
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("123.456"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("654.321"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )

    mock_entry = MockConfigEntry(
        entry_id="01JF0000000000000000000000",
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data=entry_data,
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_easymeter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if Q3D meter is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "Q3D",
        "serial_id": None,
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("54184.6316"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (0, 0),
            [{"value": Decimal("19981.1069"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )

    mock_entry = MockConfigEntry(
        entry_id="01JF0000000000000000000000",
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data=entry_data,
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_tcp(
    hass: HomeAssistant, dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock]
) -> None:
    """If proper config provided TCP connection should be made."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "host": "localhost",
        "port": "1234",
        "dsmr_version": "2.2",
        "protocol": "dsmr_protocol",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    # Legacy host/port entries are combined into a socket URL in memory and
    # opened with the keep-alive watchdog; the stored entry is left untouched so
    # a downgrade keeps working.
    assert mock_entry.data["host"] == "localhost"
    assert connection_factory.call_args_list[0][0][0] == "socket://localhost:1234"
    assert connection_factory.call_args_list[0][1]["keep_alive_interval"] == 60


async def test_rfxtrx_tcp(
    hass: HomeAssistant,
    rfxtrx_dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """If proper config provided RFXtrx TCP connection should be made."""
    (connection_factory, _transport, _protocol) = rfxtrx_dsmr_connection_fixture

    entry_data = {
        "host": "localhost",
        "port": "1234",
        "dsmr_version": "2.2",
        "protocol": "rfxtrx_dsmr_protocol",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    # Legacy host/port entries keep using the TCP reader (with keep-alive); the
    # stored entry is left untouched so a downgrade keeps working.
    assert mock_entry.data["host"] == "localhost"
    assert connection_factory.call_args_list[0][0][0] == "localhost"
    assert connection_factory.call_args_list[0][0][1] == 1234
    assert connection_factory.call_args_list[0][1]["keep_alive_interval"] == 60


async def test_tcp_socket_url(
    hass: HomeAssistant, dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock]
) -> None:
    """A socket:// port should be opened with the keep-alive watchdog."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "socket://localhost:1234",
        "dsmr_version": "2.2",
        "protocol": "dsmr_protocol",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    assert connection_factory.call_args_list[0][0][0] == "socket://localhost:1234"
    assert connection_factory.call_args_list[0][1]["keep_alive_interval"] == 60


async def test_serial_no_keep_alive(
    hass: HomeAssistant, dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock]
) -> None:
    """A local serial device should use the plain reader without keep-alive."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
        "protocol": "dsmr_protocol",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    assert connection_factory.call_args_list[0][0][0] == "/dev/ttyUSB0"
    assert "keep_alive_interval" not in connection_factory.call_args_list[0][1]


@patch("homeassistant.components.dsmr.sensor.DEFAULT_RECONNECT_INTERVAL", 0)
async def test_connection_errors_retry(
    hass: HomeAssistant, dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock]
) -> None:
    """Connection should be retried on error during setup."""
    (_connection_factory, transport, protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    # override the mock to have it fail the first time and succeed after
    first_fail_connection_factory = MagicMock(
        return_value=(transport, protocol),
        side_effect=chain([TimeoutError], repeat(DEFAULT)),
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.dsmr.sensor.create_dsmr_reader",
        first_fail_connection_factory,
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        # wait for sleep to resolve
        await hass.async_block_till_done()
        assert first_fail_connection_factory.call_count >= 2, "connecting not retried"


@patch("homeassistant.components.dsmr.sensor.DEFAULT_RECONNECT_INTERVAL", 0)
async def test_reconnect(
    hass: HomeAssistant, dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock]
) -> None:
    """If transport disconnects, the connection should be retried."""

    (connection_factory, _transport, protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        CURRENT_ELECTRICITY_USAGE,
        CosemObject(
            (0, 0),
            [{"value": Decimal("35.0"), "unit": UnitOfPower.WATT}],
        ),
        "CURRENT_ELECTRICITY_USAGE",
    )
    telegram.add(
        ELECTRICITY_ACTIVE_TARIFF,
        CosemObject((0, 0), [{"value": "0001", "unit": ""}]),
        "ELECTRICITY_ACTIVE_TARIFF",
    )

    # mock waiting coroutine while connection lasts
    closed = asyncio.Event()
    # Handshake so that `hass.async_block_till_done()` doesn't cycle forever
    closed2 = asyncio.Event()

    async def wait_closed():
        await closed.wait()
        closed2.set()

    protocol.wait_closed = wait_closed

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    assert connection_factory.call_count == 1

    state = hass.states.get("sensor.electricity_meter_power_consumption")
    assert state
    assert state.state == "35.0"

    # indicate disconnect, release wait lock and allow reconnect to happen
    closed.set()
    # wait for lock set to resolve
    await closed2.wait()
    closed2.clear()
    closed.clear()

    await hass.async_block_till_done()

    assert connection_factory.call_count >= 2, "connecting not retried"
    # setting it so teardown can be successful
    closed.set()

    await hass.config_entries.async_unload(mock_entry.entry_id)

    assert mock_entry.state is ConfigEntryState.NOT_LOADED


async def test_gas_meter_providing_energy_reading(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test that gas providing energy readings use the correct device class."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "2.2",
        "serial_id": "1234",
        "serial_id_gas": "5678",
    }

    telegram = Telegram()
    telegram.add(
        GAS_METER_READING,
        MBusObject(
            (0, 0),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("123.456"), "unit": UnitOfEnergy.GIGA_JOULE},
            ],
        ),
        "GAS_METER_READING",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]
    telegram_callback(telegram)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_heat_meter_mbus(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if heat meter reading is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5",
        "serial_id": "1234",
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 1), [{"value": "004", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 1),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": "GJ"},
            ],
        ),
        "MBUS_METER_READING",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    hass.loop.set_debug(True)
    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


async def test_heat_cool_meter_mbus(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    snapshot: SnapshotAssertion,
) -> None:
    """Test if heat/cool meter reading is correctly parsed."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry_data = {
        "port": "/dev/ttyUSB0",
        "dsmr_version": "5",
        "serial_id": "1234",
        "serial_id_gas": None,
    }

    telegram = Telegram()
    telegram.add(
        MBUS_DEVICE_TYPE,
        CosemObject((0, 1), [{"value": "012", "unit": ""}]),
        "MBUS_DEVICE_TYPE",
    )
    telegram.add(
        MBUS_METER_READING,
        MBusObject(
            (0, 1),
            [
                {"value": dt.datetime.fromtimestamp(1551642213)},
                {"value": Decimal("745.695"), "unit": "GJ"},
            ],
        ),
        "MBUS_METER_READING",
    )

    mock_entry = MockConfigEntry(
        domain="dsmr", unique_id="/dev/ttyUSB0", data=entry_data
    )

    hass.loop.set_debug(True)
    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # simulate a telegram pushed from the smartmeter and parsed by dsmr_parser
    telegram_callback(telegram)

    # after receiving telegram entities need to have the chance to be created
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_entry.entry_id)


def test_all_obis_references_exists() -> None:
    """Verify that all attributes exist by name in database."""
    for sensor in SENSORS:
        assert hasattr(obis_references, sensor.obis_reference)

    for sensors in SENSORS_MBUS_DEVICE_TYPE.values():
        for sensor in sensors:
            assert hasattr(obis_references, sensor.obis_reference)


def test_belgian_diagnostic_descriptions() -> None:
    """Belgian diagnostic descriptions are limited to DSMR 5B."""
    keys = {
        "belgium_version_information",
        "belgium_equipment_identifier",
        "belgium_switch_position",
        "belgium_text_message",
        "belgium_maximum_demand_history",
    }
    descriptions = {description.key: description for description in SENSORS}
    assert keys <= descriptions.keys()
    for key in keys:
        assert descriptions[key].dsmr_versions == {"5B"}
    gas_keys = {
        "belgium_gas_device_type",
        "belgium_gas_equipment_identifier",
        "belgium_gas_valve_position",
    }
    gas_descriptions = {
        description.key: description for description in SENSORS_MBUS_DEVICE_TYPE[3]
    }
    assert gas_keys <= gas_descriptions.keys()


def test_belgian_monthly_demand_history() -> None:
    """Expose completed months, ignoring malformed placeholder peak records."""
    description = next(
        item for item in SENSORS if item.key == "belgium_maximum_demand_history"
    )
    telegram = Telegram()
    peaks = [
        MBusObjectPeak(
            (0, 0),
            [
                {"value": None},
                {"value": None},
                {"value": Decimal(0), "unit": "kW"},
            ],
        ),
        MBusObjectPeak(
            (0, 0),
            [
                {"value": dt.datetime(2026, 11, 1, tzinfo=dt.UTC)},
                {"value": dt.datetime(2026, 10, 29, 16, 30, tzinfo=dt.UTC)},
                {"value": Decimal("3.277"), "unit": "kW"},
            ],
        ),
    ]
    telegram.add(
        BELGIUM_MAXIMUM_DEMAND_13_MONTHS,
        peaks,
        "BELGIUM_MAXIMUM_DEMAND_13_MONTHS",
    )
    entry = MockConfigEntry(
        domain="dsmr",
        data={"serial_id": "test-meter", "dsmr_version": "5B"},
    )
    entity = DSMRBelgiumDemandHistory(description, entry, telegram)
    assert entity.native_value == 3.277
    assert entity.extra_state_attributes == {
        "monthly_peaks": [
            {
                "month": "2026-10",
                "peak": 3.277,
                "occurred": "2026-10-29T16:30:00+00:00",
            }
        ]
    }


def test_belgian_diagnostics_preserve_text_and_gas_unique_ids() -> None:
    """Diagnostics must not overwrite consumption IDs or convert text."""
    entry = MockConfigEntry(
        domain="dsmr",
        data={"serial_id": "1234", "serial_id_gas": "5678", "dsmr_version": "5B"},
    )
    for key, value in (
        ("belgium_version_information", "0050221"),
        ("belgium_equipment_identifier", "000A0123"),
        ("belgium_text_message", "Meter message"),
    ):
        description = next(item for item in SENSORS if item.key == key)
        telegram = Telegram()
        telegram.add(
            (0, 0),
            CosemObject((0, 0), [{"value": value, "unit": None}]),
            description.obis_reference,
        )
        entity = DSMREntity(description, entry, telegram, None, None)
        assert entity.native_value == value

    telegram = Telegram()
    telegram.add(
        (0, 1),
        CosemObject((0, 1), [{"value": "0000000088", "unit": None}]),
        "MBUS_EQUIPMENT_IDENTIFIER",
    )
    ids = set()
    for description in SENSORS_MBUS_DEVICE_TYPE[3]:
        entity = DSMREntity(description, entry, telegram, None, None, "5678", 1)
        assert entity.unique_id not in ids
        ids.add(entity.unique_id)
        if description.key == "gas_reading":
            assert entity.unique_id == "5678"
        if description.key == "belgium_gas_equipment_identifier":
            assert entity.native_value == "0000000088"


def test_belgian_monthly_history_newest_first_and_empty() -> None:
    """Use the newest completed month and clear state when history is empty."""
    description = next(
        item for item in SENSORS if item.key == "belgium_maximum_demand_history"
    )
    telegram = Telegram()
    telegram.add(
        BELGIUM_MAXIMUM_DEMAND_13_MONTHS,
        [
            MBusObjectPeak(
                (0, 0),
                [
                    {"value": month},
                    {"value": month - dt.timedelta(days=5)},
                    {"value": value, "unit": "kW"},
                ],
            )
            for month, value in (
                (dt.datetime(2026, 11, 1, tzinfo=dt.UTC), Decimal("3.277")),
                (dt.datetime(2026, 10, 1, tzinfo=dt.UTC), Decimal("3.175")),
            )
        ],
        "BELGIUM_MAXIMUM_DEMAND_13_MONTHS",
    )
    entry = MockConfigEntry(
        domain="dsmr", data={"serial_id": "test-meter", "dsmr_version": "5B"}
    )
    entity = DSMRBelgiumDemandHistory(description, entry, telegram)
    assert entity.native_value == 3.277
    assert len(entity.extra_state_attributes["monthly_peaks"]) == 2
    empty_telegram = Telegram()
    empty_telegram.add(
        BELGIUM_MAXIMUM_DEMAND_13_MONTHS, [], "BELGIUM_MAXIMUM_DEMAND_13_MONTHS"
    )
    entity.hass = MagicMock()
    with patch.object(entity, "async_write_ha_state") as write_state:
        entity.update_data(empty_telegram)
        write_state.assert_called_once()
    assert entity.native_value is None
    assert entity.extra_state_attributes == {"monthly_peaks": []}


def test_belgian_long_text_message_state() -> None:
    """Truncate message states but retain complete messages in attributes."""
    description = next(item for item in SENSORS if item.key == "belgium_text_message")
    entry = MockConfigEntry(
        domain="dsmr", data={"serial_id": "test-meter", "dsmr_version": "5B"}
    )
    telegram = Telegram()
    message = "Important message. " * 20
    telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject((0, 0), [{"value": message, "unit": None}]),
        "TEXT_MESSAGE",
    )
    entity = DSMREntity(description, entry, telegram, None, None)
    assert entity.native_value == message[:255]
    assert entity.extra_state_attributes == {"full_message": message}


@pytest.mark.parametrize("newest_first", [True, False])
async def test_belgian_history_sensor_integration(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    newest_first: bool,
    snapshot: SnapshotAssertion,
) -> None:
    """Create the history entity and update its published state through telegrams."""
    connection_factory, _transport, _protocol = dsmr_connection_fixture
    entry = MockConfigEntry(
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data={
            "port": "/dev/ttyUSB0",
            "dsmr_version": "5B",
            "serial_id": "1234",
        },
        options={"time_between_update": 0},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def history_telegram(
        monthly_peaks: tuple[tuple[dt.datetime, str], ...],
    ) -> Telegram:
        """Construct a DSMR telegram with its historical demand buffer."""
        telegram = Telegram()
        telegram.add(
            BELGIUM_MAXIMUM_DEMAND_13_MONTHS,
            [
                MBusObjectPeak(
                    (0, 0),
                    [
                        {"value": month},
                        {"value": month - dt.timedelta(days=5)},
                        {"value": Decimal(peak), "unit": "kW"},
                    ],
                )
                for month, peak in monthly_peaks
            ],
            "BELGIUM_MAXIMUM_DEMAND_13_MONTHS",
        )
        return telegram

    october = (dt.datetime(2026, 11, 1, tzinfo=dt.UTC), "3.277")
    september = (dt.datetime(2026, 10, 1, tzinfo=dt.UTC), "3.175")
    months = (october, september) if newest_first else (september, october)

    telegram_callback = connection_factory.call_args_list[0][0][2]
    telegram_callback(history_telegram(months))
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", "dsmr", "1234_belgium_maximum_demand_history"
    )
    assert entity_id is not None
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    telegram_callback(
        history_telegram(((dt.datetime(2026, 12, 1, tzinfo=dt.UTC), "4.125"),))
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "4.125"
    assert state.attributes["monthly_peaks"] == [
        {
            "month": "2026-11",
            "peak": 4.125,
            "occurred": "2026-11-26T00:00:00+00:00",
        }
    ]

    telegram_callback(history_telegram(()))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes["monthly_peaks"] == []


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_eso_lt_meter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Test ESO energy totals and all tariff registers create the expected entities."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture

    entry = MockConfigEntry(
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data={
            "port": "/dev/ttyUSB0",
            "dsmr_version": "5ESOLT",
            "serial_id": "1234",
        },
    )

    readings = (
        (
            ELECTRICITY_IMPORTED_TOTAL,
            "ELECTRICITY_IMPORTED_TOTAL",
            "7926",
            "electricity_imported_total",
        ),
        (
            ELECTRICITY_EXPORTED_TOTAL,
            "ELECTRICITY_EXPORTED_TOTAL",
            "20183",
            "electricity_exported_total",
        ),
        (
            ELECTRICITY_USED_TARIFF_1,
            "ELECTRICITY_USED_TARIFF_1",
            "100",
            "electricity_used_tariff_1",
        ),
        (
            ELECTRICITY_USED_TARIFF_2,
            "ELECTRICITY_USED_TARIFF_2",
            "200",
            "electricity_used_tariff_2",
        ),
        (
            ELECTRICITY_USED_TARIFF_3,
            "ELECTRICITY_USED_TARIFF_3",
            "300",
            "electricity_used_tariff_3",
        ),
        (
            ELECTRICITY_USED_TARIFF_4,
            "ELECTRICITY_USED_TARIFF_4",
            "400",
            "electricity_used_tariff_4",
        ),
        (
            ELECTRICITY_DELIVERED_TARIFF_1,
            "ELECTRICITY_DELIVERED_TARIFF_1",
            "10",
            "electricity_delivered_tariff_1",
        ),
        (
            ELECTRICITY_DELIVERED_TARIFF_2,
            "ELECTRICITY_DELIVERED_TARIFF_2",
            "20",
            "electricity_delivered_tariff_2",
        ),
        (
            ELECTRICITY_DELIVERED_TARIFF_3,
            "ELECTRICITY_DELIVERED_TARIFF_3",
            "30",
            "electricity_delivered_tariff_3",
        ),
        (
            ELECTRICITY_DELIVERED_TARIFF_4,
            "ELECTRICITY_DELIVERED_TARIFF_4",
            "40",
            "electricity_delivered_tariff_4",
        ),
    )
    telegram = Telegram()
    telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F657874656E6465645F317068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    for obis_reference, obis_name, value, _entity_key in readings:
        telegram.add(
            obis_reference,
            CosemObject(
                (1, 0),
                [{"value": Decimal(value), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
            ),
            obis_name,
        )
    for obis_reference, obis_name, value, unit in (
        (CURRENT_ELECTRICITY_USAGE, "CURRENT_ELECTRICITY_USAGE", "0.145", "kW"),
        (INSTANTANEOUS_VOLTAGE_L1, "INSTANTANEOUS_VOLTAGE_L1", "243.0", "V"),
        (INSTANTANEOUS_CURRENT_L1, "INSTANTANEOUS_CURRENT_L1", "1", "A"),
        (
            obis_references.INSTANTANEOUS_REACTIVE_POWER_L1_POSITIVE,
            "INSTANTANEOUS_REACTIVE_POWER_L1_POSITIVE",
            "0.085",
            "kvar",
        ),
        (
            obis_references.ESO_LT_INSTANTANEOUS_APPARENT_IMPORT_POWER,
            "ESO_LT_INSTANTANEOUS_APPARENT_IMPORT_POWER",
            "0.683",
            "kVA",
        ),
        (
            obis_references.ESO_LT_AVERAGE_IMPORT_POWER,
            "ESO_LT_AVERAGE_IMPORT_POWER",
            "0.145",
            "kW",
        ),
        (
            obis_references.SHORT_POWER_FAILURE_COUNT,
            "SHORT_POWER_FAILURE_COUNT",
            "10",
            "",
        ),
        (
            obis_references.VOLTAGE_SAG_L1_COUNT,
            "VOLTAGE_SAG_L1_COUNT",
            "3",
            "",
        ),
    ):
        telegram.add(
            obis_reference,
            CosemObject((1, 0), [{"value": Decimal(value), "unit": unit}]),
            obis_name,
        )

    for obis_reference, obis_name, value in (
        (
            obis_references.ESO_LT_ACTIVE_FIRMWARE_IDENTIFIER,
            "ESO_LT_ACTIVE_FIRMWARE_IDENTIFIER",
            "000012345678901234",
        ),
        (
            obis_references.ESO_LT_ACTIVE_FIRMWARE_SIGNATURE,
            "ESO_LT_ACTIVE_FIRMWARE_SIGNATURE",
            "000098765432109876",
        ),
        (
            obis_references.ESO_LT_ACTIVE_FIRMWARE_IDENTIFIER_1,
            "ESO_LT_ACTIVE_FIRMWARE_IDENTIFIER_1",
            "000000000000123456",
        ),
        (
            obis_references.ESO_LT_ACTIVE_FIRMWARE_SIGNATURE_1,
            "ESO_LT_ACTIVE_FIRMWARE_SIGNATURE_1",
            "000000000000654321",
        ),
    ):
        telegram.add(
            obis_reference,
            CosemObject((1, 0), [{"value": value, "unit": ""}]),
            obis_name,
        )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]
    telegram_callback(telegram)
    await hass.async_block_till_done()

    for _obis_reference, _obis_name, value, entity_key in readings:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "dsmr", f"1234_{entity_key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert Decimal(state.state) == Decimal(value)

    assert (
        entity_registry.async_get_entity_id(
            "sensor", "dsmr", "1234_electricity_active_tariff"
        )
        is None
    )

    # Diagnostic entities are enabled by the fixture, so their readings can
    # be verified from the initial telegram without reloading the config entry.
    diagnostic_states = (
        ("instantaneous_voltage_l1", "243.0"),
        ("instantaneous_current_l1", "1"),
        ("instantaneous_reactive_power_l1_positive", "0.085"),
        ("instantaneous_apparent_import_power", "0.683"),
        ("average_import_power", "0.145"),
        ("short_power_failure_count", "10"),
        ("voltage_sag_l1_count", "3"),
    )
    for entity_key, value in diagnostic_states:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "dsmr", f"1234_{entity_key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert Decimal(state.state) == Decimal(value)

    for entity_key, expected_value in (
        ("active_firmware_identifier", "000012345678901234"),
        ("active_firmware_signature", "000098765432109876"),
        ("active_firmware_identifier_1", "000000000000123456"),
        ("active_firmware_signature_1", "000000000000654321"),
    ):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "dsmr", f"1234_{entity_key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_value

    expected_attributes = {
        "electricity_imported_total": ("energy", "kWh", "total_increasing"),
        "electricity_exported_total": ("energy", "kWh", "total_increasing"),
        "electricity_used_tariff_1": ("energy", "kWh", "total_increasing"),
        "electricity_used_tariff_2": ("energy", "kWh", "total_increasing"),
        "electricity_used_tariff_3": ("energy", "kWh", "total_increasing"),
        "electricity_used_tariff_4": ("energy", "kWh", "total_increasing"),
        "electricity_delivered_tariff_1": ("energy", "kWh", "total_increasing"),
        "electricity_delivered_tariff_2": ("energy", "kWh", "total_increasing"),
        "electricity_delivered_tariff_3": ("energy", "kWh", "total_increasing"),
        "electricity_delivered_tariff_4": ("energy", "kWh", "total_increasing"),
        "current_electricity_usage": ("power", "kW", "measurement"),
        "instantaneous_voltage_l1": ("voltage", "V", "measurement"),
        "instantaneous_current_l1": ("current", "A", "measurement"),
        "average_import_power": ("power", "kW", "measurement"),
    }
    for entity_key, (device_class, unit, state_class) in expected_attributes.items():
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "dsmr", f"1234_{entity_key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes["device_class"] == device_class
        assert state.attributes["unit_of_measurement"] == unit
        assert state.attributes["state_class"] == state_class

    for entity_key, unit, device_class in (
        ("instantaneous_reactive_power_l1_positive", "kvar", "reactive_power"),
        ("instantaneous_apparent_import_power", "kVA", "apparent_power"),
    ):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "dsmr", f"1234_{entity_key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes["device_class"] == device_class
        assert state.attributes["unit_of_measurement"] == unit
        assert state.attributes["state_class"] == "measurement"

    # Switching profiles removes sensors that no longer belong to the telegram
    # while keeping their registry entries and stable unique IDs.
    average_power_entity_id = entity_registry.async_get_entity_id(
        "sensor", "dsmr", "1234_average_import_power"
    )
    assert average_power_entity_id is not None

    # A profile label in a partial telegram must not remove entities.
    partial_three_phase_telegram = Telegram()
    partial_three_phase_telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F6D61785F337068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    partial_three_phase_telegram.add(
        obis_references.INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE,
        CosemObject((1, 0), [{"value": Decimal("0.032"), "unit": "kvar"}]),
        "INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE",
    )
    telegram_callback(partial_three_phase_telegram)
    await hass.async_block_till_done()

    old_state = hass.states.get(average_power_entity_id)
    assert old_state is not None
    assert Decimal(old_state.state) == Decimal("0.145")

    # The complete telegram confirms the profile transition.
    three_phase_telegram = Telegram()
    three_phase_telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F6D61785F337068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    three_phase_telegram.add(
        obis_references.ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("100.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    three_phase_telegram.add(
        obis_references.ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("10.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )
    three_phase_telegram.add(
        obis_references.INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE,
        CosemObject((1, 0), [{"value": Decimal("0.032"), "unit": "kvar"}]),
        "INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE",
    )
    telegram_callback(three_phase_telegram)
    await hass.async_block_till_done()

    old_state = hass.states.get(average_power_entity_id)
    assert old_state is not None
    assert old_state.state == "unavailable"

    phase_two_entity_id = entity_registry.async_get_entity_id(
        "sensor", "dsmr", "1234_instantaneous_reactive_power_l2_positive"
    )
    assert phase_two_entity_id is not None
    phase_two_state = hass.states.get(phase_two_entity_id)
    assert phase_two_state is not None
    assert Decimal(phase_two_state.state) == Decimal("0.032")

    # Switching back restores the original entity ID instead of creating a duplicate.
    extended_telegram = Telegram()
    extended_telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F657874656E6465645F317068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    extended_telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("100.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    extended_telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("10.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )
    extended_telegram.add(
        obis_references.ESO_LT_AVERAGE_IMPORT_POWER,
        CosemObject((1, 0), [{"value": Decimal("0.200"), "unit": "kW"}]),
        "ESO_LT_AVERAGE_IMPORT_POWER",
    )
    telegram_callback(extended_telegram)
    await hass.async_block_till_done()

    phase_two_state = hass.states.get(phase_two_entity_id)
    assert phase_two_state is not None
    assert phase_two_state.state == "unavailable"

    restored_average_power_entity_id = entity_registry.async_get_entity_id(
        "sensor", "dsmr", "1234_average_import_power"
    )
    assert restored_average_power_entity_id == average_power_entity_id
    restored_state = hass.states.get(average_power_entity_id)
    assert restored_state is not None
    assert Decimal(restored_state.state) == Decimal("0.2")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_eso_lt_initial_profile_confirmation_removes_provisional_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
) -> None:
    """Remove provisional phase entities when the first complete profile arrives."""
    connection_factory, _transport, _protocol = dsmr_connection_fixture
    entry = MockConfigEntry(
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data={
            "port": "/dev/ttyUSB0",
            "dsmr_version": "5ESOLT",
            "serial_id": "1234",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]

    # A partial startup telegram can create a provisional L2 entity before
    # the meter has supplied enough data to confirm its profile.
    partial_telegram = Telegram()
    partial_telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F6D61785F337068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    partial_telegram.add(
        obis_references.INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE,
        CosemObject((1, 0), [{"value": Decimal("0.032"), "unit": "kvar"}]),
        "INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE",
    )
    telegram_callback(partial_telegram)
    await hass.async_block_till_done()

    # A subsequent partial telegram may omit the field; keep the provisional
    # entity available until a complete telegram confirms the meter profile.
    partial_without_phase_two = Telegram()
    partial_without_phase_two.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F6D61785F337068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    telegram_callback(partial_without_phase_two)
    await hass.async_block_till_done()

    phase_two_entity_id = entity_registry.async_get_entity_id(
        "sensor", "dsmr", "1234_instantaneous_reactive_power_l2_positive"
    )
    assert phase_two_entity_id is not None
    phase_two_state = hass.states.get(phase_two_entity_id)
    assert phase_two_state is not None
    assert Decimal(phase_two_state.state) == Decimal("0.032")

    # The first complete telegram confirms a one-phase profile. The
    # provisional L2 entity must become unavailable but remain registered.
    complete_telegram = Telegram()
    complete_telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F7374616E646172645F317068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    complete_telegram.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("100.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    complete_telegram.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("10.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )
    telegram_callback(complete_telegram)
    await hass.async_block_till_done()

    phase_two_state = hass.states.get(phase_two_entity_id)
    assert phase_two_state is not None
    assert phase_two_state.state == "unavailable"
    assert (
        entity_registry.async_get_entity_id(
            "sensor", "dsmr", "1234_instantaneous_reactive_power_l2_positive"
        )
        == phase_two_entity_id
    )

    # A complete A -> partial B -> complete A sequence must also prune
    # provisional phase entities when the confirmed profile did not change.
    partial_again = Telegram()
    partial_again.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F6D61785F337068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    partial_again.add(
        obis_references.INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE,
        CosemObject((1, 0), [{"value": Decimal("0.045"), "unit": "kvar"}]),
        "INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE",
    )
    telegram_callback(partial_again)
    await hass.async_block_till_done()

    phase_two_state = hass.states.get(phase_two_entity_id)
    assert phase_two_state is not None
    assert Decimal(phase_two_state.state) == Decimal("0.045")

    complete_again = Telegram()
    complete_again.add(
        obis_references.TEXT_MESSAGE,
        CosemObject(
            (0, 0),
            [{"value": "73657450315F7374616E646172645F317068", "unit": ""}],
        ),
        "TEXT_MESSAGE",
    )
    complete_again.add(
        ELECTRICITY_IMPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("101.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_IMPORTED_TOTAL",
    )
    complete_again.add(
        ELECTRICITY_EXPORTED_TOTAL,
        CosemObject(
            (1, 0),
            [{"value": Decimal("11.0"), "unit": UnitOfEnergy.KILO_WATT_HOUR}],
        ),
        "ELECTRICITY_EXPORTED_TOTAL",
    )
    telegram_callback(complete_again)
    await hass.async_block_till_done()

    phase_two_state = hass.states.get(phase_two_entity_id)
    assert phase_two_state is not None
    assert phase_two_state.state == "unavailable"


def test_eso_lt_sensor_descriptions_cover_parser_catalog() -> None:
    """Test the parser catalog is described without treating every field as present."""
    parser_objects = {
        item["value_name"] for item in telegram_specifications.V5_ESO_LT["objects"]
    }
    described_objects = {
        description.obis_reference
        for description in SENSORS
        if description.dsmr_versions is None or "5ESOLT" in description.dsmr_versions
    }
    assert (
        parser_objects - {"EQUIPMENT_IDENTIFIER", "TEXT_MESSAGE"}
    ) <= described_objects


@pytest.mark.parametrize(
    ("encoded_profile", "expected_profile"),
    [
        ("73657450315F7374616E646172645F317068", "setP1_standard_1ph"),
        ("73657450315F7374616E646172645F337068", "setP1_standard_3ph"),
        ("73657450315F657874656E6465645F317068", "setP1_extended_1ph"),
        ("73657450315F657874656E6465645F337068", "setP1_extended_3ph"),
        ("73657450315F6D61785F317068", "setP1_max_1ph"),
        ("73657450315F6D61785F337068", "setP1_max_3ph"),
        ("756e6b6e6f776e", "unknown"),
        ("not-hex", None),
        ("ff", None),
        ("", None),
    ],
)
def test_get_eso_profile(encoded_profile: str, expected_profile: str | None) -> None:
    """Test decoding known and future ESO profile labels without a whitelist."""
    telegram = Telegram()
    telegram.add(
        obis_references.TEXT_MESSAGE,
        CosemObject((0, 0), [{"value": encoded_profile, "unit": ""}]),
        "TEXT_MESSAGE",
    )

    assert get_eso_profile(telegram) == expected_profile


def test_parse_eso_lt_telegram() -> None:
    """Test parsing a representative Lithuanian ESO telegram."""
    telegram_text = (
        "/ESO5\\253880853_A\r\n"
        "\r\n"
        "0-0:1.0.0(250712193949S)\r\n"
        "1-0:1.8.0(007926.000*kWh)\r\n"
        "1-0:2.8.0(020183.680*kWh)\r\n"
        "1-0:1.7.0(00.145*kW)\r\n"
        "1-0:32.7.0(243.0*V)\r\n"
        "1-0:31.7.0(001*A)\r\n"
        "0-0:96.1.1(53414731303030303030303030303031)\r\n"
    )
    telegram_text += "!"
    telegram_text += f"{TelegramParser.crc16(telegram_text):04X}\r\n"

    telegram = TelegramParser(telegram_specifications.V5_ESO_LT).parse(
        telegram_text, throw_ex=True
    )

    assert telegram.ELECTRICITY_IMPORTED_TOTAL.value == Decimal(7926)
    assert telegram.ELECTRICITY_EXPORTED_TOTAL.value == Decimal("20183.680")
    assert telegram.CURRENT_ELECTRICITY_USAGE.value == Decimal("0.145")
    assert telegram.INSTANTANEOUS_VOLTAGE_L1.value == Decimal("243.0")
    assert telegram.INSTANTANEOUS_CURRENT_L1.value == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    (
        "version",
        "specification",
        "telegram_text",
        "expected_entities",
        "missing_entities",
    ),
    [
        (
            "5SWISS",
            "SWISS",
            (
                "/ISK5\\2MT382-1000\r\n"
                "\r\n"
                "0-0:1.0.0(240101120000W)\r\n"
                "0-0:0.0.0(12345678)\r\n"
                "1-0:1.8.0(000123.456*kWh)\r\n"
                "1-0:1.8.1(000100.000*kWh)\r\n"
                "1-0:1.8.2(000023.456*kWh)\r\n"
                "0-0:96.14.0(0001)\r\n"
                "1-0:96.7.21(2)\r\n"
                "!CF92\r\n"
            ),
            {
                "electricity_imported_total": "123.456",
                "electricity_used_tariff_1": "100.0",
                "short_power_failure_count": "2.0",
            },
            {"electricity_exported_total"},
        ),
        (
            "ISKRA_IE",
            "ISKRA_IE",
            (
                "/ISK5\\2MT382-1000\r\n"
                "\r\n"
                "0-0:1.0.0(240101120000W)\r\n"
                "1-0:1.8.1(000100.000*kWh)\r\n"
                "1-0:1.8.2(000023.456*kWh)\r\n"
                "1-0:2.8.1(000010.000*kWh)\r\n"
                "1-0:2.8.2(000002.000*kWh)\r\n"
                "0-0:96.14.0(0001)\r\n"
                "1-0:1.7.0(00.145*kW)\r\n"
            ),
            {
                "electricity_used_tariff_1": "100.0",
                "electricity_delivered_tariff_1": "10.0",
                "current_electricity_usage": "0.145",
            },
            {
                "electricity_imported_total",
                "electricity_exported_total",
                "short_power_failure_count",
            },
        ),
    ],
)
async def test_swiss_and_iskra_meter_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    dsmr_connection_fixture: tuple[MagicMock, MagicMock, MagicMock],
    version: str,
    specification: str,
    telegram_text: str,
    expected_entities: dict[str, str],
    missing_entities: set[str],
) -> None:
    """Test profile-specific entities with telegrams parsed by dsmr-parser."""
    (connection_factory, _transport, _protocol) = dsmr_connection_fixture
    telegram = TelegramParser(getattr(telegram_specifications, specification)).parse(
        telegram_text, throw_ex=True
    )

    entry = MockConfigEntry(
        domain="dsmr",
        unique_id="/dev/ttyUSB0",
        data={
            "port": "/dev/ttyUSB0",
            "dsmr_version": version,
            "serial_id": "1234",
        },
        options={"time_between_update": 0},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    telegram_callback = connection_factory.call_args_list[0][0][2]
    telegram_callback(telegram)
    await hass.async_block_till_done()

    # Non-ESO entity discovery is complete after the first telegram. Later
    # telegrams must not schedule another reconciliation task.
    with patch.object(
        entry, "async_create_task", wraps=entry.async_create_task
    ) as create_task:
        telegram_callback(telegram)
        await hass.async_block_till_done()
    create_task.assert_not_called()

    for entity_key, expected_state in expected_entities.items():
        entity_id = entity_registry.async_get_entity_id(
            "sensor", "dsmr", f"1234_{entity_key}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state

    for entity_key in missing_entities:
        assert (
            entity_registry.async_get_entity_id("sensor", "dsmr", f"1234_{entity_key}")
            is None
        )


def test_swiss_and_iskra_sensor_support() -> None:
    """Guard profile allowlists, including disabled-by-default Swiss counters."""
    sensors = {sensor.key: sensor for sensor in SENSORS}

    for key in (
        "electricity_active_tariff",
        "electricity_used_tariff_1",
        "electricity_used_tariff_2",
        "electricity_delivered_tariff_1",
        "electricity_delivered_tariff_2",
    ):
        versions = sensors[key].dsmr_versions
        assert versions is not None
        assert {"5SWISS", "ISKRA_IE"} <= versions

    versions = sensors["electricity_imported_total"].dsmr_versions
    assert versions is not None
    assert "5SWISS" in versions
    assert "ISKRA_IE" not in versions

    versions = sensors["electricity_exported_total"].dsmr_versions
    assert versions is not None
    assert "5SWISS" not in versions
    assert "ISKRA_IE" not in versions

    for key in (
        "short_power_failure_count",
        "long_power_failure_count",
        "voltage_sag_l1_count",
        "voltage_sag_l2_count",
        "voltage_sag_l3_count",
        "voltage_swell_l1_count",
        "voltage_swell_l2_count",
        "voltage_swell_l3_count",
    ):
        versions = sensors[key].dsmr_versions
        assert versions is not None
        assert "5SWISS" in versions
        assert "ISKRA_IE" not in versions
