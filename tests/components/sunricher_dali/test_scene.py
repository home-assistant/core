"""Test the Sunricher DALI scene platform."""

from unittest.mock import MagicMock

from PySrDaliGateway.exceptions import DaliGatewayError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    SnapshotAssertion,
    snapshot_platform,
)

from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN, SceneService
from homeassistant.components.sunricher_dali.const import DOMAIN
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import trigger_availability_callback

TEST_SCENE_1_ENTITY_ID = "scene.test_gateway_living_room_evening"
TEST_SCENE_2_ENTITY_ID = "scene.test_gateway_kitchen_bright"
TEST_DIMMER_ENTITY_ID = "light.dimmer_0000_02"
TEST_CCT_ENTITY_ID = "light.cct_0000_03"


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify which platforms to test."""
    return [Platform.SCENE]


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_scenes: list[MagicMock],
) -> None:
    """Test the scene entities and their attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    device_entry = device_registry.async_get_device_by_identifier(
        ("sunricher_dali", "6A242121110E"), mock_config_entry.entry_id
    )
    assert device_entry

    entity_entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    for entity_entry in entity_entries:
        assert entity_entry.device_id == device_entry.id

    state = hass.states.get(TEST_SCENE_1_ENTITY_ID)
    assert state is not None


async def test_activate_scenes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_scenes: list[MagicMock],
) -> None:
    """Test activating single and multiple scenes."""
    await hass.services.async_call(
        SCENE_DOMAIN,
        SceneService.TURN_ON,
        {TargetKey.ENTITY_ID: TEST_SCENE_1_ENTITY_ID},
        blocking=True,
    )
    mock_scenes[0].activate.assert_called_once()

    await hass.services.async_call(
        SCENE_DOMAIN,
        SceneService.TURN_ON,
        {
            TargetKey.ENTITY_ID: [
                TEST_SCENE_1_ENTITY_ID,
                TEST_SCENE_2_ENTITY_ID,
            ]
        },
        blocking=True,
    )
    assert mock_scenes[0].activate.call_count == 2
    mock_scenes[1].activate.assert_called_once()


@pytest.mark.usefixtures("init_integration")
async def test_activate_scene_error(
    hass: HomeAssistant,
    mock_scenes: list[MagicMock],
) -> None:
    """Test activating a scene raises HomeAssistantError on gateway failure."""
    mock_scenes[0].activate.side_effect = DaliGatewayError("Gateway error")

    with pytest.raises(
        HomeAssistantError, match="Failed to send command to the DALI gateway"
    ) as exc_info:
        await hass.services.async_call(
            SCENE_DOMAIN,
            SceneService.TURN_ON,
            {TargetKey.ENTITY_ID: TEST_SCENE_1_ENTITY_ID},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "command_failed"
    assert isinstance(exc_info.value.__cause__, DaliGatewayError)
    mock_scenes[0].activate.assert_called_once()


async def test_scene_availability(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_scenes: list[MagicMock],
) -> None:
    """Test scene availability changes when gateway goes offline."""
    state = hass.states.get(TEST_SCENE_1_ENTITY_ID)
    assert state is not None
    assert state.state != "unavailable"

    # Simulate gateway going offline
    trigger_availability_callback(mock_scenes[0], False)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_SCENE_1_ENTITY_ID)
    assert state.state == "unavailable"

    # Simulate gateway coming back online
    trigger_availability_callback(mock_scenes[0], True)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_SCENE_1_ENTITY_ID)
    assert state.state != "unavailable"
