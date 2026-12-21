"""Test the duotecno climate platform."""

from unittest.mock import MagicMock

from duotecno.unit import SensUnit
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError

from .conftest import mock_unit, setup_units

ENTITY_ID = "climate.ground_floor_living"


def _thermostat(
    state: int, control_on: bool = True, working_mode: int = 0
) -> MagicMock:
    return mock_unit(
        SensUnit,
        1,
        "Living",
        get_cur_temp=20.5,
        get_target_temp=21.0,
        get_state=state,
        get_working_mode=working_mode,
        is_control_on=control_on,
        get_preset=0,
    )


@pytest.mark.parametrize(
    ("control_on", "state", "working_mode", "mode", "action", "modes"),
    [
        (True, 0, 0, HVACMode.HEAT, HVACAction.IDLE, [HVACMode.OFF, HVACMode.HEAT]),
        (True, 1, 1, HVACMode.HEAT, HVACAction.HEATING, [HVACMode.OFF, HVACMode.HEAT]),
        (
            True,
            2,
            2,
            HVACMode.COOL,
            HVACAction.COOLING,
            [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL],
        ),
        (
            True,
            0,
            2,
            HVACMode.COOL,
            HVACAction.IDLE,
            [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL],
        ),
        (False, 0, 0, HVACMode.OFF, HVACAction.OFF, [HVACMode.OFF, HVACMode.HEAT]),
    ],
)
async def test_modes(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    control_on: bool,
    state: int,
    working_mode: int,
    mode: HVACMode,
    action: HVACAction,
    modes: list[HVACMode],
) -> None:
    """Test an idle thermostat is not off, and cooling shows once seen."""
    await setup_units(
        hass,
        mock_config_entry,
        mock_get_units,
        _thermostat(state, control_on, working_mode),
    )

    climate = hass.states.get(ENTITY_ID)
    assert climate is not None
    assert climate.state == mode
    assert climate.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == action
    assert climate.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == modes


async def test_set_temperature(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the target temperature."""
    thermostat = _thermostat(0)
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 22.5},
        blocking=True,
    )
    thermostat.set_temp.assert_awaited_once_with(22.5)


async def test_remembers_cooling(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cool stays shown while idle, and offered once heating resumes."""
    thermostat = _thermostat(0)
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)
    update = thermostat.on_status_update.call_args.args[0]

    for state, mode, action, can_cool in (
        (0, HVACMode.HEAT, HVACAction.IDLE, False),
        (2, HVACMode.COOL, HVACAction.COOLING, True),
        (0, HVACMode.COOL, HVACAction.IDLE, True),
        (1, HVACMode.HEAT, HVACAction.HEATING, True),
        (0, HVACMode.HEAT, HVACAction.IDLE, True),
    ):
        thermostat.get_state.return_value = state
        await update()
        climate = hass.states.get(ENTITY_ID)
        assert climate is not None
        assert climate.state == mode
        assert climate.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == action
        modes = climate.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
        assert (HVACMode.COOL in modes) is can_cool


@pytest.mark.parametrize(
    ("control_on", "state", "working_mode"),
    [
        pytest.param(True, 2, 0, id="was-cooling"),
        pytest.param(True, 0, 2, id="set-to-cool"),
        pytest.param(False, 0, 2, id="set-to-cool-while-off"),
    ],
)
async def test_remembers_cooling_after_reload(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    control_on: bool,
    state: int,
    working_mode: int,
) -> None:
    """Test an idle cooling thermostat still shows and offers cool after a reload."""
    thermostat = _thermostat(state, control_on, working_mode)
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)
    thermostat.is_control_on.return_value = True
    thermostat.get_state.return_value = 0
    thermostat.get_working_mode.return_value = None
    await thermostat.on_status_update.call_args.args[0]()

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    climate = hass.states.get(ENTITY_ID)
    assert climate is not None
    assert climate.state == HVACMode.COOL
    assert (
        climate.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE
    )
    modes = climate.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    assert HVACMode.COOL in modes


async def test_restores_cooling_after_restart(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an idle thermostat shows and offers cool from the restored data."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY_ID, HVACMode.COOL),
                {"can_cool": True, "last_active_mode": HVACMode.COOL},
            )
        ],
    )
    thermostat = _thermostat(0)
    thermostat.get_working_mode.return_value = None
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)

    climate = hass.states.get(ENTITY_ID)
    assert climate is not None
    assert climate.state == HVACMode.COOL
    assert (
        climate.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE
    )
    assert climate.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
        HVACMode.COOL,
    ]


@pytest.mark.parametrize(
    ("hvac_mode", "command"),
    [(HVACMode.OFF, "turn_off"), (HVACMode.HEAT, "turn_on")],
)
async def test_set_hvac_mode(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    hvac_mode: HVACMode,
    command: str,
) -> None:
    """Test off switches the thermostat off, and its own mode switches it on."""
    thermostat = _thermostat(0, control_on=False)
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.HVAC_MODE: hvac_mode},
        blocking=True,
    )
    getattr(thermostat, command).assert_awaited_once_with()


async def test_set_other_hvac_mode(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test heat is refused on a thermostat set to cool."""
    thermostat = _thermostat(0, working_mode=2)
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "hvac_mode_on_thermostat"
    thermostat.turn_on.assert_not_called()


@pytest.mark.parametrize(
    ("service", "command"),
    [(ClimateService.TURN_ON, "turn_on"), (ClimateService.TURN_OFF, "turn_off")],
)
async def test_turn_on_off_cooling(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    command: str,
) -> None:
    """Test turn on and off work on a thermostat set to cool."""
    thermostat = _thermostat(0, control_on=False, working_mode=2)
    await setup_units(hass, mock_config_entry, mock_get_units, thermostat)

    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    getattr(thermostat, command).assert_awaited_once_with()
