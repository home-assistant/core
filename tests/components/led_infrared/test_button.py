"""Tests for the LED Infrared button platform."""

from collections.abc import Generator
from unittest.mock import patch

from infrared_protocols.codes.generic.led import (
    BaseGenericLEDCode,
    Generic6KeyCode,
    Generic8KeyCode,
    Generic10KeyCode,
    Generic13KeyCode,
    Generic21KeyCode,
    Generic24KeyCode,
    Generic40KeyCode,
    Generic44KeyCode,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.led_infrared.const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    DOMAIN,
    LEDIrDeviceType,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def button_only() -> Generator[None]:
    """Enable only the button platform."""
    with patch(
        "homeassistant.components.led_infrared.PLATFORMS",
        [Platform.BUTTON],
    ):
        yield


@pytest.mark.parametrize(
    "config_entry",
    [
        LEDIrDeviceType.GENERIC_6_KEY,
        LEDIrDeviceType.GENERIC_8_KEY,
        LEDIrDeviceType.GENERIC_10_KEY,
        LEDIrDeviceType.GENERIC_10_KEY_B708,
        LEDIrDeviceType.GENERIC_13_KEY,
        LEDIrDeviceType.GENERIC_21_KEY,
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
    """Snapshot test states of button platform."""

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


_BUTTON_PRESSES: dict[LEDIrDeviceType, list[tuple[str, list[BaseGenericLEDCode]]]] = {
    LEDIrDeviceType.GENERIC_6_KEY: [
        ("timer_4h", [Generic6KeyCode.TIMER_4H]),
        ("timer_6h", [Generic6KeyCode.TIMER_6H]),
        ("timer_8h", [Generic6KeyCode.TIMER_8H]),
        ("timer_10h", [Generic6KeyCode.TIMER_10H]),
    ],
    LEDIrDeviceType.GENERIC_8_KEY: [
        ("brightness_up", [Generic8KeyCode.BRIGHTNESS_UP]),
        ("brightness_down", [Generic8KeyCode.BRIGHTNESS_DOWN]),
        ("timer_4h", [Generic8KeyCode.TIMER_4H]),
        ("timer_8h", [Generic8KeyCode.TIMER_8H]),
    ],
    LEDIrDeviceType.GENERIC_10_KEY: [
        ("brightness_up", [Generic10KeyCode.BRIGHTNESS_UP]),
        ("brightness_down", [Generic10KeyCode.BRIGHTNESS_DOWN]),
        ("timer_2h", [Generic10KeyCode.TIMER_2H]),
        ("timer_4h", [Generic10KeyCode.TIMER_4H]),
        ("timer_6h", [Generic10KeyCode.TIMER_6H]),
        ("timer_8h", [Generic10KeyCode.TIMER_8H]),
    ],
    LEDIrDeviceType.GENERIC_13_KEY: [
        ("brightness_up", [Generic13KeyCode.BRIGHTNESS_UP]),
        ("brightness_down", [Generic13KeyCode.BRIGHTNESS_DOWN]),
        ("timer", [Generic13KeyCode.TIMER]),
    ],
    LEDIrDeviceType.GENERIC_24_KEY: [
        ("brightness_up", [Generic24KeyCode.BRIGHTNESS_UP]),
        ("brightness_down", [Generic24KeyCode.BRIGHTNESS_DOWN]),
    ],
    LEDIrDeviceType.GENERIC_40_KEY: [
        ("brightness_up", [Generic40KeyCode.BRIGHTNESS_UP]),
        ("brightness_down", [Generic40KeyCode.BRIGHTNESS_DOWN]),
        ("white_brightness_up", [Generic40KeyCode.WHITE_BRIGHTNESS_UP]),
        ("white_brightness_down", [Generic40KeyCode.WHITE_BRIGHTNESS_DOWN]),
        ("white_on", [Generic40KeyCode.WHITE_ON]),
        ("white_off", [Generic40KeyCode.WHITE_OFF]),
        ("white_brightness_25", [Generic40KeyCode.WHITE_BRIGHTNESS_25]),
        ("white_brightness_50", [Generic40KeyCode.WHITE_BRIGHTNESS_50]),
        ("white_brightness_75", [Generic40KeyCode.WHITE_BRIGHTNESS_75]),
        ("white_brightness_100", [Generic40KeyCode.WHITE_BRIGHTNESS_100]),
        ("quick", [Generic40KeyCode.QUICK]),
        ("slow", [Generic40KeyCode.SLOW]),
    ],
    LEDIrDeviceType.GENERIC_44_KEY: [
        ("brightness_up", [Generic44KeyCode.BRIGHTNESS_UP]),
        ("brightness_down", [Generic44KeyCode.BRIGHTNESS_DOWN]),
        ("red_up", [Generic44KeyCode.RED_UP]),
        ("green_up", [Generic44KeyCode.GREEN_UP]),
        ("blue_up", [Generic44KeyCode.BLUE_UP]),
        ("red_down", [Generic44KeyCode.RED_DOWN]),
        ("green_down", [Generic44KeyCode.GREEN_DOWN]),
        ("blue_down", [Generic44KeyCode.BLUE_DOWN]),
        ("quick", [Generic44KeyCode.QUICK]),
        ("slow", [Generic44KeyCode.SLOW]),
    ],
    LEDIrDeviceType.GENERIC_21_KEY: [
        ("brightness_down", [Generic21KeyCode.BRIGHTNESS_DOWN]),
        ("brightness_up", [Generic21KeyCode.BRIGHTNESS_UP]),
        ("mode_down", [Generic21KeyCode.MODE_DOWN]),
        ("mode_up", [Generic21KeyCode.MODE_UP]),
        ("speed_down", [Generic21KeyCode.SPEED_DOWN]),
        ("speed_up", [Generic21KeyCode.SPEED_UP]),
    ],
}


@pytest.mark.parametrize("device_type", list(_BUTTON_PRESSES))
@pytest.mark.usefixtures("infrared_codes")
async def test_button_press(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    entity_registry: er.EntityRegistry,
    device_type: LEDIrDeviceType,
) -> None:
    """Test button press action."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="LED Infrared",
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

    for key, expected_codes in _BUTTON_PRESSES[device_type]:
        entity_id = entity_registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, f"{config_entry.entry_id}_{key}"
        )
        assert entity_id is not None

        mock_infrared_emitter_entity.send_command_calls.clear()

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        assert mock_infrared_emitter_entity.send_command_calls == expected_codes
