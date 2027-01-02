"""Tests for the bosch_shc light platform."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant

from .conftest import (
    color_light_device,
    micromodule_dimmer_device,
    motion_detector2_device,
    setup_integration,
)


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Restrict bosch_shc setup to the light platform."""
    with patch("homeassistant.components.bosch_shc.PLATFORMS", [Platform.LIGHT]):
        yield


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "micromodule_dimmers": [
                micromodule_dimmer_device(binarystate=True, brightness=100)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_dimmer_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The dimmer reports its on/off state and brightness."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("light.dimmer")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    assert state.attributes["supported_color_modes"] == [ColorMode.BRIGHTNESS]


@pytest.mark.parametrize(
    "device_buckets",
    [{"micromodule_dimmers": [micromodule_dimmer_device()]}],
    indirect=True,
)
async def test_dimmer_turn_on_with_brightness(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Turning on with a brightness sets the level and switches the dimmer on."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.micromodule_dimmers[0]
    assert hass.states.get("light.dimmer").state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.dimmer", LightServiceArgument.BRIGHTNESS: 128},
        blocking=True,
    )

    assert device.brightness == 50
    assert device.binarystate is True


@pytest.mark.parametrize(
    "device_buckets",
    [{"micromodule_dimmers": [micromodule_dimmer_device(binarystate=True)]}],
    indirect=True,
)
async def test_dimmer_turn_off(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Turning off clears the binary state."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.micromodule_dimmers[0]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.dimmer"},
        blocking=True,
    )

    assert device.binarystate is False


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "motion_detectors2": [
                motion_detector2_device(binaryswitch=True, multi_level_switch=50)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_motion_light_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The orientation light reports its on/off state and brightness."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("light.motion_detector_orientation_light")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128
    assert state.attributes["supported_color_modes"] == [ColorMode.BRIGHTNESS]


@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_motion_light_turn_on_off(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Turning the orientation light on sets brightness and switch, off clears it."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.motion_detectors2[0]
    entity_id = "light.motion_detector_orientation_light"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 255},
        blocking=True,
    )
    assert device.multi_level_switch == 100
    assert device.binaryswitch is True

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: 1},
        blocking=True,
    )
    assert device.multi_level_switch == 1

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert device.binaryswitch is False


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "hue_lights": [
                color_light_device(
                    binarystate=True,
                    brightness=100,
                    color=250,
                    supports_color_temp=True,
                    supports_color_hsb=True,
                )
            ],
            "ledvance_lights": [
                color_light_device(
                    device_id="hdm:ZigBee:plug",
                    name="Ledvance",
                    binarystate=True,
                    supports_brightness=False,
                )
            ],
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_color_light_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The color modes follow the device capabilities."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("light.hue_light")
    assert state is not None
    assert state.attributes["supported_color_modes"] == [
        ColorMode.COLOR_TEMP,
        ColorMode.HS,
    ]
    assert state.attributes["min_color_temp_kelvin"] == 2000
    assert state.attributes["max_color_temp_kelvin"] == 6535
    state = hass.states.get("light.ledvance")
    assert state is not None
    assert state.attributes["supported_color_modes"] == [ColorMode.ONOFF]


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "hue_lights": [
                color_light_device(supports_color_temp=True, supports_color_hsb=True)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.parametrize(
    ("service_data", "attribute", "value"),
    [
        ({LightServiceArgument.BRIGHTNESS: 128}, "brightness", 50),
        ({LightServiceArgument.COLOR_TEMP_KELVIN: 4000}, "color", 250),
        ({LightServiceArgument.HS_COLOR: (0, 100)}, "rgb", 0xFF0000),
    ],
)
async def test_color_light_turn_on(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    service_data: dict[str, Any],
    attribute: str,
    value: int,
) -> None:
    """Turning on writes the requested value and switches the light on."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.hue_lights[0]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.hue_light", **service_data},
        blocking=True,
    )

    assert getattr(device, attribute) == value
    assert device.binarystate is True


@pytest.mark.parametrize(
    "device_buckets",
    [{"hue_lights": [color_light_device(binarystate=True)]}],
    indirect=True,
)
async def test_color_light_turn_off(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Turning off clears the binary state."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.hue_lights[0]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.hue_light"},
        blocking=True,
    )

    assert device.binarystate is False
