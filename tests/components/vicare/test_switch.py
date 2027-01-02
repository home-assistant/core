"""Test ViCare switch."""

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareNotSupportedFeatureError,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.vicare.const import DEFAULT_CACHE_DURATION
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import MODULE, setup_integration
from .conftest import Fixture, MockPyViCare

VENTILATION_FIXTURES: list[Fixture] = [
    Fixture({"type:ventilation"}, "vicare/ViAir300F.json"),
    Fixture({"type:ventilation"}, "vicare/VitoPure.json"),
    Fixture({"type:heatpump"}, "vicare/Vitocal222G_Vitovent300W.json"),
]


async def setup_switch_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_vicare: MockPyViCare,
) -> None:
    """Set up the switch platform with the given mocked devices."""
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.SWITCH]),
    ):
        await setup_integration(hass, mock_config_entry)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    fixtures = [
        *VENTILATION_FIXTURES,
        Fixture({"type:heatpump"}, "vicare/Vitocal250A.json"),
    ]
    await setup_switch_platform(hass, mock_config_entry, MockPyViCare(fixtures))

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_switch_created_per_available_quickmode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that only quickmodes that can be switched get an entity."""
    await setup_switch_platform(
        hass, mock_config_entry, MockPyViCare(VENTILATION_FIXTURES)
    )

    assert set(hass.states.async_entity_ids(SWITCH_DOMAIN)) == {
        "switch.model0_boost",
        "switch.model0_silent",
        "switch.model1_boost",
        "switch.model1_silent",
        "switch.model2_intensive",
        "switch.model2_eco",
    }


async def test_switch_state_follows_quickmode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that an active quickmode is reported as on."""
    mock_vicare = MockPyViCare(VENTILATION_FIXTURES)
    activate_quickmode(mock_vicare, 2, "comfort")

    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    assert hass.states.get("switch.model2_intensive").state == STATE_ON
    assert hass.states.get("switch.model2_eco").state == STATE_OFF


async def test_turn_on_activates_quickmode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that turning the switch on activates the quickmode."""
    mock_vicare = MockPyViCare(VENTILATION_FIXTURES)
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: "switch.model2_intensive"},
        blocking=True,
    )

    device = mock_vicare.devices[2]
    device.service.setProperty.assert_called_once_with(
        device.accessor, "ventilation.quickmodes.comfort", "activate", {}
    )


async def test_turn_off_deactivates_quickmode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that turning the switch off deactivates the quickmode."""
    mock_vicare = MockPyViCare(VENTILATION_FIXTURES)
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: "switch.model0_boost"},
        blocking=True,
    )

    device = mock_vicare.devices[0]
    device.service.setProperty.assert_called_once_with(
        device.accessor, "ventilation.quickmodes.forcedLevelFour", "deactivate", {}
    )


async def test_no_switch_for_non_ventilation_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a device without ventilation does not get quickmode switches."""
    await setup_switch_platform(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]),
    )

    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)


async def test_turn_on_error_is_raised(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a failed activation is not swallowed."""
    mock_vicare = MockPyViCare(VENTILATION_FIXTURES)
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)
    mock_vicare.devices[
        2
    ].service.setProperty.side_effect = PyViCareNotSupportedFeatureError("comfort")

    with pytest.raises(PyViCareNotSupportedFeatureError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.model2_intensive"},
            blocking=True,
        )


async def test_turn_on_refused_while_another_quickmode_runs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the device refusing a second quickmode reads as a clear error."""
    mock_vicare = MockPyViCare(VENTILATION_FIXTURES)
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)
    mock_vicare.devices[2].service.setProperty.side_effect = PyViCareCommandError(
        {"statusCode": 400, "extendedPayload": "COMMAND_NOT_EXECUTABLE"}
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.model2_intensive"},
            blocking=True,
        )

    assert err.value.translation_key == "quickmode_not_activated"


def activate_quickmode(mock_vicare: MockPyViCare, device: int, quickmode: str) -> None:
    """Mark a quickmode as active in the fixture data of a mocked device."""
    config = mock_vicare.devices[device]
    for feature in config.service._features[config.device_id]:
        if feature["feature"] == f"ventilation.quickmodes.{quickmode}":
            feature["properties"]["active"]["value"] = True
            return
    pytest.fail(f"quickmode {quickmode} not found in fixture")


EXTENDED_HEATING_SWITCH = "switch.model0_heating_circuit_0_extended_heating"


def extended_heating_feature(mock_vicare: MockPyViCare) -> dict:
    """Return the forcedLastFromSchedule feature of circuit 0 on the first mocked device."""
    return next(
        feature
        for feature in mock_vicare.services["gateway0"]._features["deviceId0"]
        if feature["feature"]
        == "heating.circuits.0.operating.programs.forcedLastFromSchedule"
    )


@pytest.mark.parametrize(
    ("active", "expected_state"),
    [
        pytest.param(False, STATE_OFF, id="inactive"),
        pytest.param(True, STATE_ON, id="active"),
    ],
)
async def test_extended_heating_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    active: bool,
    expected_state: str,
) -> None:
    """Test that the extended heating switch follows the active flag."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    extended_heating_feature(mock_vicare)["properties"]["active"]["value"] = active

    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == expected_state


async def test_extended_heating_turn_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that turning the switch on activates forcedLastFromSchedule."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: EXTENDED_HEATING_SWITCH},
        blocking=True,
    )

    device = mock_vicare.devices[0]
    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.circuits.0.operating.programs.forcedLastFromSchedule",
        "activate",
        {},
    )
    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_ON


async def test_extended_heating_turn_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that turning the switch off deactivates forcedLastFromSchedule."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    extended_heating_feature(mock_vicare)["properties"]["active"]["value"] = True
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: EXTENDED_HEATING_SWITCH},
        blocking=True,
    )

    device = mock_vicare.devices[0]
    device.service.setProperty.assert_called_once_with(
        device.accessor,
        "heating.circuits.0.operating.programs.forcedLastFromSchedule",
        "deactivate",
        {},
    )
    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_OFF


async def test_extended_heating_refused_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a refused command raises HomeAssistantError and keeps state."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)
    mock_vicare.devices[0].service.setProperty.side_effect = PyViCareCommandError(
        {"statusCode": 400, "extendedPayload": "COMMAND_NOT_EXECUTABLE"}
    )

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: EXTENDED_HEATING_SWITCH},
            blocking=True,
        )

    assert err.value.translation_key == "switch_not_changed"
    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_OFF


async def test_no_extended_heating_switch_without_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a device without forcedLastFromSchedule gets no switch for it."""
    await setup_switch_platform(
        hass,
        mock_config_entry,
        MockPyViCare([Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]),
    )

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.translation_key == "extended_heating"
    ]


async def test_extended_heating_coordinator_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that external active-flag changes are picked up on coordinator refresh."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_OFF

    extended_heating_feature(mock_vicare)["properties"]["active"]["value"] = True
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_ON


async def test_extended_heating_unavailable_on_read_error_and_recovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a failed read marks the switch unavailable until recovery."""
    mock_vicare = MockPyViCare([Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")])
    await setup_switch_platform(hass, mock_config_entry, mock_vicare)

    feature = extended_heating_feature(mock_vicare)
    saved_properties = feature["properties"]
    feature["properties"] = {}

    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    saved_properties["active"]["value"] = True
    feature["properties"] = saved_properties
    freezer.tick(timedelta(seconds=DEFAULT_CACHE_DURATION))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(EXTENDED_HEATING_SWITCH)
    assert state is not None
    assert state.state == STATE_ON
