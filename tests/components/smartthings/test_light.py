"""Test for the SmartThings light platform."""

import logging
from typing import Any
from unittest.mock import AsyncMock, call

from pysmartthings import (
    Attribute,
    Capability,
    Command,
    SmartThingsForbiddenError,
    SmartThingsQuotaExceededError,
)
from pysmartthings.models import HealthStatus
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.smartthings.const import DOMAIN, MAIN, MANAGE_PLANS_URL
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    set_attribute_value,
    setup_integration,
    snapshot_smartthings_entities,
    trigger_health_update,
    trigger_update,
)


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_integration(hass, mock_config_entry)

    snapshot_smartthings_entities(hass, entity_registry, snapshot, Platform.LIGHT)


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
@pytest.mark.parametrize(
    ("data", "calls"),
    [
        (
            {},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH,
                    Command.ON,
                    MAIN,
                )
            ],
        ),
        (
            {LightServiceArgument.COLOR_TEMP_KELVIN: 4000},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.COLOR_TEMPERATURE,
                    Command.SET_COLOR_TEMPERATURE,
                    MAIN,
                    argument=4000,
                ),
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH,
                    Command.ON,
                    MAIN,
                ),
            ],
        ),
        (
            {LightServiceArgument.HS_COLOR: [350, 90]},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.COLOR_CONTROL,
                    Command.SET_COLOR,
                    MAIN,
                    argument={"hue": 97.2222, "saturation": 90.0},
                ),
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH,
                    Command.ON,
                    MAIN,
                ),
            ],
        ),
        (
            {LightServiceArgument.BRIGHTNESS: 50},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH_LEVEL,
                    Command.SET_LEVEL,
                    MAIN,
                    argument=[20, 0],
                )
            ],
        ),
        (
            {LightServiceArgument.BRIGHTNESS: 50, LightServiceArgument.TRANSITION: 3},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH_LEVEL,
                    Command.SET_LEVEL,
                    MAIN,
                    argument=[20, 3],
                )
            ],
        ),
    ],
)
async def test_turn_on_light(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    data: dict[str, Any],
    calls: list[call],
) -> None:
    """Test light turn on command."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.standing_light"} | data,
        blocking=True,
    )
    assert devices.execute_device_command.mock_calls == calls


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
@pytest.mark.parametrize(
    ("data", "calls"),
    [
        (
            {},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH,
                    Command.OFF,
                    MAIN,
                )
            ],
        ),
        (
            {LightServiceArgument.TRANSITION: 3},
            [
                call(
                    "cb958955-b015-498c-9e62-fc0c51abd054",
                    Capability.SWITCH_LEVEL,
                    Command.SET_LEVEL,
                    MAIN,
                    argument=[0, 3],
                )
            ],
        ),
    ],
)
async def test_turn_off_light(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    data: dict[str, Any],
    calls: list[call],
) -> None:
    """Test light turn off command."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.standing_light"} | data,
        blocking=True,
    )
    assert devices.execute_device_command.mock_calls == calls


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_state_update(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test state update."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.standing_light").state == STATE_OFF

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.SWITCH,
        Attribute.SWITCH,
        "on",
    )

    assert hass.states.get("light.standing_light").state == STATE_ON


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_updating_brightness(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test brightness update."""
    set_attribute_value(devices, Capability.SWITCH, Attribute.SWITCH, "on")
    await setup_integration(hass, mock_config_entry)

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_CONTROL,
        Attribute.HUE,
        40,
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        == 178
    )

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.SWITCH_LEVEL,
        Attribute.LEVEL,
        20,
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        == 51
    )


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_updating_hs(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test hue/saturation update."""
    set_attribute_value(devices, Capability.SWITCH, Attribute.SWITCH, "on")
    await setup_integration(hass, mock_config_entry)

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_CONTROL,
        Attribute.HUE,
        40,
    )

    assert hass.states.get("light.standing_light").attributes[
        LightEntityStateAttribute.HS_COLOR
    ] == (
        144.0,
        60,
    )

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_CONTROL,
        Attribute.HUE,
        20,
    )

    assert hass.states.get("light.standing_light").attributes[
        LightEntityStateAttribute.HS_COLOR
    ] == (
        72.0,
        60,
    )


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_updating_color_temp(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test color temperature update."""
    set_attribute_value(devices, Capability.SWITCH, Attribute.SWITCH, "on")
    await setup_integration(hass, mock_config_entry)

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_TEMPERATURE,
        Attribute.COLOR_TEMPERATURE,
        3000,
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_MODE
        ]
        is ColorMode.COLOR_TEMP
    )
    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_TEMP_KELVIN
        ]
        == 3000
    )

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_TEMPERATURE,
        Attribute.COLOR_TEMPERATURE,
        2000,
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_TEMP_KELVIN
        ]
        == 2000
    )


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_color_modes(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test color mode changes."""
    set_attribute_value(devices, Capability.SWITCH, Attribute.SWITCH, "on")
    set_attribute_value(devices, Capability.COLOR_CONTROL, Attribute.SATURATION, 50)
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_MODE
        ]
        is ColorMode.HS
    )

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_TEMPERATURE,
        Attribute.COLOR_TEMPERATURE,
        2000,
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_MODE
        ]
        is ColorMode.COLOR_TEMP
    )

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_CONTROL,
        Attribute.HUE,
        20,
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_MODE
        ]
        is ColorMode.HS
    )


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
@pytest.mark.parametrize(
    ("switch", "state"),
    [
        pytest.param("on", STATE_ON, id="on"),
        pytest.param("off", STATE_OFF, id="off"),
    ],
)
async def test_color_mode_after_startup(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    switch: str,
    state: str,
) -> None:
    """Test the color mode is restored after startup, also for a light that was off."""
    set_attribute_value(devices, Capability.SWITCH, Attribute.SWITCH, switch)

    mock_restore_cache_with_extra_data(
        hass,
        ((State("light.standing_light", state), {"color_mode": "color_temp"}),),
    )
    await setup_integration(hass, mock_config_entry)

    # Turning a light on without a color command keeps the restored color mode
    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.SWITCH,
        Attribute.SWITCH,
        "on",
    )

    assert (
        hass.states.get("light.standing_light").attributes[
            LightEntityStateAttribute.COLOR_MODE
        ]
        is ColorMode.COLOR_TEMP
    )


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_color_mode_stored(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the color mode is stored for the next startup."""
    await setup_integration(hass, mock_config_entry)

    await trigger_update(
        hass,
        devices,
        "cb958955-b015-498c-9e62-fc0c51abd054",
        Capability.COLOR_TEMPERATURE,
        Attribute.COLOR_TEMPERATURE,
        3000,
    )

    restore_data = await async_mock_restore_state_shutdown_restart(hass)

    stored_state = restore_data.async_get_stored_state("light.standing_light")
    assert stored_state is not None
    assert stored_state.extra_data is not None
    assert stored_state.extra_data.as_dict() == {"color_mode": ColorMode.COLOR_TEMP}


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_availability(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test availability."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.standing_light").state == STATE_OFF

    await trigger_health_update(
        hass, devices, "cb958955-b015-498c-9e62-fc0c51abd054", HealthStatus.OFFLINE
    )

    assert hass.states.get("light.standing_light").state == STATE_UNAVAILABLE

    await trigger_health_update(
        hass, devices, "cb958955-b015-498c-9e62-fc0c51abd054", HealthStatus.ONLINE
    )

    assert hass.states.get("light.standing_light").state == STATE_OFF


@pytest.mark.parametrize("device_fixture", ["hue_rgbw_color_bulb"])
async def test_availability_at_start(
    hass: HomeAssistant,
    unavailable_device: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unavailable at boot."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("light.standing_light").state == STATE_UNAVAILABLE


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
@pytest.mark.parametrize(
    ("service", "command"),
    [
        (LightService.TURN_ON, Command.ON),
        (LightService.TURN_OFF, Command.OFF),
    ],
)
async def test_lamp_with_switch(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    command: Command,
) -> None:
    """Test samsungce.lamp on/off with switch capability."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "light.range_hood_light"},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
        Capability.SWITCH,
        command,
        "lamp",
    )


@pytest.mark.parametrize(
    ("brightness", "brightness_level"),
    [(128, "low"), (129, "high"), (240, "high")],
)
@pytest.mark.parametrize(
    ("device_fixture", "entity_id", "device_id", "component"),
    [
        (
            "da_ks_hood_01001",
            "light.range_hood_light",
            "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
            "lamp",
        ),
        (
            "da_ks_microwave_0101x",
            "light.theater_microwave_light",
            "2bad3237-4886-e699-1b90-4a51a3d55c8a",
            "hood",
        ),
    ],
)
async def test_lamp_component_with_brightness(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    device_id: str,
    component: str,
    brightness: int,
    brightness_level: str,
) -> None:
    """Test samsungce.lamp on/off with switch capability."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.BRIGHTNESS: brightness},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        device_id,
        Capability.SAMSUNG_CE_LAMP,
        Command.SET_BRIGHTNESS_LEVEL,
        component,
        argument=brightness_level,
    )


@pytest.mark.parametrize("device_fixture", ["da_ks_range_0101x"])
@pytest.mark.parametrize(
    ("service", "argument"),
    [(LightService.TURN_ON, "extraHigh"), (LightService.TURN_OFF, "off")],
)
async def test_lamp_without_switch(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    argument: str,
) -> None:
    """Test samsungce.lamp on/off without switch capability."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "light.vulcan_light"},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "2c3cbaa0-1899-5ddc-7b58-9d657bd48f18",
        Capability.SAMSUNG_CE_LAMP,
        Command.SET_BRIGHTNESS_LEVEL,
        MAIN,
        argument=argument,
    )


def connect_cooktop_hood(devices: AsyncMock) -> None:
    """Set the hood of the cooktop fixture as connected with an enabled lamp."""
    set_attribute_value(
        devices,
        Capability.SAMSUNG_CE_CONNECTION_STATE,
        Attribute.CONNECTION_STATE,
        "connected",
        component="hood",
    )
    set_attribute_value(
        devices,
        Capability.CUSTOM_DISABLED_CAPABILITIES,
        Attribute.DISABLED_CAPABILITIES,
        [Capability.SAMSUNG_CE_COUNT_DOWN_TIMER],
        component="hood",
    )


@pytest.mark.parametrize("device_fixture", ["da_ks_cooktop_000001"])
@pytest.mark.parametrize(
    ("service", "option"),
    [(SERVICE_TURN_ON, "Lamp_On"), (SERVICE_TURN_OFF, "Lamp_Off")],
)
async def test_cooktop_hood_lamp(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    option: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the lamp of a hood paired with a cooktop uses the execute capability."""
    connect_cooktop_hood(devices)
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.smartthings")
    await setup_integration(hass, mock_config_entry)
    assert (
        "Controlling the hood lamp of 5c202ad1-d112-d746-50b8-bd76a554b362 "
        "through execute on main" in caplog.text
    )

    state = hass.states.get("light.table_de_cuisson_light")
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_SUPPORTED_COLOR_MODES] == [ColorMode.ONOFF]

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {ATTR_ENTITY_ID: "light.table_de_cuisson_light"},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "5c202ad1-d112-d746-50b8-bd76a554b362",
        Capability.EXECUTE,
        Command.EXECUTE,
        MAIN,
        argument=["/mode/vs/1", {"x.com.samsung.da.options": [option]}],
    )


@pytest.mark.parametrize("device_fixture", ["da_ks_cooktop_000001"])
async def test_cooktop_hood_lamp_state(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the lamp state of a hood paired with a cooktop."""
    connect_cooktop_hood(devices)
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.table_de_cuisson_light").state == STATE_OFF

    await trigger_update(
        hass,
        devices,
        "5c202ad1-d112-d746-50b8-bd76a554b362",
        Capability.SAMSUNG_CE_LAMP,
        Attribute.BRIGHTNESS_LEVEL,
        "high",
        component="hood",
    )

    assert hass.states.get("light.table_de_cuisson_light").state == STATE_ON


@pytest.mark.parametrize("device_fixture", ["da_ks_cooktop_000001"])
async def test_cooktop_hood_lamp_quota_exceeded(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a quota exceeded error of the cooktop hood lamp is translated."""
    connect_cooktop_hood(devices)
    await setup_integration(hass, mock_config_entry)
    devices.execute_device_command.side_effect = SmartThingsQuotaExceededError

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: "light.table_de_cuisson_light"},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "quota_exceeded"
    assert exc_info.value.translation_placeholders == {
        "manage_plans_url": MANAGE_PLANS_URL
    }


@pytest.mark.parametrize("device_fixture", ["da_ks_cooktop_000001"])
async def test_cooktop_hood_lamp_forbidden(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a forbidden cooktop hood lamp command starts reauth."""
    connect_cooktop_hood(devices)
    await setup_integration(hass, mock_config_entry)
    devices.execute_device_command.side_effect = SmartThingsForbiddenError

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: "light.table_de_cuisson_light"},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "entitlement_required"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
async def test_lamp_from_off(
    hass: HomeAssistant, devices: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test samsungce.lamp on with brightness level from off state."""
    set_attribute_value(
        devices, Capability.SWITCH, Attribute.SWITCH, "off", component="lamp"
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.range_hood_light").state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.range_hood_light",
            LightServiceArgument.BRIGHTNESS: 255,
        },
        blocking=True,
    )
    assert devices.execute_device_command.mock_calls == [
        call(
            "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
            Capability.SAMSUNG_CE_LAMP,
            Command.SET_BRIGHTNESS_LEVEL,
            "lamp",
            argument="high",
        ),
        call(
            "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
            Capability.SWITCH,
            Command.ON,
            "lamp",
        ),
    ]


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
async def test_lamp_unknown_switch(
    hass: HomeAssistant, devices: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test lamp state becomes unknown when switch state is unknown."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.range_hood_light").state == STATE_ON

    await trigger_update(
        hass,
        devices,
        "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
        Capability.SWITCH,
        Attribute.SWITCH,
        None,
        component="lamp",
    )

    assert hass.states.get("light.range_hood_light").state == STATE_UNKNOWN


@pytest.mark.parametrize("device_fixture", ["da_ks_range_0101x"])
async def test_lamp_unknown_brightness(
    hass: HomeAssistant, devices: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test lamp state becomes unknown when brightness level is unknown."""

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.vulcan_light").state == STATE_ON

    await trigger_update(
        hass,
        devices,
        "2c3cbaa0-1899-5ddc-7b58-9d657bd48f18",
        Capability.SAMSUNG_CE_LAMP,
        Attribute.BRIGHTNESS_LEVEL,
        None,
    )

    assert hass.states.get("light.vulcan_light").state == STATE_UNKNOWN


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
@pytest.mark.parametrize(
    ("service", "argument"),
    [(LightService.TURN_ON, "high"), (LightService.TURN_OFF, "off")],
)
async def test_lamp_switch_not_used_when_off_in_supported_levels(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    argument: str,
) -> None:
    """Test samsungce.lamp uses brightness when 'off' in levels."""
    # Modify the device status to include "off" in supported brightness levels
    # This simulates a device where the switch doesn't control the lamp
    set_attribute_value(
        devices,
        Capability.SAMSUNG_CE_LAMP,
        Attribute.SUPPORTED_BRIGHTNESS_LEVEL,
        ["off", "low", "high"],
        component="lamp",
    )
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "light.range_hood_light"},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
        Capability.SAMSUNG_CE_LAMP,
        Command.SET_BRIGHTNESS_LEVEL,
        "lamp",
        argument=argument,
    )


@pytest.mark.parametrize("device_fixture", ["zwave_rgbw_controller"])
async def test_color_light_with_level_on_other_component(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a color light whose switchLevel lives on another component."""
    await setup_integration(hass, mock_config_entry)

    states = hass.states.async_all(Platform.LIGHT)
    assert [state.state for state in states] == [STATE_ON]
    assert states[0].attributes[LightEntityStateAttribute.HS_COLOR] == (90.0, 50.0)
    assert states[0].attributes[LightEntityStateAttribute.BRIGHTNESS] is None

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: states[0].entity_id,
            LightServiceArgument.BRIGHTNESS: 128,
            LightServiceArgument.TRANSITION: 2,
        },
        blocking=True,
    )
    assert devices.execute_device_command.mock_calls == [
        call(
            "4c6a8a6c-7b3e-4b8e-9f2a-1d2e3f4a5b6c",
            Capability.SWITCH,
            Command.ON,
            "rgb",
        )
    ]

    devices.execute_device_command.reset_mock()
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {
            TargetKey.ENTITY_ID: states[0].entity_id,
            LightServiceArgument.TRANSITION: 2,
        },
        blocking=True,
    )
    assert devices.execute_device_command.mock_calls == [
        call(
            "4c6a8a6c-7b3e-4b8e-9f2a-1d2e3f4a5b6c",
            Capability.SWITCH,
            Command.OFF,
            "rgb",
        )
    ]
