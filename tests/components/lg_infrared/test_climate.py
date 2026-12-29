"""Tests for the LG Infrared climate platform."""

from typing import Any
from unittest.mock import patch

from infrared_protocols.codes.lg.ac import LGACCode
from infrared_protocols.commands.lg_ac import (
    MIN_TEMP,
    LgAcCommand,
    LgAcFanSpeed,
    LgAcFixedCommand,
    LgAcMode,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from pytest_homeassistant.components.common import (
    assert_availability_follows_source_entity,
)
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID,
    RECEIVER_ENTITY_ID,
)
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.components.lg_infrared.climate import (
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
    FAN_QUIET,
)
from homeassistant.components.lg_infrared.const import (
    CONF_HVAC_MODES,
    CONF_TEMPERATURE_SENSOR,
    LGDeviceType,
)
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

_CLIMATE_ENTITY_ID = "climate.lg_ac"
_TEMPERATURE_ENTITY_ID = "sensor.room_temperature"
_TEMPERATURE_ENTRY_DATA = {
    CONF_HVAC_MODES: [HVACMode.COOL, HVACMode.DRY],
    CONF_TEMPERATURE_SENSOR: _TEMPERATURE_ENTITY_ID,
}
_RECEIVED_AT = "2026-01-01T12:00:00.000+00:00"
_STORED_CLIMATE_DATA = {
    "native_current_temperature": None,
    "native_target_temperature": 25.0,
    "native_target_temperature_high": None,
    "native_target_temperature_low": None,
    "native_temperature_unit": UnitOfTemperature.CELSIUS,
}


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return [Platform.CLIMATE]


@pytest.fixture
def device_type() -> LGDeviceType:
    """Return the device type of the config entry."""
    return LGDeviceType.AC


@pytest.fixture
def has_receiver() -> bool:
    """Return whether the config entry has an infrared receiver configured."""
    return False


@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test entity state and registry snapshot."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("has_receiver", "source_entity_ids"),
    [
        pytest.param(False, [EMITTER_ENTITY_ID], id="emitter"),
        pytest.param(
            True, [EMITTER_ENTITY_ID, RECEIVER_ENTITY_ID], id="emitter_and_receiver"
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_availability_follows_sources(
    hass: HomeAssistant,
    source_entity_ids: list[str],
) -> None:
    """Test climate entity availability follows all configured infrared entities."""
    await assert_availability_follows_source_entity(
        hass, _CLIMATE_ENTITY_ID, source_entity_ids
    )


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.parametrize(
    "unavailable_entity_id",
    [
        pytest.param(EMITTER_ENTITY_ID, id="emitter"),
        pytest.param(RECEIVER_ENTITY_ID, id="receiver"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_initial_availability_requires_emitter_and_receiver(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    unavailable_entity_id: str,
) -> None:
    """Test the entity starts unavailable if either emitter or receiver is."""
    hass.states.async_set(unavailable_entity_id, STATE_UNAVAILABLE)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_set_hvac_mode_off(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test setting HVAC mode to off sends power-off timings."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.OFF},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == LgAcCommand(mode=LgAcMode.OFF).get_raw_timings()


@pytest.mark.usefixtures("init_integration")
async def test_turn_off(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test turning off sends power-off timings."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.COOL},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == LgAcCommand(mode=LgAcMode.OFF).get_raw_timings()
    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("previous_modes", "expected_mode", "expected_cmd"),
    [
        pytest.param(
            [],
            HVACMode.COOL,
            LgAcCommand(
                mode=LgAcMode.COOL, temperature=MIN_TEMP, fan=LgAcFanSpeed.AUTO
            ),
            id="first_configured_mode_by_default",
        ),
        pytest.param(
            [HVACMode.DRY, HVACMode.OFF],
            HVACMode.DRY,
            LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.AUTO),
            id="last_on_mode",
        ),
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    previous_modes: list[HVACMode],
    expected_mode: HVACMode,
    expected_cmd: LgAcCommand,
) -> None:
    """Test turning on resumes the mode the unit was last on in."""
    for hvac_mode in previous_modes:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": hvac_mode},
            blocking=True,
        )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == expected_cmd.get_raw_timings()
    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == expected_mode


@pytest.mark.usefixtures("init_integration")
async def test_turn_on_after_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test a mode switched to through set_temperature is the one turned back on."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 25,
            "hvac_mode": HVACMode.DRY,
        },
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.AUTO).get_raw_timings()
    )


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("hvac_mode", "temp", "fan", "expected_cmd"),
    [
        pytest.param(
            HVACMode.COOL,
            24,
            FAN_AUTO,
            LgAcCommand(mode=LgAcMode.COOL, temperature=24, fan=LgAcFanSpeed.AUTO),
            id="cool_24_auto",
        ),
        pytest.param(
            HVACMode.COOL,
            18,
            FAN_LOW,
            LgAcCommand(mode=LgAcMode.COOL, temperature=18, fan=LgAcFanSpeed.LOW),
            id="cool_18_low",
        ),
        pytest.param(
            HVACMode.COOL,
            30,
            FAN_HIGH,
            LgAcCommand(mode=LgAcMode.COOL, temperature=30, fan=LgAcFanSpeed.HIGH),
            id="cool_30_high",
        ),
        pytest.param(
            HVACMode.DRY,
            24,
            FAN_MEDIUM,
            LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.MEDIUM),
            id="dry_medium",
        ),
    ],
)
async def test_set_hvac_mode_encodes_correctly(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    hvac_mode: HVACMode,
    temp: int,
    fan: str,
    expected_cmd: LgAcCommand,
) -> None:
    """Test that set_hvac_mode sends correctly encoded timings."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: temp,
        },
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "fan_mode": fan},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": hvac_mode},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == expected_cmd.get_raw_timings()


@pytest.mark.parametrize(
    "hvac_modes",
    [[HVACMode.COOL, HVACMode.HEAT, HVACMode.DRY, HVACMode.FAN_ONLY]],
)
@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("hvac_mode", "expected_cmd"),
    [
        pytest.param(
            HVACMode.HEAT,
            LgAcCommand(
                mode=LgAcMode.HEAT, temperature=MIN_TEMP, fan=LgAcFanSpeed.AUTO
            ),
            id="heat",
        ),
        pytest.param(
            HVACMode.FAN_ONLY,
            LgAcCommand(mode=LgAcMode.FAN_ONLY, fan=LgAcFanSpeed.AUTO),
            id="fan_only",
        ),
    ],
)
async def test_set_hvac_mode_heat_and_fan_only(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    hvac_mode: HVACMode,
    expected_cmd: LgAcCommand,
) -> None:
    """Test heat and fan-only modes encode from the entity defaults."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": hvac_mode},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == expected_cmd.get_raw_timings()


@pytest.mark.usefixtures("init_integration")
async def test_set_temperature_sends_command_when_active(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test set_temperature sends IR when AC is on."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.COOL},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 26,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(
            mode=LgAcMode.COOL, temperature=26, fan=LgAcFanSpeed.AUTO
        ).get_raw_timings()
    )

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert float(state.attributes["temperature"]) == 26.0


@pytest.mark.parametrize(
    ("fahrenheit", "celsius"),
    [(61, 16), (62, 17), (63, 17), (64, 18)],
)
@pytest.mark.usefixtures("init_integration")
async def test_set_temperature_fahrenheit_rounds(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    fahrenheit: int,
    celsius: int,
) -> None:
    """Test a Fahrenheit target is rounded to the nearest Celsius degree."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.COOL},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: fahrenheit,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(
            mode=LgAcMode.COOL, temperature=celsius, fan=LgAcFanSpeed.AUTO
        ).get_raw_timings()
    )


@pytest.mark.usefixtures("init_integration")
async def test_set_temperature_no_command_when_off(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test set_temperature updates state but sends no IR when AC is off."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 22,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 0

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert float(state.attributes["temperature"]) == 22.0


@pytest.mark.usefixtures("init_integration")
async def test_set_temperature_no_command_in_dry_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test set_temperature sends no IR in dry mode (protocol-fixed temp)."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.DRY},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 0


@pytest.mark.usefixtures("init_integration")
async def test_set_fan_mode_sends_command_when_active(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test set_fan_mode sends IR when AC is on."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.COOL},
        blocking=True,
    )
    mock_infrared_emitter_entity.send_command_calls.clear()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "fan_mode": FAN_HIGH},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(
            mode=LgAcMode.COOL, temperature=MIN_TEMP, fan=LgAcFanSpeed.HIGH
        ).get_raw_timings()
    )


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("lib_fan", "expected_fan_mode"),
    [
        pytest.param(LgAcFanSpeed.QUIET, FAN_QUIET, id="quiet"),
        pytest.param(LgAcFanSpeed.LOW, FAN_LOW, id="low"),
        pytest.param(LgAcFanSpeed.MEDIUM_LOW, FAN_MEDIUM_LOW, id="medium_low"),
        pytest.param(LgAcFanSpeed.MEDIUM, FAN_MEDIUM, id="medium"),
        pytest.param(LgAcFanSpeed.MEDIUM_HIGH, FAN_MEDIUM_HIGH, id="medium_high"),
        pytest.param(LgAcFanSpeed.HIGH, FAN_HIGH, id="high"),
        pytest.param(LgAcFanSpeed.AUTO, FAN_AUTO, id="auto"),
    ],
)
@pytest.mark.freeze_time(_RECEIVED_AT)
async def test_receiver_updates_state_on_cool_signal(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    lib_fan: LgAcFanSpeed,
    expected_fan_mode: str,
) -> None:
    """Test that a received cool signal updates mode, temperature and every fan speed."""
    timings = LgAcCommand(
        mode=LgAcMode.COOL, temperature=24, fan=lib_fan
    ).get_raw_timings()

    signal = InfraredReceivedSignal(timings=timings)
    mock_infrared_receiver_entity._handle_received_signal(signal)
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.COOL
    assert state.attributes["fan_mode"] == expected_fan_mode
    assert float(state.attributes["temperature"]) == 24.0

    receiver_state = hass.states.get(RECEIVER_ENTITY_ID)
    assert receiver_state is not None
    assert receiver_state.state == _RECEIVED_AT


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_receiver_updates_state_on_off_signal(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Test a received off signal sets mode to off, keeping temperature and fan.

    Power-off is a fixed code carrying neither, so they must survive it.
    """
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=LgAcCommand(
                mode=LgAcMode.COOL, temperature=24, fan=LgAcFanSpeed.MEDIUM
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=LgAcCommand(mode=LgAcMode.OFF).get_raw_timings())
    )
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes["fan_mode"] == FAN_MEDIUM
    assert float(state.attributes["temperature"]) == 24.0


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
async def test_turn_on_resumes_the_mode_seen_by_the_receiver(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Test turning on resumes a mode set from the physical remote."""
    for command in (
        LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.MEDIUM),
        LgAcCommand(mode=LgAcMode.OFF),
    ):
        mock_infrared_receiver_entity._handle_received_signal(
            InfraredReceivedSignal(timings=command.get_raw_timings())
        )
        await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.MEDIUM).get_raw_timings()
    )


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
@pytest.mark.freeze_time(_RECEIVED_AT)
async def test_receiver_ignores_unconfigured_hvac_mode(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Test a signal for a mode the user did not configure does not change state."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(
            timings=LgAcCommand(
                mode=LgAcMode.HEAT, temperature=24, fan=LgAcFanSpeed.HIGH
            ).get_raw_timings()
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF
    assert state.attributes["fan_mode"] == FAN_AUTO

    # The frame is still from this unit's remote, so it is recognized.
    receiver_state = hass.states.get(RECEIVER_ENTITY_ID)
    assert receiver_state is not None
    assert receiver_state.state == _RECEIVED_AT


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "timings",
    [
        pytest.param([500, -500, 300, -300], id="noise"),
        pytest.param(
            LgAcFixedCommand(code=0x1234).get_raw_timings(), id="unknown_fixed_code"
        ),
    ],
)
async def test_receiver_ignores_non_lg_ac_signal(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    timings: list[int],
) -> None:
    """Test that an unrecognised IR signal does not change state."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=timings)
    )
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.OFF

    receiver_state = hass.states.get(RECEIVER_ENTITY_ID)
    assert receiver_state is not None
    assert receiver_state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("hvac_modes", "expected_features"),
    [
        pytest.param(
            [HVACMode.COOL, HVACMode.DRY],
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.SWING_HORIZONTAL_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF,
            id="with_temperature_mode",
        ),
        pytest.param(
            [HVACMode.DRY, HVACMode.FAN_ONLY],
            ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.SWING_HORIZONTAL_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF,
            id="without_temperature_mode",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_target_temperature_feature_follows_configured_modes(
    hass: HomeAssistant,
    expected_features: ClimateEntityFeature,
) -> None:
    """Test target temperature is only offered when a mode can carry one."""
    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.attributes["supported_features"] == expected_features


@pytest.mark.parametrize(
    ("restored_state", "restored_attributes", "expected"),
    [
        pytest.param(
            HVACMode.COOL,
            {
                "fan_mode": FAN_HIGH,
                "temperature": 29.0,
                "temperature_unit": UnitOfTemperature.CELSIUS,
                ClimateEntityStateAttribute.SWING_MODE: "high",
                ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE: "left",
            },
            (HVACMode.COOL, FAN_HIGH, 29.0, "high", "left"),
            id="full_state",
        ),
        pytest.param(
            STATE_UNAVAILABLE,
            {},
            (HVACMode.OFF, FAN_AUTO, float(MIN_TEMP), "off", "off"),
            id="unavailable_falls_back_to_defaults",
        ),
        pytest.param(
            HVACMode.HEAT,
            {
                "fan_mode": FAN_HIGH,
                "temperature": 29.0,
                "temperature_unit": UnitOfTemperature.CELSIUS,
            },
            (HVACMode.OFF, FAN_HIGH, 29.0, "off", "off"),
            id="mode_no_longer_configured_is_ignored",
        ),
    ],
)
async def test_state_restored_on_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    platforms: list[Platform],
    restored_state: str,
    restored_attributes: dict[str, Any],
    expected: tuple[HVACMode, str, float, str, str],
) -> None:
    """Test the assumed state is restored, since infrared cannot read it back."""
    mock_restore_cache(
        hass, [State(_CLIMATE_ENTITY_ID, restored_state, restored_attributes)]
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.lg_infrared.PLATFORMS", platforms):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    expected_mode, expected_fan, expected_temp, expected_swing, expected_swing_h = (
        expected
    )
    assert state.state == expected_mode
    assert state.attributes["fan_mode"] == expected_fan
    assert state.attributes["temperature"] == expected_temp
    assert state.attributes[ClimateEntityStateAttribute.SWING_MODE] == expected_swing
    assert (
        state.attributes[ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE]
        == expected_swing_h
    )


@pytest.mark.parametrize(
    (
        "restored_attributes",
        "extra_data",
        "unit_system",
        "expected_temperature",
        "expected_native",
    ),
    [
        pytest.param(
            {"temperature": 17, "temperature_unit": UnitOfTemperature.CELSIUS},
            None,
            METRIC_SYSTEM,
            17,
            17,
            id="celsius_to_celsius",
        ),
        pytest.param(
            {"temperature": 17, "temperature_unit": UnitOfTemperature.CELSIUS},
            None,
            US_CUSTOMARY_SYSTEM,
            63,
            17,
            id="celsius_to_fahrenheit",
        ),
        pytest.param(
            {"temperature": 63, "temperature_unit": UnitOfTemperature.FAHRENHEIT},
            None,
            METRIC_SYSTEM,
            17,
            17,
            id="fahrenheit_to_celsius",
        ),
        pytest.param(
            {"temperature": 63, "temperature_unit": UnitOfTemperature.FAHRENHEIT},
            None,
            US_CUSTOMARY_SYSTEM,
            63,
            17,
            id="fahrenheit_to_fahrenheit",
        ),
        pytest.param(
            {"temperature": 17}, None, METRIC_SYSTEM, 17, 17, id="legacy_celsius"
        ),
        pytest.param(
            {"temperature": 63},
            None,
            US_CUSTOMARY_SYSTEM,
            63,
            17,
            id="legacy_fahrenheit",
        ),
        pytest.param(
            {"temperature": 63, "temperature_unit": UnitOfTemperature.FAHRENHEIT},
            _STORED_CLIMATE_DATA,
            US_CUSTOMARY_SYSTEM,
            77,
            25,
            id="extra_data_preferred_over_attributes",
        ),
    ],
)
async def test_restore_temperature_unit(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    platforms: list[Platform],
    restored_attributes: dict[str, int | str],
    extra_data: dict[str, Any] | None,
    unit_system: UnitSystem,
    expected_temperature: int,
    expected_native: int,
) -> None:
    """Test restoration uses the saved unit, falling back to the configured unit."""
    hass.config.units = unit_system
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    _CLIMATE_ENTITY_ID,
                    HVACMode.COOL,
                    restored_attributes,
                ),
                extra_data,
            )
        ],
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.lg_infrared.PLATFORMS", platforms):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.attributes["temperature"] == expected_temperature

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.COOL},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(
            mode=LgAcMode.COOL, temperature=expected_native, fan=LgAcFanSpeed.AUTO
        ).get_raw_timings()
    )


@pytest.mark.parametrize(
    ("restored_state", "extra_data", "expected_cmd"),
    [
        pytest.param(
            HVACMode.OFF,
            {**_STORED_CLIMATE_DATA, "last_on_hvac_mode": HVACMode.DRY.value},
            LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.AUTO),
            id="off_with_last_on_mode",
        ),
        pytest.param(
            HVACMode.OFF,
            {**_STORED_CLIMATE_DATA, "last_on_hvac_mode": HVACMode.HEAT.value},
            LgAcCommand(mode=LgAcMode.COOL, temperature=25, fan=LgAcFanSpeed.AUTO),
            id="off_with_unconfigured_last_on_mode",
        ),
        pytest.param(
            HVACMode.OFF,
            _STORED_CLIMATE_DATA,
            LgAcCommand(mode=LgAcMode.COOL, temperature=25, fan=LgAcFanSpeed.AUTO),
            id="off_without_last_on_mode",
        ),
        pytest.param(
            HVACMode.OFF,
            {"last_on_hvac_mode": HVACMode.DRY.value},
            LgAcCommand(
                mode=LgAcMode.COOL, temperature=MIN_TEMP, fan=LgAcFanSpeed.AUTO
            ),
            id="off_without_climate_data",
        ),
        pytest.param(
            STATE_UNAVAILABLE,
            {**_STORED_CLIMATE_DATA, "last_on_hvac_mode": HVACMode.DRY.value},
            LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.AUTO),
            id="unavailable_with_last_on_mode",
        ),
        pytest.param(
            HVACMode.DRY,
            _STORED_CLIMATE_DATA,
            LgAcCommand(mode=LgAcMode.DRY, fan=LgAcFanSpeed.AUTO),
            id="on_without_last_on_mode",
        ),
    ],
)
async def test_last_on_mode_restored_on_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    platforms: list[Platform],
    restored_state: str,
    extra_data: dict[str, Any],
    expected_cmd: LgAcCommand,
) -> None:
    """Test turning on after a restart resumes the mode the unit was last on in.

    Once the unit is off the visible state only records off, so the mode to turn
    back on in comes from the extra restore data.
    """
    mock_restore_cache_with_extra_data(
        hass, [(State(_CLIMATE_ENTITY_ID, restored_state), extra_data)]
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.lg_infrared.PLATFORMS", platforms):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == expected_cmd.get_raw_timings()


@pytest.mark.usefixtures("init_integration")
async def test_restore_data_saved(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test the native temperatures are stored along with the last on mode."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 25,
            "hvac_mode": HVACMode.DRY,
        },
        blocking=True,
    )

    await async_mock_restore_state_shutdown_restart(hass)

    stored = {
        data["state"]["entity_id"]: data["extra_data"]
        for data in hass_storage[RESTORE_STATE_KEY]["data"]
    }
    assert stored[_CLIMATE_ENTITY_ID] == {
        **_STORED_CLIMATE_DATA,
        "last_on_hvac_mode": HVACMode.DRY.value,
    }


@pytest.mark.usefixtures("init_integration")
async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test set_temperature switches mode when one is given, even while off."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 24,
            "hvac_mode": HVACMode.COOL,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert (
        timings
        == LgAcCommand(
            mode=LgAcMode.COOL, temperature=24, fan=LgAcFanSpeed.AUTO
        ).get_raw_timings()
    )

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.COOL
    assert state.attributes["temperature"] == 24.0


@pytest.mark.usefixtures("init_integration")
async def test_set_temperature_with_unsupported_hvac_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Test a mode the unit does not support is rejected instead of sent."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 24,
                "hvac_mode": HVACMode.HEAT,
            },
            blocking=True,
        )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 0


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("swing_mode", "expected_button"),
    [
        pytest.param("off", LGACCode.SWING_V_OFF, id="off"),
        pytest.param("lowest", LGACCode.SWING_V_LOWEST, id="lowest"),
        pytest.param("low", LGACCode.SWING_V_LOW, id="low"),
        pytest.param("middle_low", LGACCode.SWING_V_MIDDLE_LOW, id="middle_low"),
        pytest.param("middle_high", LGACCode.SWING_V_MIDDLE_HIGH, id="middle_high"),
        pytest.param("high", LGACCode.SWING_V_HIGH, id="high"),
        pytest.param("highest", LGACCode.SWING_V_HIGHEST, id="highest"),
        pytest.param("swing", LGACCode.SWING_V_SWING, id="swing"),
    ],
)
async def test_set_swing_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    swing_mode: str,
    expected_button: LGACCode,
) -> None:
    """Test setting a vertical swing mode sends that vane's fixed code."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.SWING_MODE: swing_mode,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == expected_button.to_command().get_raw_timings()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.attributes[ClimateEntityStateAttribute.SWING_MODE] == swing_mode


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("swing_mode", "expected_button"),
    [
        pytest.param("off", LGACCode.SWING_H_OFF, id="off"),
        pytest.param("left", LGACCode.SWING_H_LEFT, id="left"),
        pytest.param("middle_left", LGACCode.SWING_H_MIDDLE_LEFT, id="middle_left"),
        pytest.param("middle", LGACCode.SWING_H_MIDDLE, id="middle"),
        pytest.param("middle_right", LGACCode.SWING_H_MIDDLE_RIGHT, id="middle_right"),
        pytest.param("right", LGACCode.SWING_H_RIGHT, id="right"),
        pytest.param("left_half", LGACCode.SWING_H_MIDDLE_TO_LEFT, id="left_half"),
        pytest.param("right_half", LGACCode.SWING_H_MIDDLE_TO_RIGHT, id="right_half"),
        pytest.param("swing", LGACCode.SWING_H_SWING, id="swing"),
    ],
)
async def test_set_swing_horizontal_mode(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    swing_mode: str,
    expected_button: LGACCode,
) -> None:
    """Test setting a horizontal swing mode sends that vane's fixed code."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_HORIZONTAL_MODE,
        {
            TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID,
            ClimateServiceArgument.SWING_HORIZONTAL_MODE: swing_mode,
        },
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    timings = mock_infrared_emitter_entity.send_command_calls[0].get_raw_timings()
    assert timings == expected_button.to_command().get_raw_timings()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert (
        state.attributes[ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE]
        == swing_mode
    )


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("button", "attribute", "expected"),
    [
        pytest.param(
            LGACCode.SWING_V_HIGH,
            ClimateEntityStateAttribute.SWING_MODE,
            "high",
            id="vertical_position",
        ),
        pytest.param(
            LGACCode.SWING_H_RIGHT,
            ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE,
            "right",
            id="horizontal_position",
        ),
    ],
)
@pytest.mark.freeze_time(_RECEIVED_AT)
async def test_receiver_updates_swing_from_fixed_code(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    button: LGACCode,
    attribute: str,
    expected: str,
) -> None:
    """Test a received vane fixed code updates the matching swing attribute."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=button.to_command().get_raw_timings())
    )
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.attributes[attribute] == expected

    receiver_state = hass.states.get(RECEIVER_ENTITY_ID)
    assert receiver_state is not None
    assert receiver_state.state == _RECEIVED_AT


@pytest.mark.parametrize("has_receiver", [True])
@pytest.mark.usefixtures("init_integration")
@pytest.mark.freeze_time(_RECEIVED_AT)
async def test_receiver_recognizes_fixed_code_without_swing(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> None:
    """Test a known fixed code that maps to no swing is recognized but changes nothing."""
    initial_state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert initial_state is not None

    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=LGACCode.JET.to_command().get_raw_timings())
    )
    await hass.async_block_till_done()

    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state is not None
    assert state.attributes == initial_state.attributes

    receiver_state = hass.states.get(RECEIVER_ENTITY_ID)
    assert receiver_state is not None
    assert receiver_state.state == _RECEIVED_AT


@pytest.mark.parametrize("extra_entry_data", [_TEMPERATURE_ENTRY_DATA])
@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        pytest.param("26.4", UnitOfTemperature.CELSIUS, 26.4, id="celsius"),
        pytest.param("77", UnitOfTemperature.FAHRENHEIT, 25, id="fahrenheit"),
        pytest.param("298.15", UnitOfTemperature.KELVIN, 25, id="kelvin"),
    ],
)
async def test_external_temperature_updates_and_initial_read(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    value: str,
    unit: UnitOfTemperature,
    expected: float,
) -> None:
    """Read live measurements and the initial measurement after reload without IR."""
    assert (
        hass.states.get(_CLIMATE_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE
        ]
        is None
    )
    hass.states.async_set(
        _TEMPERATURE_ENTITY_ID, value, {ATTR_UNIT_OF_MEASUREMENT: unit}
    )
    await hass.async_block_till_done()
    assert hass.states.get(_CLIMATE_ENTITY_ID).attributes[
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE
    ] == pytest.approx(expected)

    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(_CLIMATE_ENTITY_ID).attributes[
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE
    ] == pytest.approx(expected)
    assert not mock_infrared_emitter_entity.send_command_calls


@pytest.mark.parametrize("extra_entry_data", [_TEMPERATURE_ENTRY_DATA])
@pytest.mark.parametrize(
    ("value", "unit"),
    [
        pytest.param(STATE_UNKNOWN, UnitOfTemperature.CELSIUS, id="unknown"),
        pytest.param(STATE_UNAVAILABLE, UnitOfTemperature.CELSIUS, id="unavailable"),
        pytest.param("nan", UnitOfTemperature.CELSIUS, id="nan"),
        pytest.param("inf", UnitOfTemperature.CELSIUS, id="infinity"),
        pytest.param("-inf", UnitOfTemperature.CELSIUS, id="negative-infinity"),
        pytest.param("invalid", UnitOfTemperature.CELSIUS, id="nonnumeric"),
        pytest.param("25", None, id="missing-unit"),
        pytest.param("25", "%", id="unsupported-unit"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_external_temperature_invalid_and_recovery(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    value: str,
    unit: str | None,
) -> None:
    """A lost measurement clears temperature without disabling AC controls."""
    hass.states.async_set(
        _TEMPERATURE_ENTITY_ID,
        "26",
        {ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(_CLIMATE_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE
        ]
        == 26
    )

    hass.states.async_set(
        _TEMPERATURE_ENTITY_ID, value, {ATTR_UNIT_OF_MEASUREMENT: unit}
    )
    await hass.async_block_till_done()
    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None

    assert not mock_infrared_emitter_entity.send_command_calls
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: _CLIMATE_ENTITY_ID, "hvac_mode": HVACMode.COOL},
        blocking=True,
    )
    assert hass.states.get(_CLIMATE_ENTITY_ID).state == HVACMode.COOL
    assert len(mock_infrared_emitter_entity.send_command_calls) == 1

    hass.states.async_set(
        _TEMPERATURE_ENTITY_ID,
        "27",
        {ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(_CLIMATE_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE
        ]
        == 27
    )
    assert hass.states.get(_CLIMATE_ENTITY_ID).state == HVACMode.COOL
    assert len(mock_infrared_emitter_entity.send_command_calls) == 1


@pytest.mark.parametrize("extra_entry_data", [_TEMPERATURE_ENTRY_DATA])
async def test_external_temperature_removal_and_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
) -> None:
    """Handle sensor removal and unregister its listener on integration unload."""
    hass.states.async_set(
        _TEMPERATURE_ENTITY_ID,
        "26",
        {ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    hass.states.async_remove(_TEMPERATURE_ENTITY_ID)
    await hass.async_block_till_done()
    state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] is None

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    unloaded_state = hass.states.get(_CLIMATE_ENTITY_ID)
    assert unloaded_state.state == STATE_UNAVAILABLE
    hass.states.async_set(
        _TEMPERATURE_ENTITY_ID,
        "27",
        {ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    assert hass.states.get(_CLIMATE_ENTITY_ID) is unloaded_state
    assert not mock_infrared_emitter_entity.send_command_calls
