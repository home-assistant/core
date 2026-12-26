"""Test the Škoda climate platform."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from skoda_public_api.api_layer.exceptions import OpenApiError
from skoda_public_api.models.common import TargetTemperature
from skoda_public_api.models.enums import (
    AirConditioningState,
    AuxiliaryHeatingState,
    TemperatureUnit,
)
from skoda_public_api.models.vehicle import VehicleOperation, VehicleResponse
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.skoda.const import CONF_SPIN, DOMAIN
from homeassistant.components.skoda.coordinator import UPDATE_INTERVAL
from homeassistant.const import STATE_UNKNOWN, EntityStateAttribute, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import SPIN, VIN

ENYAQ = "climate.enyaq_coupe_air_conditioning"
SUPERB = "climate.superb_air_conditioning"
OCTAVIA_HEATING = "climate.octavia_auxiliary_heating"
SUPERB_HEATING = "climate.superb_auxiliary_heating"

WITH_SPIN = pytest.mark.parametrize("entry_options", [{CONF_SPIN: SPIN}])
OCTAVIA = pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the climate platform."""
    with patch("homeassistant.components.skoda._PLATFORMS", [Platform.CLIMATE]):
        yield


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize(
    "vehicle_fixture",
    ["vehicle_electric.json", "vehicle_hybrid.json", "vehicle_unavailable.json"],
)
async def test_climate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Škoda climate entities against a snapshot."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_skoda_client")
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_combustion.json"])
async def test_no_climate_without_air_conditioning(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test no climate entity is created for a vehicle without air conditioning."""
    await setup_integration(hass, mock_config_entry)

    assert not hass.states.async_entity_ids(CLIMATE_DOMAIN)


async def test_no_climate_without_operation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test no climate entity is created when the vehicle cannot start it remotely."""
    vehicle = await async_load_json_object_fixture(
        hass, "vehicle_electric.json", DOMAIN
    )
    vehicle["vehicle"]["operations"] = [{"name": "startCharging"}]
    mock_skoda_client.get_vehicle.return_value = VehicleResponse.model_validate(vehicle)

    await setup_integration(hass, mock_config_entry)

    assert not hass.states.async_entity_ids(CLIMATE_DOMAIN)


@pytest.mark.parametrize("vehicle_fixture", ["vehicle_incomplete.json"])
async def test_climate_when_operations_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test the climate entity is created from capabilities when operations are unknown."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(SUPERB))
    assert state.state == HVACMode.HEAT_COOL


async def test_start_air_conditioning(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test starting the air conditioning uses the target temperature."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENYAQ,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
        },
        blocking=True,
    )

    mock_skoda_client.start_air_conditioning.assert_awaited_once_with(VIN, 21.5)
    assert (state := hass.states.get(ENYAQ))
    assert state.state == HVACMode.HEAT_COOL


@pytest.mark.parametrize("vehicle_fixture", ["vehicle_incomplete.json"])
async def test_start_without_target_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test starting without a known target temperature keeps the vehicle's own."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: SUPERB},
        blocking=True,
    )

    mock_skoda_client.start_air_conditioning.assert_awaited_once_with(VIN, None)


@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_stop_air_conditioning(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test turning the air conditioning off stops it."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: SUPERB},
        blocking=True,
    )

    mock_skoda_client.stop_air_conditioning.assert_awaited_once_with(VIN)
    assert (state := hass.states.get(SUPERB))
    assert state.state == HVACMode.OFF


@pytest.mark.parametrize("vehicle_fixture", ["vehicle_hybrid.json"])
async def test_set_temperature_while_running(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test changing the target temperature restarts the running air conditioning."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: SUPERB, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    mock_skoda_client.start_air_conditioning.assert_awaited_once_with(VIN, 25)
    assert (state := hass.states.get(SUPERB))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 25


async def test_set_temperature_while_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a target temperature set while off is kept and used on the next start."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENYAQ, ClimateServiceArgument.TEMPERATURE: 23},
        blocking=True,
    )
    mock_skoda_client.start_air_conditioning.assert_not_awaited()

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (state := hass.states.get(ENYAQ))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENYAQ},
        blocking=True,
    )
    mock_skoda_client.start_air_conditioning.assert_awaited_once_with(VIN, 23)


async def test_vehicle_target_temperature_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new target temperature reported by the vehicle replaces the shown one."""
    await setup_integration(hass, mock_config_entry)

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.air_conditioning.target_temperature.value = 19.0
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENYAQ))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 19.0


async def test_target_temperature_kept_without_vehicle_target(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a chosen target temperature survives a poll without a vehicle target."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENYAQ, ClimateServiceArgument.TEMPERATURE: 23},
        blocking=True,
    )

    air_conditioning = (
        mock_skoda_client.get_vehicle.return_value.vehicle.air_conditioning
    )
    reported_target = air_conditioning.target_temperature
    air_conditioning.target_temperature = None
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    air_conditioning.target_temperature = reported_target
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENYAQ))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23


@pytest.mark.parametrize(
    (
        "vehicle_fixture",
        "entity_id",
        "hvac_mode",
        "sent_command",
        "skipped_command",
        "expected_mode",
    ),
    [
        (
            "vehicle_electric.json",
            ENYAQ,
            HVACMode.HEAT_COOL,
            "start_air_conditioning",
            "stop_air_conditioning",
            HVACMode.HEAT_COOL,
        ),
        (
            "vehicle_hybrid.json",
            SUPERB,
            HVACMode.OFF,
            "stop_air_conditioning",
            "start_air_conditioning",
            HVACMode.OFF,
        ),
    ],
)
async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    entity_id: str,
    hvac_mode: HVACMode,
    sent_command: str,
    skipped_command: str,
    expected_mode: HVACMode,
) -> None:
    """Test setting the temperature together with a mode applies the mode too."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TEMPERATURE: 23,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    getattr(mock_skoda_client, sent_command).assert_awaited_once()
    getattr(mock_skoda_client, skipped_command).assert_not_awaited()
    assert (state := hass.states.get(entity_id))
    assert state.state == expected_mode
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23


async def test_set_temperature_with_unsupported_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test an unsupported mode is rejected without sending or changing anything."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENYAQ,
                ClimateServiceArgument.TEMPERATURE: 23,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "invalid_hvac_mode"
    mock_skoda_client.start_air_conditioning.assert_not_awaited()
    mock_skoda_client.stop_air_conditioning.assert_not_awaited()
    assert (state := hass.states.get(ENYAQ))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 21.5


@pytest.mark.parametrize(
    ("air_conditioning_state", "expected_mode", "expected_action"),
    [
        (AirConditioningState.COOLING, HVACMode.HEAT_COOL, HVACAction.COOLING),
        (AirConditioningState.HEATING, HVACMode.HEAT_COOL, HVACAction.HEATING),
        (
            AirConditioningState.HEATING_AUXILIARY,
            HVACMode.HEAT_COOL,
            HVACAction.HEATING,
        ),
        (AirConditioningState.VENTILATION, HVACMode.HEAT_COOL, HVACAction.FAN),
        (AirConditioningState.COMPLETED, HVACMode.OFF, HVACAction.OFF),
        (AirConditioningState.UNKNOWN, STATE_UNKNOWN, None),
    ],
)
async def test_climate_follows_vehicle_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    air_conditioning_state: AirConditioningState,
    expected_mode: str,
    expected_action: HVACAction | None,
) -> None:
    """Test the climate mode and action follow the air conditioning state."""
    await setup_integration(hass, mock_config_entry)

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.air_conditioning.state = air_conditioning_state
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENYAQ))
    assert state.state == expected_mode
    assert (
        state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION) == expected_action
    )


async def test_climate_action_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a failed command raises a translated error and keeps the state."""
    await setup_integration(hass, mock_config_entry)
    mock_skoda_client.start_air_conditioning.side_effect = OpenApiError("boom")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENYAQ},
            blocking=True,
        )

    assert exc_info.value.translation_key == "command_failed"
    assert (state := hass.states.get(ENYAQ))
    assert state.state == HVACMode.OFF


@WITH_SPIN
@OCTAVIA
@pytest.mark.usefixtures("mock_skoda_client")
async def test_auxiliary_heating(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the auxiliary heating entity against a snapshot."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@OCTAVIA
@pytest.mark.usefixtures("mock_skoda_client")
async def test_no_auxiliary_heating_without_spin(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test no auxiliary heating entity is created without the S-PIN."""
    await setup_integration(hass, mock_config_entry)

    assert not hass.states.async_entity_ids(CLIMATE_DOMAIN)


@WITH_SPIN
async def test_no_auxiliary_heating_without_operation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test no entity is created when the vehicle cannot start the heating remotely."""
    vehicle = await async_load_json_object_fixture(
        hass, "vehicle_combustion.json", DOMAIN
    )
    vehicle["vehicle"]["operations"] = [{"name": "startActiveVentilation"}]
    mock_skoda_client.get_vehicle.return_value = VehicleResponse.model_validate(vehicle)

    await setup_integration(hass, mock_config_entry)

    assert not hass.states.async_entity_ids(CLIMATE_DOMAIN)


@WITH_SPIN
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_incomplete.json"])
async def test_auxiliary_heating_when_operations_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test unknown operations give an entity that sends no optional fields."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(SUPERB_HEATING))
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
    ]

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: SUPERB_HEATING},
        blocking=True,
    )

    mock_skoda_client.start_auxiliary_heating.assert_awaited_once_with(
        VIN, SPIN, duration_in_seconds=1200, start_mode=None, target_temperature=None
    )


@WITH_SPIN
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_incomplete.json"])
async def test_auxiliary_heating_operations_reported_later(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the optional controls appear once the vehicle reports them, and stay."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(SUPERB_HEATING))
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.HEAT,
    ]
    assert not (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    )

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    # The second poll leaves the operations out again.
    for operations in (
        [
            VehicleOperation.model_validate(
                {
                    "name": "startAuxiliaryHeating",
                    "vehicleDependentParameters": [
                        {"name": "targetTemperature"},
                        {"name": "startMode"},
                    ],
                    "requiresSpin": True,
                }
            )
        ],
        None,
    ):
        vehicle.operations = operations
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        assert (state := hass.states.get(SUPERB_HEATING))
        assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
            HVACMode.OFF,
            HVACMode.HEAT,
            HVACMode.FAN_ONLY,
        ]
        assert (
            state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
            & ClimateEntityFeature.TARGET_TEMPERATURE
        )


@WITH_SPIN
@pytest.mark.parametrize("vehicle_fixture", ["vehicle_incomplete.json"])
async def test_ventilation_without_start_mode_support(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test ventilation is shown as running when the mode cannot be chosen."""
    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.auxiliary_heating.state = AuxiliaryHeatingState.VENTILATION

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(SUPERB_HEATING))
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.FAN


@WITH_SPIN
@OCTAVIA
@pytest.mark.parametrize(
    ("hvac_mode", "start_mode"),
    [(HVACMode.HEAT, "HEATING"), (HVACMode.FAN_ONLY, "VENTILATION")],
)
async def test_start_auxiliary_heating(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    hvac_mode: HVACMode,
    start_mode: str,
) -> None:
    """Test starting the auxiliary heating sends the S-PIN and the chosen mode."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: OCTAVIA_HEATING,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    mock_skoda_client.start_auxiliary_heating.assert_awaited_once_with(
        VIN,
        SPIN,
        duration_in_seconds=600,
        start_mode=start_mode,
        target_temperature=None,
    )
    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == hvac_mode
    # The action stays as reported until the vehicle reports a new one.
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.FAN


@WITH_SPIN
@OCTAVIA
async def test_start_auxiliary_heating_default_duration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a default duration is sent when the vehicle does not report one."""
    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.auxiliary_heating.duration_in_seconds = None

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: OCTAVIA_HEATING},
        blocking=True,
    )

    mock_skoda_client.start_auxiliary_heating.assert_awaited_once_with(
        VIN,
        SPIN,
        duration_in_seconds=600,
        start_mode="HEATING",
        target_temperature=None,
    )


@WITH_SPIN
@OCTAVIA
async def test_stop_auxiliary_heating(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test turning the auxiliary heating off stops it."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: OCTAVIA_HEATING},
        blocking=True,
    )

    mock_skoda_client.stop_auxiliary_heating.assert_awaited_once_with(VIN)
    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == HVACMode.OFF
    # The action stays as reported until the vehicle reports a new one.
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.FAN


@WITH_SPIN
@OCTAVIA
async def test_auxiliary_heating_set_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test the target temperature is kept and sent when heating is started."""
    await setup_integration(hass, mock_config_entry)

    # The vehicle is ventilating, so a new target does not start anything.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: OCTAVIA_HEATING, ClimateServiceArgument.TEMPERATURE: 22},
        blocking=True,
    )
    mock_skoda_client.start_auxiliary_heating.assert_not_awaited()
    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: OCTAVIA_HEATING,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_skoda_client.start_auxiliary_heating.assert_awaited_once_with(
        VIN, SPIN, duration_in_seconds=600, start_mode="HEATING", target_temperature=22
    )

    # While heating, a new target restarts the heating with it.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: OCTAVIA_HEATING, ClimateServiceArgument.TEMPERATURE: 24},
        blocking=True,
    )
    mock_skoda_client.start_auxiliary_heating.assert_awaited_with(
        VIN, SPIN, duration_in_seconds=600, start_mode="HEATING", target_temperature=24
    )


@WITH_SPIN
@OCTAVIA
async def test_auxiliary_heating_set_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a mode given with the target temperature is applied or rejected."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: OCTAVIA_HEATING,
                ClimateServiceArgument.TEMPERATURE: 22,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "invalid_hvac_mode"
    mock_skoda_client.start_auxiliary_heating.assert_not_awaited()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: OCTAVIA_HEATING,
            ClimateServiceArgument.TEMPERATURE: 22,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    mock_skoda_client.stop_auxiliary_heating.assert_awaited_once_with(VIN)
    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22

    # Ventilation is started without the target, and not again while it runs.
    for temperature in (21, 23):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: OCTAVIA_HEATING,
                ClimateServiceArgument.TEMPERATURE: temperature,
                ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY,
            },
            blocking=True,
        )
    mock_skoda_client.start_auxiliary_heating.assert_awaited_once_with(
        VIN,
        SPIN,
        duration_in_seconds=600,
        start_mode="VENTILATION",
        target_temperature=None,
    )
    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == HVACMode.FAN_ONLY
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23


@WITH_SPIN
@OCTAVIA
@pytest.mark.parametrize(
    ("heating_state", "expected_mode", "expected_action"),
    [
        (AuxiliaryHeatingState.OFF, HVACMode.OFF, HVACAction.OFF),
        (AuxiliaryHeatingState.PREHEATING, HVACMode.HEAT, HVACAction.PREHEATING),
        (AuxiliaryHeatingState.HEATING, HVACMode.HEAT, HVACAction.HEATING),
        (AuxiliaryHeatingState.HEATING_AUXILIARY, HVACMode.HEAT, HVACAction.HEATING),
        (AuxiliaryHeatingState.VENTILATION, HVACMode.FAN_ONLY, HVACAction.FAN),
        (AuxiliaryHeatingState.UNKNOWN, STATE_UNKNOWN, None),
    ],
)
async def test_auxiliary_heating_follows_vehicle_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    heating_state: AuxiliaryHeatingState,
    expected_mode: str,
    expected_action: HVACAction | None,
) -> None:
    """Test the mode and action follow the auxiliary heating state."""
    await setup_integration(hass, mock_config_entry)

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.auxiliary_heating.state = heating_state
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == expected_mode
    assert (
        state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION) == expected_action
    )


@WITH_SPIN
@OCTAVIA
async def test_auxiliary_heating_vehicle_target_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a target temperature reported by the vehicle is shown in Celsius."""
    await setup_integration(hass, mock_config_entry)

    vehicle = mock_skoda_client.get_vehicle.return_value.vehicle
    vehicle.auxiliary_heating.target_temperature = TargetTemperature(
        value=68, unit=TemperatureUnit.FAHRENHEIT
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20.0

    vehicle.auxiliary_heating = None
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20.0


@WITH_SPIN
@OCTAVIA
async def test_auxiliary_heating_start_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_skoda_client: AsyncMock,
) -> None:
    """Test a failed start points to the S-PIN and keeps the state."""
    await setup_integration(hass, mock_config_entry)
    mock_skoda_client.start_auxiliary_heating.side_effect = OpenApiError("boom")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: OCTAVIA_HEATING},
            blocking=True,
        )

    assert exc_info.value.translation_key == "auxiliary_heating_start_failed"
    assert (state := hass.states.get(OCTAVIA_HEATING))
    assert state.state == HVACMode.FAN_ONLY
