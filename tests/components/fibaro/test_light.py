"""Test the Fibaro light platform."""

from unittest.mock import Mock, patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import init_integration


async def test_light_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_light: Mock,
    mock_room: Mock,
) -> None:
    """Test that the light creates an entity."""

    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        entry = entity_registry.async_get("light.test_light_room_1_test_light")
        assert entry
        assert entry.unique_id == "hc2_111111.3"
        assert entry.original_name == "Room 1 Test light"


async def test_light_brightness(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_light: Mock,
    mock_room: Mock,
) -> None:
    """Test that the light brightness value is translated."""

    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        state = hass.states.get("light.test_light_room_1_test_light")
        assert state.attributes["brightness"] == 51
        assert state.state == "on"


async def test_fgd212_light_brightness_without_setvalue_action(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_fgd212_light: Mock,
    mock_room: Mock,
) -> None:
    """Test FGD212 dimmers with levelChange but no setValue action."""

    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_fgd212_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)
        state = hass.states.get("light.my_fibaro_home_center_room_1_8_spots")
        assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 127
        assert state.attributes["color_mode"] == ColorMode.BRIGHTNESS
        assert state.state == "on"


async def test_dimming_via_multilevel_base_type_without_level_change(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_multilevel_base_type_light: Mock,
    mock_room: Mock,
) -> None:
    """Test dimming via multilevelSwitch base_type when levelChange is absent."""

    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_multilevel_base_type_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)
        state = hass.states.get("light.base_type_dimmer_room_1_base_type_dimmer")
        assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 51
        assert state.attributes["color_mode"] == ColorMode.BRIGHTNESS
        assert state.state == "on"


async def test_zigbee_light_brightness(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_zigbee_light: Mock,
    mock_room: Mock,
) -> None:
    """Test that the zigbee dimmable light is detected."""

    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_zigbee_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        # Act
        await init_integration(hass, mock_config_entry)
        # Assert
        state = hass.states.get("light.test_light_room_1_test_light")
        assert state.attributes["brightness"] == 51
        assert state.state == "on"


async def test_light_turn_off(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_light: Mock,
    mock_room: Mock,
) -> None:
    """Test activate scene is called."""
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)
        # Act
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.test_light_room_1_test_light"},
            blocking=True,
        )
        # Assert
        assert mock_light.execute_action.call_count == 1


async def test_light_set_brightness(
    hass: HomeAssistant,
    mock_fibaro_client: Mock,
    mock_config_entry: MockConfigEntry,
    mock_light: Mock,
    mock_room: Mock,
) -> None:
    """Test activate scene is called."""
    # Arrange
    mock_fibaro_client.read_rooms.return_value = [mock_room]
    mock_fibaro_client.read_devices.return_value = [mock_light]

    with patch("homeassistant.components.fibaro.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)
        # Act
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                LightServiceArgument.BRIGHTNESS: 98,
                TargetKey.ENTITY_ID: "light.test_light_room_1_test_light",
            },
            blocking=True,
        )
        # Assert
        assert mock_light.execute_action.call_count == 1
        # Assert that the brightness value is scaled to 0-99 for Fibaro
        assert mock_light.execute_action.call_args[0] == ("setValue", [38])
