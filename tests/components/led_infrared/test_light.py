"""Tests for the LED Infrared light platform."""

from collections.abc import Generator
from unittest.mock import patch

from infrared_protocols.codes.generic.led import (
    BaseGenericLEDCode,
    Generic10KeyCode,
    Generic13KeyCode,
    Generic21KeyCode,
    Generic21KeyCode2,
    Generic24KeyCode,
    Generic40KeyCode,
    Generic44KeyCode,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.led_infrared.const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    DOMAIN,
    LEDIrDeviceType,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightService,
    LightServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import LIGHT_ENTITY_ID


@pytest.fixture(autouse=True)
def light_only() -> Generator[None]:
    """Enable only the light platform."""
    with patch(
        "homeassistant.components.led_infrared.PLATFORMS",
        [Platform.LIGHT],
    ):
        yield


@pytest.fixture(autouse=True)
def no_repeat_delay() -> Generator[None]:
    """Skip the delay between repeated commands."""
    with patch(
        "homeassistant.components.led_infrared.light.UNRESPONSIVE_REPEAT_DELAY", 0
    ):
        yield


@pytest.mark.parametrize(
    "config_entry",
    [
        LEDIrDeviceType.GENERIC_10_KEY,
        LEDIrDeviceType.GENERIC_10_KEY_B708,
        LEDIrDeviceType.GENERIC_13_KEY,
        LEDIrDeviceType.GENERIC_21_KEY,
        LEDIrDeviceType.GENERIC_21_KEY_2,
        LEDIrDeviceType.GENERIC_24_KEY,
        LEDIrDeviceType.GENERIC_40_KEY,
        LEDIrDeviceType.GENERIC_44_KEY,
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_infrared_emitter_entity")
async def test_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Snapshot test states of light platform."""

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


_LIGHT_ACTIONS: dict[
    LEDIrDeviceType, list[tuple[str, dict[str, str], list[BaseGenericLEDCode]]]
] = {
    LEDIrDeviceType.GENERIC_10_KEY: [
        (LightService.TURN_ON, {}, [Generic10KeyCode.ON]),
        (LightService.TURN_OFF, {}, [Generic10KeyCode.OFF]),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "candle"},
            [Generic10KeyCode.ON, Generic10KeyCode.CANDLE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light"},
            [Generic10KeyCode.ON, Generic10KeyCode.LIGHT],
        ),
    ],
    LEDIrDeviceType.GENERIC_13_KEY: [
        (LightService.TURN_ON, {}, [Generic13KeyCode.ON]),
        (LightService.TURN_OFF, {}, [Generic13KeyCode.OFF]),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_1"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_1],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_2"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_2],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_3"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_3],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_4"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_4],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_5"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_5],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_6"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_6],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_7"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_7],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "mode_8"},
            [Generic13KeyCode.ON, Generic13KeyCode.MODE_8],
        ),
    ],
    LEDIrDeviceType.GENERIC_24_KEY: [
        (LightService.TURN_ON, {}, [Generic24KeyCode.ON]),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "flash"},
            [Generic24KeyCode.ON, Generic24KeyCode.FLASH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "strobe"},
            [Generic24KeyCode.ON, Generic24KeyCode.STROBE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "fade"},
            [Generic24KeyCode.ON, Generic24KeyCode.FADE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "smooth"},
            [Generic24KeyCode.ON, Generic24KeyCode.SMOOTH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "red"},
            [Generic24KeyCode.ON, Generic24KeyCode.RED],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "green"},
            [Generic24KeyCode.ON, Generic24KeyCode.GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "blue"},
            [Generic24KeyCode.ON, Generic24KeyCode.BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "white"},
            [Generic24KeyCode.ON, Generic24KeyCode.WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "orange_red"},
            [Generic24KeyCode.ON, Generic24KeyCode.ORANGE_RED],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "tomato"},
            [Generic24KeyCode.ON, Generic24KeyCode.TOMATO],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_green"},
            [Generic24KeyCode.ON, Generic24KeyCode.LIGHT_GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "sky_blue"},
            [Generic24KeyCode.ON, Generic24KeyCode.SKY_BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "cyan"},
            [Generic24KeyCode.ON, Generic24KeyCode.CYAN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "rebecca_purple"},
            [Generic24KeyCode.ON, Generic24KeyCode.REBECCA_PURPLE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "orange"},
            [Generic24KeyCode.ON, Generic24KeyCode.ORANGE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "turquoise"},
            [Generic24KeyCode.ON, Generic24KeyCode.TURQUOISE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "purple"},
            [Generic24KeyCode.ON, Generic24KeyCode.PURPLE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "yellow"},
            [Generic24KeyCode.ON, Generic24KeyCode.YELLOW],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "dark_cyan"},
            [Generic24KeyCode.ON, Generic24KeyCode.DARK_CYAN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "plum"},
            [Generic24KeyCode.ON, Generic24KeyCode.PLUM],
        ),
        (LightService.TURN_OFF, {}, [Generic24KeyCode.OFF]),
    ],
    LEDIrDeviceType.GENERIC_40_KEY: [
        (LightService.TURN_ON, {}, [Generic40KeyCode.ON]),
        (LightService.TURN_OFF, {}, [Generic40KeyCode.OFF]),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "auto"},
            [Generic40KeyCode.ON, Generic40KeyCode.AUTO],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "fade3"},
            [Generic40KeyCode.ON, Generic40KeyCode.FADE3],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "fade7"},
            [Generic40KeyCode.ON, Generic40KeyCode.FADE7],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "flash"},
            [Generic40KeyCode.ON, Generic40KeyCode.FLASH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "jump3"},
            [Generic40KeyCode.ON, Generic40KeyCode.JUMP3],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "jump7"},
            [Generic40KeyCode.ON, Generic40KeyCode.JUMP7],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "red"},
            [Generic40KeyCode.ON, Generic40KeyCode.RED],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "green"},
            [Generic40KeyCode.ON, Generic40KeyCode.GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "blue"},
            [Generic40KeyCode.ON, Generic40KeyCode.BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "white"},
            [Generic40KeyCode.ON, Generic40KeyCode.WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "tomato"},
            [Generic40KeyCode.ON, Generic40KeyCode.TOMATO],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_green"},
            [Generic40KeyCode.ON, Generic40KeyCode.LIGHT_GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "deep_blue"},
            [Generic40KeyCode.ON, Generic40KeyCode.DEEP_BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "floral_white"},
            [Generic40KeyCode.ON, Generic40KeyCode.FLORAL_WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "orange"},
            [Generic40KeyCode.ON, Generic40KeyCode.ORANGE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "turquoise"},
            [Generic40KeyCode.ON, Generic40KeyCode.TURQUOISE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "purple"},
            [Generic40KeyCode.ON, Generic40KeyCode.PURPLE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "lavender_blush"},
            [Generic40KeyCode.ON, Generic40KeyCode.LAVENDER_BLUSH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "yellowish"},
            [Generic40KeyCode.ON, Generic40KeyCode.YELLOWISH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "cyan"},
            [Generic40KeyCode.ON, Generic40KeyCode.CYAN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "magenta"},
            [Generic40KeyCode.ON, Generic40KeyCode.MAGENTA],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "ghost_white"},
            [Generic40KeyCode.ON, Generic40KeyCode.GHOST_WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "yellow"},
            [Generic40KeyCode.ON, Generic40KeyCode.YELLOW],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "aqua"},
            [Generic40KeyCode.ON, Generic40KeyCode.AQUA],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "pink"},
            [Generic40KeyCode.ON, Generic40KeyCode.PINK],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_cyan"},
            [Generic40KeyCode.ON, Generic40KeyCode.LIGHT_CYAN],
        ),
    ],
    LEDIrDeviceType.GENERIC_44_KEY: [
        (LightService.TURN_ON, {}, [Generic44KeyCode.ON]),
        (LightService.TURN_OFF, {}, [Generic44KeyCode.OFF]),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "auto"},
            [Generic44KeyCode.ON, Generic44KeyCode.AUTO],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "fade3"},
            [Generic44KeyCode.ON, Generic44KeyCode.FADE3],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "fade7"},
            [Generic44KeyCode.ON, Generic44KeyCode.FADE7],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "flash"},
            [Generic44KeyCode.ON, Generic44KeyCode.FLASH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "jump3"},
            [Generic44KeyCode.ON, Generic44KeyCode.JUMP3],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "jump7"},
            [Generic44KeyCode.ON, Generic44KeyCode.JUMP7],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "diy1"},
            [Generic44KeyCode.ON, Generic44KeyCode.DIY1],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "diy2"},
            [Generic44KeyCode.ON, Generic44KeyCode.DIY2],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "diy3"},
            [Generic44KeyCode.ON, Generic44KeyCode.DIY3],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "diy4"},
            [Generic44KeyCode.ON, Generic44KeyCode.DIY4],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "diy5"},
            [Generic44KeyCode.ON, Generic44KeyCode.DIY5],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "diy6"},
            [Generic44KeyCode.ON, Generic44KeyCode.DIY6],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "red"},
            [Generic44KeyCode.ON, Generic44KeyCode.RED],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "green"},
            [Generic44KeyCode.ON, Generic44KeyCode.GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "blue"},
            [Generic44KeyCode.ON, Generic44KeyCode.BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "white"},
            [Generic44KeyCode.ON, Generic44KeyCode.WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "tomato"},
            [Generic44KeyCode.ON, Generic44KeyCode.TOMATO],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_green"},
            [Generic44KeyCode.ON, Generic44KeyCode.LIGHT_GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "deep_blue"},
            [Generic44KeyCode.ON, Generic44KeyCode.DEEP_BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "floral_white"},
            [Generic44KeyCode.ON, Generic44KeyCode.FLORAL_WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "orange"},
            [Generic44KeyCode.ON, Generic44KeyCode.ORANGE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "turquoise"},
            [Generic44KeyCode.ON, Generic44KeyCode.TURQUOISE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "purple"},
            [Generic44KeyCode.ON, Generic44KeyCode.PURPLE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "lavender_blush"},
            [Generic44KeyCode.ON, Generic44KeyCode.LAVENDER_BLUSH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "yellowish"},
            [Generic44KeyCode.ON, Generic44KeyCode.YELLOWISH],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "cyan"},
            [Generic44KeyCode.ON, Generic44KeyCode.CYAN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "magenta"},
            [Generic44KeyCode.ON, Generic44KeyCode.MAGENTA],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "ghost_white"},
            [Generic44KeyCode.ON, Generic44KeyCode.GHOST_WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "yellow"},
            [Generic44KeyCode.ON, Generic44KeyCode.YELLOW],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "aqua"},
            [Generic44KeyCode.ON, Generic44KeyCode.AQUA],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "pink"},
            [Generic44KeyCode.ON, Generic44KeyCode.PINK],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_cyan"},
            [Generic44KeyCode.ON, Generic44KeyCode.LIGHT_CYAN],
        ),
    ],
    LEDIrDeviceType.GENERIC_21_KEY: [
        (LightService.TURN_ON, {}, [Generic21KeyCode.ON]),
        (LightService.TURN_OFF, {}, [Generic21KeyCode.OFF]),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "auto"},
            [Generic21KeyCode.ON, Generic21KeyCode.AUTO],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "red"},
            [Generic21KeyCode.ON, Generic21KeyCode.RED],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "green"},
            [Generic21KeyCode.ON, Generic21KeyCode.GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "blue"},
            [Generic21KeyCode.ON, Generic21KeyCode.BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_yellow"},
            [Generic21KeyCode.ON, Generic21KeyCode.LIGHT_YELLOW],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "moccasin"},
            [Generic21KeyCode.ON, Generic21KeyCode.MOCCASIN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "yellow"},
            [Generic21KeyCode.ON, Generic21KeyCode.YELLOW],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "orange"},
            [Generic21KeyCode.ON, Generic21KeyCode.ORANGE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "ghost_white"},
            [Generic21KeyCode.ON, Generic21KeyCode.GHOST_WHITE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "sky_blue"},
            [Generic21KeyCode.ON, Generic21KeyCode.SKY_BLUE],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "pink"},
            [Generic21KeyCode.ON, Generic21KeyCode.PINK],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "light_green"},
            [Generic21KeyCode.ON, Generic21KeyCode.LIGHT_GREEN],
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "floral_white"},
            [Generic21KeyCode.ON, Generic21KeyCode.FLORAL_WHITE],
        ),
    ],
    LEDIrDeviceType.GENERIC_21_KEY_2: [
        (SERVICE_TURN_ON, {}, [Generic21KeyCode2.ON]),
        (SERVICE_TURN_OFF, {}, [Generic21KeyCode2.OFF]),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "flash"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.FLASH],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "smooth"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.SMOOTH],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "red"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.RED],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "green"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.GREEN],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "blue"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.BLUE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "cold_white"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.COLD_WHITE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "warm_white"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.WARM_WHITE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "orange"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.ORANGE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "light_green"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.LIGHT_GREEN],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "sky_blue"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.SKY_BLUE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "amber"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.AMBER],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "cyan"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.CYAN],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "purple"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.PURPLE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "light_blue"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.LIGHT_BLUE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "pink"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.PINK],
        ),
        # During strobe and fade the light misses most commands, so they repeat.
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "strobe"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.STROBE],
        ),
        (
            SERVICE_TURN_OFF,
            {},
            [Generic21KeyCode2.OFF] * 8,
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "fade"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.FADE],
        ),
        # The light is on already, so nothing is sent without a new effect.
        (SERVICE_TURN_ON, {}, []),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "red"},
            [Generic21KeyCode2.RED] * 8,
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "strobe"},
            [Generic21KeyCode2.ON, Generic21KeyCode2.STROBE],
        ),
        (
            SERVICE_TURN_ON,
            {ATTR_EFFECT: "smooth"},
            [Generic21KeyCode2.SMOOTH] * 8,
        ),
    ],
}


@pytest.mark.parametrize("device_type", list(_LIGHT_ACTIONS))
@pytest.mark.usefixtures("infrared_codes")
async def test_light_actions(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    device_type: LEDIrDeviceType,
) -> None:
    """Test light actions."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="LED Infrared via Test IR emitter",
        entry_id="1234567890",
        data={
            CONF_DEVICE_TYPE: device_type,
            CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID,
        },
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    for service, service_data, expected_codes in _LIGHT_ACTIONS[device_type]:
        mock_infrared_emitter_entity.send_command_calls.clear()

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: LIGHT_ENTITY_ID, **service_data},
            blocking=True,
        )

        assert mock_infrared_emitter_entity.send_command_calls == expected_codes
