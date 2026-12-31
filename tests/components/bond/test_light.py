"""Tests for the Bond light device."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import call, patch

from bond_async import Action, BPUPSubscriptions, DeviceType
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.bond.const import DOMAIN, SET_HSV
from homeassistant.components.bond.services import BondService, BondServiceArgument
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import ATTR_ENTITY_ID, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import (
    async_get as async_get_restore_state_data,
)
from homeassistant.util import utcnow

from .common import (
    help_test_entity_available,
    patch_bond_action,
    patch_bond_action_returns_clientresponseerror,
    patch_bond_device_state,
    setup_platform,
)


def light(name: str):
    """Create a light with a given name."""
    return {
        "name": name,
        "type": DeviceType.LIGHT,
        "actions": [Action.TURN_LIGHT_ON, Action.TURN_LIGHT_OFF, Action.SET_BRIGHTNESS],
    }


def dimmable_color_light(name: str):
    """Create a dimmable color (HSV) light with a given name."""
    return {
        "name": name,
        "type": DeviceType.LIGHT,
        "actions": [
            Action.TURN_LIGHT_ON,
            Action.TURN_LIGHT_OFF,
            Action.SET_BRIGHTNESS,
            SET_HSV,
        ],
    }


def light_no_brightness(name: str):
    """Create a light with a given name."""
    return {
        "name": name,
        "type": DeviceType.LIGHT,
        "actions": [Action.TURN_LIGHT_ON, Action.TURN_LIGHT_OFF],
    }


def ceiling_fan(name: str):
    """Create a ceiling fan (that has built-in light) with given name."""
    return {
        "name": name,
        "type": DeviceType.CEILING_FAN,
        "actions": [Action.TURN_LIGHT_ON, Action.TURN_LIGHT_OFF],
    }


def dimmable_ceiling_fan(name: str):
    """Create a ceiling fan (that has built-in light) with given name."""
    return {
        "name": name,
        "type": DeviceType.CEILING_FAN,
        "actions": [Action.TURN_LIGHT_ON, Action.TURN_LIGHT_OFF, Action.SET_BRIGHTNESS],
    }


def dimmable_color_temp_ceiling_fan(name: str):
    """Create a ceiling fan (that has built-in CCT light) with given name."""
    return {
        "name": name,
        "type": DeviceType.CEILING_FAN,
        "actions": [
            Action.TURN_LIGHT_ON,
            Action.TURN_LIGHT_OFF,
            Action.SET_BRIGHTNESS,
            Action.SET_COLOR_TEMP,
        ],
    }


def down_light_ceiling_fan(name: str):
    """Create a ceiling fan (that has built-in down light) with given name."""
    return {
        "name": name,
        "type": DeviceType.CEILING_FAN,
        "actions": [Action.TURN_DOWN_LIGHT_ON, Action.TURN_DOWN_LIGHT_OFF],
    }


def up_light_ceiling_fan(name: str):
    """Create a ceiling fan (that has built-in down light) with given name."""
    return {
        "name": name,
        "type": DeviceType.CEILING_FAN,
        "actions": [Action.TURN_UP_LIGHT_ON, Action.TURN_UP_LIGHT_OFF],
    }


def fireplace(name: str):
    """Create a fireplace with given name."""
    return {
        "name": name,
        "type": DeviceType.FIREPLACE,
        "actions": [Action.TURN_ON, Action.TURN_OFF],
    }


def fireplace_with_light(name: str):
    """Create a fireplace with given name."""
    return {
        "name": name,
        "type": DeviceType.FIREPLACE,
        "actions": [
            Action.TURN_ON,
            Action.TURN_OFF,
            Action.TURN_LIGHT_ON,
            Action.TURN_LIGHT_OFF,
        ],
    }


def fireplace_with_light_supports_brightness(name: str):
    """Create a fireplace with given name."""
    return {
        "name": name,
        "type": DeviceType.FIREPLACE,
        "actions": [
            Action.TURN_ON,
            Action.TURN_OFF,
            Action.TURN_LIGHT_ON,
            Action.TURN_LIGHT_OFF,
            Action.SET_BRIGHTNESS,
        ],
    }


def light_brightness_increase_decrease_only(name: str):
    """Create a light that can only increase or decrease brightness."""
    return {
        "name": name,
        "type": DeviceType.LIGHT,
        "actions": [
            Action.TURN_LIGHT_ON,
            Action.TURN_LIGHT_OFF,
            Action.START_INCREASING_BRIGHTNESS,
            Action.START_DECREASING_BRIGHTNESS,
            Action.STOP,
        ],
    }


@pytest.mark.parametrize(
    ("device", "expected"),
    [
        pytest.param(
            ceiling_fan("name-1"),
            {"light.name_1": (None, "name-1")},
            id="fan-light",
        ),
        pytest.param(
            up_light_ceiling_fan("name-1"),
            {"light.name_1_up_light": ("Up light", "name-1 Up light")},
            id="fan-up-light",
        ),
        pytest.param(
            down_light_ceiling_fan("name-1"),
            {"light.name_1_down_light": ("Down light", "name-1 Down light")},
            id="fan-down-light",
        ),
        pytest.param(
            {
                "name": "name-1",
                "type": DeviceType.CEILING_FAN,
                "actions": [
                    Action.TURN_LIGHT_ON,
                    Action.TURN_LIGHT_OFF,
                    Action.TURN_UP_LIGHT_ON,
                    Action.TURN_UP_LIGHT_OFF,
                ],
            },
            {
                "light.name_1": (None, "name-1"),
                "light.name_1_up_light": ("Up light", "name-1 Up light"),
            },
            id="fan-light-and-up-light",
        ),
        pytest.param(
            fireplace_with_light("name-1"),
            {
                "light.name_1": (None, "name-1"),
                "light.name_1_light": ("Light", "name-1 Light"),
            },
            id="fireplace",
        ),
        pytest.param(
            light("name-1"),
            {"light.name_1": (None, "name-1")},
            id="light",
        ),
    ],
)
async def test_light_names(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device: dict[str, Any],
    expected: dict[str, tuple[str | None, str]],
) -> None:
    """Test main lights use the device name and other lights add their own."""
    await setup_platform(hass, LIGHT_DOMAIN, device)

    entries = [
        entry for entry in entity_registry.entities.values() if entry.platform == DOMAIN
    ]
    assert all(entry.has_entity_name for entry in entries)
    assert {
        entry.entity_id: (
            entry.original_name,
            hass.states.get(entry.entity_id).attributes[
                EntityStateAttribute.FRIENDLY_NAME
            ],
        )
        for entry in entries
    } == expected


async def test_fan_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that fan with light devices are registered in the entity registry."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        ceiling_fan("fan-name"),
        bond_version={"bondid": "test-hub-id"},
        bond_device_id="test-device-id",
    )

    entity = entity_registry.entities["light.fan_name"]
    assert entity.unique_id == "test-hub-id_test-device-id"


async def test_fan_up_light_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that fan with up light devices are registered in the entity registry."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        up_light_ceiling_fan("fan-name"),
        bond_version={"bondid": "test-hub-id"},
        bond_device_id="test-device-id",
    )

    entity = entity_registry.entities["light.fan_name_up_light"]
    assert entity.unique_id == "test-hub-id_test-device-id_up_light"


async def test_fan_down_light_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that fan with down light devices are registered in the entity registry."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        down_light_ceiling_fan("fan-name"),
        bond_version={"bondid": "test-hub-id"},
        bond_device_id="test-device-id",
    )

    entity = entity_registry.entities["light.fan_name_down_light"]
    assert entity.unique_id == "test-hub-id_test-device-id_down_light"


async def test_fireplace_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that flame fireplace devices are registered in the entity registry."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace("fireplace-name"),
        bond_version={"bondid": "test-hub-id"},
        bond_device_id="test-device-id",
    )

    entity = entity_registry.entities["light.fireplace_name"]
    assert entity.unique_id == "test-hub-id_test-device-id"


async def test_fireplace_with_light_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that flame+light devices are registered in the entity registry."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light("fireplace-name"),
        bond_version={"bondid": "test-hub-id"},
        bond_device_id="test-device-id",
    )

    entity_flame = entity_registry.entities["light.fireplace_name"]
    assert entity_flame.unique_id == "test-hub-id_test-device-id"
    entity_light = entity_registry.entities["light.fireplace_name_light"]
    assert entity_light.unique_id == "test-hub-id_test-device-id_light"


async def test_light_entity_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests lights are registered in the entity registry."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("light-name"),
        bond_version={"bondid": "test-hub-id"},
        bond_device_id="test-device-id",
    )

    entity = entity_registry.entities["light.light_name"]
    assert entity.unique_id == "test-hub-id_test-device-id"


async def test_sbb_trust_state(hass: HomeAssistant) -> None:
    """Assumed state should be False if device is a Smart by Bond."""
    version = {
        "model": "MR123A",
        "bondid": "KXXX12345",
    }
    await setup_platform(
        hass, LIGHT_DOMAIN, ceiling_fan("name-1"), bond_version=version, bridge={}
    )

    device = hass.states.get("light.name_1")
    assert device.attributes.get(EntityStateAttribute.ASSUMED_STATE) is not True


async def test_trust_state_not_specified(hass: HomeAssistant) -> None:
    """Assumed state should be True if Trust State is not specified."""
    await setup_platform(hass, LIGHT_DOMAIN, ceiling_fan("name-1"))

    device = hass.states.get("light.name_1")
    assert device.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True


async def test_trust_state(hass: HomeAssistant) -> None:
    """Assumed state should be True if Trust State is False."""
    await setup_platform(
        hass, LIGHT_DOMAIN, ceiling_fan("name-1"), props={"trust_state": False}
    )

    device = hass.states.get("light.name_1")
    assert device.attributes.get(EntityStateAttribute.ASSUMED_STATE) is True


async def test_no_trust_state(hass: HomeAssistant) -> None:
    """Assumed state should be False if Trust State is True."""
    await setup_platform(
        hass, LIGHT_DOMAIN, ceiling_fan("name-1"), props={"trust_state": True}
    )
    device = hass.states.get("light.name_1")
    assert device.attributes.get(EntityStateAttribute.ASSUMED_STATE) is not True


async def test_light_set_brightness_belief_full(hass: HomeAssistant) -> None:
    """Tests that the set brightness belief function of a light delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 255},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action.set_brightness_belief(brightness=100)
    )


async def test_light_set_brightness_belief_api_error(hass: HomeAssistant) -> None:
    """Tests that set brightness belief throws HomeAssistantError on api error."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with (
        pytest.raises(HomeAssistantError),
        patch_bond_action_returns_clientresponseerror(),
        patch_bond_device_state(),
    ):
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 255},
            blocking=True,
        )


async def test_fp_light_set_brightness_belief_full(hass: HomeAssistant) -> None:
    """Tests that the set brightness belief function of a light delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light_supports_brightness("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 255},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action.set_brightness_belief(brightness=100)
    )


async def test_fp_light_set_brightness_belief_api_error(hass: HomeAssistant) -> None:
    """Tests that set brightness belief throws HomeAssistantError on api error."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light_supports_brightness("name-1"),
        bond_device_id="test-device-id",
    )

    with (
        pytest.raises(HomeAssistantError),
        patch_bond_action_returns_clientresponseerror(),
        patch_bond_device_state(),
    ):
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 255},
            blocking=True,
        )


async def test_light_set_brightness_belief_brightness_not_supported(
    hass: HomeAssistant,
) -> None:
    """Tests that set brightness belief returns error when brightness is unsupported."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light_no_brightness("name-1"),
        bond_device_id="test-device-id",
    )

    with pytest.raises(HomeAssistantError), patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 255},
            blocking=True,
        )


async def test_light_set_brightness_belief_zero(hass: HomeAssistant) -> None:
    """Tests that the set brightness belief function of a light delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 0},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action.set_light_state_belief(False)
    )


async def test_fp_light_set_brightness_belief_zero(hass: HomeAssistant) -> None:
    """Tests that the set brightness belief function of a light delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light_supports_brightness("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 0},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action.set_power_state_belief(False)
    )


async def test_light_set_power_belief(hass: HomeAssistant) -> None:
    """Tests that the set brightness belief function of a light delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_POWER_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.POWER_STATE: False},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action.set_light_state_belief(False)
    )


async def test_light_set_power_belief_api_error(hass: HomeAssistant) -> None:
    """Tests that set power belief throws HomeAssistantError on api error."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with (
        pytest.raises(HomeAssistantError),
        patch_bond_action_returns_clientresponseerror(),
        patch_bond_device_state(),
    ):
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_POWER_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.POWER_STATE: False},
            blocking=True,
        )


async def test_fp_light_set_power_belief(hass: HomeAssistant) -> None:
    """Tests that the set brightness belief function of a light delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_POWER_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.POWER_STATE: False},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action.set_power_state_belief(False)
    )


async def test_fp_light_set_power_belief_api_error(hass: HomeAssistant) -> None:
    """Tests that set power belief throws HomeAssistantError on api error."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light("name-1"),
        bond_device_id="test-device-id",
    )

    with (
        pytest.raises(HomeAssistantError),
        patch_bond_action_returns_clientresponseerror(),
        patch_bond_device_state(),
    ):
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_POWER_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.POWER_STATE: False},
            blocking=True,
        )


async def test_fp_light_set_brightness_belief_brightness_not_supported(
    hass: HomeAssistant,
) -> None:
    """Tests set brightness belief returns error for fireplace without brightness."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        fireplace_with_light("name-1"),
        bond_device_id="test-device-id",
    )

    with pytest.raises(HomeAssistantError), patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.SET_LIGHT_BRIGHTNESS_TRACKED_STATE,
            {ATTR_ENTITY_ID: "light.name_1", BondServiceArgument.BRIGHTNESS: 255},
            blocking=True,
        )


async def test_light_start_increasing_brightness(hass: HomeAssistant) -> None:
    """Tests a light with only increase/decrease brightness can start increasing."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light_brightness_increase_decrease_only("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.START_INCREASING_BRIGHTNESS,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action(Action.START_INCREASING_BRIGHTNESS)
    )


async def test_light_start_increasing_brightness_missing_service(
    hass: HomeAssistant,
) -> None:
    """Tests a light does not have start increasing brightness throws."""
    await setup_platform(
        hass, LIGHT_DOMAIN, light("name-1"), bond_device_id="test-device-id"
    )

    with pytest.raises(HomeAssistantError), patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.START_INCREASING_BRIGHTNESS,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )


async def test_light_start_decreasing_brightness(hass: HomeAssistant) -> None:
    """Tests a light with only increase/decrease brightness can start decreasing."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light_brightness_increase_decrease_only("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.START_DECREASING_BRIGHTNESS,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with(
        "test-device-id", Action(Action.START_DECREASING_BRIGHTNESS)
    )


async def test_light_start_decreasing_brightness_missing_service(
    hass: HomeAssistant,
) -> None:
    """Tests a light does not have start decreasing brightness throws."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with pytest.raises(HomeAssistantError), patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.START_DECREASING_BRIGHTNESS,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )


async def test_light_stop(hass: HomeAssistant) -> None:
    """Tests a light with only increase/decrease brightness can stop."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light_brightness_increase_decrease_only("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_bond_action, patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.STOP,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_bond_action.assert_called_once_with("test-device-id", Action(Action.STOP))


async def test_light_stop_missing_service(
    hass: HomeAssistant,
) -> None:
    """Tests a light does not have stop throws."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        light("name-1"),
        bond_device_id="test-device-id",
    )

    with pytest.raises(HomeAssistantError), patch_bond_device_state():
        await hass.services.async_call(
            DOMAIN,
            BondService.STOP,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )


async def test_turn_on_light(hass: HomeAssistant) -> None:
    """Tests that turn on command delegates to API."""
    await setup_platform(
        hass, LIGHT_DOMAIN, ceiling_fan("name-1"), bond_device_id="test-device-id"
    )

    with patch_bond_action() as mock_turn_light_on, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_light_on.assert_called_once_with("test-device-id", Action.turn_light_on())


async def test_turn_off_light(hass: HomeAssistant) -> None:
    """Tests that turn off command delegates to API."""
    await setup_platform(
        hass, LIGHT_DOMAIN, ceiling_fan("name-1"), bond_device_id="test-device-id"
    )

    with patch_bond_action() as mock_turn_light_off, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_light_off.assert_called_once_with(
        "test-device-id", Action.turn_light_off()
    )


async def test_brightness_support(hass: HomeAssistant) -> None:
    """Tests that a dimmable light should support the brightness feature."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    state = hass.states.get("light.name_1")
    assert state.state == "off"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.BRIGHTNESS
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    with patch_bond_device_state(return_value={"light": 1, "brightness": 50}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    state = hass.states.get("light.name_1")
    assert state.state == "on"
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.BRIGHTNESS
    )
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.BRIGHTNESS
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0


async def test_brightness_not_supported(hass: HomeAssistant) -> None:
    """Tests that a non-dimmable light should not support the brightness feature."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    state = hass.states.get("light.name_1")
    assert state.state == "off"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.ONOFF
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    with patch_bond_device_state(return_value={"light": 1}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    state = hass.states.get("light.name_1")
    assert state.state == "on"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.ONOFF
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.ONOFF
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0


@pytest.mark.parametrize(
    ("brightness", "bond_brightness"),
    [
        pytest.param(1, 1, id="min_rounds_to_zero"),
        pytest.param(2, 1, id="low"),
        pytest.param(128, 50, id="mid"),
        pytest.param(255, 100, id="max"),
    ],
)
async def test_turn_on_light_with_brightness_in_bond_range(
    hass: HomeAssistant, brightness: int, bond_brightness: int
) -> None:
    """Tests a nonzero brightness is sent within Bond's 1-100 range."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_set_brightness, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.BRIGHTNESS: brightness,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_set_brightness.assert_called_once_with(
        "test-device-id", Action(Action.SET_BRIGHTNESS, bond_brightness)
    )


async def test_color_temp_support(hass: HomeAssistant) -> None:
    """Tests that a dimmable CCT light should support the color temperature feature."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_temp_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
        props={"min_color_temp_kelvin": 2700, "max_color_temp_kelvin": 5000},
    )

    state = hass.states.get("light.name_1")
    assert state.state == "off"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] is None
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0

    with patch_bond_device_state(
        return_value={"light": 1, "brightness": 50, "color_temp": 3000}
    ):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    state = hass.states.get("light.name_1")
    assert state.state == "on"
    assert (
        state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.COLOR_TEMP
    )
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.COLOR_TEMP
    ]
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert state.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN] == 3000


async def test_turn_on_light_with_color(hass: HomeAssistant) -> None:
    """Tests turning on a dimmable CCT light delegates to API and parses brightness + color temp."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_temp_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_set_color, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.BRIGHTNESS: 128,
                LightServiceArgument.COLOR_TEMP_KELVIN: 4000,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_set_color.assert_has_calls(
        calls=[
            call("test-device-id", Action(Action.SET_BRIGHTNESS, 50)),
            call("test-device-id", Action(Action.SET_COLOR_TEMP, 4000)),
        ]
    )


async def test_turn_on_up_light(hass: HomeAssistant) -> None:
    """Tests that turn on command, on an up light, delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        up_light_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_turn_on, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: "light.name_1_up_light"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_on.assert_called_once_with(
        "test-device-id", Action(Action.TURN_UP_LIGHT_ON)
    )


async def test_turn_off_up_light(hass: HomeAssistant) -> None:
    """Tests that turn off command, on an up light, delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        up_light_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_turn_off, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.name_1_up_light"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_off.assert_called_once_with(
        "test-device-id", Action(Action.TURN_UP_LIGHT_OFF)
    )


async def test_turn_on_down_light(hass: HomeAssistant) -> None:
    """Tests that turn on command, on a down light, delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        down_light_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_turn_on, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: "light.name_1_down_light"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_on.assert_called_once_with(
        "test-device-id", Action(Action.TURN_DOWN_LIGHT_ON)
    )


async def test_turn_off_down_light(hass: HomeAssistant) -> None:
    """Tests that turn off command, on a down light, delegates to API."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        down_light_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_turn_off, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.name_1_down_light"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_off.assert_called_once_with(
        "test-device-id", Action(Action.TURN_DOWN_LIGHT_OFF)
    )


async def test_update_reports_light_is_on(hass: HomeAssistant) -> None:
    """Tests that update sets correct state when Bond API reports light is on."""
    await setup_platform(hass, LIGHT_DOMAIN, ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"light": 1}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1").state == "on"


async def test_update_reports_light_is_off(hass: HomeAssistant) -> None:
    """Tests that update sets correct state when Bond API reports light is off."""
    await setup_platform(hass, LIGHT_DOMAIN, ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"light": 0}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1").state == "off"


async def test_update_reports_up_light_is_on(hass: HomeAssistant) -> None:
    """Tests that update sets correct state when Bond API reports up light is on."""
    await setup_platform(hass, LIGHT_DOMAIN, up_light_ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"up_light": 1, "light": 1}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1_up_light").state == "on"


async def test_update_reports_up_light_is_off(hass: HomeAssistant) -> None:
    """Tests that update sets correct state when Bond API reports up light is off."""
    await setup_platform(hass, LIGHT_DOMAIN, up_light_ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"up_light": 0, "light": 0}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1_up_light").state == "off"


async def test_update_reports_down_light_is_on(hass: HomeAssistant) -> None:
    """Tests that update sets correct state when Bond API reports down light is on."""
    await setup_platform(hass, LIGHT_DOMAIN, down_light_ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"down_light": 1, "light": 1}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1_down_light").state == "on"


async def test_update_reports_down_light_is_off(hass: HomeAssistant) -> None:
    """Tests that update sets correct state when Bond API reports down light is off."""
    await setup_platform(hass, LIGHT_DOMAIN, down_light_ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"down_light": 0, "light": 0}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1_down_light").state == "off"


async def test_turn_on_fireplace_with_brightness(hass: HomeAssistant) -> None:
    """Tests that turn on command delegates to set flame API."""
    await setup_platform(
        hass, LIGHT_DOMAIN, fireplace("name-1"), bond_device_id="test-device-id"
    )

    with patch_bond_action() as mock_set_flame, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: "light.name_1", LightServiceArgument.BRIGHTNESS: 128},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_set_flame.assert_called_once_with("test-device-id", Action.set_flame(50))


async def test_turn_on_fireplace_without_brightness(hass: HomeAssistant) -> None:
    """Tests that turn on command delegates to turn on API."""
    await setup_platform(
        hass, LIGHT_DOMAIN, fireplace("name-1"), bond_device_id="test-device-id"
    )

    with patch_bond_action() as mock_turn_on, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_on.assert_called_once_with("test-device-id", Action.turn_on())


async def test_turn_off_fireplace(hass: HomeAssistant) -> None:
    """Tests that turn off command delegates to API."""
    await setup_platform(
        hass, LIGHT_DOMAIN, fireplace("name-1"), bond_device_id="test-device-id"
    )

    with patch_bond_action() as mock_turn_off, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_turn_off.assert_called_once_with("test-device-id", Action.turn_off())


async def test_flame_converted_to_brightness(hass: HomeAssistant) -> None:
    """Tests that reported flame level (0..100) converted to HA brightness (0...255)."""
    await setup_platform(hass, LIGHT_DOMAIN, fireplace("name-1"))

    with patch_bond_device_state(return_value={"power": 1, "flame": 50}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert (
        hass.states.get("light.name_1").attributes[LightEntityStateAttribute.BRIGHTNESS]
        == 128
    )


async def test_light_available(hass: HomeAssistant) -> None:
    """Tests that available state is updated based on API errors."""
    await help_test_entity_available(
        hass, LIGHT_DOMAIN, ceiling_fan("name-1"), "light.name_1"
    )


async def test_parse_brightness(hass: HomeAssistant) -> None:
    """Tests that reported brightness (0..100) converted to HA brightness (0..255)."""
    await setup_platform(hass, LIGHT_DOMAIN, dimmable_ceiling_fan("name-1"))

    with patch_bond_device_state(return_value={"light": 1, "brightness": 50}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    assert (
        hass.states.get("light.name_1").attributes[LightEntityStateAttribute.BRIGHTNESS]
        == 128
    )


async def test_parse_color_temp(hass: HomeAssistant) -> None:
    """Tests that HA color temp converts to nearest 100K (max precision of Bond API)."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_temp_ceiling_fan("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_set_color, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.COLOR_TEMP_KELVIN: 3250,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_set_color.assert_called_once_with(
        "test-device-id", Action.set_color_temperature(3200)
    )


async def test_hs_color_support(hass: HomeAssistant) -> None:
    """Tests that a light with SetHSV supports the HS color mode."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
    )

    state = hass.states.get("light.name_1")
    assert state.state == "off"
    assert state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES] == [
        ColorMode.HS
    ]

    with patch_bond_device_state(
        return_value={
            "light": 1,
            "brightness": 50,
            "hsv": {"h": 240, "s": 100, "v": 50},
        }
    ):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    state = hass.states.get("light.name_1")
    assert state.state == "on"
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] == ColorMode.HS
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (240, 100)
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128


async def test_turn_on_light_with_hs_color(hass: HomeAssistant) -> None:
    """Tests turning on a color light with an HS color sends SetHSV."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_action, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (120, 75),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_action.assert_called_once_with(
        "test-device-id", Action(SET_HSV, {"h": 120, "s": 75})
    )


async def test_turn_on_light_with_hs_color_and_brightness(hass: HomeAssistant) -> None:
    """Tests brightness and HS color are both sent, without TurnLightOn."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_action, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.BRIGHTNESS: 128,
                LightServiceArgument.HS_COLOR: (120, 75),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert mock_action.call_args_list == [
        call("test-device-id", Action(Action.SET_BRIGHTNESS, 50)),
        call("test-device-id", Action(SET_HSV, {"h": 120, "s": 75})),
    ]


async def test_turn_on_hs_hue_wraps(hass: HomeAssistant) -> None:
    """Tests a hue of 360 is sent as 0, which Bond accepts."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_action() as mock_action, patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (360, 50),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    mock_action.assert_called_once_with(
        "test-device-id", Action(SET_HSV, {"h": 0, "s": 50})
    )


async def test_hs_state_missing(hass: HomeAssistant) -> None:
    """Tests a color light whose state has no hsv key reports no HS color."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
    )

    with patch_bond_device_state(return_value={"light": 1, "brightness": 50}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    state = hass.states.get("light.name_1")
    assert state.state == "on"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] is None


async def test_hs_and_color_temp_device(hass: HomeAssistant) -> None:
    """Tests a light with both HSV and color temp tracks the last commanded mode."""
    device = dimmable_color_light("name-1")
    device["actions"] = [*device["actions"], Action.SET_COLOR_TEMP]
    await setup_platform(hass, LIGHT_DOMAIN, device, bond_device_id="test-device-id")

    state = hass.states.get("light.name_1")
    assert sorted(
        state.attributes[LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES]
    ) == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]

    with (
        patch_bond_action(),
        patch_bond_device_state(
            return_value={"light": 1, "brightness": 50, "color_temp": 3000}
        ),
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.COLOR_TEMP_KELVIN: 3000,
            },
            blocking=True,
        )
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()
    assert hass.states.get("light.name_1").attributes[
        LightEntityStateAttribute.COLOR_MODE
    ] == (ColorMode.COLOR_TEMP)

    with (
        patch_bond_action(),
        patch_bond_device_state(
            return_value={
                "light": 1,
                "brightness": 50,
                "hsv": {"h": 10, "s": 10, "v": 50},
            }
        ),
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (10, 10),
            },
            blocking=True,
        )
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()
    assert (
        hass.states.get("light.name_1").attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.HS
    )


@pytest.mark.parametrize(
    ("restored_mode", "expected_mode"),
    [
        (ColorMode.COLOR_TEMP, ColorMode.COLOR_TEMP),
        (ColorMode.HS, ColorMode.HS),
        (ColorMode.BRIGHTNESS, ColorMode.HS),
        (None, ColorMode.HS),
    ],
)
async def test_hs_and_color_temp_device_restores_color_mode(
    hass: HomeAssistant, restored_mode: ColorMode | None, expected_mode: ColorMode
) -> None:
    """Tests a dual-mode light restores its last color mode, even if it was off."""
    mock_restore_cache_with_extra_data(
        hass, [(State("light.name_1", "off"), {"color_mode": restored_mode})]
    )
    device = dimmable_color_light("name-1")
    device["actions"] = [*device["actions"], Action.SET_COLOR_TEMP]
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        device,
        bond_device_id="test-device-id",
        state={
            "light": 1,
            "brightness": 50,
            "color_temp": 3000,
            "hsv": {"h": 10, "s": 10, "v": 50},
        },
    )

    assert (
        hass.states.get("light.name_1").attributes[LightEntityStateAttribute.COLOR_MODE]
        == expected_mode
    )


async def test_hs_and_color_temp_device_saves_color_mode_while_off(
    hass: HomeAssistant,
) -> None:
    """Tests a dual-mode light stores its last commanded mode after turning off."""
    device = dimmable_color_light("name-1")
    device["actions"] = [*device["actions"], Action.SET_COLOR_TEMP]
    await setup_platform(hass, LIGHT_DOMAIN, device, bond_device_id="test-device-id")

    with patch_bond_action(), patch_bond_device_state():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.COLOR_TEMP_KELVIN: 3000,
            },
            blocking=True,
        )
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_OFF,
            {TargetKey.ENTITY_ID: "light.name_1"},
            blocking=True,
        )
        await hass.async_block_till_done()

    stored = next(
        stored
        for stored in async_get_restore_state_data(hass).async_get_stored_states()
        if stored.state.entity_id == "light.name_1"
    )
    assert stored.state.state == "off"
    assert stored.extra_data.as_dict() == {"color_mode": ColorMode.COLOR_TEMP}


async def test_hs_color_mode_published_when_push_update_arrives_first(
    hass: HomeAssistant,
) -> None:
    """Tests the new mode is published even if BPUP reports state mid-command."""
    bpup_subs = BPUPSubscriptions()
    device = dimmable_color_light("name-1")
    device["actions"] = [*device["actions"], Action.SET_COLOR_TEMP]
    with patch(
        "homeassistant.components.bond.BPUPSubscriptions", return_value=bpup_subs
    ):
        await setup_platform(
            hass, LIGHT_DOMAIN, device, bond_device_id="test-device-id"
        )

    def push_state(*_: Any) -> None:
        bpup_subs.notify(
            {
                "s": 200,
                "t": "devices/test-device-id/state",
                "b": {"light": 1, "brightness": 50, "color_temp": 3000},
            }
        )

    with patch("homeassistant.components.bond.Bond.action", side_effect=push_state):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.COLOR_TEMP_KELVIN: 3000,
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert (
        hass.states.get("light.name_1").attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.COLOR_TEMP
    )


async def test_hs_state_missing_keeps_last_known_color(hass: HomeAssistant) -> None:
    """Tests a state update without hsv keeps the last known HS color."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
        state={"light": 1, "brightness": 50, "hsv": {"h": 240, "s": 100, "v": 50}},
    )

    with patch_bond_device_state(return_value={"light": 1, "brightness": 50}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    state = hass.states.get("light.name_1")
    assert state.state == "on"
    assert state.attributes[LightEntityStateAttribute.HS_COLOR] == (240, 100)


async def test_hs_color_command_updates_color_when_state_omits_hsv(
    hass: HomeAssistant,
) -> None:
    """Tests a successful SetHSV is shown when the device does not report hsv."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
        state={"light": 1, "brightness": 50, "hsv": {"h": 240, "s": 100, "v": 50}},
    )
    with patch_bond_device_state(return_value={"light": 1, "brightness": 50}):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()

    with patch_bond_action():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (120, 75),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1").attributes[
        LightEntityStateAttribute.HS_COLOR
    ] == (120, 75)


async def test_hs_color_command_keeps_newer_reported_color(
    hass: HomeAssistant,
) -> None:
    """Tests an hsv report that arrives during SetHSV wins over the request."""
    bpup_subs = BPUPSubscriptions()
    with patch(
        "homeassistant.components.bond.BPUPSubscriptions", return_value=bpup_subs
    ):
        await setup_platform(
            hass,
            LIGHT_DOMAIN,
            dimmable_color_light("name-1"),
            bond_device_id="test-device-id",
        )

    def push_state(*_: Any) -> None:
        bpup_subs.notify(
            {
                "s": 200,
                "t": "devices/test-device-id/state",
                "b": {"light": 1, "brightness": 50, "hsv": {"h": 121, "s": 74}},
            }
        )

    with patch("homeassistant.components.bond.Bond.action", side_effect=push_state):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (120, 75),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1").attributes[
        LightEntityStateAttribute.HS_COLOR
    ] == (121, 74)


async def test_overlapping_color_commands_publish_last_mode(
    hass: HomeAssistant,
) -> None:
    """Tests overlapping color temp and HS commands publish the HS mode last set."""
    bpup_subs = BPUPSubscriptions()
    device = dimmable_color_light("name-1")
    device["actions"] = [*device["actions"], Action.SET_COLOR_TEMP]
    with patch(
        "homeassistant.components.bond.BPUPSubscriptions", return_value=bpup_subs
    ):
        await setup_platform(
            hass,
            LIGHT_DOMAIN,
            device,
            bond_device_id="test-device-id",
            state={"light": 1, "brightness": 50},
        )

    release = {
        Action.SET_COLOR_TEMP: asyncio.Event(),
        SET_HSV: asyncio.Event(),
    }

    async def wait_for_release(_device_id: str, action: Action) -> None:
        await release[action.name].wait()

    with patch(
        "homeassistant.components.bond.Bond.action", side_effect=wait_for_release
    ):
        color_temp_call = hass.async_create_task(
            hass.services.async_call(
                LIGHT_DOMAIN,
                LightService.TURN_ON,
                {
                    TargetKey.ENTITY_ID: "light.name_1",
                    LightServiceArgument.COLOR_TEMP_KELVIN: 3000,
                },
                blocking=True,
            )
        )
        hs_call = hass.async_create_task(
            hass.services.async_call(
                LIGHT_DOMAIN,
                LightService.TURN_ON,
                {
                    TargetKey.ENTITY_ID: "light.name_1",
                    LightServiceArgument.HS_COLOR: (10, 10),
                },
                blocking=True,
            )
        )
        # Let both calls reach their Bond action before releasing either
        for _ in range(10):
            await asyncio.sleep(0)

        release[Action.SET_COLOR_TEMP].set()
        await color_temp_call
        assert (
            hass.states.get("light.name_1").attributes[
                LightEntityStateAttribute.COLOR_MODE
            ]
            == ColorMode.COLOR_TEMP
        )

        release[SET_HSV].set()
        await hs_call
        await hass.async_block_till_done()

    assert (
        hass.states.get("light.name_1").attributes[LightEntityStateAttribute.COLOR_MODE]
        == ColorMode.HS
    )


async def test_hs_color_command_shows_color_when_cached_hsv_not_updated(
    hass: HomeAssistant,
) -> None:
    """Tests SetHSV shows the requested color if no new hsv report arrives."""
    await setup_platform(
        hass,
        LIGHT_DOMAIN,
        dimmable_color_light("name-1"),
        bond_device_id="test-device-id",
        state={"light": 1, "brightness": 50, "hsv": {"h": 240, "s": 100, "v": 50}},
    )

    with patch_bond_action():
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (120, 75),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1").attributes[
        LightEntityStateAttribute.HS_COLOR
    ] == (120, 75)


async def test_hs_color_command_keeps_report_followed_by_update_without_hsv(
    hass: HomeAssistant,
) -> None:
    """Tests an hsv report during SetHSV wins even if a later update omits hsv."""
    bpup_subs = BPUPSubscriptions()
    with patch(
        "homeassistant.components.bond.BPUPSubscriptions", return_value=bpup_subs
    ):
        await setup_platform(
            hass,
            LIGHT_DOMAIN,
            dimmable_color_light("name-1"),
            bond_device_id="test-device-id",
        )

    def push_states(*_: Any) -> None:
        for state in (
            {"light": 1, "brightness": 50, "hsv": {"h": 121, "s": 74}},
            {"light": 1, "brightness": 50},
        ):
            bpup_subs.notify(
                {"s": 200, "t": "devices/test-device-id/state", "b": state}
            )

    with patch("homeassistant.components.bond.Bond.action", side_effect=push_states):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: "light.name_1",
                LightServiceArgument.HS_COLOR: (120, 75),
            },
            blocking=True,
        )
        await hass.async_block_till_done()

    assert hass.states.get("light.name_1").attributes[
        LightEntityStateAttribute.HS_COLOR
    ] == (121, 74)
