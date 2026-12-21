"""Tests for Gree IR Wave 1 features: swing, vane, sleep, health, fresh air."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from infrared_protocols.commands.gree_ac import (
    GreeAcCommand,
    GreeAcFreshAir,
    GreeAcMode,
    GreeYap1fCommand,
    GreeYap1fHorizontalSwing,
    GreeYap1fVerticalSwing,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.gree_infrared import PLATFORMS, GreeCommand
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
from homeassistant.helpers.restore_state import (
    STORAGE_KEY as RESTORE_STATE_KEY,
    RestoreEntity,
)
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


def _last_command(emitter: MockInfraredEmitterEntity) -> GreeCommand:
    command = emitter.send_command_calls[-1]
    assert isinstance(command, (GreeAcCommand, GreeYap1fCommand))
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
    assert command.swing_v_position is GreeYap1fVerticalSwing.POSITION_2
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
    assert command.swing_v_position is GreeYap1fVerticalSwing.LOW_SWING
    assert command.swing_v is True


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("option", "expected_code", "expected_swing_h"),
    [
        ("max_right", GreeYap1fHorizontalSwing.MAX_RIGHT, False),
        ("wide_fixed", GreeYap1fHorizontalSwing.POSITION_12, False),
        ("wide_auto", GreeYap1fHorizontalSwing.SWING_13, True),
    ],
)
async def test_yap1f_horizontal_position_select(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    option: str,
    expected_code: GreeYap1fHorizontalSwing,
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
    assert command.swing_h_position is expected_code
    assert command.swing_h is expected_swing_h
    assert _state_value(hass, entity_id) == option


@pytest.mark.usefixtures("init_integration")
async def test_yap1f_fahrenheit_control(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """YAP1F fahrenheit select control sets the protocol display unit flag."""
    await _turn_on_mode(hass, HVACMode.COOL)
    entity_id = _entity_id(hass, "select", "fahrenheit")
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: entity_id, "option": "fahrenheit"},
        blocking=True,
    )
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert command.is_fahrenheit is True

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
async def test_health_switch(
    hass: HomeAssistant, mock_infrared_emitter_entity: MockInfraredEmitterEntity
) -> None:
    """Health ionizer (anion) lands in emitted YAP1F commands."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _entity_id(hass, "switch", "health")},
        blocking=True,
    )
    assert _last_command(mock_infrared_emitter_entity).anion is True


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
                    "swing_v": False,
                    "swing_h": True,
                    "swing_v_position": 3,
                    "fresh_air": int(GreeAcFreshAir.LEVEL_1),
                    "swing_h_position": 13,
                    "is_fahrenheit": True,
                    "received_fahrenheit_temperature": 75,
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
    assert state.swing_v_position is GreeYap1fVerticalSwing.POSITION_2
    assert state.swing_h_position is GreeYap1fHorizontalSwing.SWING_13
    assert state.sleep is True
    assert state.anion is True
    assert state.fresh_air is GreeAcFreshAir.LEVEL_1
    assert state.is_fahrenheit is True
    assert (
        _state_value(hass, _entity_id(hass, "select", "swing_h_position"))
        == "wide_auto"
    )

    await _turn_on_mode(hass, HVACMode.COOL)
    command = _last_command(mock_infrared_emitter_entity)
    assert isinstance(command, GreeYap1fCommand)
    assert (command.swing_v, command.swing_h) == (False, True)
    assert command.swing_v_position is GreeYap1fVerticalSwing.POSITION_2
    assert command.swing_h_position is GreeYap1fHorizontalSwing.SWING_13
    assert command.sleep is True
    assert command.anion is True
    assert command.fresh_air is GreeAcFreshAir.LEVEL_1
    assert command.is_fahrenheit is True
    assert command.temperature == 75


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
    """Generic profile carries swing, sleep, fresh air, and health, omitting YAP1F selects."""
    assert (
        entity_registry.async_get_entity_id(
            "select", DOMAIN, f"{ENTRY_ID}_swing_h_position"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id("select", DOMAIN, f"{ENTRY_ID}_fahrenheit")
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


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.parametrize(
    "extra_entry_data",
    [{CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY], CONF_MODEL: MODEL_GENERIC}],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_generic_rejects_four_burst_yap1f_signal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Generic profile ignores 4-burst YAP1F signals instead of decoding only frame 1."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.COOL,
                temperature=22,
                swing_v_position=GreeYap1fVerticalSwing.POSITION_2,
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
    """Disabling climate entity leaves switches and selects usable and receiving."""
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
                swing_v_position=GreeYap1fVerticalSwing.POSITION_3,
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    assert _state_value(hass, turbo_id) == "off"
    assert _state_value(hass, _entity_id(hass, "select", "swing_v_position")) == "4"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_unconfigured_mode_signal_ignored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Receiving a power-on frame in an unconfigured mode is ignored."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.HEAT,
                temperature=22,
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.ac_state.power is False


async def test_platforms_include_new_entities(hass: HomeAssistant) -> None:
    """Verify Wave 1 exposes only select alongside climate and switch."""
    assert set(PLATFORMS) == {
        Platform.CLIMATE,
        Platform.SWITCH,
        Platform.SELECT,
    }


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_enabling_horizontal_swing_after_stopped_latched_vertical_sweep(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Stopped frame retaining active swing_v_position must not break horizontal swing."""
    stopped_frame = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        swing_v=False,
        swing_h=False,
        swing_v_position=GreeYap1fVerticalSwing.FULL_SWING,
        swing_h_position=GreeYap1fHorizontalSwing.STOP,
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
    assert command.swing_v_position is GreeYap1fVerticalSwing.STOP
    assert command.swing_h_position is GreeYap1fHorizontalSwing.FULL_SWING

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
    assert command.swing_v_position is GreeYap1fVerticalSwing.STOP
    assert command.swing_h_position is GreeYap1fHorizontalSwing.SWING_13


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
    assert (
        command.swing_v_position,
        command.swing_h_position,
    ) == (
        GreeYap1fVerticalSwing.FULL_SWING,
        GreeYap1fHorizontalSwing.FULL_SWING,
    )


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
    assert (
        command.swing_v_position,
        command.swing_h_position,
    ) == (
        GreeYap1fVerticalSwing.FULL_SWING,
        GreeYap1fHorizontalSwing.FULL_SWING,
    )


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
        swing_v_position=GreeYap1fVerticalSwing.FULL_SWING,
        swing_h_position=GreeYap1fHorizontalSwing.STOP,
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
    assert (
        mock_config_entry.runtime_data.ac_state.swing_v_position
        is GreeYap1fVerticalSwing.STOP
    )
    assert _state_value(hass, _entity_id(hass, "select", "swing_v_position")) == "0"

    stopped_h = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        swing_v=False,
        swing_h=False,
        swing_v_position=GreeYap1fVerticalSwing.STOP,
        swing_h_position=GreeYap1fHorizontalSwing.FULL_SWING,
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
    assert isinstance(command, GreeYap1fCommand)
    assert command.swing_h_position is GreeYap1fHorizontalSwing.STOP
    assert (
        mock_config_entry.runtime_data.ac_state.swing_h_position
        is GreeYap1fHorizontalSwing.STOP
    )
    assert _state_value(hass, _entity_id(hass, "select", "swing_h_position")) == "off"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_delayed_emitter_echo_ignored_without_overwriting_newer_send(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Delayed echo from an earlier send does not revert a newer outgoing state."""
    start = dt_util.utcnow()
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 23},
        blocking=True,
    )
    first_timings = _last_command(mock_infrared_emitter_entity).get_raw_timings()

    freezer.move_to(start + timedelta(seconds=1))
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

    assert mock_config_entry.runtime_data.ac_state.temperature == 22


async def test_mode_gated_switch_subscribes_to_receiver_while_power_off(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """A mode-gated switch still receives physical-remote power-on frames while unavailable."""
    for suffix in (
        None,
        "fresh_air",
        "swing_v_position",
        "swing_h_position",
        "fahrenheit",
        "turbo",
        "light",
        "xfan",
        "health",
    ):
        domain = Platform.CLIMATE if suffix is None else Platform.SELECT
        if suffix in ("turbo", "light", "xfan", "health"):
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
    assert _state_value(hass, sleep_entity) == STATE_UNAVAILABLE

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
    ).get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=power_on_cool)
    )
    await hass.async_block_till_done()

    assert entry.runtime_data.ac_state.power is True
    assert _state_value(hass, sleep_entity) == "on"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_cancelled_send_clears_pending_echo(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """A cancelled outgoing send does not leave a phantom pending echo behind."""

    async def _cancel_send(_cmd: Any) -> None:
        raise asyncio.CancelledError

    with (
        patch.object(
            mock_infrared_emitter_entity,
            "async_send_command",
            side_effect=_cancel_send,
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await _turn_on_mode(hass, HVACMode.COOL)

    assert not mock_config_entry.runtime_data._pending_echoes

    remote_timings = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=16,
    ).get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=remote_timings)
    )
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data.ac_state.power is True
    assert mock_config_entry.runtime_data.ac_state.mode is GreeAcMode.COOL


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_delayed_latest_emitter_echo_does_not_revert_local_off_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """A delayed echo of the latest send is ignored and preserves local off-state edits."""
    await _turn_on_mode(hass, HVACMode.COOL)
    await hass.services.async_call(
        "climate",
        "turn_off",
        {ATTR_ENTITY_ID: _CLIMATE},
        blocking=True,
    )
    off_echo_timings = _last_command(mock_infrared_emitter_entity).get_raw_timings()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, "temperature": 21},
        blocking=True,
    )
    assert mock_config_entry.runtime_data.ac_state.temperature == 21

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=off_echo_timings)
    )
    await hass.async_block_till_done()

    state = mock_config_entry.runtime_data.ac_state
    assert state.power is False
    assert state.temperature == 21


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_restored_climate_beats_stale_select_and_switch_caches(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Climate extra restore takes precedence over stale select and switch caches."""
    entity_registry.async_get_or_create(
        Platform.SELECT,
        DOMAIN,
        f"{ENTRY_ID}_fresh_air",
        suggested_object_id="gree_ac_fresh_air",
    )
    entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{ENTRY_ID}_health",
        suggested_object_id="gree_ac_health",
    )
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
                    "fresh_air": int(GreeAcFreshAir.LEVEL_2),
                    "anion": True,
                },
            ),
            (State("select.gree_ac_fresh_air", "off"), {}),
            (State("switch.gree_ac_health", "off"), {}),
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = mock_config_entry.runtime_data.ac_state
    assert state.fresh_air is GreeAcFreshAir.LEVEL_2
    assert state.anion is True
    assert _state_value(hass, _entity_id(hass, "select", "fresh_air")) == "level_2"
    assert _state_value(hass, _entity_id(hass, "switch", "health")) == "on"


@pytest.mark.parametrize("has_receiver", [True])
async def test_live_state_beats_stale_select_and_switch_caches_on_late_restore(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Late select/switch restore does not overwrite newer live IR state."""
    entity_registry.async_get_or_create(
        Platform.CLIMATE,
        DOMAIN,
        ENTRY_ID,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    entity_registry.async_get_or_create(
        Platform.SELECT,
        DOMAIN,
        f"{ENTRY_ID}_fresh_air",
        suggested_object_id="gree_ac_fresh_air",
    )
    entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{ENTRY_ID}_health",
        suggested_object_id="gree_ac_health",
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (State("select.gree_ac_fresh_air", "off"), {}),
            (State("switch.gree_ac_health", "off"), {}),
        ],
    )

    orig_get_last_state = RestoreEntity.async_get_last_state
    live_signal_sent = False

    async def _get_last_state_with_live_ir(entity: RestoreEntity) -> State | None:
        nonlocal live_signal_sent
        state = await orig_get_last_state(entity)
        if not live_signal_sent:
            live_signal_sent = True
            timings = GreeYap1fCommand(
                power=True,
                mode=GreeAcMode.COOL,
                temperature=24,
                fresh_air=GreeAcFreshAir.LEVEL_1,
                anion=True,
            ).get_raw_timings()
            mock_infrared_receiver_entity._handle_received_signal(
                InfraredReceivedSignal(timings=timings)
            )
        return state

    with patch.object(
        RestoreEntity,
        "async_get_last_state",
        autospec=True,
        side_effect=_get_last_state_with_live_ir,
    ):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = mock_config_entry.runtime_data.ac_state
    assert state.fresh_air is GreeAcFreshAir.LEVEL_1
    assert state.anion is True
    assert _state_value(hass, _entity_id(hass, "select", "fresh_air")) == "level_1"
    assert _state_value(hass, _entity_id(hass, "switch", "health")) == "on"


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.parametrize(
    "extra_entry_data",
    [
        {
            CONF_HVAC_MODES: [HVACMode.AUTO, HVACMode.COOL, HVACMode.DRY],
            CONF_MODEL: MODEL_YAP1F,
        }
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_mode_transition_resets_sleep_even_if_remote_enables_sleep_in_flight(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Mode transitions reset sleep even when an in-flight remote frame enables sleep."""
    await _turn_on_mode(hass, HVACMode.COOL)
    assert mock_config_entry.runtime_data.ac_state.sleep is False

    orig_send = mock_infrared_emitter_entity.async_send_command
    cool_sleep_timings = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=16,
        sleep=True,
    ).get_raw_timings()

    async def _send_with_in_flight_sleep(cmd: Any) -> None:
        mock_infrared_receiver_entity._handle_received_signal(
            InfraredReceivedSignal(timings=cool_sleep_timings)
        )
        await orig_send(cmd)

    with patch.object(
        mock_infrared_emitter_entity,
        "async_send_command",
        side_effect=_send_with_in_flight_sleep,
    ):
        await _turn_on_mode(hass, HVACMode.AUTO)

    assert mock_config_entry.runtime_data.ac_state.mode is GreeAcMode.AUTO
    assert mock_config_entry.runtime_data.ac_state.sleep is False

    await _turn_on_mode(hass, HVACMode.COOL)
    with patch.object(
        mock_infrared_emitter_entity,
        "async_send_command",
        side_effect=_send_with_in_flight_sleep,
    ):
        await hass.services.async_call(
            "climate",
            "turn_off",
            {ATTR_ENTITY_ID: _CLIMATE},
            blocking=True,
        )

    assert mock_config_entry.runtime_data.ac_state.power is False
    assert mock_config_entry.runtime_data.ac_state.sleep is False


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
@pytest.mark.parametrize(
    ("extra_entry_data", "restored_mode", "expected_sleep"),
    [
        (
            {
                CONF_HVAC_MODES: [HVACMode.AUTO, HVACMode.COOL, HVACMode.DRY],
                CONF_MODEL: MODEL_YAP1F,
            },
            HVACMode.COOL,
            True,
        ),
        (
            {
                CONF_HVAC_MODES: [HVACMode.AUTO, HVACMode.COOL, HVACMode.DRY],
                CONF_MODEL: MODEL_YAP1F,
            },
            HVACMode.AUTO,
            False,
        ),
    ],
)
async def test_older_climate_cache_without_option_fields_preserves_select_and_switch_restore(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    restored_mode: HVACMode,
    expected_sleep: bool,
) -> None:
    """Missing optional keys in older climate cache do not shadow switch/select state."""
    entity_registry.async_get_or_create(
        Platform.SELECT,
        DOMAIN,
        f"{ENTRY_ID}_fresh_air",
        suggested_object_id="gree_ac_fresh_air",
    )
    entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{ENTRY_ID}_health",
        suggested_object_id="gree_ac_health",
    )
    entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        f"{ENTRY_ID}_sleep",
        suggested_object_id="gree_ac_sleep",
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    _CLIMATE,
                    restored_mode,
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
                },
            ),
            (State("select.gree_ac_fresh_air", "level_1"), {}),
            (State("switch.gree_ac_health", "on"), {}),
            (State("switch.gree_ac_sleep", "on"), {}),
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = mock_config_entry.runtime_data.ac_state
    assert state.fresh_air is GreeAcFreshAir.LEVEL_1
    assert state.anion is True
    assert state.sleep is expected_sleep
    assert _state_value(hass, _entity_id(hass, "select", "fresh_air")) == "level_1"
    assert _state_value(hass, _entity_id(hass, "switch", "health")) == "on"
    if restored_mode is HVACMode.AUTO:
        assert (
            _state_value(hass, _entity_id(hass, "switch", "sleep")) == STATE_UNAVAILABLE
        )
    else:
        assert _state_value(hass, _entity_id(hass, "switch", "sleep")) == "on"
