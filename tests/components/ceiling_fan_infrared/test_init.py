"""Tests for the E27 Fan Light Infrared integration setup."""

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID

from homeassistant.components.ceiling_fan_infrared.const import CONF_INFRARED_ENTITY_ID
from homeassistant.components.fan import (
    ATTR_PERCENTAGE,
    DOMAIN as FAN_DOMAIN,
    SERVICE_SET_PERCENTAGE,
    SERVICE_TURN_ON,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON
from homeassistant.core import HomeAssistant


async def test_setup_and_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test setting up and unloading a config entry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state: ConfigEntryState = mock_config_entry.state
    assert state is ConfigEntryState.LOADED
    assert mock_config_entry.data == {CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID}

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = mock_config_entry.state
    assert state is ConfigEntryState.NOT_LOADED


async def test_state_survives_a_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fan_entity_id: str,
) -> None:
    """Test the assumed state is restored when the entry is reloaded."""
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: fan_entity_id, ATTR_PERCENTAGE: 66},
        blocking=True,
    )

    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(fan_entity_id)) is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == 66


async def test_unknown_speed_survives_a_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    fan_entity_id: str,
) -> None:
    """Test an unknown speed is not restored as 0 %, which would mean off."""
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: fan_entity_id},
        blocking=True,
    )
    assert (state := hass.states.get(fan_entity_id)) is not None
    assert state.attributes[ATTR_PERCENTAGE] is None

    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(fan_entity_id)) is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] is None
