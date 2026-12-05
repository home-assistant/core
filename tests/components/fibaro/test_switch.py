"""Test the Fibaro switch platform."""

from unittest.mock import Mock, patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import init_integration


async def test_switch_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_switch: Mock,
    mock_room: Mock,
) -> None:
    """Test that the switch creates an entity."""

    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_switch]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SWITCH]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        entry = entity_registry.async_get("switch.test_switch_room_1_test_switch")
        assert entry
        assert entry.unique_id == "hc2_111111.9"
        assert entry.original_name == "Room 1 Test switch"


async def test_switch_state_update(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_switch: Mock,
    mock_room: Mock,
) -> None:
    """Test that the switch state is updated when Fibaro sends a change."""

    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_switch]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, mock_config_entry)

    entity_id = "switch.test_switch_room_1_test_switch"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"

    update_handler = mock_fibaro_client.register_update_handler.call_args.args[0]
    mock_switch.value.bool_value.return_value = False
    update_handler({"changes": [{"id": mock_switch.fibaro_id, "value": False}]})
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "off"


async def test_switch_turn_on(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_switch: Mock,
    mock_room: Mock,
) -> None:
    """Test activate scene is called."""
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_switch]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, mock_config_entry)
        # Act
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.test_switch_room_1_test_switch"},
            blocking=True,
        )
        # Assert
        assert mock_switch.execute_action.call_count == 1


async def test_switch_turn_off(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_switch: Mock,
    mock_room: Mock,
) -> None:
    """Test activate scene is called."""
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_switch]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.SWITCH]):
        await init_integration(hass, mock_config_entry)
        # Act
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: "switch.test_switch_room_1_test_switch"},
            blocking=True,
        )
        # Assert
        assert mock_switch.execute_action.call_count == 1
