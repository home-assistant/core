"""Tests for the Sony Infrared button platform."""

from infrared_protocols.codes.sony.bluray import (
    SONY_BLURAY_ADDRESS,
    SONY_BLURAY_ADDRESS_BITS,
    SonyBlurayCode,
)
from infrared_protocols.commands.sony import SonyCommand
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.common import (
    assert_availability_follows_source_entity,
)
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.sony_infrared.const import SonyDeviceType
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture
def device_type() -> SonyDeviceType:
    """Return the device type of the config entry."""
    return SonyDeviceType.BLURAY


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return [Platform.BUTTON]


@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test button entities are created with correct attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "expected_code"),
    [
        ("button.sony_blu_ray_power", SonyBlurayCode.POWER),
        ("button.sony_blu_ray_eject", SonyBlurayCode.EJECT),
        ("button.sony_blu_ray_red", SonyBlurayCode.RED),
        ("button.sony_blu_ray_green", SonyBlurayCode.GREEN),
        ("button.sony_blu_ray_yellow", SonyBlurayCode.YELLOW),
        ("button.sony_blu_ray_blue", SonyBlurayCode.BLUE),
        ("button.sony_blu_ray_top_menu", SonyBlurayCode.TOP_MENU),
        ("button.sony_blu_ray_pop_up_menu", SonyBlurayCode.POP_UP_MENU),
        ("button.sony_blu_ray_return", SonyBlurayCode.RETURN),
        ("button.sony_blu_ray_options", SonyBlurayCode.OPTIONS),
        ("button.sony_blu_ray_up", SonyBlurayCode.UP),
        ("button.sony_blu_ray_down", SonyBlurayCode.DOWN),
        ("button.sony_blu_ray_left", SonyBlurayCode.LEFT),
        ("button.sony_blu_ray_right", SonyBlurayCode.RIGHT),
        ("button.sony_blu_ray_ok", SonyBlurayCode.OK),
        ("button.sony_blu_ray_home", SonyBlurayCode.HOME),
        ("button.sony_blu_ray_rewind", SonyBlurayCode.REWIND),
        ("button.sony_blu_ray_fast_forward", SonyBlurayCode.FAST_FORWARD),
        ("button.sony_blu_ray_subtitle", SonyBlurayCode.SUBTITLE),
        ("button.sony_blu_ray_audio", SonyBlurayCode.AUDIO),
        ("button.sony_blu_ray_display", SonyBlurayCode.DISPLAY),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_button_press_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    entity_id: str,
    expected_code: SonyBlurayCode,
) -> None:
    """Test pressing each button sends the correct IR code."""
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    command = mock_infrared_emitter_entity.send_command_calls[0]
    assert isinstance(command, SonyCommand)
    assert command.address == SONY_BLURAY_ADDRESS
    assert command.address_bits == SONY_BLURAY_ADDRESS_BITS
    assert command.command == expected_code
    assert command.repeat_count == 2


@pytest.mark.usefixtures("init_integration")
async def test_button_availability_follows_ir_entity(hass: HomeAssistant) -> None:
    """Test button becomes unavailable when IR entity is unavailable."""
    await assert_availability_follows_source_entity(
        hass, "button.sony_blu_ray_power", [EMITTER_ENTITY_ID]
    )
