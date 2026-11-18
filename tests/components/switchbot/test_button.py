"""Tests for the switchbot button platform."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    inject_bluetooth_service_info,
)
from switchbot import SwitchbotOperationError

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.switchbot.const import (
    CONF_BOT_PRESS_BUTTON,
    CONF_ENCRYPTION_KEY,
    CONF_KEY_ID,
    CONF_LOCK_NIGHTLATCH,
    CONF_RETRY_COUNT,
    DEFAULT_RETRY_COUNT,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_NAME,
    CONF_SENSOR_TYPE,
    CommonServiceArgument,
    EntityCategory,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import (
    AIR_PURIFIER_JP_SERVICE_INFO,
    AIR_PURIFIER_TABLE_JP_SERVICE_INFO,
    AIR_PURIFIER_TABLE_US_SERVICE_INFO,
    AIR_PURIFIER_US_SERVICE_INFO,
    ART_FRAME_INFO,
    DOMAIN,
    LOCK_ULTRA_SERVICE_INFO,
    WOHAND_SERVICE_INFO,
    WOMETERTHP_SERVICE_INFO,
    WOMETERTHPC_SERVICE_INFO,
)

BOT_BUTTON_ENTITY_ID = "button.test_name"
BOT_REVERSE_DIRECTIONS_ENTITY_ID = "switch.test_name_reverse_on_off_directions"
BOT_SWITCH_ENTITY_ID = "switch.test_name"


@pytest.mark.parametrize(
    ("frame_model", "frame_class", "model_bytes"),
    [
        ("art_frame", "SwitchbotArtFrame", "01113e10"),
        ("art_frame_luma", "SwitchbotArtFrame2", "0111f1c0"),
        ("ai_memory_frame", "SwitchbotEInkPhotoMagnet", "011295d0"),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method", "entity_id"),
    [
        (ButtonService.PRESS, "next_image", "button.test_name_next_image"),
        (ButtonService.PRESS, "prev_image", "button.test_name_previous_image"),
        (ButtonService.PRESS, "random_image", "button.test_name_random_image"),
    ],
)
async def test_art_frame_button_press(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    frame_model: str,
    frame_class: str,
    model_bytes: str,
    service: str,
    mock_method: str,
    entity_id: str,
) -> None:
    """Test pressing the button on the art frame device."""
    service_info = BluetoothServiceInfoBleak.from_device_and_advertisement_data(
        ART_FRAME_INFO.device,
        generate_advertisement_data(
            service_data={
                "0000fd3d-0000-1000-8000-00805f9b34fb": b"\x00\x007"
                + bytes.fromhex(model_bytes)
            },
            manufacturer_data={2409: bytes.fromhex("b0e9fee2fa381537030008")},
        ),
        source="local",
        connectable=True,
        time=0,
    )
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(frame_model)
    entry.add_to_hass(hass)

    mock_basic_info = AsyncMock(
        return_value=b"\x016\x07\x01\x00\x00\x04\x00\xde\x18\xa5\x00\x00\x00\x00\x00\x00"
    )
    mocked_instance = AsyncMock(return_value=True)
    with patch.multiple(
        f"homeassistant.components.switchbot.button.switchbot.{frame_class}",
        _get_basic_info=mock_basic_info,
        **{mock_method: mocked_instance},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_ids = [
            entity.entity_id for entity in hass.states.async_all(BUTTON_DOMAIN)
        ]
        assert entity_ids, "No button entities found"

        await hass.services.async_call(
            BUTTON_DOMAIN,
            service,
            {CommonServiceArgument.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once()


@pytest.mark.parametrize(
    ("service_info", "sensor_type", "device_class"),
    [
        (WOMETERTHP_SERVICE_INFO, "meter_pro", "SwitchbotMeterPro"),
        (WOMETERTHPC_SERVICE_INFO, "meter_pro_co2", "SwitchbotMeterProCO2"),
    ],
)
async def test_meter_pro_sync_datetime_button(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service_info: BluetoothServiceInfoBleak,
    sensor_type: str,
    device_class: str,
) -> None:
    """Test pressing the sync datetime button on Meter Pro and Meter Pro CO2."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_factory(sensor_type)
    entry.add_to_hass(hass)

    mock_set_datetime = AsyncMock(return_value=True)

    # Use a fixed datetime for testing
    fixed_time = datetime(2025, 1, 9, 12, 30, 45, tzinfo=UTC)

    with (
        patch(
            f"switchbot.{device_class}.set_datetime",
            mock_set_datetime,
        ),
        patch(
            "homeassistant.components.switchbot.button.dt_util.now",
            return_value=fixed_time,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_ids = [
            entity.entity_id for entity in hass.states.async_all(BUTTON_DOMAIN)
        ]
        assert "button.test_name_sync_date_and_time" in entity_ids

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.test_name_sync_date_and_time"},
            blocking=True,
        )

        mock_set_datetime.assert_awaited_once_with(
            timestamp=int(fixed_time.timestamp()),
            utc_offset_hours=0,
            utc_offset_minutes=0,
        )


@pytest.mark.parametrize(
    ("tz", "expected_utc_offset_hours", "expected_utc_offset_minutes"),
    [
        (timezone(timedelta(hours=0, minutes=0)), 0, 0),
        (timezone(timedelta(hours=0, minutes=30)), 0, 30),
        (timezone(timedelta(hours=8, minutes=0)), 8, 0),
        (timezone(timedelta(hours=-5, minutes=30)), -5, 30),
        (timezone(timedelta(hours=5, minutes=30)), 5, 30),
        (timezone(timedelta(hours=-5, minutes=-30)), -6, 30),  # -6h + 30m = -5:30
        (timezone(timedelta(hours=-5, minutes=-45)), -6, 15),  # -6h + 15m = -5:45
    ],
)
async def test_meter_pro_co2_sync_datetime_button_with_timezone(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    tz: timezone,
    expected_utc_offset_hours: int,
    expected_utc_offset_minutes: int,
) -> None:
    """Test sync datetime button with non-UTC timezone."""
    inject_bluetooth_service_info(hass, WOMETERTHPC_SERVICE_INFO)

    entry = mock_entry_factory("meter_pro_co2")
    entry.add_to_hass(hass)

    mock_set_datetime = AsyncMock(return_value=True)

    fixed_time = datetime(2025, 1, 9, 18, 0, 45, tzinfo=tz)

    with (
        patch(
            "switchbot.SwitchbotMeterProCO2.set_datetime",
            mock_set_datetime,
        ),
        patch(
            "homeassistant.components.switchbot.button.dt_util.now",
            return_value=fixed_time,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.test_name_sync_date_and_time"},
            blocking=True,
        )

        mock_set_datetime.assert_awaited_once_with(
            timestamp=int(fixed_time.timestamp()),
            utc_offset_hours=expected_utc_offset_hours,
            utc_offset_minutes=expected_utc_offset_minutes,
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
async def test_air_purifier_buttons(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service_info: BluetoothServiceInfoBleak,
    sensor_type: str,
) -> None:
    """Test pressing the air purifier buttons."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type)
    entry.add_to_hass(hass)

    entity_id = "button.test_name_light_sensor"
    mock_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.button.switchbot.SwitchbotAirPurifier",
        update=AsyncMock(return_value=None),
        get_basic_info=AsyncMock(return_value=None),
        open_light_sensitive_switch=mock_instance,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mock_instance.assert_awaited_once()


@pytest.mark.parametrize(
    ("service_info", "sensor_type"),
    [
        pytest.param(AIR_PURIFIER_US_SERVICE_INFO, "air_purifier_us", id="us"),
        pytest.param(AIR_PURIFIER_JP_SERVICE_INFO, "air_purifier_jp", id="jp"),
        pytest.param(
            AIR_PURIFIER_TABLE_US_SERVICE_INFO, "air_purifier_table_us", id="table_us"
        ),
        pytest.param(
            AIR_PURIFIER_TABLE_JP_SERVICE_INFO, "air_purifier_table_jp", id="table_jp"
        ),
    ],
)
async def test_air_purifier_reset_filter_usage(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service_info: BluetoothServiceInfoBleak,
    sensor_type: str,
) -> None:
    """Test the configuration button calls the public API for each purifier."""
    inject_bluetooth_service_info(hass, service_info)
    entry = mock_entry_encrypted_factory(sensor_type)
    entry.add_to_hass(hass)
    reset_filter_usage = AsyncMock(return_value=True)
    with patch.multiple(
        "switchbot.SwitchbotAirPurifier",
        get_basic_info=AsyncMock(return_value=None),
        reset_filter_usage=reset_filter_usage,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entity_id = "button.test_name_reset_filter_usage"
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes["friendly_name"] == "test-name Reset filter usage"
        registry_entry = entity_registry.async_get(entity_id)
        assert registry_entry is not None
        assert registry_entry.entity_category is EntityCategory.CONFIG
        assert registry_entry.unique_id == "aabbccddeeff_reset_filter_usage"
        reset_filter_usage.assert_not_awaited()

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        reset_filter_usage.assert_awaited_once_with()
        assert hass.states.get(entity_id).attributes["last_run_success"] is True
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_air_purifier_reset_filter_usage_failure(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Propagate reset errors without retaining a previous successful result."""
    inject_bluetooth_service_info(hass, AIR_PURIFIER_US_SERVICE_INFO)
    entry = mock_entry_encrypted_factory("air_purifier_us")
    entry.add_to_hass(hass)
    reset_filter_usage = AsyncMock(
        side_effect=[True, SwitchbotOperationError("Filter usage read was rejected")]
    )
    with patch.multiple(
        "switchbot.SwitchbotAirPurifier",
        get_basic_info=AsyncMock(return_value=None),
        reset_filter_usage=reset_filter_usage,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entity_id = "button.test_name_reset_filter_usage"
        initial_usage = hass.states.get("sensor.test_name_filter_usage").state

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        assert hass.states.get(entity_id).attributes["last_run_success"] is True

        with pytest.raises(HomeAssistantError, match="Filter usage read was rejected"):
            await hass.services.async_call(
                BUTTON_DOMAIN,
                ButtonService.PRESS,
                {TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )
        assert reset_filter_usage.await_count == 2
        assert hass.states.get("sensor.test_name_filter_usage").state == initial_usage
        assert hass.states.get(entity_id).attributes["last_run_success"] is False
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_lock_ultra_half_lock_button(
    hass: HomeAssistant,
) -> None:
    """Test pressing the half lock button on Lock Ultra when nightlatch is enabled."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_SERVICE_INFO)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ADDRESS: "aa:bb:cc:dd:ee:ff",
            CONF_NAME: "test-name",
            CONF_SENSOR_TYPE: "lock_ultra",
            CONF_KEY_ID: "ff",
            CONF_ENCRYPTION_KEY: "ffffffffffffffffffffffffffffffff",
        },
        unique_id="aabbccddeeff",
        version=1,
        minor_version=2,
        options={CONF_RETRY_COUNT: DEFAULT_RETRY_COUNT, CONF_LOCK_NIGHTLATCH: True},
    )
    entry.add_to_hass(hass)

    mock_instance = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.button.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
        half_lock=mock_instance,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_ids = [
            entity.entity_id for entity in hass.states.async_all(BUTTON_DOMAIN)
        ]
        assert "button.test_name_half_lock" in entity_ids

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.test_name_half_lock"},
            blocking=True,
        )

        mock_instance.assert_awaited_once()


async def test_lock_ultra_half_lock_button_not_registered_without_nightlatch(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test that the half lock button is not registered when nightlatch is disabled."""
    inject_bluetooth_service_info(hass, LOCK_ULTRA_SERVICE_INFO)

    entry = mock_entry_encrypted_factory("lock_ultra")
    entry.add_to_hass(hass)

    with patch.multiple(
        "homeassistant.components.switchbot.button.switchbot.SwitchbotLock",
        update=AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_ids = [
            entity.entity_id for entity in hass.states.async_all(BUTTON_DOMAIN)
        ]
        assert "button.test_name_half_lock" not in entity_ids


async def test_bot_press_button(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the Bot is exposed as a button when the option is enabled."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory("bot")
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BOT_PRESS_BUTTON: True}
    )

    mock_press = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.button.switchbot.Switchbot",
        update=AsyncMock(return_value=None),
        press=mock_press,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert hass.states.async_entity_ids(SWITCH_DOMAIN) == []

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: BOT_BUTTON_ENTITY_ID},
            blocking=True,
        )

    mock_press.assert_awaited_once()
    state = hass.states.get(BOT_BUTTON_ENTITY_ID)
    assert state.attributes["last_run_success"] is True


async def test_bot_press_button_failure(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test a failed press does not retain a previous successful result."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory("bot")
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BOT_PRESS_BUTTON: True}
    )

    mock_press = AsyncMock(side_effect=[True, SwitchbotOperationError("Press failed")])

    with patch.multiple(
        "homeassistant.components.switchbot.button.switchbot.Switchbot",
        update=AsyncMock(return_value=None),
        press=mock_press,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: BOT_BUTTON_ENTITY_ID},
            blocking=True,
        )
        state = hass.states.get(BOT_BUTTON_ENTITY_ID)
        assert state.attributes["last_run_success"] is True

        with pytest.raises(HomeAssistantError, match="Press failed"):
            await hass.services.async_call(
                BUTTON_DOMAIN,
                ButtonService.PRESS,
                {TargetKey.ENTITY_ID: BOT_BUTTON_ENTITY_ID},
                blocking=True,
            )

    assert mock_press.await_count == 2
    state = hass.states.get(BOT_BUTTON_ENTITY_ID)
    assert state.attributes["last_run_success"] is False


async def test_bot_press_button_option_toggle(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test toggling the option swaps the Bot entities and removes stale ones."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory("bot")
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.switchbot.button.switchbot.Switchbot.update",
        AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        assert entity_registry.async_get(BOT_SWITCH_ENTITY_ID) is not None
        assert entity_registry.async_get(BOT_REVERSE_DIRECTIONS_ENTITY_ID) is not None
        assert entity_registry.async_get(BOT_BUTTON_ENTITY_ID) is None

        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={CONF_BOT_PRESS_BUTTON: True}
        )
        await hass.async_block_till_done(wait_background_tasks=True)

        assert entity_registry.async_get(BOT_SWITCH_ENTITY_ID) is None
        assert entity_registry.async_get(BOT_REVERSE_DIRECTIONS_ENTITY_ID) is None
        assert entity_registry.async_get(BOT_BUTTON_ENTITY_ID) is not None

        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={CONF_BOT_PRESS_BUTTON: False}
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get(BOT_SWITCH_ENTITY_ID) is not None
    assert entity_registry.async_get(BOT_REVERSE_DIRECTIONS_ENTITY_ID) is not None
    assert entity_registry.async_get(BOT_BUTTON_ENTITY_ID) is None
