"""Test the switchbot switches."""

from collections.abc import Callable
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from bleak.exc import BleakError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
import switchbot
from switchbot import SwitchbotOperationError

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    STATE_ON,
    SwitchService,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import (
    AIR_PURIFIER_JP_SERVICE_INFO,
    AIR_PURIFIER_TABLE_JP_SERVICE_INFO,
    AIR_PURIFIER_TABLE_US_SERVICE_INFO,
    AIR_PURIFIER_US_SERVICE_INFO,
    CIRCULATOR_FAN_PRO_SERVICE_INFO,
    OUTDOOR_PLUG_EU_SERVICE_INFO,
    PLUG_MINI_EU_SERVICE_INFO,
    PLUG_MINI_IT_SERVICE_INFO,
    RELAY_SWITCH_1_SERVICE_INFO,
    RELAY_SWITCH_2PM_SERVICE_INFO,
    STANDING_FAN_SERVICE_INFO,
    WOHAND_SERVICE_INFO,
    WORELAY_SWITCH_1PM_SERVICE_INFO,
)

REVERSE_DIRECTIONS_ENTITY_ID = "switch.test_name_reverse_on_off_directions"


async def test_switchbot_switch_with_restore_state(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test that Switchbot Switch restores state correctly after reboot."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entity_id = "switch.test_name"

    mock_restore_cache(
        hass,
        [
            State(
                entity_id,
                STATE_ON,
                {"last_run_success": True},
            )
        ],
    )

    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.switchbot.switch.switchbot.Switchbot.switch_mode",
        return_value=False,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(entity_id)
        assert state.state == STATE_ON
        assert state.attributes["last_run_success"] is True


@pytest.mark.parametrize(
    ("exception", "error_message"),
    [
        (
            SwitchbotOperationError("Operation failed"),
            "An error occurred while performing the action: Operation failed",
        ),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method"),
    [
        (SwitchService.TURN_ON, "turn_on"),
        (SwitchService.TURN_OFF, "turn_off"),
    ],
)
async def test_exception_handling_switch(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    mock_method: str,
    exception: Exception,
    error_message: str,
) -> None:
    """Test exception handling for switch service with exception."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)
    entity_id = "switch.test_name"

    patch_target = (
        f"homeassistant.components.switchbot.switch.switchbot.Switchbot.{mock_method}"
    )

    with patch(patch_target, new=AsyncMock(side_effect=exception)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


async def test_bot_reverse_on_off_directions_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the reverse on/off directions setting is disabled by default."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)
    update = AsyncMock()

    with patch.object(switchbot.Switchbot, "update", update):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID) is None
    registry_entry = entity_registry.async_get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert registry_entry is not None
    assert registry_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    update.assert_not_awaited()


@pytest.mark.parametrize(
    ("inverse_direction", "expected_state"),
    [(False, STATE_OFF), (True, STATE_ON)],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bot_reverse_on_off_directions_initial_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    inverse_direction: bool,
    expected_state: str,
) -> None:
    """Test the initial reverse on/off directions setting."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)
    update = AsyncMock()

    with (
        patch.object(switchbot.Switchbot, "update", update),
        patch.object(
            switchbot.Switchbot,
            "inverse_direction",
            return_value=inverse_direction,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    update.assert_awaited_once_with()
    state = hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state

    registry_entry = entity_registry.async_get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert registry_entry is not None
    assert registry_entry.entity_category is EntityCategory.CONFIG


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bot_reverse_on_off_directions_waits_for_start(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the first connection is deferred until Home Assistant has started."""
    hass.set_state(CoreState.not_running)
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)
    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)

    with patch.object(switchbot.Switchbot, "update", new_callable=AsyncMock) as update:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        update.assert_not_awaited()
        assert hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID).state == STATE_UNKNOWN

        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done(wait_background_tasks=True)

        update.assert_awaited_with()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bot_reverse_on_off_directions_periodic_update(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the setting is periodically read because advertisements omit it."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)
    update = AsyncMock()

    with (
        patch.object(switchbot.Switchbot, "update", update),
        patch.object(switchbot.Switchbot, "inverse_direction", return_value=False),
        patch(
            "homeassistant.components.switchbot.switch.SCAN_INTERVAL",
            timedelta(minutes=1),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        update.reset_mock()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
        await hass.async_block_till_done(wait_background_tasks=True)

    update.assert_awaited_once_with()


@pytest.mark.parametrize(
    "read_error",
    [SwitchbotOperationError("Read failed"), BleakError("Connection failed")],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bot_reverse_on_off_directions_unknown_after_read_failure(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    read_error: Exception,
) -> None:
    """Test the setting remains available with unknown state after a read failure."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)

    with (
        patch.object(
            switchbot.Switchbot,
            "update",
            AsyncMock(side_effect=read_error),
        ),
        patch.object(
            switchbot.Switchbot,
            "inverse_direction",
            return_value=None,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("service", "initial_setting", "new_setting", "expected_state"),
    [
        (SwitchService.TURN_ON, False, True, STATE_ON),
        (SwitchService.TURN_OFF, True, False, STATE_OFF),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_bot_reverse_on_off_directions(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    initial_setting: bool,
    new_setting: bool,
    expected_state: str,
) -> None:
    """Test changing the reverse on/off directions setting."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)
    setting = {"value": initial_setting}

    async def set_inverse_direction(*, inverse: bool) -> bool:
        setting["value"] = inverse
        return True

    set_inverse_direction_mock = AsyncMock(side_effect=set_inverse_direction)

    with (
        patch.object(switchbot.Switchbot, "update", AsyncMock()),
        patch.object(
            switchbot.Switchbot,
            "inverse_direction",
            side_effect=lambda: setting["value"],
        ),
        patch.object(
            switchbot.Switchbot,
            "set_inverse_direction",
            set_inverse_direction_mock,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: REVERSE_DIRECTIONS_ENTITY_ID},
            blocking=True,
        )

    set_inverse_direction_mock.assert_awaited_once_with(inverse=new_setting)
    state = hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("service", "initial_setting", "expected_state"),
    [
        (SwitchService.TURN_ON, False, STATE_OFF),
        (SwitchService.TURN_OFF, True, STATE_ON),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bot_reverse_on_off_directions_write_failure(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    service: str,
    initial_setting: bool,
    expected_state: str,
) -> None:
    """Test an error changing the reverse on/off directions setting."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)

    with (
        patch.object(switchbot.Switchbot, "update", AsyncMock()),
        patch.object(
            switchbot.Switchbot,
            "inverse_direction",
            return_value=initial_setting,
        ),
        patch.object(
            switchbot.Switchbot,
            "set_inverse_direction",
            AsyncMock(side_effect=SwitchbotOperationError("Write failed")),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(
            HomeAssistantError,
            match="An error occurred while performing the action: Write failed",
        ):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: REVERSE_DIRECTIONS_ENTITY_ID},
                blocking=True,
            )

    state = hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_bot_reverse_on_off_directions_unavailable_in_momentary_mode(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the setting is unavailable when the Bot is in momentary mode."""
    inject_bluetooth_service_info(hass, WOHAND_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="bot")
    entry.add_to_hass(hass)

    with (
        patch.object(switchbot.Switchbot, "update", AsyncMock()),
        patch.object(switchbot.Switchbot, "switch_mode", return_value=False),
        patch.object(
            switchbot.Switchbot,
            "inverse_direction",
            return_value=False,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reverse_on_off_directions_not_created_for_other_devices(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
) -> None:
    """Test the setting is only created for Bots."""
    inject_bluetooth_service_info(hass, PLUG_MINI_EU_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="plug_mini_eu")
    entry.add_to_hass(hass)

    with patch.object(switchbot.SwitchbotRelaySwitch, "update", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(REVERSE_DIRECTIONS_ENTITY_ID) is None
    assert entity_registry.async_get(REVERSE_DIRECTIONS_ENTITY_ID) is None


@pytest.mark.parametrize(
    ("sensor_type", "service_info"),
    [
        ("plug_mini_eu", PLUG_MINI_EU_SERVICE_INFO),
        ("plug_mini_it", PLUG_MINI_IT_SERVICE_INFO),
        ("outdoor_plug_eu", OUTDOOR_PLUG_EU_SERVICE_INFO),
        ("relay_switch_1", RELAY_SWITCH_1_SERVICE_INFO),
        ("relay_switch_1pm", WORELAY_SWITCH_1PM_SERVICE_INFO),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method"),
    [
        (SwitchService.TURN_ON, "turn_on"),
        (SwitchService.TURN_OFF, "turn_off"),
    ],
)
async def test_relay_switch_control(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service_info: BluetoothServiceInfoBleak,
    service: str,
    mock_method: str,
) -> None:
    """Test Relay Switch control."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)

    mocked_instance = AsyncMock(return_value=True)
    with patch.multiple(
        "homeassistant.components.switchbot.switch.switchbot.SwitchbotRelaySwitch",
        update=AsyncMock(return_value=None),
        **{mock_method: mocked_instance},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_id = "switch.test_name"

        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_instance.assert_awaited_once()


@pytest.mark.parametrize(
    ("service", "mock_method"),
    [(SwitchService.TURN_ON, "turn_on"), (SwitchService.TURN_OFF, "turn_off")],
)
async def test_relay_switch_2pm_control(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    mock_method: str,
) -> None:
    """Test Relay Switch 2PM control."""
    inject_bluetooth_service_info(hass, RELAY_SWITCH_2PM_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="relay_switch_2pm")
    entry.add_to_hass(hass)

    mocked_instance = AsyncMock(return_value=True)
    with patch.multiple(
        "homeassistant.components.switchbot.switch.switchbot.SwitchbotRelaySwitch2PM",
        update=AsyncMock(return_value=None),
        **{mock_method: mocked_instance},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        entity_id_1 = "switch.test_name_channel_1"

        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id_1},
            blocking=True,
        )

        mocked_instance.assert_called_with(1)

        entity_id_2 = "switch.test_name_channel_2"

        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id_2},
            blocking=True,
        )

        mocked_instance.assert_called_with(2)


@pytest.mark.parametrize(
    ("sensor_type", "service_info", "entity_id", "mock_class"),
    [
        (
            "relay_switch_1",
            RELAY_SWITCH_1_SERVICE_INFO,
            "switch.test_name",
            "SwitchbotRelaySwitch",
        ),
        (
            "relay_switch_1pm",
            WORELAY_SWITCH_1PM_SERVICE_INFO,
            "switch.test_name",
            "SwitchbotRelaySwitch",
        ),
        (
            "plug_mini_eu",
            PLUG_MINI_EU_SERVICE_INFO,
            "switch.test_name",
            "SwitchbotRelaySwitch",
        ),
        (
            "plug_mini_it",
            PLUG_MINI_IT_SERVICE_INFO,
            "switch.test_name",
            "SwitchbotRelaySwitch",
        ),
        (
            "outdoor_plug_eu",
            OUTDOOR_PLUG_EU_SERVICE_INFO,
            "switch.test_name",
            "SwitchbotOutdoorPlug",
        ),
        (
            "relay_switch_2pm",
            RELAY_SWITCH_2PM_SERVICE_INFO,
            "switch.test_name_channel_1",
            "SwitchbotRelaySwitch2PM",
        ),
        (
            "relay_switch_2pm",
            RELAY_SWITCH_2PM_SERVICE_INFO,
            "switch.test_name_channel_2",
            "SwitchbotRelaySwitch2PM",
        ),
    ],
)
@pytest.mark.parametrize(
    ("service", "mock_method"),
    [
        (SwitchService.TURN_ON, "turn_on"),
        (SwitchService.TURN_OFF, "turn_off"),
    ],
)
@pytest.mark.parametrize(
    ("exception", "error_message"),
    [
        (
            SwitchbotOperationError("Operation failed"),
            "An error occurred while performing the action: Operation failed",
        ),
    ],
)
async def test_relay_switch_control_with_exception(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    sensor_type: str,
    service_info: BluetoothServiceInfoBleak,
    entity_id: str,
    mock_class: str,
    service: str,
    mock_method: str,
    exception: Exception,
    error_message: str,
) -> None:
    """Test Relay Switch control with exception."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)

    with patch.multiple(
        f"homeassistant.components.switchbot.switch.switchbot.{mock_class}",
        update=AsyncMock(return_value=None),
        **{mock_method: AsyncMock(side_effect=exception)},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        with pytest.raises(HomeAssistantError, match=error_message):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                service,
                {TargetKey.ENTITY_ID: entity_id},
                blocking=True,
            )


@pytest.mark.parametrize(
    (
        "service_info",
        "sensor_type",
        "entity_id",
        "turn_on_method",
        "turn_off_method",
    ),
    [
        (
            AIR_PURIFIER_JP_SERVICE_INFO,
            "air_purifier_jp",
            "switch.test_name_child_lock",
            "open_child_lock",
            "close_child_lock",
        ),
        (
            AIR_PURIFIER_TABLE_JP_SERVICE_INFO,
            "air_purifier_table_jp",
            "switch.test_name_child_lock",
            "open_child_lock",
            "close_child_lock",
        ),
        (
            AIR_PURIFIER_US_SERVICE_INFO,
            "air_purifier_us",
            "switch.test_name_child_lock",
            "open_child_lock",
            "close_child_lock",
        ),
        (
            AIR_PURIFIER_TABLE_US_SERVICE_INFO,
            "air_purifier_table_us",
            "switch.test_name_child_lock",
            "open_child_lock",
            "close_child_lock",
        ),
        (
            AIR_PURIFIER_TABLE_JP_SERVICE_INFO,
            "air_purifier_table_jp",
            "switch.test_name_wireless_charging",
            "open_wireless_charging",
            "close_wireless_charging",
        ),
        (
            AIR_PURIFIER_TABLE_US_SERVICE_INFO,
            "air_purifier_table_us",
            "switch.test_name_wireless_charging",
            "open_wireless_charging",
            "close_wireless_charging",
        ),
    ],
)
async def test_air_purifier_switch_control(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service_info: BluetoothServiceInfoBleak,
    sensor_type: str,
    entity_id: str,
    turn_on_method: str,
    turn_off_method: str,
) -> None:
    """Test air purifier switch control."""
    inject_bluetooth_service_info(hass, service_info)

    entry = mock_entry_encrypted_factory(sensor_type=sensor_type)
    entry.add_to_hass(hass)

    mocked_turn_on = AsyncMock(return_value=True)
    mocked_turn_off = AsyncMock(return_value=True)

    with patch.multiple(
        "homeassistant.components.switchbot.switch.switchbot.SwitchbotAirPurifier",
        update=AsyncMock(return_value=None),
        **{turn_on_method: mocked_turn_on, turn_off_method: mocked_turn_off},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_turn_on.assert_awaited_once()

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

        mocked_turn_off.assert_awaited_once()


@pytest.mark.parametrize(
    ("entity_id", "set_method", "get_state_method"),
    [
        (
            "switch.test_name_horizontal_oscillation",
            "set_horizontal_oscillation",
            "get_horizontal_oscillating_state",
        ),
        (
            "switch.test_name_vertical_oscillation",
            "set_vertical_oscillation",
            "get_vertical_oscillating_state",
        ),
    ],
)
async def test_standing_fan_oscillation_switches(
    hass: HomeAssistant,
    mock_entry_factory: Callable[[str], MockConfigEntry],
    entity_id: str,
    set_method: str,
    get_state_method: str,
) -> None:
    """Test horizontal/vertical oscillation switches for the standing fan."""
    inject_bluetooth_service_info(hass, STANDING_FAN_SERVICE_INFO)

    entry = mock_entry_factory(sensor_type="standing_fan")
    entry.add_to_hass(hass)

    mocked_set = AsyncMock(return_value=True)
    with patch.multiple(
        "homeassistant.components.switchbot.switch.switchbot.SwitchbotStandingFan",
        get_basic_info=AsyncMock(return_value=None),
        **{
            set_method: mocked_set,
            get_state_method: lambda self: False,
        },
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        mocked_set.assert_awaited_once_with(True)

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        assert mocked_set.await_count == 2
        mocked_set.assert_awaited_with(False)


@pytest.mark.parametrize(
    ("service", "mock_method", "expected_arg"),
    [
        (SwitchService.TURN_ON, "set_vertical_oscillation", True),
        (SwitchService.TURN_OFF, "set_vertical_oscillation", False),
    ],
)
async def test_circulator_fan_pro_vertical_oscillation_switch(
    hass: HomeAssistant,
    mock_entry_encrypted_factory: Callable[[str], MockConfigEntry],
    service: str,
    mock_method: str,
    expected_arg: bool,
) -> None:
    """Test the Circulator Fan Pro vertical oscillation switch."""
    inject_bluetooth_service_info(hass, CIRCULATOR_FAN_PRO_SERVICE_INFO)

    entry = mock_entry_encrypted_factory(sensor_type="circulator_fan_pro")
    entry.add_to_hass(hass)

    mocked_instance = AsyncMock(return_value=True)
    with patch.multiple(
        "homeassistant.components.switchbot.switch.switchbot.SwitchbotCirculatorFanPro",
        get_basic_info=AsyncMock(return_value=None),
        update=AsyncMock(return_value=None),
        **{mock_method: mocked_instance},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "switch.test_name_vertical_oscillation"},
            blocking=True,
        )

        mocked_instance.assert_awaited_once_with(expected_arg)
