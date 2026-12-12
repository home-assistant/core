"""Test the switchbot lights."""

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    inject_bluetooth_service_info,
)
from switchbot import SwitchbotOperationError

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    AIR_PURIFIER_JP_SERVICE_INFO,
    AIR_PURIFIER_TABLE_JP_SERVICE_INFO,
    AIR_PURIFIER_TABLE_US_SERVICE_INFO,
    AIR_PURIFIER_US_SERVICE_INFO,
    BULB_SERVICE_INFO,
    CANDLE_WARMER_LAMP_SERVICE_INFO,
    CEILING_LIGHT_SERVICE_INFO,
    CIRCULATOR_FAN_PRO_SERVICE_INFO,
    FLOOR_LAMP_SERVICE_INFO,
    PERMANENT_OUTDOOR_LIGHT_SERVICE_INFO,
    RGBIC_NEON_LIGHT_SERVICE_INFO,
    RGBICWW_CEILING_LIGHT_SERVICE_INFO,
    RGBICWW_FLOOR_LAMP_SERVICE_INFO,
    RGBICWW_LIGHT_BARS_SERVICE_INFO,
    RGBICWW_STRIP_LIGHT_SERVICE_INFO,
    STRIP_LIGHT_3_SERVICE_INFO,
    WOSTRIP_SERVICE_INFO,
)

COMMON_PARAMETERS = (
    "service",
    "service_data",
    "mock_method",
    "expected_args",
)
TURN_ON_PARAMETERS = (
    LightService.TURN_ON,
    {},
    "turn_on",
    {},
)
TURN_OFF_PARAMETERS = (
    LightService.TURN_OFF,
    {},
    "turn_off",
    {},
)
SET_BRIGHTNESS_PARAMETERS = (
    LightService.TURN_ON,
    {LightServiceArgument.BRIGHTNESS: 128},
    "set_brightness",
    (round(128 / 255 * 100),),
)
SET_RGB_PARAMETERS = (
    LightService.TURN_ON,
    {LightServiceArgument.BRIGHTNESS: 128, LightServiceArgument.RGB_COLOR: (255, 0, 0)},
    "set_rgb",
    (round(128 / 255 * 100), 255, 0, 0),
)
SET_COLOR_TEMP_PARAMETERS = (
    LightService.TURN_ON,
    {
        LightServiceArgument.BRIGHTNESS: 128,
        LightServiceArgument.COLOR_TEMP_KELVIN: 4000,
    },
    "set_color_temp",
    (round(128 / 255 * 100), 4000),
)
BULB_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        TURN_ON_PARAMETERS,
        TURN_OFF_PARAMETERS,
        SET_BRIGHTNESS_PARAMETERS,
        SET_RGB_PARAMETERS,
        SET_COLOR_TEMP_PARAMETERS,
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "breathing"},
            "set_effect",
            ("breathing",),
        ),
    ],
)
CEILING_LIGHT_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        TURN_ON_PARAMETERS,
        TURN_OFF_PARAMETERS,
        SET_BRIGHTNESS_PARAMETERS,
        SET_COLOR_TEMP_PARAMETERS,
    ],
)
STRIP_LIGHT_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        TURN_ON_PARAMETERS,
        TURN_OFF_PARAMETERS,
        SET_BRIGHTNESS_PARAMETERS,
        SET_RGB_PARAMETERS,
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "halloween"},
            "set_effect",
            ("halloween",),
        ),
    ],
)
FLOOR_LAMP_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        TURN_ON_PARAMETERS,
        TURN_OFF_PARAMETERS,
        SET_BRIGHTNESS_PARAMETERS,
        SET_RGB_PARAMETERS,
        SET_COLOR_TEMP_PARAMETERS,
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "halloween"},
            "set_effect",
            ("halloween",),
        ),
    ],
)

CANDLE_WARMER_LAMP_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        TURN_ON_PARAMETERS,
        TURN_OFF_PARAMETERS,
        SET_BRIGHTNESS_PARAMETERS,
    ],
)

RGBIC_NEON_LIGHT_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        TURN_ON_PARAMETERS,
        TURN_OFF_PARAMETERS,
        SET_BRIGHTNESS_PARAMETERS,
        SET_RGB_PARAMETERS,
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "party"},
            "set_effect",
            ("party",),
        ),
    ],
)

AIR_PURIFIER_LIGHT_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        (
            LightService.TURN_ON,
            {},
            "turn_led_on",
            (),
        ),
        (
            LightService.TURN_OFF,
            {},
            "turn_led_off",
            (),
        ),
        SET_BRIGHTNESS_PARAMETERS,
        SET_RGB_PARAMETERS,
    ],
)


@pytest.mark.parametrize(*BULB_PARAMETERS)
async def test_bulb_services(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot bulb services."""
    inject_bluetooth_service_info(hass, BULB_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bulb")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotBulb",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(*BULB_PARAMETERS)
async def test_bulb_services_exception(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot bulb services with exception."""
    inject_bluetooth_service_info(hass, BULB_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bulb")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    exception = SwitchbotOperationError("Operation failed")
    error_message = "An error occurred while performing the action: Operation failed"

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotBulb",
        **{mock_method: AsyncMock(side_effect=exception)},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                service,
                {**service_data, TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(*CEILING_LIGHT_PARAMETERS)
async def test_ceiling_light_services(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot ceiling light services."""
    inject_bluetooth_service_info(hass, CEILING_LIGHT_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="ceiling_light")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotCeilingLight",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(*CEILING_LIGHT_PARAMETERS)
async def test_ceiling_light_services_exception(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot ceiling light services with exception."""
    inject_bluetooth_service_info(hass, CEILING_LIGHT_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="ceiling_light")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    exception = SwitchbotOperationError("Operation failed")
    error_message = "An error occurred while performing the action: Operation failed"

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotCeilingLight",
        **{mock_method: AsyncMock(side_effect=exception)},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                service,
                {**service_data, TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(*STRIP_LIGHT_PARAMETERS)
async def test_strip_light_services(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot strip light services."""
    inject_bluetooth_service_info(hass, WOSTRIP_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="light_strip")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotLightStrip",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(*STRIP_LIGHT_PARAMETERS)
async def test_strip_light_services_exception(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot strip light services with exception."""
    inject_bluetooth_service_info(hass, WOSTRIP_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="light_strip")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    exception = SwitchbotOperationError("Operation failed")
    error_message = "An error occurred while performing the action: Operation failed"

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotLightStrip",
        **{mock_method: AsyncMock(side_effect=exception)},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                service,
                {**service_data, TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(
    ("sensor_type", "service_info", "dev_cls"),
    [
        ("strip_light_3", STRIP_LIGHT_3_SERVICE_INFO, "SwitchbotStripLight3"),
        ("floor_lamp", FLOOR_LAMP_SERVICE_INFO, "SwitchbotStripLight3"),
        (
            "rgbicww_strip_light",
            RGBICWW_STRIP_LIGHT_SERVICE_INFO,
            "SwitchbotRgbicLight",
        ),
        ("rgbicww_floor_lamp", RGBICWW_FLOOR_LAMP_SERVICE_INFO, "SwitchbotRgbicLight"),
        ("rgbicww_light_bars", RGBICWW_LIGHT_BARS_SERVICE_INFO, "SwitchbotRgbicLight"),
        (
            "permanent_outdoor_light",
            PERMANENT_OUTDOOR_LIGHT_SERVICE_INFO,
            "SwitchbotPermanentOutdoorLight",
        ),
    ],
)
@pytest.mark.parametrize(*FLOOR_LAMP_PARAMETERS)
async def test_floor_lamp_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service_info: BluetoothServiceInfoBleak,
    dev_cls: str,
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot floor lamp services."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        f"homeassistant.components.switchbot.light.switchbot.{dev_cls}",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(
    ("sensor_type", "service_info"),
    [
        ("strip_light_3", STRIP_LIGHT_3_SERVICE_INFO),
        ("floor_lamp", FLOOR_LAMP_SERVICE_INFO),
    ],
)
@pytest.mark.parametrize(*FLOOR_LAMP_PARAMETERS)
async def test_floor_lamp_services_exception(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service_info: BluetoothServiceInfoBleak,
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot floor lamp services with exception."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)
    entity_id = "light.test_name"
    exception = SwitchbotOperationError("Operation failed")
    error_message = "An error occurred while performing the action: Operation failed"
    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotStripLight3",
        **{mock_method: AsyncMock(side_effect=exception)},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                service,
                {**service_data, TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(*CANDLE_WARMER_LAMP_PARAMETERS)
async def test_candle_warmer_lamp_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot candle warmer lamp services."""
    inject_bluetooth_service_info(hass, CANDLE_WARMER_LAMP_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="candle_warmer_lamp")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotCandleWarmerLamp",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(*CANDLE_WARMER_LAMP_PARAMETERS)
async def test_candle_warmer_lamp_services_exception(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot candle warmer lamp services with exception."""
    inject_bluetooth_service_info(hass, CANDLE_WARMER_LAMP_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="candle_warmer_lamp")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"
    exception = SwitchbotOperationError("Operation failed")
    error_message = "An error occurred while performing the action: Operation failed"
    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotCandleWarmerLamp",
        **{mock_method: AsyncMock(side_effect=exception)},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                service,
                {**service_data, TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(
    "sensor_type",
    ["rgbic_neon_rope_light", "rgbic_neon_wire_rope_light"],
)
@pytest.mark.parametrize(*RGBIC_NEON_LIGHT_PARAMETERS)
async def test_rgbic_neon_light_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot RGBIC neon light services."""
    inject_bluetooth_service_info(hass, RGBIC_NEON_LIGHT_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)
    entity_id = "light.test_name"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotRgbicNeonLight",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


@pytest.mark.parametrize(*RGBIC_NEON_LIGHT_PARAMETERS)
async def test_rgbic_neon_light_services_exception(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot RGBIC neon light services with exception."""
    inject_bluetooth_service_info(hass, RGBIC_NEON_LIGHT_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="rgbic_neon_rope_light")
    entry.add_to_hass(hass)
    entity_id = "light.test_name"
    exception = SwitchbotOperationError("Operation failed")
    error_message = "An error occurred while performing the action: Operation failed"
    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotRgbicNeonLight",
        **{mock_method: AsyncMock(side_effect=exception)},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                LIGHT_DOMAIN,
                service,
                {**service_data, TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(
    ("service_info", "sensor_type"),
    [
        (AIR_PURIFIER_JP_SERVICE_INFO, "air_purifier_jp"),
        (AIR_PURIFIER_TABLE_JP_SERVICE_INFO, "air_purifier_table_jp"),
        (AIR_PURIFIER_US_SERVICE_INFO, "air_purifier_us"),
        (AIR_PURIFIER_TABLE_US_SERVICE_INFO, "air_purifier_table_us"),
    ],
)
@pytest.mark.parametrize(*AIR_PURIFIER_LIGHT_PARAMETERS)
async def test_air_purifier_light_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service_info: BluetoothServiceInfoBleak,
    sensor_type: str,
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test all SwitchBot air purifier light services."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)
    entity_id = "light.test_name_light"

    mocked_instance = AsyncMock(return_value=True)
    mocked_none_instance = AsyncMock(return_value=None)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotAirPurifier",
        **{mock_method: mocked_instance},
        get_basic_info=mocked_none_instance,
        update=mocked_none_instance,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


async def test_air_purifier_light_restore_state(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test restoring state of SwitchBot air purifier light."""
    inject_bluetooth_service_info(hass, AIR_PURIFIER_JP_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="air_purifier_jp")
    entry.add_to_hass(hass)
    entity_id = "light.test_name_light"
    mock_restore_cache(hass, [State(entity_id, "on")])

    mocked_info = AsyncMock(
        return_value=[
            bytearray(
                b"\x01\xa7\xe9\x8c\x08\x00\xb2\x01\x96\x00\x00\x00\x00\x01\x00\x17"
            ),
            bytearray(b"\x01\x01\x02\x03\x04\x05"),
            bytearray(b"\x01\x01"),
        ]
    )

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotAirPurifier",
        _get_basic_info_by_multi_commands=mocked_info,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(entity_id)
        assert state.state == STATE_ON

        assert state.attributes.get(LightEntityStateAttribute.BRIGHTNESS) == 13
        assert state.attributes.get(LightEntityStateAttribute.RGB_COLOR) == (2, 3, 4)


@pytest.mark.parametrize(
    ("service", "service_data", "mock_method", "expected_kwargs"),
    [
        (LightService.TURN_ON, {}, "turn_on_light", {"low": False}),
        (
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 255},
            "turn_on_light",
            {"low": False},
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 128},
            "turn_on_light",
            {"low": True},
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 100},
            "turn_on_light",
            {"low": True},
        ),
        (LightService.TURN_OFF, {}, "turn_off_light", {}),
    ],
)
async def test_circulator_fan_pro_light_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_kwargs: dict,
) -> None:
    """Test the Circulator Fan Pro night-light services."""
    inject_bluetooth_service_info(hass, CIRCULATOR_FAN_PRO_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="circulator_fan_pro")
    entry.add_to_hass(hass)
    entity_id = "light.test_name_light"

    mocked_instance = AsyncMock(return_value=True)
    mocked_none_instance = AsyncMock(return_value=None)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotCirculatorFanPro",
        **{mock_method: mocked_instance},
        get_basic_info=mocked_none_instance,
        update=mocked_none_instance,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(**expected_kwargs)


@pytest.mark.parametrize(
    ("is_on", "level", "expected_state", "expected_brightness"),
    [
        pytest.param(True, 1, STATE_ON, 255, id="high"),
        pytest.param(True, 2, STATE_ON, 128, id="low"),
        pytest.param(False, 0, STATE_OFF, None, id="off"),
    ],
)
async def test_circulator_fan_pro_light_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    is_on: bool,
    level: int,
    expected_state: str,
    expected_brightness: int | None,
) -> None:
    """Test the Circulator Fan Pro night-light states."""
    inject_bluetooth_service_info(hass, CIRCULATOR_FAN_PRO_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="circulator_fan_pro")
    entry.add_to_hass(hass)
    entity_id = "light.test_name_light"

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotCirculatorFanPro",
        is_night_light_on=lambda self: is_on,
        get_night_light_level=lambda self: level,
        get_basic_info=AsyncMock(return_value=None),
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state
        assert (
            state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
            == expected_brightness
        )
        assert hass.states.get("sensor.test_name_battery") is not None
        assert (
            entity_registry.async_get("sensor.test_name_bluetooth_signal") is not None
        )


RGBICWW_CEILING_MAIN_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        (LightService.TURN_ON, {}, "turn_on_main", ()),
        (LightService.TURN_OFF, {}, "turn_off_main", ()),
        (
            LightService.TURN_ON,
            {LightServiceArgument.BRIGHTNESS: 128},
            "set_main_brightness",
            (round(128 / 255 * 100),),
        ),
        (
            LightService.TURN_ON,
            {LightServiceArgument.COLOR_TEMP_KELVIN: 4000},
            "set_main_color_temp",
            (4000,),
        ),
    ],
)
RGBICWW_CEILING_COLOR_PARAMETERS = (
    COMMON_PARAMETERS,
    [
        (LightService.TURN_ON, {}, "turn_on_color", ()),
        (LightService.TURN_OFF, {}, "turn_off_color", ()),
        SET_BRIGHTNESS_PARAMETERS,
        SET_RGB_PARAMETERS,
        (
            LightService.TURN_ON,
            {LightServiceArgument.EFFECT: "halloween"},
            "set_effect",
            ("halloween",),
        ),
    ],
)


@pytest.mark.parametrize(*RGBICWW_CEILING_MAIN_PARAMETERS)
async def test_rgbicww_ceiling_light_main_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test RGBICWW Ceiling Light main (warm-white) sub-light services."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    entity_id = "light.test_name_main_light"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotRgbicwwCeilingLight",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


async def test_rgbicww_ceiling_light_main_brightness_and_color_temp(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the main light applies brightness and color temp in a single turn_on."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    entity_id = "light.test_name_main_light"

    mocked_color_temp = AsyncMock(return_value=True)
    mocked_brightness = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotRgbicwwCeilingLight",
        set_main_color_temp=mocked_color_temp,
        set_main_brightness=mocked_brightness,
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                LightServiceArgument.BRIGHTNESS: 128,
                LightServiceArgument.COLOR_TEMP_KELVIN: 4000,
            },
            blocking=True,
        )

        # Both attributes in one call must be applied, not just color temp.
        mocked_color_temp.assert_awaited_once_with(4000)
        mocked_brightness.assert_awaited_once_with(round(128 / 255 * 100))


@pytest.mark.parametrize(*RGBICWW_CEILING_COLOR_PARAMETERS)
async def test_rgbicww_ceiling_light_color_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    service_data: dict,
    mock_method: str,
    expected_args: Any,
) -> None:
    """Test RGBICWW Ceiling Light color (RGB) sub-light services."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    entity_id = "light.test_name_color_light"

    mocked_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotRgbicwwCeilingLight",
        **{mock_method: mocked_instance},
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {**service_data, TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(*expected_args)


async def test_rgbicww_ceiling_light_creates_three_entities(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test that RGBICWW Ceiling Light creates a master and two sub-light entities."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="rgbicww_ceiling_light")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.light.switchbot.SwitchbotRgbicwwCeilingLight",
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("light.test_name") is not None
    assert hass.states.get("light.test_name_main_light") is not None
    assert hass.states.get("light.test_name_color_light") is not None


@pytest.mark.parametrize(
    ("channel_states", "master_state", "main_state", "color_state"),
    [
        ("1e20", STATE_OFF, STATE_OFF, STATE_OFF),
        ("1ea0", STATE_ON, STATE_ON, STATE_OFF),
        ("9e20", STATE_ON, STATE_OFF, STATE_ON),
        ("9ea0", STATE_ON, STATE_ON, STATE_ON),
    ],
)
async def test_ceiling_independent_states(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    channel_states: str,
    master_state: str,
    main_state: str,
    color_state: str,
) -> None:
    """Read both channels independently and derive the master state."""
    channels = bytes.fromhex(channel_states)
    manufacturer = bytearray(RGBICWW_CEILING_LIGHT_SERVICE_INFO.manufacturer_data[2409])
    manufacturer[7] = channels[0]
    manufacturer[13] = channels[1]
    info = BluetoothServiceInfoBleak.from_device_and_advertisement_data(
        RGBICWW_CEILING_LIGHT_SERVICE_INFO.device,
        generate_advertisement_data(
            manufacturer_data={2409: bytes(manufacturer)},
            service_data=RGBICWW_CEILING_LIGHT_SERVICE_INFO.service_data,
        ),
        source="local",
        connectable=True,
        time=0,
    )
    inject_bluetooth_service_info(hass, info)
    entry = mock_entry_encrypted_factory("rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    with patch(
        "switchbot.SwitchbotRgbicwwCeilingLight._get_multi_commands_results",
        return_value=(
            bytes.fromhex("01001c"),
            bytes.fromhex("01001e285078a00fa0000200"),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    master = hass.states.get("light.test_name")
    main = hass.states.get("light.test_name_main_light")
    color = hass.states.get("light.test_name_color_light")
    assert master.state == master_state
    assert master.attributes["supported_color_modes"] == ["onoff"]
    assert main.state == main_state
    assert color.state == color_state
    assert main.attributes["supported_color_modes"] == ["color_temp"]
    assert color.attributes["supported_color_modes"] == ["rgb"]


async def test_ceiling_channel_attributes(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Expose each channel's brightness, color and color temperature."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)
    entry = mock_entry_encrypted_factory("rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    with patch(
        "switchbot.SwitchbotRgbicwwCeilingLight._get_multi_commands_results",
        return_value=(
            bytes.fromhex("01001c"),
            bytes.fromhex("01001e285078a00fa0000200"),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    main = hass.states.get("light.test_name_main_light")
    color = hass.states.get("light.test_name_color_light")
    assert main.attributes[LightServiceArgument.BRIGHTNESS] == 82
    assert main.attributes[LightServiceArgument.COLOR_TEMP_KELVIN] == 4000
    assert color.attributes[LightServiceArgument.BRIGHTNESS] == 76
    assert color.attributes[LightServiceArgument.RGB_COLOR] == (40, 80, 120)


@pytest.mark.parametrize(
    ("service", "method"),
    [(LightService.TURN_ON, "turn_on"), (LightService.TURN_OFF, "turn_off")],
)
async def test_ceiling_master_services(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    method: str,
) -> None:
    """Use the native master command instead of forcing both channels on."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)
    entry = mock_entry_encrypted_factory("rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    operations = {
        name: AsyncMock(return_value=True)
        for name in (
            "turn_on",
            "turn_off",
            "turn_on_main",
            "turn_off_main",
            "turn_on_color",
            "turn_off_color",
        )
    }
    with patch.multiple(
        "switchbot.SwitchbotRgbicwwCeilingLight", update=AsyncMock(), **operations
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await hass.services.async_call(
            LIGHT_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "light.test_name"},
            blocking=True,
        )
    operations[method].assert_awaited_once_with()
    for name in operations.keys() - {method}:
        operations[name].assert_not_awaited()


@pytest.mark.parametrize(
    ("entity_id", "attributes", "first_method", "first_args", "brightness_method"),
    [
        pytest.param(
            "light.test_name_main_light",
            {LightServiceArgument.COLOR_TEMP_KELVIN: 4000},
            "set_main_color_temp",
            (4000,),
            "set_main_brightness",
            id="color-temperature-and-brightness",
        ),
        pytest.param(
            "light.test_name_color_light",
            {LightServiceArgument.EFFECT: "halloween"},
            "set_effect",
            ("halloween",),
            "set_brightness",
            id="effect-and-brightness",
        ),
    ],
)
async def test_ceiling_combined_brightness(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    entity_id: str,
    attributes: dict[str, Any],
    first_method: str,
    first_args: tuple[Any, ...],
    brightness_method: str,
) -> None:
    """Apply brightness together with a color temperature or effect request."""
    inject_bluetooth_service_info(hass, RGBICWW_CEILING_LIGHT_SERVICE_INFO)
    entry = mock_entry_encrypted_factory("rgbicww_ceiling_light")
    entry.add_to_hass(hass)
    first_command = AsyncMock(return_value=True)
    brightness_command = AsyncMock(return_value=True)
    with patch.multiple(
        "switchbot.SwitchbotRgbicwwCeilingLight",
        update=AsyncMock(return_value=None),
        **{first_method: first_command, brightness_method: brightness_command},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                LightServiceArgument.BRIGHTNESS: 128,
                **attributes,
            },
            blocking=True,
        )
    first_command.assert_awaited_once_with(*first_args)
    brightness_command.assert_awaited_once_with(50)
