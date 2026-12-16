"""Tests for home_connect climate entities."""

from collections.abc import Awaitable, Callable
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock

from aiohomeconnect.model import (
    ApplianceType,
    ArrayOfEvents,
    ArrayOfOptions,
    ArrayOfPrograms,
    ArrayOfSettings,
    Event,
    EventKey,
    EventMessage,
    EventType,
    GetSetting,
    HomeAppliance,
    Option,
    OptionKey,
    Program,
    ProgramDefinition,
    ProgramKey,
    SettingKey,
)
from aiohomeconnect.model.error import (
    ActiveProgramNotSetError,
    HomeConnectApiError,
    HomeConnectError,
    SelectedProgramNotSetError,
)
from aiohomeconnect.model.program import (
    EnumerateProgram,
    EnumerateProgramConstraints,
    Execution,
    ProgramDefinitionConstraints,
    ProgramDefinitionOption,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.home_connect.const import (
    BSH_POWER_ON,
    BSH_POWER_STANDBY,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.CLIMATE]


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_paired_depaired_devices_flow(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test device removal and re-addition on API events."""
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[
                ProgramDefinitionOption(
                    OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE,
                    "Enumeration",
                )
            ],
        )
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    assert device
    entity_entries = entity_registry.entities.get_entries_for_device_id(device.id)
    assert entity_entries

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.DEPAIRED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    assert not device
    for entity_entry in entity_entries:
        assert not entity_registry.async_get(entity_entry.entity_id)

    # Now that everything related to the device is removed, pair it again
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.PAIRED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    for entity_entry in entity_entries:
        assert entity_registry.async_get(entity_entry.entity_id)


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_connected_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that devices reconnected.

    Specifically those devices whose settings, status, etc. could
    not be obtained while disconnected and once connected, the entities are added.
    """
    get_settings_original_mock = client.get_settings
    get_all_programs_mock = client.get_all_programs

    async def get_settings_side_effect(ha_id: str):
        if ha_id == appliance.ha_id:
            raise HomeConnectApiError(
                "SDK.Error.HomeAppliance.Connection.Initialization.Failed"
            )
        return await get_settings_original_mock.side_effect(ha_id)

    async def get_all_programs_side_effect(ha_id: str):
        if ha_id == appliance.ha_id:
            raise HomeConnectApiError(
                "SDK.Error.HomeAppliance.Connection.Initialization.Failed"
            )
        return await get_all_programs_mock.side_effect(ha_id)

    client.get_settings = AsyncMock(side_effect=get_settings_side_effect)
    client.get_all_programs = AsyncMock(side_effect=get_all_programs_side_effect)
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    client.get_settings = get_settings_original_mock
    client.get_all_programs = get_all_programs_mock

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, appliance.ha_id), config_entry.entry_id
    )
    assert device
    assert not entity_registry.async_get_entity_id(
        Platform.CLIMATE,
        DOMAIN,
        f"{appliance.ha_id}-air_conditioner",
    )

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(
        Platform.CLIMATE,
        DOMAIN,
        f"{appliance.ha_id}-air_conditioner",
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_climate_entity_availability(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test climate entity availability based on appliance connection."""
    entity_ids = [
        "climate.air_conditioner",
    ]
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state != STATE_UNAVAILABLE

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.DISCONNECTED,
                ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.CONNECTED,
                ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state
        assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    "program_keys",
    [
        [],
        [ProgramKey.LAUNDRY_CARE_DRYER_ANTI_SHRINK],
    ],
)
async def test_entity_not_added_if_no_air_conditioner_programs(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    program_keys: list[ProgramKey],
) -> None:
    """Test AC entity is not added without AC programs."""
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=program_key,
                raw_key=program_key.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_AND_START,
                ),
            )
            for program_key in program_keys
        ]
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert not entity_registry.async_get("climate.air_conditioner")


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_turn_on_off(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test turning the climate entity on and off.

    The test also checks that the entity state is updated accordingly.
    """
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = "climate.air_conditioner"

    state = hass.states.get(entity_id)
    assert state
    hvac_mode_state_while_turned_on = state.state
    assert hvac_mode_state_while_turned_on not in (HVACMode.OFF, STATE_UNKNOWN)

    for service, expected_setting_value, expected_state, call_count in (
        (ClimateService.TURN_OFF, BSH_POWER_STANDBY, HVACMode.OFF, 1),
        (ClimateService.TURN_ON, BSH_POWER_ON, hvac_mode_state_while_turned_on, 2),
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN, service, {"entity_id": entity_id}, True
        )
        await hass.async_block_till_done()

        client.set_setting.assert_awaited_with(
            appliance.ha_id,
            setting_key=SettingKey.BSH_COMMON_POWER_STATE,
            value=expected_setting_value,
        )
        assert client.set_setting.call_count == call_count
        assert hass.states.is_state(entity_id, expected_state)


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    ("service", "expected_error"),
    [
        (ClimateService.TURN_ON, r"Error.*turn.*on.*"),
        (ClimateService.TURN_OFF, r"Error.*turn.*off.*"),
    ],
)
async def test_turn_on_off_exception(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    service: str,
    expected_error: str,
) -> None:
    """Test Home Connect exception while turning the climate entity on and off."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.set_setting.side_effect = HomeConnectError("Test error")

    with pytest.raises(HomeAssistantError, match=expected_error):
        await hass.services.async_call(
            CLIMATE_DOMAIN, service, {"entity_id": "climate.air_conditioner"}, True
        )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    ("program_keys", "expected_hvac_modes"),
    [
        (
            [
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_COOL,
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_DRY,
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN,
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_HEAT,
            ],
            [
                HVACMode.AUTO,
                HVACMode.COOL,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
                HVACMode.HEAT,
            ],
        ),
        *[
            ([program_key], [hvac_mode])
            for program_key, hvac_mode in zip(
                [
                    ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                    ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_COOL,
                    ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_DRY,
                    ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN,
                    ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_HEAT,
                ],
                [
                    HVACMode.AUTO,
                    HVACMode.COOL,
                    HVACMode.DRY,
                    HVACMode.FAN_ONLY,
                    HVACMode.HEAT,
                ],
                strict=True,
            )
        ],
        (
            [
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_COOL,
                ProgramKey.LAUNDRY_CARE_DRYER_ANTI_SHRINK,
            ],
            [HVACMode.COOL],
        ),
    ],
)
async def test_hvac_modes_programs_mapping_and_functionality(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    expected_hvac_modes: list[HVACMode],
    program_keys: list[ProgramKey],
) -> None:
    """Test the HVAC modes to programs mapping."""
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=program_key,
                raw_key=program_key.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_AND_START,
                ),
            )
            for program_key in program_keys
        ]
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity = entity_registry.async_get("climate.air_conditioner")
    assert entity
    assert entity.capabilities
    assert entity.capabilities[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        *expected_hvac_modes,
        HVACMode.OFF,
    ]
    assert entity.supported_features & (
        ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            ClimateServiceArgument.HVAC_MODE: expected_hvac_modes[0],
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    client.start_program.assert_called_once_with(
        appliance.ha_id, program_key=program_keys[0]
    )
    assert hass.states.is_state(entity.entity_id, expected_hvac_modes[0])


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_set_hvac_mode_raises_home_assistant_error_on_api_errors(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that setting HVAC mode raises HomeAssistantError on API errors."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.start_program.side_effect = HomeConnectError("Test error")

    with pytest.raises(HomeAssistantError, match="Test error"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: "climate.air_conditioner",
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_hvac_mode_off_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test setting the HVAC mode to off."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: "climate.air_conditioner",
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    client.set_setting.assert_called_once_with(
        appliance.ha_id,
        setting_key=SettingKey.BSH_COMMON_POWER_STATE,
        value=BSH_POWER_STANDBY,
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_hvac_mode_off_exception(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test Home Connect exception while setting the HVAC mode to off."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.set_setting.side_effect = HomeConnectError("Test error")

    with pytest.raises(HomeAssistantError, match=r"Error.*turn.*off.*"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: "climate.air_conditioner",
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            blocking=True,
        )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_state_when_appliance_is_in_standby(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that when the appliance is in standby, the climate entity state is off."""
    client.get_settings = AsyncMock(
        return_value=ArrayOfSettings(
            [
                GetSetting(
                    SettingKey.BSH_COMMON_POWER_STATE,
                    SettingKey.BSH_COMMON_POWER_STATE.value,
                    BSH_POWER_STANDBY,
                )
            ]
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.states.is_state("climate.air_conditioner", HVACMode.OFF)


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_not_supported_functionality_if_not_power_setting(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test off HVAC mode and turn on/off unsupported without setting."""
    client.get_settings = AsyncMock(return_value=ArrayOfSettings([]))

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity = entity_registry.async_get("climate.air_conditioner")
    assert entity
    assert entity.capabilities
    assert entity.capabilities[ClimateEntityCapabilityAttribute.HVAC_MODES]
    assert (
        HVACMode.OFF
        not in entity.capabilities[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )
    assert not entity.supported_features & (
        ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    ("program_keys", "expected_preset_modes"),
    [
        (
            [
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_ACTIVE_CLEAN
            ],
            ["active_clean"],
        ),
        (
            [
                ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_ACTIVE_CLEAN,
                ProgramKey.LAUNDRY_CARE_DRYER_ANTI_SHRINK,
            ],
            ["active_clean"],
        ),
    ],
)
async def test_preset_modes_programs_mapping_and_functionality(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    program_keys: list[ProgramKey],
    expected_preset_modes: list[str],
) -> None:
    """Test the preset modes to programs mapping and functionality."""
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                raw_key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_AND_START,
                ),
            ),
            *[
                EnumerateProgram(
                    key=program_key,
                    raw_key=program_key.value,
                    constraints=EnumerateProgramConstraints(
                        execution=Execution.SELECT_AND_START,
                    ),
                )
                for program_key in program_keys
            ],
        ]
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity = entity_registry.async_get("climate.air_conditioner")
    assert entity
    assert entity.capabilities
    assert (
        entity.capabilities[ClimateEntityCapabilityAttribute.PRESET_MODES]
        == expected_preset_modes
    )
    state = hass.states.get(entity.entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.PRESET_MODE
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            ClimateServiceArgument.PRESET_MODE: expected_preset_modes[0],
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    client.start_program.assert_called_once_with(
        appliance.ha_id, program_key=program_keys[0]
    )
    entity_state = hass.states.get(entity.entity_id)
    assert entity_state
    assert (
        entity_state.attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == expected_preset_modes[0]
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_set_preset_mode_raises_home_assistant_error_on_api_errors(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that setting preset mode raises HomeAssistantError on API errors."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.start_program.side_effect = HomeConnectError("Test error")

    with pytest.raises(HomeAssistantError, match="Test error"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: "climate.air_conditioner",
                ClimateServiceArgument.PRESET_MODE: "active_clean",
            },
            blocking=True,
        )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    (
        "set_active_program_options_side_effect",
        "set_selected_program_options_side_effect",
        "called_mock_method",
    ),
    [
        (
            None,
            SelectedProgramNotSetError("error.key"),
            "set_active_program_option",
        ),
        (
            ActiveProgramNotSetError("error.key"),
            None,
            "set_selected_program_option",
        ),
    ],
)
@pytest.mark.parametrize(
    (
        "min_temperature",
        "expected_min_temperature",
        "max_temperature",
        "expected_max_temperature",
        "temperature_stepsize",
        "temperature_unit",
        "target_temperature",
        "expected_temperature_call",
    ),
    [
        (None, DEFAULT_MIN_TEMP, None, DEFAULT_MAX_TEMP, None, None, 20, 20),
        (None, DEFAULT_MIN_TEMP, None, DEFAULT_MAX_TEMP, None, "°C", 20, 20.0),
        (None, DEFAULT_MIN_TEMP, None, DEFAULT_MAX_TEMP, None, "°F", 20, 68.0),
        (16, 16, 30, 30, 1, "°C", 20, 20.0),
        (15.5, 15.5, 25.5, 25.5, 0.5, "°C", 20.5, 20.5),
        (20, -6.7, 80, 26.7, 1, "°F", 20, 68.0),
    ],
)
async def test_set_temperature_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    min_temperature: float | None,
    expected_min_temperature: float | None,
    max_temperature: float | None,
    expected_max_temperature: float | None,
    temperature_stepsize: float | None,
    temperature_unit: str | None,
    target_temperature: float,
    expected_temperature_call: float,
    appliance: HomeAppliance,
    set_active_program_options_side_effect: ActiveProgramNotSetError | None,
    set_selected_program_options_side_effect: SelectedProgramNotSetError | None,
    called_mock_method: str,
) -> None:
    """Test temperature option functionality."""
    entity_id = "climate.air_conditioner"
    option_key = OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE
    if set_active_program_options_side_effect:
        client.set_active_program_option.side_effect = (
            set_active_program_options_side_effect
        )
    else:
        assert set_selected_program_options_side_effect
        client.set_selected_program_option.side_effect = (
            set_selected_program_options_side_effect
        )
    called_mock: AsyncMock = getattr(client, called_mock_method)
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    option_key,
                    "Double",
                    unit=temperature_unit,
                    constraints=ProgramDefinitionConstraints(
                        min=min_temperature,
                        max=max_temperature,
                        step_size=temperature_stepsize,
                    ),
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        entity_state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP]
        == expected_min_temperature
    )
    assert (
        entity_state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP]
        == expected_max_temperature
    )
    assert (
        entity_state.attributes.get(ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP)
        == temperature_stepsize
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TEMPERATURE: target_temperature,
        },
    )
    await hass.async_block_till_done()

    called_mock.assert_called_once_with(
        appliance.ha_id, option_key=option_key, value=expected_temperature_call
    )
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        entity_state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == target_temperature
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_set_temperature_raises_home_assistant_error_on_api_errors(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that setting a temperature raises HomeAssistantError on API errors."""
    entity_id = "climate.air_conditioner"
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE,
                    "Double",
                    unit="°C",
                    constraints=ProgramDefinitionConstraints(
                        min=16.0,
                        max=30.0,
                        step_size=1,
                    ),
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.set_active_program_option.side_effect = HomeConnectError("Test error")
    with pytest.raises(HomeAssistantError, match="Test error"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.TEMPERATURE: 20.0,
            },
            blocking=True,
        )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_temperature_feature_supported(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that temperature feature is supported depending on the temperature option availability."""
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE,
                    "Double",
                    unit="°C",
                    constraints=ProgramDefinitionConstraints(
                        min=16.0,
                        max=30.0,
                        step_size=1,
                    ),
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = "climate.air_conditioner"
    state = hass.states.get(entity_id)
    assert state

    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    )

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[],
        )
    )
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                            raw_key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.UNKNOWN.value,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_no_issue_with_null_temperature(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that there is no issue when the temperature option returns a null value.

    Because this test does not contain any event, the option getter will be None,
    and therefore the temperature will be None.
    """
    entity_id = "climate.air_conditioner"
    option_key = OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    option_key,
                    "Double",
                    unit="°C",
                    constraints=ProgramDefinitionConstraints(
                        min=16.0,
                        max=30.0,
                        step_size=1,
                    ),
                )
            ],
        )
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    (
        "set_active_program_options_side_effect",
        "set_selected_program_options_side_effect",
        "called_mock_method",
    ),
    [
        (
            None,
            SelectedProgramNotSetError("error.key"),
            "set_active_program_option",
        ),
        (
            ActiveProgramNotSetError("error.key"),
            None,
            "set_selected_program_option",
        ),
    ],
)
@pytest.mark.parametrize(
    ("allowed_values", "expected_fan_modes"),
    [
        (
            None,
            [FAN_AUTO, "manual"],
        ),
        (
            [
                "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
                "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Manual",
            ],
            [FAN_AUTO, "manual"],
        ),
        (
            [
                "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
            ],
            [FAN_AUTO],
        ),
        (
            [
                "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Manual",
                "A.Non.Documented.Option",
            ],
            ["manual"],
        ),
    ],
)
async def test_fan_mode_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    allowed_values: list[str | None] | None,
    expected_fan_modes: list[str],
    appliance: HomeAppliance,
    set_active_program_options_side_effect: ActiveProgramNotSetError | None,
    set_selected_program_options_side_effect: SelectedProgramNotSetError | None,
    called_mock_method: str,
) -> None:
    """Test options functionality."""
    entity_id = "climate.air_conditioner"
    option_key = (
        OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE
    )
    if set_active_program_options_side_effect:
        client.set_active_program_option.side_effect = (
            set_active_program_options_side_effect
        )
    else:
        assert set_selected_program_options_side_effect
        client.set_selected_program_option.side_effect = (
            set_selected_program_options_side_effect
        )
    called_mock: AsyncMock = getattr(client, called_mock_method)
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    option_key,
                    "Enumeration",
                    constraints=ProgramDefinitionConstraints(
                        allowed_values=allowed_values
                    ),
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        entity_state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
        == expected_fan_modes
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.FAN_MODE: expected_fan_modes[0],
        },
    )
    await hass.async_block_till_done()

    called_mock.assert_called_once_with(
        appliance.ha_id,
        option_key=option_key,
        value=allowed_values[0]
        if allowed_values
        else (
            "HeatingVentilationAirConditioning"
            ".AirConditioner.EnumType.FanSpeedMode.Automatic"
        ),
    )
    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        entity_state.attributes[ClimateEntityStateAttribute.FAN_MODE]
        == expected_fan_modes[0]
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_set_fan_mode_raises_home_assistant_error_on_api_errors(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that setting a fan mode raises HomeAssistantError on API errors."""
    entity_id = "climate.air_conditioner"
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
                    "Enumeration",
                    constraints=ProgramDefinitionConstraints(
                        allowed_values=[
                            "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
                            "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Manual",
                        ]
                    ),
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.set_active_program_option.side_effect = HomeConnectError("Test error")
    with pytest.raises(HomeAssistantError, match="Test error"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.FAN_MODE: FAN_AUTO,
            },
            blocking=True,
        )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_fan_mode_feature_supported(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test fan feature support based on fan speed mode option."""
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[
                ProgramDefinitionOption(
                    OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
                    "Enumeration",
                    constraints=ProgramDefinitionConstraints(
                        allowed_values=[
                            "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
                            "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Manual",
                        ]
                    ),
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = "climate.air_conditioner"
    state = hass.states.get(entity_id)
    assert state

    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.FAN_MODE
    )

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[],
        )
    )
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                            raw_key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.UNKNOWN.value,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.FAN_MODE
    )


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
@pytest.mark.parametrize(
    "program_keys",
    [
        [ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO],
        [
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            ProgramKey.LAUNDRY_CARE_DRYER_ANTI_SHRINK,
        ],
    ],
)
async def test_preset_mode_feature_not_supported_on_missing_active_clean(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    program_keys: list[ProgramKey],
) -> None:
    """Test preset modes not supported if active clean program missing."""
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=program_key,
                raw_key=program_key.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_AND_START,
                ),
            )
            for program_key in program_keys
        ]
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("climate.air_conditioner")
    assert state
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.PRESET_MODE
    )


@pytest.mark.parametrize("get_all_programs_arg", ["active", "selected"])
@pytest.mark.parametrize(
    (
        "option",
        "option_data",
        "option_definition",
        "feature",
        "service",
        "service_data_args",
        "expected_call_value",
        "state_attribute",
        "new_value",
        "expected_state_attribute_value",
        "attributes_to_check",
    ),
    [
        (
            OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
            Option(
                key=OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
                value="HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
            ),
            ProgramDefinitionOption(
                OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
                "Enumeration",
                constraints=ProgramDefinitionConstraints(
                    allowed_values=[
                        "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
                    ]
                ),
            ),
            ClimateEntityFeature.FAN_MODE,
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: FAN_AUTO},
            "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
            ClimateEntityStateAttribute.FAN_MODE,
            "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Manual",
            "manual",
            {ClimateEntityStateAttribute.FAN_MODES: ["auto"]},
        ),
        (
            OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE,
            Option(
                key=OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE,
                value=20.0,
                unit="°C",
            ),
            ProgramDefinitionOption(
                OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_SETPOINT_TEMPERATURE,
                "Double",
                unit="°C",
                constraints=ProgramDefinitionConstraints(
                    min=16.0,
                    max=30.0,
                    step_size=1,
                ),
            ),
            ClimateEntityFeature.TARGET_TEMPERATURE,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20.0},
            20.0,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE,
            22.0,
            22.0,
            {},
        ),
    ],
    ids=["fan_speed_mode", "setpoint_temperature"],
)
@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_options_features_available_non_writable(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    get_all_programs_arg: Literal["active", "selected"],
    option: OptionKey,
    option_data: Option,
    option_definition: ProgramDefinitionOption,
    feature: ClimateEntityFeature,
    service: str,
    service_data_args: dict[str, Any],
    expected_call_value: Any,
    state_attribute: str,
    new_value: Any,
    expected_state_attribute_value: Any,
    attributes_to_check: dict[str, Any],
) -> None:
    """Test that option enters in read-only mode when is not listed in available program.

    The feature is still there because is listed as selected/active program option,
    but because is not listed in available program options, it cannot be set.
    """
    entity_id = "climate.air_conditioner"
    options = [option_data]
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                raw_key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_AND_START,
                ),
            ),
        ],
        **{
            get_all_programs_arg: Program(
                key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                options=options,
            )
        },
    )
    client.get_active_program_options = client.get_selected_program_options = AsyncMock(
        return_value=ArrayOfOptions(options)
    )
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[option_definition],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.SUPPORTED_FEATURES] & feature

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: entity_id,
            **service_data_args,
        },
        blocking=True,
    )

    client.set_active_program_option.assert_awaited_once_with(
        appliance.ha_id,
        option_key=option,
        value=expected_call_value,
    )

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
            options=[],
        )
    )
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                            raw_key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO.value,
                        ),
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[ClimateEntityStateAttribute.SUPPORTED_FEATURES] & feature
    assert state.attributes[state_attribute] != expected_state_attribute_value
    for attr, expected_value in attributes_to_check.items():
        assert state.attributes[attr] == expected_value

    client.set_active_program_option.reset_mock()
    with pytest.raises(HomeAssistantError, match=r"Option.*cannot be set"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: entity_id,
                **service_data_args,
            },
            blocking=True,
        )
    client.set_active_program_option.assert_not_awaited()

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=option,
                            raw_key=option.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=new_value,
                        ),
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[state_attribute] == expected_state_attribute_value


@pytest.mark.parametrize("appliance", [ApplianceType.AIR_CONDITIONER], indirect=True)
async def test_options_features_error_obtaining_available_program(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test exposed fan modes when cannot get options constraints.

    The entity should expose all the fan modes by default.
    Setting the option should be also possible.
    """
    entity_id = "climate.air_conditioner"
    client.get_available_program.side_effect = HomeConnectError("error.key")
    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            [
                EnumerateProgram(
                    key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                    raw_key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                )
            ],
            Program(
                key=ProgramKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_AUTO,
                options=[
                    Option(
                        OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
                        "HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Automatic",
                    )
                ],
            ),
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state
    assert set(state.attributes[ClimateEntityStateAttribute.FAN_MODES]) == {
        "auto",
        "manual",
    }

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.FAN_MODE: "manual",
        },
        blocking=True,
    )

    client.set_active_program_option.assert_awaited_once_with(
        appliance.ha_id,
        option_key=OptionKey.HEATING_VENTILATION_AIR_CONDITIONING_AIR_CONDITIONER_FAN_SPEED_MODE,
        value="HeatingVentilationAirConditioning.AirConditioner.EnumType.FanSpeedMode.Manual",
    )
