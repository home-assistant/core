"""Tests for the bosch_shc light platform."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from boschshcpy import PowerSwitchService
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
from homeassistant.helpers import entity_registry as er

from .conftest import (
    light_attached_device,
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
    ("device_buckets", "expected_state"),
    [
        (
            {
                "micromodule_light_attached": [
                    light_attached_device(switchstate=PowerSwitchService.State.ON)
                ]
            },
            STATE_ON,
        ),
        (
            {
                "micromodule_light_attached": [
                    light_attached_device(switchstate=PowerSwitchService.State.OFF)
                ]
            },
            STATE_OFF,
        ),
    ],
    indirect=["device_buckets"],
)
@pytest.mark.usefixtures("mock_session")
async def test_light_control_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    expected_state: str,
) -> None:
    """A Light Control II channel reports its relay state as an on/off light."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("light.light_channel")
    assert state is not None
    assert state.state == expected_state
    assert state.attributes["supported_color_modes"] == [ColorMode.ONOFF]


@pytest.mark.parametrize(
    "device_buckets",
    [{"micromodule_light_attached": [light_attached_device()]}],
    indirect=True,
)
async def test_light_control_turn_on_off(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Turning a Light Control II channel on and off switches its relay."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.micromodule_light_attached[0]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.light_channel"},
        blocking=True,
    )
    assert device.switchstate is True

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.light_channel"},
        blocking=True,
    )
    assert device.switchstate is False


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "micromodule_light_attached": [
                light_attached_device(
                    device_id="hdm:ZigBee:lightcontrol1#2", name="Kitchen island"
                ),
                light_attached_device(
                    device_id="hdm:ZigBee:lightcontrol1#3", name="Salon lounge"
                ),
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_light_control_two_channels(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Both channels of a two-channel module get their own light."""
    await setup_integration(hass, mock_config_entry)

    assert (
        entity_registry.async_get("light.kitchen_island").unique_id
        == "test-mac_hdm:ZigBee:lightcontrol1#2"
    )
    assert (
        entity_registry.async_get("light.salon_lounge").unique_id
        == "test-mac_hdm:ZigBee:lightcontrol1#3"
    )
