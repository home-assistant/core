"""Test ViCare climate entity."""

from typing import Any
from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from PyViCare.PyViCareUtils import (
    PyViCareCommandError,
    PyViCareNotSupportedFeatureError,
    PyViCareRateLimitError,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_SLEEP,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.vicare.const import DOMAIN
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_component,
    entity_registry as er,
)

from . import MODULE, setup_integration
from .conftest import Fixture, MockPyViCare


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json"),
    ]
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("phase", "active", "expected_action"),
    [
        ("heating", True, HVACAction.HEATING),
        ("cooling", True, HVACAction.COOLING),
        ("off", False, HVACAction.IDLE),
        ("ready", False, HVACAction.IDLE),
        # Heat pumps that phrase their phase differently ("ready" while the
        # compressor runs) are heating, not idle.
        ("ready", True, HVACAction.HEATING),
        # Active compressor without a recognisable phase falls back to
        # HEATING (matches the pre-cooling-support behaviour for hybrid
        # devices that may not expose the phase property).
        (None, True, HVACAction.HEATING),
    ],
)
async def test_hvac_action_compressor_phase(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    phase: str | None,
    active: bool,
    expected_action: HVACAction,
) -> None:
    """hvac_action follows compressor.getPhase for heat pumps.

    Regression test for #171849: previously the entity reported HEATING
    whenever any compressor was active, even during cooling mode.
    """
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json"),
    ]
    mock_compressor = Mock()
    mock_compressor.getActive.return_value = active
    if phase is None:
        mock_compressor.getPhase.side_effect = PyViCareNotSupportedFeatureError("phase")
    else:
        mock_compressor.getPhase.return_value = phase

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
        patch(
            "homeassistant.components.vicare.climate.get_compressors",
            return_value=[mock_compressor],
        ),
        patch(
            "homeassistant.components.vicare.climate.get_burners",
            return_value=[],
        ),
    ):
        await setup_integration(hass, mock_config_entry)
        # Force a refresh while the get_compressors/get_burners patches
        # are still active so the entity's update() picks up the mock.
        component: entity_component.EntityComponent = hass.data["climate"]
        for entity in component.entities:
            await entity.async_update_ha_state(force_refresh=True)

    climate_states = [
        state
        for state in hass.states.async_all("climate")
        if state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION) is not None
    ]
    assert climate_states, "no climate entity exposed hvac_action"
    for state in climate_states:
        assert (
            state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == expected_action
        )


async def test_hvac_action_multi_compressor_cooling_takes_precedence(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Cooling on any compressor must win over heating/unknown on another.

    Regression guard for the order-dependent bug raised on #171945: with
    one compressor reporting `cooling` and a second compressor active
    without a recognisable phase, the result must be COOLING regardless
    of iteration order.
    """
    fixtures: list[Fixture] = [
        Fixture({"type:boiler"}, "vicare/Vitodens300W.json"),
    ]
    cooling_compressor = Mock()
    cooling_compressor.getActive.return_value = True
    cooling_compressor.getPhase.return_value = "cooling"
    unknown_compressor = Mock()
    unknown_compressor.getActive.return_value = True
    unknown_compressor.getPhase.side_effect = PyViCareNotSupportedFeatureError("phase")

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
        patch(
            "homeassistant.components.vicare.climate.get_compressors",
            return_value=[unknown_compressor, cooling_compressor],
        ),
        patch(
            "homeassistant.components.vicare.climate.get_burners",
            return_value=[],
        ),
    ):
        await setup_integration(hass, mock_config_entry)
        component: entity_component.EntityComponent = hass.data["climate"]
        for entity in component.entities:
            await entity.async_update_ha_state(force_refresh=True)

    climate_states = [
        state
        for state in hass.states.async_all("climate")
        if state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION) is not None
    ]
    assert climate_states, "no climate entity exposed hvac_action"
    for state in climate_states:
        assert (
            state.attributes[ClimateEntityStateAttribute.HVAC_ACTION]
            == HVACAction.COOLING
        )


async def test_hvac_mode_cooling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """hvac_mode maps the ViCare cooling operating mode to HVACMode.COOL."""
    fixtures: list[Fixture] = [
        Fixture(set(), "vicare/Vitocal250A_cooling.json"),
    ]

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=MockPyViCare(fixtures)),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)
        component: entity_component.EntityComponent = hass.data["climate"]
        for entity in component.entities:
            await entity.async_update_ha_state(force_refresh=True)

    state = hass.states.get("climate.model0_heating_circuit_0_heating")
    assert state is not None
    assert state.state == HVACMode.COOL
    assert (
        HVACMode.COOL in state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES]
    )


async def test_set_hvac_mode_off_uses_standby(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Off sets standby, not forcedReduced, which also maps to off."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)
    await entity_component.async_update_entity(
        hass, "climate.model0_heating_circuit_0_heating"
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating",
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    mock_vicare.devices[0].service.setProperty.assert_called_once_with(
        mock_vicare.devices[0].accessor,
        "heating.circuits.0.operating.modes.active",
        "setMode",
        {"mode": "standby"},
    )


@pytest.mark.parametrize(
    ("stepping", "expected_step"),
    [
        (0.5, 0.5),
        (1, 1),
        (None, 1),
    ],
)
async def test_target_temperature_step_from_active_program(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    stepping: float | None,
    expected_step: float,
) -> None:
    """target_temp_step follows the active program's API stepping constraint."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    features = mock_vicare.services["gateway0"]._features["deviceId0"]
    active = next(
        feature
        for feature in features
        if feature["feature"] == "heating.circuits.0.operating.programs.active"
    )
    active["properties"]["value"]["value"] = "normal"
    program = next(
        feature
        for feature in features
        if feature["feature"] == "heating.circuits.0.operating.programs.normal"
    )
    constraints = program["commands"]["setTemperature"]["params"]["targetTemperature"][
        "constraints"
    ]
    if stepping is None:
        constraints.pop("stepping", None)
    else:
        constraints["stepping"] = stepping

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)
    await entity_component.async_update_entity(
        hass, "climate.model0_heating_circuit_0_heating"
    )

    state = hass.states.get("climate.model0_heating_circuit_0_heating")
    assert state is not None
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP]
        == expected_step
    )


async def test_target_temperature_step_resets_when_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """target_temp_step resets to 1 when switching to a program without stepping."""
    fixtures: list[Fixture] = [Fixture({"type:boiler"}, "vicare/Vitodens300W.json")]
    mock_vicare = MockPyViCare(fixtures)
    features = mock_vicare.services["gateway0"]._features["deviceId0"]
    active = next(
        feature
        for feature in features
        if feature["feature"] == "heating.circuits.0.operating.programs.active"
    )
    active["properties"]["value"]["value"] = "normal"
    program = next(
        feature
        for feature in features
        if feature["feature"] == "heating.circuits.0.operating.programs.normal"
    )
    program["commands"]["setTemperature"]["params"]["targetTemperature"]["constraints"][
        "stepping"
    ] = 0.5

    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)
    await entity_component.async_update_entity(
        hass, "climate.model0_heating_circuit_0_heating"
    )

    state = hass.states.get("climate.model0_heating_circuit_0_heating")
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 0.5

    active["properties"]["value"]["value"] = "standby"
    await entity_component.async_update_entity(
        hass, "climate.model0_heating_circuit_0_heating"
    )

    state = hass.states.get("climate.model0_heating_circuit_0_heating")
    assert state is not None
    assert state.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1


async def _setup_climate(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, fixture: Fixture
) -> MockPyViCare:
    mock_vicare = MockPyViCare([fixture])
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(f"{MODULE}.PyViCare", return_value=mock_vicare),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)
    return mock_vicare


HEAT_PUMP = Fixture({"type:heatpump"}, "vicare/Vitocal250A.json")


@pytest.mark.parametrize(
    ("data", "feature"),
    [
        ({}, "heating.operating.programs.holiday"),
        ({"program": "holiday_at_home"}, "heating.operating.programs.holidayAtHome"),
    ],
)
async def test_schedule_holiday(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    data: dict[str, Any],
    feature: str,
) -> None:
    """Test scheduling a holiday program."""
    mock_vicare = await _setup_climate(hass, mock_config_entry, HEAT_PUMP)

    await hass.services.async_call(
        DOMAIN,
        "schedule_holiday",
        {
            TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating",
            "start_date": "2026-12-20",
            "end_date": "2027-01-06",
            **data,
        },
        blocking=True,
    )

    device = mock_vicare.devices[0]
    device.service.setProperty.assert_called_once_with(
        device.accessor,
        feature,
        "schedule",
        {"start": "2026-12-20", "end": "2027-01-06"},
    )


@pytest.mark.parametrize(
    ("data", "feature"),
    [
        ({}, "heating.operating.programs.holiday"),
        ({"program": "holiday_at_home"}, "heating.operating.programs.holidayAtHome"),
    ],
)
async def test_cancel_holiday(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    data: dict[str, Any],
    feature: str,
) -> None:
    """Test cancelling a holiday program."""
    mock_vicare = await _setup_climate(hass, mock_config_entry, HEAT_PUMP)

    await hass.services.async_call(
        DOMAIN,
        "cancel_holiday",
        {TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating", **data},
        blocking=True,
    )

    device = mock_vicare.devices[0]
    device.service.setProperty.assert_called_once_with(
        device.accessor, feature, "unschedule", {}
    )


async def test_schedule_holiday_end_before_start(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a holiday that ends before it starts is rejected."""
    mock_vicare = await _setup_climate(hass, mock_config_entry, HEAT_PUMP)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "schedule_holiday",
            {
                TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating",
                "start_date": "2027-01-06",
                "end_date": "2026-12-20",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "holiday_end_before_start"
    mock_vicare.devices[0].service.setProperty.assert_not_called()


async def test_holiday_program_not_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a holiday program the device does not have is rejected."""
    mock_vicare = await _setup_climate(
        hass, mock_config_entry, Fixture({"type:boiler"}, "vicare/Vitodens300W.json")
    )

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "cancel_holiday",
            {
                TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating",
                "program": "holiday_at_home",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "holiday_not_supported"
    mock_vicare.devices[0].service.setProperty.assert_not_called()


@pytest.mark.parametrize(
    ("service", "data", "message"),
    [
        (
            "schedule_holiday",
            {"start_date": "2026-12-20", "end_date": "2027-01-06"},
            'Unable to schedule the holiday program: Command failed with message "rejected"',
        ),
        (
            "cancel_holiday",
            {},
            'Unable to cancel the holiday program: Command failed with message "rejected"',
        ),
    ],
)
async def test_holiday_command_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    service: str,
    data: dict[str, Any],
    message: str,
) -> None:
    """Test a holiday command the API rejects is reported to the user."""
    mock_vicare = await _setup_climate(hass, mock_config_entry, HEAT_PUMP)
    mock_vicare.devices[0].service.setProperty.side_effect = PyViCareCommandError(
        "rejected"
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating", **data},
            blocking=True,
        )
    assert str(exc_info.value) == message


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("schedule_holiday", {"start_date": "2026-12-20", "end_date": "2027-01-06"}),
        ("cancel_holiday", {}),
    ],
)
async def test_holiday_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    service: str,
    data: dict[str, Any],
) -> None:
    """Test an API failure during a holiday command is reported to the user."""
    mock_vicare = await _setup_climate(hass, mock_config_entry, HEAT_PUMP)
    mock_vicare.devices[0].service.setProperty.side_effect = PyViCareRateLimitError(
        {
            "extendedPayload": {
                "name": "rate limit",
                "requestCountLimit": 1450,
                "limitReset": 1584462010106,
            }
        }
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating", **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == "api_error"


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("schedule_holiday", {"start_date": "2026-12-20", "end_date": "2027-01-06"}),
        ("cancel_holiday", {}),
    ],
)
async def test_holiday_support_check_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    service: str,
    data: dict[str, Any],
) -> None:
    """Test an API failure while checking for the holiday program."""
    mock_vicare = await _setup_climate(hass, mock_config_entry, HEAT_PUMP)
    device_service = mock_vicare.devices[0].service

    with (
        patch.object(
            device_service,
            "getProperty",
            side_effect=PyViCareRateLimitError(
                {
                    "extendedPayload": {
                        "name": "rate limit",
                        "requestCountLimit": 1450,
                        "limitReset": 1584462010106,
                    }
                }
            ),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating", **data},
            blocking=True,
        )
    assert exc_info.value.translation_key == "api_error"
    device_service.setProperty.assert_not_called()


@pytest.mark.parametrize(
    ("fixture", "circuits"),
    [
        (
            "vicare/Vitocal222G_Vitovent300W.json",
            ["Heizkreis Heizung", "Heizkreis Lüftung"],
        ),
        ("vicare/Vitocal250A.json", ["Heating circuit 0"]),
    ],
)
async def test_heating_circuit_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    fixture: str,
    circuits: list[str],
) -> None:
    """Test that each heating circuit is a child device, named as in the app."""
    with (
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        ),
        patch(
            f"{MODULE}.PyViCare",
            return_value=MockPyViCare([Fixture({"type:heatpump"}, fixture)]),
        ),
        patch(f"{MODULE}.PLATFORMS", [Platform.CLIMATE]),
    ):
        await setup_integration(hass, mock_config_entry)

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    children = dr.async_entries_for_parent_device(device_registry, device.id)
    assert sorted(child.name for child in children) == circuits


async def test_set_preset_mode_schedule_program(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A preset for a schedule program raises instead of doing nothing."""
    mock_vicare = await _setup_climate(
        hass, mock_config_entry, Fixture({"type:boiler"}, "vicare/Vitodens300W.json")
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: "climate.model0_heating_circuit_0_heating",
                ClimateServiceArgument.PRESET_MODE: PRESET_SLEEP,
            },
            blocking=True,
        )

    assert err.value.translation_key == "program_not_selectable"
    mock_vicare.devices[0].service.setProperty.assert_not_called()
