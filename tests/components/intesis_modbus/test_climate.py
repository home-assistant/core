"""Tests for the Intesis Modbus climate platform."""

from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from intesis_gw_modbus import UnsupportedValueError
from modbus_connection import IllegalDataAddressError, ModbusTimeoutError
from modbus_connection.mock import MockModbusConnection, WriteEvent
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.intesis_modbus.const import CONF_HAS_VANE, DOMAIN
from homeassistant.components.intesis_modbus.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from . import INIT_VALUE, INITIALISING_REGISTERS, SINGLE_UNIT_REGISTERS

ENTITY_ID = "climate.inmbsmhi001r000_air_conditioner"


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_climate_snapshot(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
) -> None:
    """The climate entity matches its snapshot."""
    with patch("homeassistant.components.intesis_modbus.PLATFORMS", [Platform.CLIMATE]):
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("registers", [{21: 3}])
async def test_fan_mode_powerful_not_offered_on_three_speed_unit(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A unit with three speeds does not list powerful."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES] == [
        "auto",
        "low",
        "medium",
        "high",
    ]


@pytest.mark.parametrize("registers", [{21: 3}])
async def test_set_unsupported_fan_mode_raises(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Asking a three-speed unit for powerful is refused before any write."""
    unit = mock_connection.for_unit(1)
    writes: list[WriteEvent] = []
    unit.on_write(writes.append)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.FAN_MODE: "powerful",
            },
            blocking=True,
        )
    assert err.value.translation_domain == CLIMATE_DOMAIN
    assert err.value.translation_key == "not_valid_fan_mode"
    assert writes == []


@pytest.mark.parametrize("registers", [{0: 0}])
async def test_set_hvac_mode_cool_turns_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Picking a mode on a unit that is off sets the mode, then turns it on."""
    unit = mock_connection.for_unit(1)
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF
    writes: list[WriteEvent] = []
    unit.on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(1, 4), (0, 1)]
    assert hass.states.get(ENTITY_ID).state == HVACMode.COOL


async def test_set_hvac_mode_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Off writes the power register only."""
    writes: list[WriteEvent] = []
    mock_connection.for_unit(1).on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(0, 0)]
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF


async def test_set_hvac_mode_heat_while_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A mode change always writes power on, as the cached power can be stale."""
    writes: list[WriteEvent] = []
    mock_connection.for_unit(1).on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.DRY,
        },
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(1, 2), (0, 1)]


async def test_set_temperature_fan_swing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Temperature, fan and swing land on registers 4, 2 and 3."""
    writes: list[WriteEvent] = []
    mock_connection.for_unit(1).on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 24.5},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: "high"},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.SWING_MODE: "position_2",
        },
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(4, 245), (2, 3), (3, 2)]
    await _poll(hass, freezer)  # the refresh after a write is debounced
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 24.5
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "high"
    assert state.attributes[ClimateEntityStateAttribute.SWING_MODE] == "position_2"


@pytest.mark.parametrize("registers", [{0: 0}])
async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A temperature sent together with a mode applies both on a unit that is off."""
    unit = mock_connection.for_unit(1)
    writes: list[WriteEvent] = []
    unit.on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 22,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(1, 4), (0, 1), (4, 220)]
    state = hass.states.get(ENTITY_ID)
    assert state.state == HVACMode.COOL
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22


async def test_set_temperature_with_unsupported_hvac_mode_raises(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A mode the unit does not have is refused before any write."""
    writes: list[WriteEvent] = []
    mock_connection.for_unit(1).on_write(writes.append)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 22,
                ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
            },
            blocking=True,
        )
    assert err.value.translation_domain == CLIMATE_DOMAIN
    assert err.value.translation_key == "not_valid_hvac_mode"
    assert writes == []


async def test_set_hvac_mode_heat_cool(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Heat/cool selects the automatic mode of the unit."""
    writes: list[WriteEvent] = []
    mock_connection.for_unit(1).on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
        },
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(1, 0), (0, 1)]
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT_COOL


async def test_set_temperature_out_of_range_raises(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A setpoint above the unit's maximum is refused."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 31},
            blocking=True,
        )
    assert err.value.translation_domain == CLIMATE_DOMAIN
    assert err.value.translation_key == "temp_out_of_range"


async def test_write_failure_raises_home_assistant_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A write the gateway does not answer surfaces as an error."""
    mock_connection.for_unit(1).fail_write(4, ModbusTimeoutError())
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 22},
            blocking=True,
        )
    assert not isinstance(err.value, ServiceValidationError)
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "write_failed"
    assert err.value.translation_placeholders is None


async def test_value_the_gateway_library_refuses_raises_validation_error(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A value the library refuses before it writes is reported as invalid."""
    with (
        patch(
            "intesis_gw_modbus.IntesisSingleUnitGateway.async_set_setpoint",
            side_effect=UnsupportedValueError("refused"),
        ),
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 22},
            blocking=True,
        )
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "unsupported_value"


async def test_write_failing_midway_shows_what_was_applied(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """The mode the gateway took before the setpoint failed is shown at once."""
    mock_connection.for_unit(1).fail_write(4, ModbusTimeoutError())
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 22,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )
    assert hass.states.get(ENTITY_ID).state == HVACMode.COOL


async def test_manual_update_polls_the_gateway(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Updating the entity by hand reads the gateway, without the next poll."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    mock_connection.for_unit(1).holding[1] = 4
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ENTITY_ID).state == HVACMode.COOL


@pytest.mark.parametrize("registers", [INITIALISING_REGISTERS])
async def test_initialising_gateway_climate_unavailable_until_started(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """The placeholders a starting gateway reads are not shown as a state."""
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    unit = mock_connection.for_unit(1)
    for address, value in SINGLE_UNIT_REGISTERS.items():
        unit.holding[address] = value
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT


@pytest.mark.parametrize(
    "registers",
    [
        pytest.param({0: INIT_VALUE}, id="no_power"),
        pytest.param({1: INIT_VALUE}, id="no_mode_while_on"),
    ],
)
async def test_register_without_a_value_is_unknown(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A unit whose power or mode register holds no value yet has no state."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_timeout_marks_unavailable_then_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_get_unit: MagicMock,
    mock_connection: MockModbusConnection,
) -> None:
    """A silent gateway makes the entity unavailable; the next poll restores it."""
    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError())
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert init_integration.state is ConfigEntryState.LOADED
    mock_connection.for_unit(1).fail_requests(None)
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT
    assert mock_get_unit.call_count == 1


async def test_other_subsystem_failing_keeps_climate_available(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A refused block the climate entity does not read leaves it available."""
    mock_connection.for_unit(1).fail_read(60, IllegalDataAddressError())
    await _poll(hass, freezer)
    assert "temperatures failed to refresh" in caplog.text
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT


async def test_control_subsystem_failing_makes_climate_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A refused control block hides the climate entity, others still answer."""
    mock_connection.for_unit(1).fail_read(0, IllegalDataAddressError())
    await _poll(hass, freezer)
    assert "control failed to refresh" in caplog.text
    assert "Error fetching" not in caplog.text
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_subsystem_failure_and_recovery_are_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A failing block is logged when it fails and when it answers again."""
    unit = mock_connection.for_unit(1)
    unit.fail_read(0, IllegalDataAddressError())
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert caplog.text.count("control failed to refresh") == 1
    assert "control is available again" not in caplog.text
    unit.fail_read(0, None)
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert caplog.text.count("control is available again") == 1
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT


async def test_every_subsystem_failing_is_an_update_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """When no block answers the entity goes unavailable."""
    unit = mock_connection.for_unit(1)
    for address in (0, 13, 21, 31, 46, 55, 60, 65, 81, 97):
        unit.fail_read(address, IllegalDataAddressError())
    await _poll(hass, freezer)
    assert "Error fetching INMBSMHI001R000 data" in caplog.text
    assert "failed to refresh, its entities" not in caplog.text
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_turn_on_and_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """Each action writes the power register and shows what the gateway took."""
    writes: list[WriteEvent] = []
    mock_connection.for_unit(1).on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT
    assert [(w.address, w.values[0]) for w in writes] == [(0, 0), (0, 1)]


@pytest.mark.parametrize("entry_options", [{CONF_HAS_VANE: False}])
async def test_unit_without_vane_has_no_swing(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """An entry set up without a vane offers no swing mode at all."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert ClimateEntityStateAttribute.SWING_MODE not in state.attributes
    assert ClimateEntityCapabilityAttribute.SWING_MODES not in state.attributes
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.SWING_MODE
    )
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "medium"


async def test_unreachable_indoor_unit_is_unavailable_then_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A gateway that lost its air conditioner answers, but the unit is gone."""
    unit = mock_connection.for_unit(1)
    unit.holding[11] = 65535
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    unit.holding[11] = 0
    await _poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT


@pytest.mark.parametrize(
    "error_code",
    [
        pytest.param(65535, id="unreachable"),
        pytest.param(65532, id="gateway_initialising"),
    ],
)
async def test_unreachable_indoor_unit_is_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
    error_code: int,
) -> None:
    """Losing the air conditioner and getting it back are each logged once."""
    unit = mock_connection.for_unit(1)
    unit.holding[11] = error_code
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert caplog.text.count("INMBSMHI001R000 air conditioner is unavailable") == 1
    assert "Error fetching" not in caplog.text
    assert "data recovered" not in caplog.text
    unit.holding[11] = 0
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert (
        caplog.text.count("Fetching INMBSMHI001R000 air conditioner data recovered")
        == 1
    )


async def test_silent_gateway_is_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A gateway that stops answering takes the air conditioner with it."""
    mock_connection.for_unit(1).fail_requests(ModbusTimeoutError())
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert caplog.text.count("Error fetching INMBSMHI001R000 data") == 1
    assert caplog.text.count("INMBSMHI001R000 air conditioner is unavailable") == 1
    mock_connection.for_unit(1).fail_requests(None)
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert caplog.text.count("Fetching INMBSMHI001R000 data recovered") == 1
    assert (
        caplog.text.count("Fetching INMBSMHI001R000 air conditioner data recovered")
        == 1
    )


async def test_temperature_format_follows_the_dip_switches(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_connection: MockModbusConnection,
) -> None:
    """A gateway switched to whole degrees is read and written in whole degrees."""
    unit = mock_connection.for_unit(1)
    for address, value in {4: 22, 5: 20, 23: 22, 24: 30, 25: 16}.items():
        unit.holding[address] = value
    await _poll(hass, freezer)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 20
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == 16
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == 30
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1
    writes: list[WriteEvent] = []
    unit.on_write(writes.append)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 24},
        blocking=True,
    )
    assert [(w.address, w.values[0]) for w in writes] == [(4, 24)]
