"""Tests for the Gree Infrared YAP1F remote profile."""

from typing import Any

from infrared_protocols.commands.gree_ac import (
    GreeAcCommand,
    GreeAcFanSpeed,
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

from homeassistant.components.climate import (
    FAN_HIGH,
    ClimateEntityStateAttribute,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.gree_infrared.const import (
    CONF_HVAC_MODES,
    DOMAIN,
    MODEL_GENERIC,
    MODEL_YAP1F,
)
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_MODEL,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .conftest import ENTRY_ID

_CLIMATE = "climate.gree_ac"


def _switch_entity_id(hass: HomeAssistant, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{ENTRY_ID}_{key}"
    )
    assert entity_id is not None
    return entity_id


@pytest.fixture
def extra_entry_data(
    hvac_modes: list[HVACMode], request: pytest.FixtureRequest
) -> dict[str, Any]:
    """Default to the YAP1F profile unless a test overrides entry data."""
    return getattr(
        request, "param", {CONF_HVAC_MODES: hvac_modes, CONF_MODEL: MODEL_YAP1F}
    )


@pytest.mark.usefixtures("init_integration")
async def test_yap1f_climate_emits_yap1f_commands(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Climate actions emit GreeYap1fCommand frames for YAP1F entries."""
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {ATTR_ENTITY_ID: _CLIMATE, ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, ATTR_TEMPERATURE: 23},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {ATTR_ENTITY_ID: _CLIMATE, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    command = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(command, GreeYap1fCommand)
    assert command.power is True
    assert command.mode is GreeAcMode.COOL
    assert command.temperature == 23
    assert command.fan is GreeAcFanSpeed.HIGH

    await hass.services.async_call(
        "climate",
        "turn_off",
        {ATTR_ENTITY_ID: _CLIMATE},
        blocking=True,
    )
    off_command = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(off_command, GreeYap1fCommand)
    assert off_command.power is False
    assert off_command.mode is GreeAcMode.COOL

    await hass.services.async_call(
        "climate",
        "turn_on",
        {ATTR_ENTITY_ID: _CLIMATE},
        blocking=True,
    )
    on_command = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(on_command, GreeYap1fCommand)
    assert on_command.power is True
    assert on_command.mode is GreeAcMode.COOL
    assert on_command.temperature == 23
    assert on_command.fan is GreeAcFanSpeed.HIGH


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("key", "attr"),
    [("turbo", "turbo"), ("light", "display"), ("xfan", "blow")],
)
async def test_yap1f_existing_switches_emit_and_receive(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    key: str,
    attr: str,
) -> None:
    """Existing switches emit GreeYap1fCommand (even while off) and track receiver."""
    entity_id = _switch_entity_id(hass, key)

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    command = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(command, GreeYap1fCommand)
    assert command.power is False
    assert getattr(command, attr) is True

    kwargs: dict[str, Any] = {
        "power": True,
        "mode": GreeAcMode.COOL,
        "temperature": 22,
        attr: False,
    }
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=GreeYap1fCommand(**kwargs).get_raw_timings())
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("init_integration")
async def test_yap1f_receiver_decodes_and_preserves_swing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """YAP1F receiver updates climate and switches and preserves swing flags."""
    incoming = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        fan=GreeAcFanSpeed.LOW,
        swing_v=True,
        swing_h=True,
        swing_v_position=GreeYap1fVerticalSwing.LOW_SWING,
        swing_h_position=GreeYap1fHorizontalSwing.SWING_13,
        turbo=True,
        display=False,
        blow=True,
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=incoming.get_raw_timings())
    )
    await hass.async_block_till_done()

    climate = hass.states.get(_CLIMATE)
    assert climate is not None
    assert climate.state == HVACMode.COOL
    assert climate.attributes[ATTR_TEMPERATURE] == 24
    assert climate.attributes[ClimateEntityStateAttribute.FAN_MODE] == "low"
    turbo_state = hass.states.get(_switch_entity_id(hass, "turbo"))
    light_state = hass.states.get(_switch_entity_id(hass, "light"))
    xfan_state = hass.states.get(_switch_entity_id(hass, "xfan"))
    assert turbo_state is not None and turbo_state.state == STATE_ON
    assert light_state is not None and light_state.state == STATE_OFF
    assert xfan_state is not None and xfan_state.state == STATE_ON

    # Generic frames and unconfigured modes are ignored on YAP1F entries.
    generic = GreeAcCommand(power=True, mode=GreeAcMode.COOL, temperature=19)
    unconfigured = GreeYap1fCommand(power=True, mode=GreeAcMode.HEAT, temperature=26)
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=generic.get_raw_timings())
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=unconfigured.get_raw_timings())
    )
    await hass.async_block_till_done()

    assert mock_config_entry.runtime_data.ac_state.temperature == 24
    assert mock_config_entry.runtime_data.ac_state.mode is GreeAcMode.COOL

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, ATTR_TEMPERATURE: 25},
        blocking=True,
    )
    resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(resent, GreeYap1fCommand)
    assert resent.swing_v is True
    assert resent.swing_h is True
    assert resent.swing_v_position is GreeYap1fVerticalSwing.LOW_SWING
    assert resent.swing_h_position is GreeYap1fHorizontalSwing.SWING_13
    assert resent.turbo is True
    assert resent.display is False
    assert resent.blow is True

    await hass.services.async_call(
        "switch",
        "turn_off",
        {ATTR_ENTITY_ID: _switch_entity_id(hass, "turbo")},
        blocking=True,
    )
    switch_resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(switch_resent, GreeYap1fCommand)
    assert switch_resent.swing_v is True
    assert switch_resent.swing_h is True
    assert switch_resent.swing_v_position is GreeYap1fVerticalSwing.LOW_SWING
    assert switch_resent.swing_h_position is GreeYap1fHorizontalSwing.SWING_13


@pytest.mark.usefixtures("init_integration")
async def test_yap1f_receiver_preserves_fixed_vane_positions(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Switch toggles preserve received fixed vane positions without enabling swing."""
    incoming = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=24,
        swing_v=False,
        swing_h=False,
        swing_v_position=GreeYap1fVerticalSwing.POSITION_3,
        swing_h_position=GreeYap1fHorizontalSwing.MAX_LEFT,
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=incoming.get_raw_timings())
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _switch_entity_id(hass, "turbo")},
        blocking=True,
    )
    resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(resent, GreeYap1fCommand)
    assert resent.swing_v is False
    assert resent.swing_h is False
    assert resent.swing_v_position is GreeYap1fVerticalSwing.POSITION_3
    assert resent.swing_h_position is GreeYap1fHorizontalSwing.MAX_LEFT


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("fahrenheit", "expected_celsius"),
    [(60, 16), (74, 23), (75, 24), (86, 30)],
)
async def test_yap1f_receiver_preserves_fahrenheit_until_set_temperature(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    fahrenheit: int,
    expected_celsius: int,
) -> None:
    """Received Fahrenheit frames stay exact until set_temperature changes the target."""
    incoming = GreeYap1fCommand(
        power=True,
        mode=GreeAcMode.COOL,
        temperature=fahrenheit,
        is_fahrenheit=True,
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=incoming.get_raw_timings())
    )
    await hass.async_block_till_done()

    climate = hass.states.get(_CLIMATE)
    assert climate is not None
    assert climate.attributes[ATTR_TEMPERATURE] == expected_celsius

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _switch_entity_id(hass, "turbo")},
        blocking=True,
    )
    resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(resent, GreeYap1fCommand)
    assert resent.is_fahrenheit is True
    assert resent.temperature == fahrenheit

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, ATTR_TEMPERATURE: 25},
        blocking=True,
    )
    updated = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(updated, GreeYap1fCommand)
    assert updated.is_fahrenheit is False
    assert updated.temperature == 25


@pytest.mark.usefixtures("init_integration")
async def test_yap1f_off_state_set_temperature_clears_received_fahrenheit(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Setting target temperature while off clears cached Fahrenheit before turn_on."""
    incoming = GreeYap1fCommand(
        power=False,
        mode=GreeAcMode.COOL,
        temperature=74,
        is_fahrenheit=True,
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=incoming.get_raw_timings())
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {ATTR_ENTITY_ID: _CLIMATE, ATTR_TEMPERATURE: 22},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "turn_on",
        {ATTR_ENTITY_ID: _CLIMATE},
        blocking=True,
    )
    command = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(command, GreeYap1fCommand)
    assert command.is_fahrenheit is False
    assert command.temperature == 22


@pytest.mark.parametrize(
    "extra_entry_data",
    [{CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY], CONF_MODEL: MODEL_GENERIC}],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_generic_receiver_rejects_complete_yap1f_signal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Generic profile ignores complete 4-burst YAP1F frames."""
    yap1f = GreeYap1fCommand(power=True, mode=GreeAcMode.COOL, temperature=25)
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=yap1f.get_raw_timings())
    )
    await hass.async_block_till_done()

    state = mock_config_entry.runtime_data.ac_state
    assert state.power is False
    assert state.temperature == 16


@pytest.mark.parametrize(
    "extra_entry_data",
    [{CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY]}],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_legacy_entry_without_model_defaults_to_generic(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Config entries without model keep emitting GreeAcCommand."""
    assert mock_config_entry.runtime_data.model == MODEL_GENERIC

    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {ATTR_ENTITY_ID: _CLIMATE, ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
        blocking=True,
    )
    command = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(command, GreeAcCommand)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("power", "swing_v", "swing_h", "v_pos", "h_pos"),
    [
        (
            True,
            True,
            True,
            GreeYap1fVerticalSwing.LOW_SWING,
            GreeYap1fHorizontalSwing.SWING_13,
        ),
        (
            False,
            False,
            False,
            GreeYap1fVerticalSwing.POSITION_3,
            GreeYap1fHorizontalSwing.MAX_LEFT,
        ),
    ],
)
async def test_yap1f_received_fahrenheit_and_vane_positions_survive_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    power: bool,
    swing_v: bool,
    swing_h: bool,
    v_pos: GreeYap1fVerticalSwing,
    h_pos: GreeYap1fHorizontalSwing,
) -> None:
    """Received Fahrenheit target and vane positions persist across reload."""
    incoming = GreeYap1fCommand(
        power=power,
        mode=GreeAcMode.COOL,
        temperature=74,
        is_fahrenheit=True,
        swing_v=swing_v,
        swing_h=swing_h,
        swing_v_position=v_pos,
        swing_h_position=h_pos,
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=incoming.get_raw_timings())
    )
    await hass.async_block_till_done()

    await async_mock_restore_state_shutdown_restart(hass)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _switch_entity_id(hass, "turbo")},
        blocking=True,
    )
    resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(resent, GreeYap1fCommand)
    assert resent.power is power
    assert resent.is_fahrenheit is True
    assert resent.temperature == 74
    assert resent.swing_v is swing_v
    assert resent.swing_h is swing_h
    assert resent.swing_v_position is v_pos
    assert resent.swing_h_position is h_pos


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_yap1f_fahrenheit_restore_when_unavailable_at_shutdown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Unavailable climate state still restores validated target with Fahrenheit cache."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(_CLIMATE, STATE_UNAVAILABLE),
                {
                    "native_current_temperature": None,
                    "native_target_temperature": 24.0,
                    "native_target_temperature_high": None,
                    "native_target_temperature_low": None,
                    "native_temperature_unit": UnitOfTemperature.CELSIUS.value,
                    "last_active_hvac_mode": HVACMode.COOL.value,
                    "swing_v": True,
                    "swing_h": False,
                    "swing_v_position": int(GreeYap1fVerticalSwing.LOW_SWING),
                    "swing_h_position": int(GreeYap1fHorizontalSwing.STOP),
                    "received_fahrenheit_temperature": 75,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    climate = hass.states.get(_CLIMATE)
    assert climate is not None
    assert climate.attributes[ATTR_TEMPERATURE] == 24

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _switch_entity_id(hass, "turbo")},
        blocking=True,
    )
    resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(resent, GreeYap1fCommand)
    assert resent.is_fahrenheit is True
    assert resent.temperature == 75
    assert resent.swing_v is True
    assert resent.swing_v_position is GreeYap1fVerticalSwing.LOW_SWING


@pytest.mark.usefixtures(
    "mock_infrared_emitter_entity", "mock_infrared_receiver_entity"
)
async def test_yap1f_mismatched_fahrenheit_cache_discarded_on_restore(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Fahrenheit cache is dropped if it does not match the restored Celsius target."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(_CLIMATE, HVACMode.COOL, {ATTR_TEMPERATURE: 20.0}),
                {
                    "native_current_temperature": None,
                    "native_target_temperature": 20.0,
                    "native_target_temperature_high": None,
                    "native_target_temperature_low": None,
                    "native_temperature_unit": UnitOfTemperature.CELSIUS.value,
                    "last_active_hvac_mode": HVACMode.COOL.value,
                    "swing_v": False,
                    "swing_h": False,
                    "swing_v_position": None,
                    "swing_h_position": None,
                    "received_fahrenheit_temperature": 75,
                },
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: _switch_entity_id(hass, "turbo")},
        blocking=True,
    )
    resent = mock_infrared_emitter_entity.send_command_calls[-1]
    assert isinstance(resent, GreeYap1fCommand)
    assert resent.is_fahrenheit is False
    assert resent.temperature == 20
