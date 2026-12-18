"""Tests for home_connect select entities."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

from aiohomeconnect.model import (
    ApplianceType,
    ArrayOfEvents,
    ArrayOfPrograms,
    ArrayOfSettings,
    Event,
    EventKey,
    EventMessage,
    EventType,
    GetSetting,
    HomeAppliance,
    OptionKey,
    ProgramDefinition,
    ProgramKey,
    SettingKey,
)
from aiohomeconnect.model.error import (
    ActiveProgramNotSetError,
    HomeConnectApiError,
    HomeConnectError,
    NoProgramActiveError,
    NoProgramSelectedError,
    SelectedProgramNotSetError,
    TooManyRequestsError,
    UnauthorizedError,
)
from aiohomeconnect.model.program import (
    EnumerateProgram,
    EnumerateProgramConstraints,
    Execution,
    Option,
    Program,
    ProgramDefinitionConstraints,
    ProgramDefinitionOption,
)
from aiohomeconnect.model.setting import SettingConstraints
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.home_connect.const import DOMAIN
from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.SELECT]


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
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

    # Now that all everything related to the device is removed, pair it again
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


@pytest.mark.parametrize(
    ("appliance", "keys_to_check"),
    [
        (
            ApplianceType.HOOD,
            (
                EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
                SettingKey.COOKING_HOOD_COLOR_TEMPERATURE,
            ),
        )
    ],
    indirect=["appliance"],
)
async def test_connected_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    keys_to_check: tuple,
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
    for key in keys_to_check:
        assert not entity_registry.async_get_entity_id(
            Platform.SELECT,
            DOMAIN,
            f"{appliance.ha_id}-{key}",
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

    for key in keys_to_check:
        assert entity_registry.async_get_entity_id(
            Platform.SELECT,
            DOMAIN,
            f"{appliance.ha_id}-{key}",
        )


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_select_entity_availability(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test select entities availability based on appliance connection."""
    entity_ids = ["select.washer_active_program", "select.washer_temperature"]
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[
                ProgramDefinitionOption(
                    OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE, "Boolean"
                )
            ],
        )
    )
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


async def test_filter_programs(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test select that only right programs are shown."""
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                raw_key=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_ONLY,
                ),
            ),
            EnumerateProgram(
                key=ProgramKey.UNKNOWN,
                raw_key="an unknown program",
            ),
            EnumerateProgram(
                key=ProgramKey.DISHCARE_DISHWASHER_QUICK_45,
                raw_key=ProgramKey.DISHCARE_DISHWASHER_QUICK_45.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.START_ONLY,
                ),
            ),
            EnumerateProgram(
                key=ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                raw_key=ProgramKey.DISHCARE_DISHWASHER_AUTO_1.value,
                constraints=EnumerateProgramConstraints(
                    execution=Execution.SELECT_AND_START,
                ),
            ),
        ]
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity = entity_registry.async_get("select.dishwasher_selected_program")
    assert entity
    assert entity.capabilities
    assert entity.capabilities[SelectEntityCapabilityAttribute.OPTIONS] == [
        "dishcare_dishwasher_program_eco_50",
        "dishcare_dishwasher_program_auto_1",
    ]

    entity = entity_registry.async_get("select.dishwasher_active_program")
    assert entity
    assert entity.capabilities
    assert entity.capabilities[SelectEntityCapabilityAttribute.OPTIONS] == [
        "dishcare_dishwasher_program_quick_45",
        "dishcare_dishwasher_program_auto_1",
    ]


@pytest.mark.parametrize(
    (
        "appliance",
        "entity_id",
        "expected_initial_state",
        "mock_method",
        "program_key",
        "program_to_set",
        "event_key",
    ),
    [
        (
            ApplianceType.DISHWASHER,
            "select.dishwasher_selected_program",
            "dishcare_dishwasher_program_auto_1",
            "set_selected_program",
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            "dishcare_dishwasher_program_eco_50",
            EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
        ),
        (
            ApplianceType.DISHWASHER,
            "select.dishwasher_active_program",
            "dishcare_dishwasher_program_auto_1",
            "start_program",
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            "dishcare_dishwasher_program_eco_50",
            EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
        ),
    ],
    indirect=["appliance"],
)
@pytest.mark.parametrize("program_value", ["A not known program", None])
async def test_select_program_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    expected_initial_state: str,
    mock_method: str,
    program_key: ProgramKey,
    program_to_set: str,
    event_key: EventKey,
    program_value: str,
) -> None:
    """Test select functionality."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.states.is_state(entity_id, expected_initial_state)
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: program_to_set,
        },
    )
    await hass.async_block_till_done()
    getattr(client, mock_method).assert_awaited_once_with(
        appliance.ha_id, program_key=program_key
    )
    assert hass.states.is_state(entity_id, program_to_set)

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=program_value,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, STATE_UNKNOWN)


@pytest.mark.parametrize(
    ("entity_id", "client_method"),
    [
        (
            "select.dishwasher_active_program",
            "get_active_program",
        ),
        (
            "select.dishwasher_selected_program",
            "get_selected_program",
        ),
    ],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_program_select_async_update(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    client_method: str,
) -> None:
    """Test manual updates fetch the active or selected program."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    setattr(
        client,
        client_method,
        method := AsyncMock(
            return_value=Program(key=ProgramKey.DISHCARE_DISHWASHER_ECO_50)
        ),
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    method.assert_awaited_once_with(appliance.ha_id)
    assert hass.states.is_state(entity_id, "dishcare_dishwasher_program_eco_50")


@pytest.mark.parametrize("platforms", [[Platform.SELECT, Platform.SWITCH]])
@pytest.mark.parametrize(
    ("updated_program", "options_program_key"),
    [
        (
            Program(
                key=ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
        ),
        (
            Program(
                key=ProgramKey.BSH_COMMON_FAVORITE_001,
                options=[
                    Option(
                        OptionKey.BSH_COMMON_BASE_PROGRAM,
                        ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                    ),
                    Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True),
                ],
            ),
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
        ),
    ],
    ids=["program", "favorite program"],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_program_select_async_update_refreshes_options(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    updated_program: Program,
    options_program_key: ProgramKey,
) -> None:
    """Test manual program updates refresh the available options."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    entity_id = "select.dishwasher_active_program"
    option_entity_id = "switch.dishwasher_half_load"
    assert not hass.states.get(option_entity_id)

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            options_program_key,
            options=[
                ProgramDefinitionOption(
                    OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=False),
                )
            ],
        )
    )
    client.get_active_program = AsyncMock(return_value=updated_program)

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    client.get_available_program.assert_awaited_once_with(
        appliance.ha_id, program_key=options_program_key
    )
    assert hass.states.is_state(option_entity_id, STATE_ON)


@pytest.mark.parametrize("platforms", [[Platform.SELECT, Platform.SWITCH]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_selected_program_async_update_keeps_active_program_options(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test selected program updates do not replace options for an active program."""
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            options=[
                ProgramDefinitionOption(
                    OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=False),
                )
            ],
        )
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    option_entity_id = "switch.dishwasher_half_load"
    assert hass.states.get(option_entity_id)

    client.get_available_program = AsyncMock()
    client.get_selected_program = AsyncMock(
        return_value=Program(key=ProgramKey.DISHCARE_DISHWASHER_ECO_50)
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: "select.dishwasher_selected_program"},
        blocking=True,
    )
    await hass.async_block_till_done()

    client.get_available_program.assert_not_awaited()
    option_state = hass.states.get(option_entity_id)
    assert option_state
    assert option_state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("platforms", [[Platform.SELECT, Platform.SWITCH]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("active_program", "entity_id", "client_method", "program_key", "expected_state"),
    [
        pytest.param(
            Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            "select.dishwasher_active_program",
            "get_active_program",
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            STATE_OFF,
            id="active-program-unchanged",
        ),
        pytest.param(
            Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            "select.dishwasher_active_program",
            "get_active_program",
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            STATE_OFF,
            id="active-program-changed",
        ),
        pytest.param(
            None,
            "select.dishwasher_selected_program",
            "get_selected_program",
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            STATE_OFF,
            id="selected-program-without-active",
        ),
        pytest.param(
            Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            "select.dishwasher_selected_program",
            "get_selected_program",
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            STATE_ON,
            id="selected-program-with-active",
        ),
    ],
)
async def test_program_select_async_update_option_values(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    active_program: Program | None,
    entity_id: str,
    client_method: str,
    program_key: ProgramKey,
    expected_state: str,
) -> None:
    """Test manual program updates apply option values for the relevant program."""
    option_key = OptionKey.DISHCARE_DISHWASHER_HALF_LOAD
    option_entity_id = "switch.dishwasher_half_load"
    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            [
                EnumerateProgram(
                    ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                    ProgramKey.DISHCARE_DISHWASHER_AUTO_1.value,
                ),
                EnumerateProgram(
                    ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                    ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                ),
            ],
            active=active_program,
            selected=Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(option_key, True)],
            ),
        )
    )
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            options=[
                ProgramDefinitionOption(
                    option_key,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=True),
                )
            ],
        )
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})
    assert hass.states.is_state(option_entity_id, STATE_ON)

    setattr(
        client,
        client_method,
        AsyncMock(
            return_value=Program(
                program_key,
                options=[Option(option_key, False)],
            )
        ),
    )
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.is_state(option_entity_id, expected_state)


@pytest.mark.parametrize("platforms", [[Platform.SELECT, Platform.SWITCH]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_active_program_async_update_refreshes_selected_options_when_empty(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test active program updates fall back to selected program options."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            options=[
                ProgramDefinitionOption(
                    OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=False),
                )
            ],
        )
    )
    client.get_active_program = AsyncMock(
        side_effect=NoProgramActiveError("no active program")
    )

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: "select.dishwasher_active_program"},
        blocking=True,
    )
    await hass.async_block_till_done()

    client.get_available_program.assert_awaited_once_with(
        appliance.ha_id, program_key=ProgramKey.DISHCARE_DISHWASHER_AUTO_1
    )
    assert hass.states.get("switch.dishwasher_half_load")


@pytest.mark.parametrize("platforms", [[Platform.SELECT, Platform.SWITCH]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    (
        "initial_active_program",
        "initial_selected_program",
        "entity_id",
        "client_method",
        "updated_program",
        "program_error",
    ),
    [
        pytest.param(
            Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            Program(ProgramKey.DISHCARE_DISHWASHER_ECO_50),
            "select.dishwasher_active_program",
            "get_active_program",
            Program(ProgramKey.DISHCARE_DISHWASHER_ECO_50),
            None,
            id="active-program",
        ),
        pytest.param(
            Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            Program(ProgramKey.DISHCARE_DISHWASHER_ECO_50),
            "select.dishwasher_active_program",
            "get_active_program",
            None,
            NoProgramActiveError("no active program"),
            id="selected-program-fallback",
        ),
        pytest.param(
            None,
            Program(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[Option(OptionKey.DISHCARE_DISHWASHER_HALF_LOAD, True)],
            ),
            "select.dishwasher_selected_program",
            "get_selected_program",
            Program(ProgramKey.DISHCARE_DISHWASHER_ECO_50),
            None,
            id="selected-program",
        ),
    ],
)
@pytest.mark.parametrize(
    ("error", "expected_reauth_flows"),
    [
        pytest.param(HomeConnectError("error.key"), 0, id="api-error"),
        pytest.param(UnauthorizedError("unauthorized"), 1, id="unauthorized"),
        pytest.param(
            TooManyRequestsError("rate-limit-error", retry_after=0), 0, id="rate-limit"
        ),
    ],
)
async def test_program_select_async_update_option_definitions_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    caplog: pytest.LogCaptureFixture,
    initial_active_program: Program | None,
    initial_selected_program: Program,
    entity_id: str,
    client_method: str,
    updated_program: Program | None,
    program_error: NoProgramActiveError | None,
    error: HomeConnectError,
    expected_reauth_flows: int,
) -> None:
    """Test option definitions are retained and retried after an update error."""
    option_entity_id = "switch.dishwasher_half_load"
    option_key = OptionKey.DISHCARE_DISHWASHER_HALF_LOAD
    program_key = ProgramKey.DISHCARE_DISHWASHER_ECO_50
    program_definition = ProgramDefinition(
        program_key,
        options=[
            ProgramDefinitionOption(
                option_key,
                "Boolean",
                constraints=ProgramDefinitionConstraints(default=True),
            )
        ],
    )
    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            [
                EnumerateProgram(
                    ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                    ProgramKey.DISHCARE_DISHWASHER_AUTO_1.value,
                ),
                EnumerateProgram(program_key, program_key.value),
            ],
            active=initial_active_program,
            selected=initial_selected_program,
        )
    )
    client.get_available_program = AsyncMock(return_value=program_definition)
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})
    assert hass.states.is_state(option_entity_id, STATE_ON)

    setattr(
        client,
        client_method,
        AsyncMock(return_value=updated_program, side_effect=program_error),
    )
    client.get_available_program = AsyncMock(side_effect=[error, program_definition])

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert any(
        record.exc_info and record.exc_info[1].__cause__ is error
        for record in caplog.records
    )
    assert hass.states.is_state(option_entity_id, STATE_ON)
    assert len(hass.config_entries.flow.async_progress()) == expected_reauth_flows

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert client.get_available_program.await_count == 2
    client.get_available_program.assert_awaited_with(
        appliance.ha_id, program_key=program_key
    )
    assert hass.states.is_state(option_entity_id, STATE_ON)


@pytest.mark.parametrize(
    ("entity_id", "client_method", "error"),
    [
        (
            "select.dishwasher_active_program",
            "get_active_program",
            NoProgramActiveError("no active program"),
        ),
        (
            "select.dishwasher_selected_program",
            "get_selected_program",
            NoProgramSelectedError("no selected program"),
        ),
    ],
    ids=["no active program", "no selected program"],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_program_select_async_update_without_program(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    client_method: str,
    error: HomeConnectError,
) -> None:
    """Test manual updates set the program state to unknown when no program exists."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    method = AsyncMock(side_effect=error)
    setattr(client, client_method, method)

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    method.assert_awaited_once_with(appliance.ha_id)
    assert hass.states.is_state(entity_id, STATE_UNKNOWN)


@pytest.mark.parametrize(
    ("entity_id", "client_method"),
    [
        ("select.dishwasher_active_program", "get_active_program"),
        ("select.dishwasher_selected_program", "get_selected_program"),
    ],
    ids=["active program", "selected program"],
)
@pytest.mark.parametrize(
    ("options", "expected_state"),
    [
        (None, STATE_UNKNOWN),
        (
            [
                Option(
                    OptionKey.BSH_COMMON_BASE_PROGRAM,
                    ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                )
            ],
            "dishcare_dishwasher_program_eco_50",
        ),
    ],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_program_select_async_update_favorite_program(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    client_method: str,
    options: list[Option] | None,
    expected_state: str,
) -> None:
    """Test manual updates resolve favorite programs to their base program."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    assert not hass.states.is_state(entity_id, expected_state)

    method = AsyncMock(
        return_value=Program(key=ProgramKey.BSH_COMMON_FAVORITE_001, options=options)
    )
    setattr(client, client_method, method)

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    method.assert_awaited_once_with(appliance.ha_id)
    assert hass.states.is_state(entity_id, expected_state)


@pytest.mark.parametrize(
    ("entity_id", "client_method"),
    [
        ("select.dishwasher_active_program", "get_active_program"),
        ("select.dishwasher_selected_program", "get_selected_program"),
    ],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_program_select_async_update_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    caplog: pytest.LogCaptureFixture,
    entity_id: str,
    client_method: str,
) -> None:
    """Test API errors while updating a program select are translated."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    error = HomeConnectError("error.key")
    setattr(client, client_method, AsyncMock(side_effect=error))

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert f"Error fetching state of {entity_id}: {error}" in caplog.text


@pytest.mark.parametrize(
    ("entity_id", "client_method"),
    [
        ("select.dishwasher_active_program", "get_active_program"),
        ("select.dishwasher_selected_program", "get_selected_program"),
    ],
    ids=["active program", "selected program"],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_program_select_async_update_unauthorized_error_starts_reauth(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    client_method: str,
) -> None:
    """Test unauthorized program updates start reauthentication."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    method = AsyncMock(side_effect=UnauthorizedError("unauthorized"))
    setattr(client, client_method, method)

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    method.assert_awaited_once_with(appliance.ha_id)
    flows_in_progress = hass.config_entries.flow.async_progress()
    assert len(flows_in_progress) == 1
    assert flows_in_progress[0]["context"]["entry_id"] == config_entry.entry_id
    assert flows_in_progress[0]["context"]["source"] == "reauth"


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_disabled_program_select_async_update_does_not_fetch_data(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test manual updates do not fetch program data for a disabled select."""
    entity_id = "select.dishwasher_active_program"

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await async_setup_component(hass, HA_DOMAIN, {})

    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    client.get_active_program = AsyncMock()
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    client.get_active_program.assert_not_awaited()


@pytest.mark.parametrize(
    (
        "entity_id",
        "program_to_set",
        "mock_attr",
        "exception_match",
    ),
    [
        (
            "select.dishwasher_selected_program",
            "dishcare_dishwasher_program_eco_50",
            "set_selected_program",
            r"Error.*select.*program.*",
        ),
        (
            "select.dishwasher_active_program",
            "dishcare_dishwasher_program_eco_50",
            "start_program",
            r"Error.*start.*program.*",
        ),
    ],
)
async def test_select_exception_handling(
    hass: HomeAssistant,
    client_with_exception: MagicMock,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    config_entry: MockConfigEntry,
    entity_id: str,
    program_to_set: str,
    mock_attr: str,
    exception_match: str,
) -> None:
    """Test exception handling."""
    client_with_exception.get_all_programs.side_effect = None
    client_with_exception.get_all_programs.return_value = ArrayOfPrograms(
        [
            EnumerateProgram(
                key=ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                raw_key=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
            )
        ]
    )

    assert await integration_setup(client_with_exception)
    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.states.is_state(entity_id, STATE_UNKNOWN)

    # Assert that an exception is called.
    with pytest.raises(HomeConnectError):
        await getattr(client_with_exception, mock_attr)()

    with pytest.raises(HomeAssistantError, match=exception_match):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: program_to_set,
            },
            blocking=True,
        )
    assert getattr(client_with_exception, mock_attr).call_count == 2


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_programs_updated_on_connect(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that devices reconnected.

    Specifically those devices whose settings, status, etc. could
    not be obtained while disconnected and once connected, the entities are added.
    """
    get_all_programs_mock = client.get_all_programs

    returned_programs = (
        await get_all_programs_mock.side_effect(appliance.ha_id)
    ).programs
    assert len(returned_programs) > 1

    async def get_all_programs_side_effect(ha_id: str):
        if ha_id == appliance.ha_id:
            return ArrayOfPrograms(returned_programs[:1])
        return await get_all_programs_mock.side_effect(ha_id)

    client.get_all_programs = AsyncMock(side_effect=get_all_programs_side_effect)
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    client.get_all_programs = get_all_programs_mock

    state = hass.states.get("select.washer_active_program")
    assert state
    programs = state.attributes[SelectEntityCapabilityAttribute.OPTIONS]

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

    state = hass.states.get("select.washer_active_program")
    assert state
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] != programs
    assert len(state.attributes[SelectEntityCapabilityAttribute.OPTIONS]) > len(
        programs
    )


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
@pytest.mark.parametrize(
    (
        "entity_id",
        "setting_key",
        "expected_options",
        "value_to_set",
        "expected_value_call_arg",
    ),
    [
        (
            "select.hood_functional_light_color_temperature",
            SettingKey.COOKING_HOOD_COLOR_TEMPERATURE,
            {
                "cooking_hood_enum_type_color_temperature_warm",
                "cooking_hood_enum_type_color_temperature_neutral",
                "cooking_hood_enum_type_color_temperature_cold",
            },
            "cooking_hood_enum_type_color_temperature_neutral",
            "Cooking.Hood.EnumType.ColorTemperature.neutral",
        ),
        (
            "select.hood_ambient_light_color",
            SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR,
            {
                "b_s_h_common_enum_type_ambient_light_color_custom_color",
                *[str(i) for i in range(1, 100)],
            },
            "42",
            "BSH.Common.EnumType.AmbientLightColor.Color42",
        ),
    ],
)
async def test_select_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    setting_key: SettingKey,
    expected_options: set[str],
    value_to_set: str,
    expected_value_call_arg: str,
) -> None:
    """Test select functionality."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        set(entity_state.attributes[SelectEntityCapabilityAttribute.OPTIONS])
        == expected_options
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: value_to_set,
        },
    )
    await hass.async_block_till_done()

    client.set_setting.assert_called_once()
    assert client.set_setting.call_args.args == (appliance.ha_id,)
    assert client.set_setting.call_args.kwargs == {
        "setting_key": setting_key,
        "value": expected_value_call_arg,
    }
    assert hass.states.is_state(entity_id, value_to_set)


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
@pytest.mark.parametrize(
    (
        "entity_id",
        "test_setting_key",
        "allowed_values",
        "expected_options",
    ),
    [
        (
            "select.hood_ambient_light_color",
            SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR,
            [f"BSH.Common.EnumType.AmbientLightColor.Color{i}" for i in range(1, 50)],
            {str(i) for i in range(1, 50)},
        ),
        (
            "select.hood_ambient_light_color",
            SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR,
            [
                "A.Non.Documented.Option",
                "BSH.Common.EnumType.AmbientLightColor.Color42",
            ],
            {"42"},
        ),
    ],
)
async def test_fetch_allowed_values(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    test_setting_key: SettingKey,
    allowed_values: list[str | None],
    expected_options: set[str],
) -> None:
    """Test fetch allowed values."""
    original_get_setting_side_effect = client.get_setting

    async def get_setting_side_effect(
        ha_id: str, setting_key: SettingKey
    ) -> GetSetting:
        if ha_id != appliance.ha_id or setting_key != test_setting_key:
            return await original_get_setting_side_effect(ha_id, setting_key)
        return GetSetting(
            key=test_setting_key,
            raw_key=test_setting_key.value,
            value="",  # Not important
            constraints=SettingConstraints(
                allowed_values=allowed_values,
            ),
        )

    client.get_setting = AsyncMock(side_effect=get_setting_side_effect)

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        set(entity_state.attributes[SelectEntityCapabilityAttribute.OPTIONS])
        == expected_options
    )


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
@pytest.mark.parametrize(
    (
        "entity_id",
        "setting_key",
        "allowed_values",
        "expected_options",
    ),
    [
        (
            "select.hood_ambient_light_color",
            SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR,
            [f"BSH.Common.EnumType.AmbientLightColor.Color{i}" for i in range(50)],
            {str(i) for i in range(1, 50)},
        ),
    ],
)
async def test_fetch_allowed_values_after_rate_limit_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    setting_key: SettingKey,
    allowed_values: list[str | None],
    expected_options: set[str],
) -> None:
    """Test fetch allowed values."""

    def get_settings_side_effect(ha_id: str):
        if ha_id != appliance.ha_id:
            return ArrayOfSettings([])
        return ArrayOfSettings(
            [
                GetSetting(
                    key=setting_key,
                    raw_key=setting_key.value,
                    value="",  # Not important
                )
            ]
        )

    client.get_settings = AsyncMock(side_effect=get_settings_side_effect)
    client.get_setting = AsyncMock(
        side_effect=[
            TooManyRequestsError("error.key", retry_after=0),
            GetSetting(
                key=setting_key,
                raw_key=setting_key.value,
                value="",  # Not important
                constraints=SettingConstraints(
                    allowed_values=allowed_values,
                ),
            ),
        ]
    )

    assert await integration_setup(client)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    assert client.get_setting.call_count == 2

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        set(entity_state.attributes[SelectEntityCapabilityAttribute.OPTIONS])
        == expected_options
    )


@pytest.mark.parametrize("appliance", [ApplianceType.HOOD], indirect=True)
@pytest.mark.parametrize(
    (
        "entity_id",
        "setting_key",
        "exception",
        "expected_options",
    ),
    [
        (
            "select.hood_ambient_light_color",
            SettingKey.BSH_COMMON_AMBIENT_LIGHT_COLOR,
            HomeConnectError(),
            {
                "b_s_h_common_enum_type_ambient_light_color_custom_color",
                *{str(i) for i in range(1, 100)},
            },
        ),
    ],
)
async def test_default_values_after_fetch_allowed_values_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    entity_id: str,
    setting_key: SettingKey,
    exception: Exception,
    expected_options: set[str],
) -> None:
    """Test fetch allowed values."""

    def get_settings_side_effect(ha_id: str):
        if ha_id != appliance.ha_id:
            return ArrayOfSettings([])
        return ArrayOfSettings(
            [
                GetSetting(
                    key=setting_key,
                    raw_key=setting_key.value,
                    value="",  # Not important
                )
            ]
        )

    client.get_settings = AsyncMock(side_effect=get_settings_side_effect)
    client.get_setting = AsyncMock(side_effect=exception)

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert client.get_setting.call_count == 1

    entity_state = hass.states.get(entity_id)
    assert entity_state
    assert (
        set(entity_state.attributes[SelectEntityCapabilityAttribute.OPTIONS])
        == expected_options
    )


@pytest.mark.parametrize(
    ("entity_id", "setting_key", "allowed_value", "value_to_set", "mock_attr"),
    [
        (
            "select.hood_functional_light_color_temperature",
            SettingKey.COOKING_HOOD_COLOR_TEMPERATURE,
            "Cooking.Hood.EnumType.ColorTemperature.neutral",
            "cooking_hood_enum_type_color_temperature_neutral",
            "set_setting",
        ),
    ],
)
async def test_select_entity_error(
    hass: HomeAssistant,
    client_with_exception: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_id: str,
    setting_key: SettingKey,
    allowed_value: str,
    value_to_set: str,
    mock_attr: str,
) -> None:
    """Test select entity error."""
    client_with_exception.get_settings.side_effect = None
    client_with_exception.get_settings.return_value = ArrayOfSettings(
        [
            GetSetting(
                key=setting_key,
                raw_key=setting_key.value,
                value=value_to_set,
                constraints=SettingConstraints(allowed_values=[allowed_value]),
            )
        ]
    )
    assert await integration_setup(client_with_exception)
    assert config_entry.state is ConfigEntryState.LOADED

    with pytest.raises(HomeConnectError):
        await getattr(client_with_exception, mock_attr)()

    with pytest.raises(
        HomeAssistantError, match=r"Error.*assign.*value.*to.*setting.*"
    ):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: value_to_set,
            },
            blocking=True,
        )
    assert getattr(client_with_exception, mock_attr).call_count == 2


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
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
    ("entity_id", "option_key", "allowed_values", "expected_options"),
    [
        (
            "select.washer_temperature",
            OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE,
            None,
            {
                "laundry_care_washer_enum_type_temperature_cold",
                "laundry_care_washer_enum_type_temperature_g_c_20",
                "laundry_care_washer_enum_type_temperature_g_c_30",
                "laundry_care_washer_enum_type_temperature_g_c_40",
                "laundry_care_washer_enum_type_temperature_g_c_50",
                "laundry_care_washer_enum_type_temperature_g_c_60",
                "laundry_care_washer_enum_type_temperature_g_c_70",
                "laundry_care_washer_enum_type_temperature_g_c_80",
                "laundry_care_washer_enum_type_temperature_g_c_90",
                "laundry_care_washer_enum_type_temperature_ul_cold",
                "laundry_care_washer_enum_type_temperature_ul_warm",
                "laundry_care_washer_enum_type_temperature_ul_hot",
                "laundry_care_washer_enum_type_temperature_ul_extra_hot",
            },
        ),
        (
            "select.washer_temperature",
            OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE,
            [
                "LaundryCare.Washer.EnumType.Temperature.UlCold",
                "LaundryCare.Washer.EnumType.Temperature.UlWarm",
                "LaundryCare.Washer.EnumType.Temperature.UlHot",
                "LaundryCare.Washer.EnumType.Temperature.UlExtraHot",
            ],
            {
                "laundry_care_washer_enum_type_temperature_ul_cold",
                "laundry_care_washer_enum_type_temperature_ul_warm",
                "laundry_care_washer_enum_type_temperature_ul_hot",
                "laundry_care_washer_enum_type_temperature_ul_extra_hot",
            },
        ),
        (
            "select.washer_temperature",
            OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE,
            [
                "A.Non.Documented.Option",
                "LaundryCare.Washer.EnumType.Temperature.UlWarm",
            ],
            {
                "laundry_care_washer_enum_type_temperature_ul_warm",
            },
        ),
    ],
)
async def test_options_functionality(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    entity_id: str,
    option_key: OptionKey,
    allowed_values: list[str | None] | None,
    expected_options: set[str],
    appliance: HomeAppliance,
    set_active_program_options_side_effect: ActiveProgramNotSetError | None,
    set_selected_program_options_side_effect: SelectedProgramNotSetError | None,
    called_mock_method: str,
) -> None:
    """Test options functionality."""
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
            ProgramKey.UNKNOWN,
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
        set(entity_state.attributes[SelectEntityCapabilityAttribute.OPTIONS])
        == expected_options
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: "laundry_care_washer_enum_type_temperature_ul_warm",
        },
    )
    await hass.async_block_till_done()

    assert called_mock.called
    assert called_mock.call_args.args == (appliance.ha_id,)
    assert called_mock.call_args.kwargs == {
        "option_key": option_key,
        "value": "LaundryCare.Washer.EnumType.Temperature.UlWarm",
    }
    assert hass.states.is_state(
        entity_id, "laundry_care_washer_enum_type_temperature_ul_warm"
    )


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_options_unavailable_when_option_is_missing(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that option entities become unavailable when the option is missing."""
    entity_id = "select.washer_temperature"
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[
                ProgramDefinitionOption(
                    OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE, "Boolean"
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.LAUNDRY_CARE_WASHER_AUTO_30,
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
                            EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                            EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM.value,
                            0,
                            level="info",
                            handling="auto",
                            value=ProgramKey.LAUNDRY_CARE_WASHER_AUTO_30,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
@pytest.mark.parametrize(
    "event_key",
    [
        EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
        EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
    ],
)
async def test_options_available_when_program_is_null(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    event_key: EventKey,
) -> None:
    """Test that option entities still available when the active program becomes null.

    This can happen when the appliance starts or finish the program; the appliance first
    updates the non-null program, and then the null program value.
    This test ensures that the options defined by the non-null program are not removed
    from the coordinator and therefore, the entities remain available.
    """
    entity_id = "select.washer_temperature"
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[
                ProgramDefinitionOption(
                    OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE, "Enumeration"
                )
            ],
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            event_key,
                            event_key.value,
                            0,
                            level="info",
                            handling="auto",
                            value=None,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_restore_option_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test restoration of option entities when program options are missing.

    This test ensures that number entities representing options are restored
    to the entity registry and set to unavailable if the current available
    program does not include them, but they existed previously.
    """
    entity_id = "select.washer_temperature"
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.UNKNOWN,
            options=[],
        )
    )

    entity_registry.async_get_or_create(
        Platform.SELECT,
        DOMAIN,
        f"{appliance.ha_id}-{OptionKey.LAUNDRY_CARE_WASHER_TEMPERATURE}",
        suggested_object_id="washer_temperature",
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert not state.attributes.get(EntityStateAttribute.RESTORED)


async def test_favorite_001_program_not_exposed_as_option(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that favorite 001 program is not exposed as an option."""
    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            [
                EnumerateProgram(
                    key=ProgramKey.BSH_COMMON_FAVORITE_001,
                    raw_key=ProgramKey.BSH_COMMON_FAVORITE_001.value,
                    constraints=EnumerateProgramConstraints(
                        execution=Execution.SELECT_AND_START,
                    ),
                ),
            ]
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    entity_state = hass.states.get("select.dishwasher_selected_program")
    assert entity_state
    assert entity_state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == []


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("array_of_programs_param", "entity_id"),
    [
        ("active", "select.dishwasher_active_program"),
        ("selected", "select.dishwasher_selected_program"),
    ],
)
@pytest.mark.parametrize(
    ("options", "expected_state"),
    [
        (
            [
                Option(
                    OptionKey.BSH_COMMON_BASE_PROGRAM,
                    ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                )
            ],
            "dishcare_dishwasher_program_eco_50",
        ),
        (None, STATE_UNKNOWN),
    ],
)
async def test_use_base_program_on_favorite_program(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    array_of_programs_param: str,
    entity_id: str,
    options: list[Option] | None,
    expected_state: str,
) -> None:
    """Test that base program is used.

    Assert that when the favorite program is active/selected,
    use the base program if present to set the value of the entity;
    if not present, the state should be unknown.
    """
    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            programs=[
                EnumerateProgram(
                    key=ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                    raw_key=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                    constraints=EnumerateProgramConstraints(
                        execution=Execution.SELECT_AND_START,
                    ),
                ),
            ],
            **{
                array_of_programs_param: Program(
                    key=ProgramKey.BSH_COMMON_FAVORITE_001,
                    options=options,
                ),
            },
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.states.is_state(entity_id, expected_state)
