"""Tests for the aerosmart switch platform."""

from modbus_connection.mock import MockModbusUnit
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aerosmart.switch import SWITCH_DESCRIPTIONS
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant

HEATING_BOOST = "switch.aerosmart_heating_boost"
BATHROOM_BOOST = "switch.aerosmart_bathroom_boost"


async def test_boost_switches_and_writes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit_ventilation: MockModbusUnit,
    mock_modbus_unit_heat_pump: MockModbusUnit,
) -> None:
    """Test boost switch states and confirmed writes."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    heating_boost = hass.states.get(HEATING_BOOST)
    bathroom_boost = hass.states.get(BATHROOM_BOOST)
    assert heating_boost is not None
    assert heating_boost.state == STATE_OFF
    assert bathroom_boost is not None
    assert bathroom_boost.state == STATE_OFF

    for entity_id in (HEATING_BOOST, BATHROOM_BOOST):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert [
        mock_modbus_unit_ventilation.holding[address] for address in (5492, 5493)
    ] == [0, 1]
    assert [
        mock_modbus_unit_heat_pump.holding[address] for address in (5036, 5037)
    ] == [0, 1]
    heating_boost = hass.states.get(HEATING_BOOST)
    bathroom_boost = hass.states.get(BATHROOM_BOOST)
    assert heating_boost is not None
    assert heating_boost.state == STATE_ON
    assert bathroom_boost is not None
    assert bathroom_boost.state == STATE_ON

    for entity_id in (HEATING_BOOST, BATHROOM_BOOST):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    heating_boost = hass.states.get(HEATING_BOOST)
    bathroom_boost = hass.states.get(BATHROOM_BOOST)
    assert heating_boost is not None
    assert heating_boost.state == STATE_OFF
    assert bathroom_boost is not None
    assert bathroom_boost.state == STATE_OFF


async def test_switch_descriptions_match_library_metadata(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test boost switches use manufacturer-verified writable fields."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = mock_config_entry.runtime_data.device
    for description in SWITCH_DESCRIPTIONS:
        component = getattr(device, description.component)
        metadata = component.require_metadata_for(description.attribute)
        assert metadata.value_kind == "boolean"
        assert metadata.verified_writable is True
