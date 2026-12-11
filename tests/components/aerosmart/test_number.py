"""Tests for the aerosmart number platform."""

from unittest.mock import patch

from aerosmart_modbus import WriteVerificationError
from modbus_connection import ModbusConnectionError
from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aerosmart.number import NUMBER_DESCRIPTIONS
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberDeviceClass,
    NumberService,
)
from homeassistant.const import EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

ROOM_SETPOINT = "number.aerosmart_room_temperature_setpoint"
HOT_WATER_SETPOINT = "number.aerosmart_domestic_hot_water_temperature_setpoint"
PARTY_DURATION = "number.aerosmart_party_duration"
HEATING_BOOST_DURATION = "number.aerosmart_heating_boost_duration"
HEATING_BOOST_TEMPERATURE_INCREASE = (
    "number.aerosmart_heating_boost_temperature_increase"
)


async def test_number_entities_and_writes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_ventilation: MockModbusUnit,
    mock_modbus_unit_heat_pump: MockModbusUnit,
) -> None:
    """Test temperature setpoint state and confirmed writes."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    room = hass.states.get(ROOM_SETPOINT)
    assert room is not None
    assert room.state == "21.0"
    assert room.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "°C"
    hot_water = hass.states.get(HOT_WATER_SETPOINT)
    assert hot_water is not None
    assert hot_water.state == "50.0"

    coordinator = mock_config_entry.runtime_data.readings
    with (
        patch.object(coordinator, "async_set_updated_data") as set_updated_data,
        patch.object(
            coordinator,
            "async_update_listeners",
            wraps=coordinator.async_update_listeners,
        ) as update_listeners,
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: ROOM_SETPOINT, "value": 21.5},
            blocking=True,
        )

    set_updated_data.assert_not_called()
    update_listeners.assert_called_once_with()
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: HOT_WATER_SETPOINT, "value": 51.5},
        blocking=True,
    )

    assert [
        mock_modbus_unit_ventilation.holding[address] for address in (5016, 5017)
    ] == [0, 21500]
    assert [
        mock_modbus_unit_heat_pump.holding[address] for address in (5064, 5065)
    ] == [0, 51500]
    room = hass.states.get(ROOM_SETPOINT)
    assert room is not None
    assert room.state == "21.5"
    hot_water = hass.states.get(HOT_WATER_SETPOINT)
    assert hot_water is not None
    assert hot_water.state == "51.5"


async def test_fahrenheit_write_is_normalized_to_register_precision(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_ventilation: MockModbusUnit,
) -> None:
    """Test a Fahrenheit setpoint can be confirmed at register precision."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: ROOM_SETPOINT, "value": 70},
        blocking=True,
    )

    assert [
        mock_modbus_unit_ventilation.holding[address] for address in (5016, 5017)
    ] == [0, 21111]
    state = hass.states.get(ROOM_SETPOINT)
    assert state is not None
    assert state.state == "70.0"


async def test_boost_setting_entities_and_writes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_ventilation: MockModbusUnit,
) -> None:
    """Test boost setting states and confirmed writes."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    party_duration = hass.states.get(PARTY_DURATION)
    heating_boost_duration = hass.states.get(HEATING_BOOST_DURATION)
    heating_boost_temperature_increase = hass.states.get(
        HEATING_BOOST_TEMPERATURE_INCREASE
    )
    assert party_duration is not None
    assert party_duration.state == "120.0"
    assert heating_boost_duration is not None
    assert heating_boost_duration.state == "60.0"
    assert heating_boost_temperature_increase is not None
    assert heating_boost_temperature_increase.state == "1.0"
    assert (
        heating_boost_temperature_increase.attributes[EntityStateAttribute.DEVICE_CLASS]
        == NumberDeviceClass.TEMPERATURE_DELTA
    )

    for entity_id, value in (
        (PARTY_DURATION, 90),
        (HEATING_BOOST_DURATION, 120),
        (HEATING_BOOST_TEMPERATURE_INCREASE, 1.2),
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: entity_id, "value": value},
            blocking=True,
        )

    assert [
        mock_modbus_unit_ventilation.holding[address]
        for address in (5038, 5039, 5494, 5495, 5496, 5497)
    ] == [0, 5400, 0, 7200, 0, 1200]
    party_duration = hass.states.get(PARTY_DURATION)
    heating_boost_duration = hass.states.get(HEATING_BOOST_DURATION)
    heating_boost_temperature_increase = hass.states.get(
        HEATING_BOOST_TEMPERATURE_INCREASE
    )
    assert party_duration is not None
    assert party_duration.state == "90.0"
    assert heating_boost_duration is not None
    assert heating_boost_duration.state == "120.0"
    assert heating_boost_temperature_increase is not None
    assert heating_boost_temperature_increase.state == "1.2"


async def test_number_write_error_is_translated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_ventilation: MockModbusUnit,
) -> None:
    """Test a rejected Modbus write becomes a Home Assistant error."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_modbus_unit_ventilation.fail_write(
        5016, ModbusConnectionError("simulated write failure")
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: ROOM_SETPOINT, "value": 21.5},
            blocking=True,
        )

    assert exc_info.value.translation_placeholders == {
        "field": "room_temperature_setpoint"
    }
    assert isinstance(exc_info.value.__cause__, ModbusConnectionError)


async def test_number_read_back_error_is_translated(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a failed write read-back becomes a Home Assistant error."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    device = mock_config_entry.runtime_data.device

    with (
        patch.object(
            device,
            "async_write_verified",
            side_effect=WriteVerificationError(
                "room_temperature", "temp_raumluft_soll", 21.5, 21.0
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {TargetKey.ENTITY_ID: ROOM_SETPOINT, "value": 21.5},
            blocking=True,
        )

    assert exc_info.value.translation_placeholders == {
        "field": "room_temperature_setpoint"
    }
    assert isinstance(exc_info.value.__cause__, WriteVerificationError)


async def test_number_descriptions_match_library_metadata(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test number limits match the authoritative library metadata."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = mock_config_entry.runtime_data.device
    for description in NUMBER_DESCRIPTIONS:
        component = getattr(device, description.component)
        metadata = component.require_metadata_for(description.attribute)
        assert metadata.value_kind == "number"
        assert metadata.verified_writable is True
        assert metadata.number is not None
        assert description.native_min_value == metadata.number.min_value
        assert description.native_max_value == metadata.number.max_value
        assert description.native_unit_of_measurement == metadata.number.unit
