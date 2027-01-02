"""Select tests of Electrolux integration."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_appliance_id, merge_dict_recursive, setup_integration


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch("homeassistant.components.electrolux.PLATFORMS", [Platform.SELECT]):
        yield


@pytest.mark.usefixtures("appliances")
async def test_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the select."""
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "entity_id",
        "appliance_state",
    ),
    [
        (
            "tumble_dryer",
            "select.dryer_program",
            {},
        ),
    ],
)
@pytest.mark.parametrize(
    ("option", "commands"),
    [
        (
            "bed_linen_xl",
            [{"userSelections": {"programUID": "BED_LINEN_PLUS_PR_BEDDINGPLUS"}}],
        ),
        (
            "cotton",
            [{"userSelections": {"programUID": "COTTON_PR_COTTONS"}}],
        ),
        (
            "cotton_eco",
            [{"userSelections": {"programUID": "COTTON_PR_ENERGYSAVER"}}],
        ),
        (
            "refresh",
            [{"userSelections": {"programUID": "DRY_CLEANING_PR_REFRESH"}}],
        ),
        ("duvet", [{"userSelections": {"programUID": "DUVET_PR_DUVET"}}]),
        (
            "delicates",
            [{"userSelections": {"programUID": "EXTRA_DELICATE_PR_DELICATES"}}],
        ),
        ("denim", [{"userSelections": {"programUID": "JEANS_PR_DENIM"}}]),
        (
            "outdoor",
            [{"userSelections": {"programUID": "OUTD_PROOF_PR_OUTDOOR"}}],
        ),
        ("silk", [{"userSelections": {"programUID": "SILK_DRY_PR_SILK"}}]),
        ("sports", [{"userSelections": {"programUID": "SPORTS_PR_SPORT"}}]),
        (
            "synthetics",
            [{"userSelections": {"programUID": "SYNTHETIC_PR_SYNTHETICS"}}],
        ),
        (
            "drying_rack",
            [{"userSelections": {"programUID": "TIMEDRY_PR_DRYINGRACK"}}],
        ),
        (
            "mixed",
            [{"userSelections": {"programUID": "UNIVERSAL_PR_MIXEDPLUSNOTXL"}}],
        ),
        (
            "wool",
            [{"userSelections": {"programUID": "WOOL_GOLD_PR_WOOL"}}],
        ),
    ],
)
async def test_select_dryer_program(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    option: str,
    commands: list[dict[str, Any]],
) -> None:
    """Test dryer program commands."""

    await command_test(
        hass,
        appliances,
        appliance_fixture,
        mock_config_entry,
        entity_id,
        appliance_state,
        {SelectServiceArgument.OPTION: option},
        commands,
    )


@pytest.mark.parametrize("appliance_fixture", ["aeg_tumble_dryer"])
@pytest.mark.usefixtures("appliances")
async def test_select_aeg_dryer_programs_mapped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test every program of the AEG dryer maps to an option, the running one too."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("select.aeg_dryer_program")
    assert state
    assert state.state == "cotton_eco"
    assert "Unmapped Electrolux option" not in caplog.text


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "entity_id",
        "appliance_state",
    ),
    [
        (
            "aeg_tumble_dryer",
            "select.aeg_dryer_program",
            {"applianceState": "READY_TO_START"},
        ),
    ],
)
@pytest.mark.parametrize(
    ("option", "commands"),
    [
        (
            "bed_linen_xl",
            [{"userSelections": {"programUID": "BED_LINEN_PLUS_PR_BEDLINENPLUS"}}],
        ),
        (
            "business_shirt",
            [{"userSelections": {"programUID": "SHIRTS_PR_BUSINESSSHIRT"}}],
        ),
        (
            "cotton_eco",
            [{"userSelections": {"programUID": "COTTON_PR_COTTONSECO"}}],
        ),
    ],
)
async def test_select_aeg_dryer_program(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    option: str,
    commands: list[dict[str, Any]],
) -> None:
    """Test AEG dryer program commands."""

    await command_test(
        hass,
        appliances,
        appliance_fixture,
        mock_config_entry,
        entity_id,
        appliance_state,
        {SelectServiceArgument.OPTION: option},
        commands,
    )


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "entity_id",
        "appliance_state",
    ),
    [
        (
            "fenix_oven",
            "select.fenix_program",
            {},
        ),
    ],
)
@pytest.mark.parametrize(
    ("option", "commands"),
    [
        (
            "air_sous_vide",
            [{"program": "AIR_SOUS_VIDE"}],
        ),
        (
            "bottom",
            [{"program": "BOTTOM"}],
        ),
        (
            "grill",
            [{"program": "GRILL"}],
        ),
        (
            "turbo_grill",
            [{"program": "GRILL_FAN"}],
        ),
        (
            "pizza",
            [{"program": "PIZZA"}],
        ),
    ],
)
async def test_select_oven_program(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    option: str,
    commands: list[dict[str, Any]],
) -> None:
    """Test oven program commands."""

    await command_test(
        hass,
        appliances,
        appliance_fixture,
        mock_config_entry,
        entity_id,
        appliance_state,
        {SelectServiceArgument.OPTION: option},
        commands,
    )


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "entity_id",
        "appliance_state",
    ),
    [
        (
            "supex_structured_oven",
            "select.supex_oven_upper_cavity_program",
            {},
        ),
    ],
)
@pytest.mark.parametrize(
    ("option", "commands"),
    [
        (
            "bake",
            [{"upperOven": {"program": "BAKE"}}],
        ),
        (
            "broil",
            [{"upperOven": {"program": "BROIL"}}],
        ),
        (
            "true_fan",
            [{"upperOven": {"program": "TRUE_FAN"}}],
        ),
    ],
)
async def test_select_structured_oven_program(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    option: str,
    commands: list[dict[str, Any]],
) -> None:
    """Test structured oven program commands."""

    await command_test(
        hass,
        appliances,
        appliance_fixture,
        mock_config_entry,
        entity_id,
        appliance_state,
        {SelectServiceArgument.OPTION: option},
        commands,
    )


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "appliance_state",
    ),
    [
        (
            "peacock_hob",
            {},
        ),
    ],
)
@pytest.mark.parametrize(
    ("entity_id", "option", "commands"),
    [
        # fan speed tests
        (
            "select.peacock_hob_fan_level",
            "low",
            [{"hobHood": {"hobToHoodFanSpeed": "STEP_1"}}],
        ),
        (
            "select.peacock_hob_fan_level",
            "medium",
            [{"hobHood": {"hobToHoodFanSpeed": "STEP_2"}}],
        ),
        (
            "select.peacock_hob_fan_level",
            "high",
            [{"hobHood": {"hobToHoodFanSpeed": "STEP_3"}}],
        ),
        # hood state tests
        (
            "select.peacock_hob_hood_state",
            "auto",
            [{"hobHood": {"hobToHoodState": "AUTOMATIC"}}],
        ),
        (
            "select.peacock_hob_hood_state",
            "manual",
            [{"hobHood": {"hobToHoodState": "MANUAL"}}],
        ),
    ],
)
async def test_select_hob(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    option: str,
    commands: list[dict[str, Any]],
) -> None:
    """Test hob commands."""

    await command_test(
        hass,
        appliances,
        appliance_fixture,
        mock_config_entry,
        entity_id,
        appliance_state,
        {SelectServiceArgument.OPTION: option},
        commands,
    )


@pytest.mark.parametrize(
    (
        "appliance_fixture",
        "appliance_state",
    ),
    [
        (
            "hood",
            {},
        ),
    ],
)
@pytest.mark.parametrize(
    ("entity_id", "option", "commands"),
    [
        # fan level tests
        (
            "select.ceiling_hood_fan_level",
            "low",
            [{"hoodFanLevel": "STEP_1"}],
        ),
        (
            "select.ceiling_hood_fan_level",
            "medium",
            [{"hoodFanLevel": "STEP_2"}],
        ),
        (
            "select.ceiling_hood_fan_level",
            "high",
            [{"hoodFanLevel": "STEP_3"}],
        ),
    ],
)
async def test_select_hood(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    option: str,
    commands: list[dict[str, Any]],
) -> None:
    """Test hob commands."""

    await command_test(
        hass,
        appliances,
        appliance_fixture,
        mock_config_entry,
        entity_id,
        appliance_state,
        {SelectServiceArgument.OPTION: option},
        commands,
    )


async def command_test(
    hass: HomeAssistant,
    appliances: AsyncMock,
    appliance_fixture: str,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    appliance_state: dict[str, Any],
    data: dict[str, Any],
    commands: list[dict[str, Any]],
) -> None:
    """Test command."""

    appliance_id = get_appliance_id(appliance_fixture)

    state = await appliances.get_appliance_state(appliance_id)
    state.properties["reported"] = merge_dict_recursive(
        state.properties["reported"], appliance_state
    )

    appliances.get_appliance_state.side_effect = None
    appliances.get_appliance_state.return_value = state

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id} | data,
        blocking=True,
    )
    assert appliances.send_command.mock_calls == [
        call(appliance_id, command) for command in commands
    ]


UNMAPPED_OPTION_LOG = "Unmapped Electrolux option found for program: %s"


@pytest.mark.parametrize("appliance_fixture", ["supex_structured_oven"])
@pytest.mark.parametrize(
    "unmapped_program",
    [
        pytest.param("GUIDED_STEAM", id="supported_program"),
        pytest.param("ASSIST_BAGUETTE", id="unsupported_program"),
    ],
)
async def test_unmapped_program_logged_once(
    hass: HomeAssistant,
    appliances: AsyncMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    unmapped_program: str,
) -> None:
    """Test an unmapped program is logged once, not on every state update."""
    await setup_integration(hass, mock_config_entry)

    handle_event = appliances.add_listener.call_args.args[1]
    for _ in range(3):
        handle_event(
            {
                "applianceId": get_appliance_id("supex_structured_oven"),
                "property": "upperOven/program",
                "value": unmapped_program,
            }
        )
        await hass.async_block_till_done()

    assert caplog.text.count(UNMAPPED_OPTION_LOG % unmapped_program) == 1
    state = hass.states.get("select.supex_oven_upper_cavity_program")
    assert state is not None
    assert state.state == STATE_UNKNOWN
