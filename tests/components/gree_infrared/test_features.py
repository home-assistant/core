"""Tests for Gree IR features: swing, vane, sleep, health, ifeel, fresh air, econo, timer."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from infrared_protocols.commands.gree_ac import (
    GreeAcCommand,
    GreeAcFreshAir,
    GreeAcMode,
    GreeYap1fCommand,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.gree_infrared import PLATFORMS
from homeassistant.components.gree_infrared.const import (
    CONF_HVAC_MODES,
    DOMAIN,
    MODEL_GENERIC,
    MODEL_YAP1F,
)
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_MODEL,
    STATE_UNAVAILABLE,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.util import dt as dt_util

from .conftest import ENTRY_ID

_CLIMATE = "climate.gree_ac"
_STORED_CLIMATE_DATA = {
    "native_current_temperature": None,
    "native_target_temperature": 24.0,
    "native_target_temperature_high": None,
    "native_target_temperature_low": None,
    "native_temperature_unit": UnitOfTemperature.CELSIUS.value,
}


@pytest.fixture
def extra_entry_data(
    hvac_modes: list[HVACMode], request: pytest.FixtureRequest
) -> dict[str, Any]:
    """Default to YAP1F; generic cases pass explicit params."""
    return getattr(
        request, "param", {CONF_HVAC_MODES: hvac_modes, CONF_MODEL: MODEL_YAP1F}
    )


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{ENTRY_ID}_{key}"
    )
    assert entity_id is not None
    return entity_id


def _last_command(emitter: MockInfraredEmitterEntity) -> GreeAcCommand:
    command = emitter.send_command_calls[-1]
    assert isinstance(command, GreeAcCommand)
    return command


def _state_value(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def _turn_on_mode(hass: HomeAssistant, mode: HVACMode = HVACMode.COOL) -> None:
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "hvac_mode": mode},
        blocking=True,
    )


@pytest.mark.usefixtures("init_integration")
async def test_vertical_and_horizontal_swing(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Swing services land in the emitted command."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "climate",
        "set_swing_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "swing_mode": "on"},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_swing_horizontal_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "swing_horizontal_mode": "on"},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (True, True)
    state = hass.states.get(_CLIMATE)
    assert state is not None
    assert state.attributes["swing_mode"] == "on"
    assert state.attributes["swing_horizontal_mode"] == "on"


@pytest.mark.usefixtures("init_integration")
async def test_vane_position_select_yap1f(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Fixed and sweeping vane positions update swing_v and swing_v_position."""
    await _turn_on_mode(hass, HVACMode.COOL)
    entity_id = _entity_id(hass, "select", "swing_v_position")
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: entity_id, "option": "3"},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.swing_v_position == 3
    assert command.swing_v is False
    assert _state_value(hass, entity_id) == "3"

    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: entity_id, "option": "7"},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.swing_v_position == 7
    assert command.swing_v is True


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("option", "expected_code", "expected_swing_h"),
    [
        ("max_right", 6, False),
        ("wide_fixed", 12, False),
        ("wide_auto", 13, True),
    ],
)
async def test_yap1f_horizontal_position_select(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    option: str,
    expected_code: int,
    expected_swing_h: bool,
) -> None:
    """YAP1F horizontal vane select handles fixed, wide fixed, and wide auto codes."""
    await _turn_on_mode(hass, HVACMode.COOL)
    entity_id = _entity_id(hass, "select", "swing_h_position")
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: entity_id, "option": option},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.swing_h_position == expected_code
    assert command.swing_h is expected_swing_h
    assert _state_value(hass, entity_id) == option


@pytest.mark.usefixtures("init_integration")
async def test_yap1f_display_and_fahrenheit_controls(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """YAP1F display_temp and fahrenheit select controls set exact protocol fields."""
    await _turn_on_mode(hass, HVACMode.COOL)
    for key, option, field, expected in (
        ("display_temp", "outdoor", "display_temp", 3),
        ("fahrenheit", "fahrenheit", "is_fahrenheit", True),
    ):
        entity_id = _entity_id(hass, "select", key)
        await hass.services.async_call(
            "select",
            "select_option",
            {ATTR_ENTITY_ID: entity_id, "option": option},
            blocking=True,
        )
        assert getattr(_last_command(mock_infrared_emitter_entity), field) == expected

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 24},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.is_fahrenheit is True
    assert command.temperature == 75


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_fahrenheit_lossy_round_trip_preserves_received_temp(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Unrelated sends preserve an exact received °F value until temp/scale changes."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.COOL,
                temperature=73,
                is_fahrenheit=True,
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.is_fahrenheit is True
    assert command.temperature == 73

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 24},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.is_fahrenheit is True
    assert command.temperature == 75


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("hvac_modes", "active_mode"),
    [
        ([HVACMode.COOL, HVACMode.DRY], HVACMode.COOL),
        ([HVACMode.HEAT, HVACMode.DRY], HVACMode.HEAT),
    ],
)
async def test_econo_switch_cool_and_heat_and_cancel_on_mode_change(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    active_mode: HVACMode,
) -> None:
    """Econo works in cool and heat and clears when leaving them."""
    await _turn_on_mode(hass, active_mode)
    entity_id = _entity_id(hass, "switch", "econo")
    await hass.services.async_call(
        "switch", "turn_on", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.econo is True

    await _turn_on_mode(hass, HVACMode.DRY)
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.econo is False
    assert _state_value(hass, entity_id) == "unavailable"


@pytest.mark.usefixtures("init_integration")
async def test_econo_blocked_outside_cool_and_heat(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Econo is unavailable in dry mode and raises ServiceValidationError if forced."""
    await _turn_on_mode(hass, HVACMode.DRY)
    entity_id = _entity_id(hass, "switch", "econo")
    assert _state_value(hass, entity_id) == "unavailable"
    entity = hass.data["entity_components"]["switch"].get_entity(entity_id)
    assert entity is not None
    with pytest.raises(ServiceValidationError):
        await entity.async_turn_on()
    assert _last_command(mock_infrared_emitter_entity).econo is False


@pytest.mark.usefixtures("init_integration")
async def test_sleep_switch_and_cancel_on_mode_change(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Sleep sends while cool and is cancelled by a mode change."""
    await _turn_on_mode(hass, HVACMode.COOL)
    entity_id = _entity_id(hass, "switch", "sleep")
    await hass.services.async_call(
        "switch", "turn_on", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert _last_command(mock_infrared_emitter_entity).sleep is True
    await _turn_on_mode(hass, HVACMode.DRY)
    assert _last_command(mock_infrared_emitter_entity).sleep is False
    assert _state_value(hass, entity_id) == "off"


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("hvac_modes", [[HVACMode.COOL, HVACMode.AUTO]])
async def test_sleep_blocked_in_auto(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Sleep is unavailable in auto mode and raises ServiceValidationError if forced."""
    await _turn_on_mode(hass, HVACMode.AUTO)
    entity_id = _entity_id(hass, "switch", "sleep")
    assert _state_value(hass, entity_id) == "unavailable"
    entity = hass.data["entity_components"]["switch"].get_entity(entity_id)
    assert entity is not None
    with pytest.raises(ServiceValidationError):
        await entity.async_turn_on()
    assert _last_command(mock_infrared_emitter_entity).sleep is False


@pytest.mark.usefixtures("init_integration")
async def test_health_and_ifeel_switches(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Health ionizer (anion) and I-Feel land in emitted YAP1F commands."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "health")},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).anion is True

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "ifeel")},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.ifeel is True


@pytest.mark.usefixtures("init_integration")
async def test_fresh_air_select(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Fresh-air levels land in the emitted command."""
    await _turn_on_mode(hass, HVACMode.COOL)
    entity_id = _entity_id(hass, "select", "fresh_air")
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: entity_id, "option": "level_2"},
        blocking=True,
    )
    assert (
        _last_command(mock_infrared_emitter_entity).fresh_air is GreeAcFreshAir.LEVEL_2
    )


@pytest.mark.usefixtures("init_integration")
async def test_timer_number(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Timer values land in the emitted command; 0 means off."""
    await _turn_on_mode(hass, HVACMode.COOL)
    entity_id = _entity_id(hass, "number", "timer_hours")
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: entity_id, "value": 2.5}, blocking=True
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 2.5
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: entity_id, "value": 0}, blocking=True
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours is None


@pytest.mark.usefixtures("init_integration")
async def test_timer_countdown_sends_remaining_and_expires(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Unrelated sends preserve remaining deadline; expiry updates power and ifeel_live."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "ifeel")},
        blocking=True,
    )
    assert mock_config_entry.runtime_data.ifeel_live is True

    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: _entity_id(hass, "number", "timer_hours"), "value": 2},
        blocking=True,
    )
    freezer.move_to(freezer() + timedelta(hours=1))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 25},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1

    freezer.move_to(freezer() + timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state_value(hass, _CLIMATE) == HVACMode.OFF
    assert mock_config_entry.runtime_data.ac_state.timer_hours is None
    assert mock_config_entry.runtime_data.ifeel_live is False


@pytest.mark.usefixtures("init_integration")
async def test_timer_deadline_reconciles_with_quantized_resend(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Subsequent sends align HA's deadline with the quantized timer sent in IR."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: _entity_id(hass, "number", "timer_hours"), "value": 1},
        blocking=True,
    )
    freezer.move_to(freezer() + timedelta(minutes=10))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 25},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1.0

    # 50 minutes after the temperature frame, the resent 1.0h timer is still active.
    freezer.move_to(freezer() + timedelta(minutes=50))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state_value(hass, _CLIMATE) == HVACMode.COOL

    # 60 minutes after the temperature frame, it expires.
    freezer.move_to(freezer() + timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state_value(hass, _CLIMATE) == HVACMode.OFF
    assert mock_config_entry.runtime_data.ac_state.timer_hours is None


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_concurrent_received_timer_not_overwritten_during_send(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """A remote frame arriving mid-send preserves its timer state."""
    await _turn_on_mode(hass, HVACMode.COOL)
    real_send = mock_infrared_emitter_entity.async_send_command

    async def _send_with_concurrent_receive(command: Any) -> None:
        mock_infrared_receiver_entity._handle_received_signal(
            InfraredReceivedSignal(
                timings=GreeYap1fCommand(
                    power=True,
                    mode=GreeAcMode.COOL,
                    temperature=22,
                    timer_hours=3.0,
                ).get_raw_timings()
            )
        )
        await real_send(command)

    with patch.object(
        mock_infrared_emitter_entity,
        "async_send_command",
        side_effect=_send_with_concurrent_receive,
    ):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
            blocking=True,
        )

    assert mock_config_entry.runtime_data.ac_state.timer_hours == 3.0
    assert mock_config_entry.runtime_data.ac_state.turbo is True


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_timer_deadline_restored_as_remaining_duration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """A persisted absolute timer deadline survives integration restart."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(_CLIMATE, HVACMode.OFF, {"temperature": 24, "fan_mode": "auto"}),
                {
                    **_STORED_CLIMATE_DATA,
                    "last_active_hvac_mode": HVACMode.COOL.value,
                    "timer_hours": 2.0,
                    "timer_deadline": (
                        dt_util.utcnow() + timedelta(hours=1)
                    ).isoformat(),
                    "timer_expiry_power": True,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await _turn_on_mode(hass, HVACMode.COOL)
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_timer_number_restores_deadline_when_climate_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """When climate is disabled, number restore still sets timer_deadline and keeps timer."""
    entity_registry.async_get_or_create(
        Platform.CLIMATE,
        DOMAIN,
        ENTRY_ID,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.gree_ac_timer", "2.0"),
                {
                    "native_max_value": 24.0,
                    "native_min_value": 0.0,
                    "native_step": 0.5,
                    "native_unit_of_measurement": "h",
                    "native_value": 2.0,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data.timer_deadline is not None
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 2.0


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_overdue_timer_on_restart_not_resurrected_by_number(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An overdue timer reconciled by climate is not restored by the number entity."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(_CLIMATE, HVACMode.COOL, {"temperature": 24, "fan_mode": "auto"}),
                {
                    **_STORED_CLIMATE_DATA,
                    "last_active_hvac_mode": HVACMode.COOL.value,
                    "timer_hours": 2.0,
                    "timer_deadline": (
                        dt_util.utcnow() - timedelta(minutes=15)
                    ).isoformat(),
                    "timer_expiry_power": False,
                },
            ),
            (
                State("number.gree_ac_timer", "2.0"),
                {
                    "native_max_value": 24.0,
                    "native_min_value": 0.0,
                    "native_step": 0.5,
                    "native_unit_of_measurement": "h",
                    "native_value": 2.0,
                },
            ),
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _state_value(hass, _CLIMATE) == HVACMode.OFF
    assert mock_config_entry.runtime_data.ac_state.timer_hours is None
    assert mock_config_entry.runtime_data.timer_deadline is None
    assert _state_value(hass, _entity_id(hass, "number", "timer_hours")) == "0.0"


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_new_fields_restore_after_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """All restored climate fields are preserved and re-emitted on the next send."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    _CLIMATE,
                    HVACMode.COOL,
                    {
                        "temperature": 24,
                        "fan_mode": "auto",
                        "swing_mode": "off",
                        "swing_horizontal_mode": "on",
                    },
                ),
                {
                    **_STORED_CLIMATE_DATA,
                    "last_active_hvac_mode": HVACMode.COOL.value,
                    "turbo": False,
                    "light": True,
                    "anion": True,
                    "xfan": False,
                    "sleep": True,
                    "ifeel": True,
                    "swing_v": False,
                    "swing_h": True,
                    "swing_v_position": 3,
                    "fresh_air": int(GreeAcFreshAir.LEVEL_1),
                    "timer_hours": 1.5,
                    "swing_h_position": 13,
                    "econo": True,
                    "is_fahrenheit": True,
                    "received_fahrenheit_temperature": 75,
                    "display_temp": 3,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_infrared_emitter_entity.send_command_calls == []
    state = mock_config_entry.runtime_data.ac_state
    assert (state.swing_v, state.swing_h) == (False, True)
    assert state.swing_v_position == 3
    assert state.swing_h_position == 13
    assert state.sleep is True
    assert state.anion is True
    assert state.ifeel is True
    assert state.fresh_air is GreeAcFreshAir.LEVEL_1
    assert state.timer_hours == 1.5
    assert state.econo is True
    assert state.is_fahrenheit is True
    assert state.display_temp == 3
    assert (
        _state_value(hass, _entity_id(hass, "select", "swing_h_position"))
        == "wide_auto"
    )

    await _turn_on_mode(hass, HVACMode.COOL)
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (False, True)
    assert command.swing_v_position == 3
    assert command.swing_h_position == 13
    assert command.sleep is True
    assert command.anion is True
    assert command.ifeel is True
    assert command.fresh_air is GreeAcFreshAir.LEVEL_1
    assert command.timer_hours == 1.5
    assert command.econo is True
    assert command.is_fahrenheit is True
    assert command.temperature == 75
    assert command.display_temp == 3


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "extra_entry_data",
    [{CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY], CONF_MODEL: MODEL_GENERIC}],
    indirect=True,
)
async def test_generic_new_fields_send_without_yap1f_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Generic profile carries swing, sleep, fresh air, health and timer, omitting YAP1F entities."""
    assert (
        entity_registry.async_get_entity_id("switch", DOMAIN, f"{ENTRY_ID}_econo")
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            "select", DOMAIN, f"{ENTRY_ID}_swing_h_position"
        )
        is None
    )

    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "climate",
        "set_swing_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "swing_mode": "on"},
        blocking=True,
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {
            ATTR_ENTITY_ID: _entity_id(hass, "select", "fresh_air"),
            "option": "level_1",
        },
        blocking=True,
    )
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: _entity_id(hass, "number", "timer_hours"), "value": 1.0},
        blocking=True,
    )
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "sleep")},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert type(command) is GreeAcCommand
    assert command.swing_v is True
    assert command.sleep is True
    assert command.fresh_air is GreeAcFreshAir.LEVEL_1
    assert command.timer_hours == 1.0


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.parametrize(
    "extra_entry_data",
    [{CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY], CONF_MODEL: MODEL_GENERIC}],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_generic_rejects_two_frame_yap1f_signal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Generic profile ignores 2-frame YAP1F signals instead of decoding only frame 1."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.COOL,
                temperature=22,
                econo=True,
                ifeel=True,
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.ac_state.power is False
    assert _state_value(hass, _CLIMATE) == HVACMode.OFF


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_options_usable_when_climate_entity_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Disabling climate entity leaves switches/selects/number usable and receiving."""
    entity_registry.async_update_entity(
        _CLIMATE, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(_CLIMATE) is None

    turbo_id = _entity_id(hass, "switch", "turbo")
    assert _state_value(hass, turbo_id) == "off"
    await hass.services.async_call(
        "switch", "turn_on", {ATTR_ENTITY_ID: turbo_id}, blocking=True
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.turbo is True

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.COOL,
                temperature=23,
                turbo=False,
                swing_v_position=4,
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    assert _state_value(hass, turbo_id) == "off"
    assert _state_value(hass, _entity_id(hass, "select", "swing_v_position")) == "4"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_unconfigured_mode_signal_ignored_without_enabling_ifeel_live(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Receiving a frame in an unconfigured mode must not enable ifeel_live."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.HEAT,
                temperature=22,
                ifeel=True,
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.ac_state.power is False
    assert mock_config_entry.runtime_data.ifeel_live is False


async def test_platforms_include_new_entities(hass: HomeAssistant) -> None:
    """Sanity check that select/number platforms are wired."""
    assert set(PLATFORMS) >= {
        Platform.CLIMATE,
        Platform.SWITCH,
        Platform.SELECT,
        Platform.NUMBER,
    }


@pytest.mark.usefixtures("init_integration")
async def test_repeated_unrelated_sends_do_not_postpone_timer_deadline(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Unrelated commands quantize from the requested deadline without postponing it."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: _entity_id(hass, "number", "timer_hours"), "value": 1.0},
        blocking=True,
    )

    # At +10 min (50 min left -> 1.0 h), the AC's timer restarts to +70 min,
    # but the requested deadline stays at +60 min.
    freezer.move_to(freezer() + timedelta(minutes=10))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 25},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1.0

    # At +20 min (40 min left from the requested +60 min -> 0.5 h, not 1.0 h).
    freezer.move_to(freezer() + timedelta(minutes=10))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 26},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 0.5

    # The 0.5 h timer sent at +20 min expires at +50 min.
    freezer.move_to(freezer() + timedelta(minutes=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _state_value(hass, _CLIMATE) == HVACMode.OFF
    assert mock_config_entry.runtime_data.ac_state.timer_hours is None


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("bad_value", [0.1, 1.2])
async def test_timer_rejects_unsupported_increments(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    bad_value: float,
) -> None:
    """Timer values that are not multiples of 0.5 h raise ServiceValidationError."""
    entity_id = _entity_id(hass, "number", "timer_hours")
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "number",
            "set_value",
            {ATTR_ENTITY_ID: entity_id, "value": bad_value},
            blocking=True,
        )
    assert err.value.translation_key == "invalid_timer_step"
    assert mock_infrared_emitter_entity.send_command_calls == []


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_timer_number_persists_and_restores_deadline_when_climate_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    hass_storage: dict[str, Any],
) -> None:
    """When climate is disabled, number persists deadline/expiry_power and does not restart."""
    entity_registry.async_get_or_create(
        Platform.CLIMATE,
        DOMAIN,
        ENTRY_ID,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    now = dt_util.utcnow()
    saved_deadline = (now + timedelta(hours=1)).isoformat()
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.gree_ac_timer", "2.0"),
                {
                    "native_max_value": 24.0,
                    "native_min_value": 0.0,
                    "native_step": 0.5,
                    "native_unit_of_measurement": "h",
                    "native_value": 2.0,
                    "timer_deadline": saved_deadline,
                    "timer_device_deadline": saved_deadline,
                    "timer_expiry_power": False,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data.timer_deadline == dt_util.parse_datetime(
        saved_deadline
    )
    assert mock_config_entry.runtime_data.timer_expiry_power is False

    # Saving on shutdown persists the timer deadline and expiry power on the number.
    await async_mock_restore_state_shutdown_restart(hass)
    stored = {
        data["state"]["entity_id"]: data["extra_data"]
        for data in hass_storage[RESTORE_STATE_KEY]["data"]
    }
    assert stored["number.gree_ac_timer"]["timer_deadline"] == saved_deadline
    assert stored["number.gree_ac_timer"]["timer_expiry_power"] is False

    # 15 minutes later (45 min left), an unrelated send quantizes to 1.0 h, not 2.0 h.
    freezer.move_to(now + timedelta(minutes=15))
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1.0


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
@pytest.mark.parametrize("expiry_power", [False, True])
async def test_timer_number_reconciles_overdue_when_climate_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    expiry_power: bool,
) -> None:
    """Overdue timers restore exact expiry power direction when climate is disabled."""
    entity_registry.async_get_or_create(
        Platform.CLIMATE,
        DOMAIN,
        ENTRY_ID,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    overdue = (dt_util.utcnow() - timedelta(minutes=15)).isoformat()
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.gree_ac_timer", "2.0"),
                {
                    "native_max_value": 24.0,
                    "native_min_value": 0.0,
                    "native_step": 0.5,
                    "native_unit_of_measurement": "h",
                    "native_value": 2.0,
                    "timer_deadline": overdue,
                    "timer_device_deadline": overdue,
                    "timer_expiry_power": expiry_power,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data.ac_state.power is expiry_power
    assert mock_config_entry.runtime_data.ac_state.timer_hours is None
    assert mock_config_entry.runtime_data.timer_deadline is None
    assert _state_value(hass, _entity_id(hass, "number", "timer_hours")) == "0.0"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_enabling_horizontal_swing_after_stopped_latched_vertical_sweep(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Stopped frame retaining swing_v_position=1 must not break horizontal swing."""
    stopped_frame = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        swing_v=False,
        swing_h=False,
        swing_v_position=1,
        swing_h_position=0,
    ).get_raw_timings()

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=stopped_frame)
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_swing_horizontal_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "swing_horizontal_mode": "on"},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (False, True)
    assert command.swing_v_position == 0
    assert command.swing_h_position == 1

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=stopped_frame)
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "select",
        "select_option",
        {
            ATTR_ENTITY_ID: _entity_id(hass, "select", "swing_h_position"),
            "option": "wide_auto",
        },
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (False, True)
    assert command.swing_v_position == 0
    assert command.swing_h_position == 13


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_vane_select_restore_does_not_restart_swing_after_climate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Select restoration keeps latched stopped vane codes without turning swing on."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    _CLIMATE,
                    HVACMode.COOL,
                    {
                        "temperature": 24,
                        "fan_mode": "auto",
                        "swing_mode": "off",
                        "swing_horizontal_mode": "off",
                    },
                ),
                {
                    **_STORED_CLIMATE_DATA,
                    "last_active_hvac_mode": HVACMode.COOL.value,
                    "swing_v_position": 1,
                    "swing_h_position": 1,
                },
            ),
            (State("select.gree_ac_vertical_vane_position", "1"), {}),
            (State("select.gree_ac_horizontal_vane_position", "auto"), {}),
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (False, False)
    assert (command.swing_v_position, command.swing_h_position) == (1, 1)


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
@pytest.mark.parametrize("swing_active", [False, True])
async def test_vane_select_persists_live_swing_when_climate_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    hass_storage: dict[str, Any],
    swing_active: bool,
) -> None:
    """Vane position selects persist live swing flags separately when climate is disabled."""
    entity_registry.async_get_or_create(
        Platform.CLIMATE,
        DOMAIN,
        ENTRY_ID,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("select.gree_ac_vertical_vane_position", "1"),
                {"swing_active": swing_active},
            ),
            (
                State("select.gree_ac_horizontal_vane_position", "auto"),
                {"swing_active": swing_active},
            ),
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await async_mock_restore_state_shutdown_restart(hass)
    stored = {
        data["state"]["entity_id"]: data["extra_data"]
        for data in hass_storage[RESTORE_STATE_KEY]["data"]
    }
    assert stored["select.gree_ac_vertical_vane_position"] == {
        "swing_active": swing_active
    }
    assert stored["select.gree_ac_horizontal_vane_position"] == {
        "swing_active": swing_active
    }

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (swing_active, swing_active)
    assert (command.swing_v_position, command.swing_h_position) == (1, 1)


@pytest.mark.usefixtures("init_integration")
async def test_unrelated_send_after_requested_deadline_applies_expiry_power(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """An unrelated send after requested deadline passes applies expiry power instead of dropping timer."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: _entity_id(hass, "number", "timer_hours"), "value": 1.0},
        blocking=True,
    )
    freezer.move_to(freezer() + timedelta(minutes=10))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 25},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1.0

    # At +65 min total, the requested 1.0h deadline passed while device expiry (+70m) has not.
    freezer.move_to(freezer() + timedelta(minutes=55))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 26},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert command.power is False
    assert command.timer_hours is None
    assert _state_value(hass, _CLIMATE) == HVACMode.OFF
    assert mock_config_entry.runtime_data.timer_deadline is None
    assert mock_config_entry.runtime_data.timer_device_deadline is None


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_normalized_vane_positions_committed_to_shared_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Enabling one swing axis commits cleared inactive opposite vane position to state and select."""
    stopped_v = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        swing_v=False,
        swing_h=False,
        swing_v_position=1,
        swing_h_position=0,
    ).get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=stopped_v)
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_swing_horizontal_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "swing_horizontal_mode": "on"},
        blocking=True,
    )
    assert mock_config_entry.runtime_data.ac_state.swing_v_position == 0
    assert _state_value(hass, _entity_id(hass, "select", "swing_v_position")) == "0"

    stopped_h = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        swing_v=False,
        swing_h=False,
        swing_v_position=0,
        swing_h_position=1,
    ).get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=stopped_h)
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_swing_mode",
        {ATTR_ENTITY_ID: _CLIMATE, "swing_mode": "on"},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert command.swing_h_position == 0
    assert mock_config_entry.runtime_data.ac_state.swing_h_position == 0
    assert _state_value(hass, _entity_id(hass, "select", "swing_h_position")) == "off"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_emitter_echo_preserves_timer_deadline(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Receiver echoes of this integration's own frames preserve requested timer_deadline."""
    start = dt_util.utcnow()
    await hass.services.async_call(
        "climate",
        "turn_on",
        {ATTR_ENTITY_ID: _CLIMATE},
        blocking=True,
    )
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: _entity_id(hass, "number", "timer_hours"), "value": 1.0},
        blocking=True,
    )
    requested_deadline = start + timedelta(hours=1)
    assert mock_config_entry.runtime_data.timer_deadline == requested_deadline

    # Echo of our own timer frame must not shift timer_deadline forward.
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=_last_command(mock_infrared_emitter_entity).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.timer_deadline == requested_deadline

    # +10 min: send two rapid changes and deliver the first send's delayed echo during the second send.
    freezer.move_to(start + timedelta(minutes=10))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 23},
        blocking=True,
    )
    first_timings = _last_command(mock_infrared_emitter_entity).get_raw_timings()
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 1.0

    freezer.move_to(start + timedelta(minutes=10, seconds=1))
    orig_send = mock_infrared_emitter_entity.async_send_command

    async def _send_with_delayed_echo(cmd: Any) -> None:
        mock_infrared_receiver_entity._handle_received_signal(
            InfraredReceivedSignal(timings=first_timings)
        )
        await orig_send(cmd)

    with patch.object(
        mock_infrared_emitter_entity,
        "async_send_command",
        side_effect=_send_with_delayed_echo,
    ):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {ATTR_ENTITY_ID: _CLIMATE, "temperature": 22},
            blocking=True,
        )
    second_timings = _last_command(mock_infrared_emitter_entity).get_raw_timings()
    assert mock_config_entry.runtime_data.ac_state.temperature == 22
    assert mock_config_entry.runtime_data.timer_deadline == requested_deadline

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=second_timings)
    )
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.ac_state.temperature == 22
    assert mock_config_entry.runtime_data.timer_deadline == requested_deadline

    # +20 min: remaining is 40 min -> quantizes to 0.5 h rather than staying stuck at 1.0 h.
    freezer.move_to(start + timedelta(minutes=20))
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 24},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).timer_hours == 0.5
    assert mock_config_entry.runtime_data.timer_deadline == requested_deadline

    # A genuine physical-remote command still resets timer_deadline.
    freezer.move_to(start + timedelta(minutes=25))
    remote_cmd = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        timer_hours=1.0,
    ).get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=remote_cmd)
    )
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.timer_deadline == start + timedelta(
        hours=1, minutes=25
    )


@pytest.mark.usefixtures("mock_infrared_receiver_entity")
async def test_timer_restore_infers_power_when_climate_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """With climate disabled, restoring a pending timer-off restores power=True too."""
    entity_registry.async_get_or_create(
        Platform.CLIMATE,
        DOMAIN,
        ENTRY_ID,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    now = dt_util.utcnow()
    saved_deadline = (now + timedelta(hours=1)).isoformat()
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.gree_ac_timer", "1.0"),
                {
                    "native_max_value": 24.0,
                    "native_min_value": 0.0,
                    "native_step": 0.5,
                    "native_unit_of_measurement": "h",
                    "native_value": 1.0,
                    "timer_deadline": saved_deadline,
                    "timer_device_deadline": saved_deadline,
                    "timer_expiry_power": False,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data.ac_state.power is True
    assert mock_config_entry.runtime_data.timer_expiry_power is False

    freezer.move_to(now + timedelta(minutes=15))
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "turbo")},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert command.power is True
    assert command.turbo is True
    assert command.timer_hours == 1.0
    assert mock_config_entry.runtime_data.timer_expiry_power is False


async def test_mode_gated_switch_subscribes_to_receiver_while_power_off(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """A mode-gated switch still receives physical-remote power-on frames while unavailable."""
    for suffix in (
        None,
        "timer_hours",
        "fresh_air",
        "swing_v_position",
        "swing_h_position",
        "display_temp",
        "fahrenheit",
        "turbo",
        "light",
        "xfan",
        "health",
        "ifeel",
    ):
        domain = Platform.CLIMATE if suffix is None else Platform.SELECT
        if suffix == "timer_hours":
            domain = Platform.NUMBER
        elif suffix in ("turbo", "light", "xfan", "health", "ifeel"):
            domain = Platform.SWITCH
        unique_id = ENTRY_ID if suffix is None else f"{ENTRY_ID}_{suffix}"
        entity_registry.async_get_or_create(
            domain,
            DOMAIN,
            unique_id,
            disabled_by=er.RegistryEntryDisabler.USER,
        )

    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        data={
            "model": MODEL_YAP1F,
            "infrared_emitter_entity_id": mock_infrared_emitter_entity.entity_id,
            "infrared_receiver_entity_id": mock_infrared_receiver_entity.entity_id,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    sleep_entity = _entity_id(hass, "switch", "sleep")
    econo_entity = _entity_id(hass, "switch", "econo")
    assert _state_value(hass, sleep_entity) == STATE_UNAVAILABLE
    assert _state_value(hass, econo_entity) == STATE_UNAVAILABLE

    # Unavailability of the receiver unsubscribes, recovery re-subscribes while power is off.
    hass.states.async_set(mock_infrared_receiver_entity.entity_id, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    hass.states.async_set(mock_infrared_receiver_entity.entity_id, "unknown")
    await hass.async_block_till_done()

    power_on_cool = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        sleep=True,
        econo=True,
    ).get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=power_on_cool)
    )
    await hass.async_block_till_done()

    assert entry.runtime_data.ac_state.power is True
    assert _state_value(hass, sleep_entity) == "on"
    assert _state_value(hass, econo_entity) == "on"
