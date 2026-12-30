"""Test the MELCloud Home climate platform."""

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch

from aiomelcloudhome import (
    ATAFanSpeed,
    ATAOperationMode,
    ATAVaneHorizontal,
    ATAVaneVertical,
    ATWZoneMode,
    MelCloudHomeAuthenticationError,
    MelCloudHomeConnectionError,
    MelCloudHomeNotFoundError,
    MelCloudHomeTimeoutError,
    UserContext,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    SnapshotAssertion,
    async_load_json_object_fixture,
    snapshot_platform,
)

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
from homeassistant.components.melcloud_home.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import EntityStateAttribute, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ATA_ENTITY_ID = "climate.living_room_ac"
ATW_ZONE1_ENTITY_ID = "climate.heat_pump_zone_1"
ATW_ZONE2_ENTITY_ID = "climate.heat_pump_zone_2"


@pytest.mark.usefixtures("mock_melcloud_client")
async def test_climate_platform(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all climate entity states and attributes from fixture data."""
    with patch(
        "homeassistant.components.melcloud_home.PLATFORMS",
        [Platform.CLIMATE],
    ):
        await setup_integration(hass, mock_config_entry)
        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.parametrize(
    ("apply_capabilities", "expected_hvac_modes"),
    [
        pytest.param(
            lambda _: None,
            [
                HVACMode.OFF,
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.AUTO,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
            ],
            id="no_capabilities",
        ),
        pytest.param(
            lambda caps: caps,
            [
                HVACMode.OFF,
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.AUTO,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
            ],
            id="all_modes",
        ),
        pytest.param(
            lambda caps: {
                **caps,
                "hasCoolOperationMode": False,
                "hasAutoOperationMode": False,
                "hasDryOperationMode": False,
                "hasFanOperationMode": False,
            },
            [HVACMode.OFF, HVACMode.HEAT],
            id="heat_only",
        ),
        pytest.param(
            lambda caps: {**caps, "hasHeatOperationMode": False},
            [
                HVACMode.OFF,
                HVACMode.COOL,
                HVACMode.AUTO,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
            ],
            id="no_heat",
        ),
    ],
)
async def test_ata_hvac_modes(
    hass: HomeAssistant,
    mock_melcloud_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    apply_capabilities: Callable[[dict[str, Any]], dict[str, Any] | None],
    expected_hvac_modes: list[HVACMode],
) -> None:
    """Test ATA hvac_modes for varying unit capabilities."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    ata_unit = context["buildings"][0]["airToAirUnits"][0]
    ata_unit["capabilities"] = apply_capabilities(ata_unit["capabilities"])
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ATA_ENTITY_ID))
    assert state.attributes["hvac_modes"] == expected_hvac_modes


@pytest.mark.parametrize(
    ("hvac_mode", "arguments"),
    [
        pytest.param(HVACMode.OFF, {"power": False}, id="off"),
        pytest.param(
            HVACMode.HEAT,
            {"power": True, "operation_mode": ATAOperationMode.HEAT},
        ),
        pytest.param(
            HVACMode.COOL,
            {"power": True, "operation_mode": ATAOperationMode.COOL},
        ),
        pytest.param(
            HVACMode.AUTO,
            {"power": True, "operation_mode": ATAOperationMode.AUTOMATIC},
        ),
        pytest.param(
            HVACMode.DRY,
            {"power": True, "operation_mode": ATAOperationMode.DRY},
        ),
        pytest.param(
            HVACMode.FAN_ONLY,
            {"power": True, "operation_mode": ATAOperationMode.FAN},
        ),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_ata_set_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    hvac_mode: HVACMode,
    arguments: dict,
) -> None:
    """Test setting HVAC mode on an ATA unit."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ATA_ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    mock_melcloud_client.control_ata_unit.assert_called_once_with(
        "ata-unit-uuid-1", **arguments
    )


@pytest.mark.parametrize(
    ("fan_mode", "expected_speed"),
    [
        pytest.param("auto", ATAFanSpeed.AUTO),
        pytest.param("speed_1", ATAFanSpeed.ONE),
        pytest.param("speed_2", ATAFanSpeed.TWO),
        pytest.param("speed_3", ATAFanSpeed.THREE),
        pytest.param("speed_4", ATAFanSpeed.FOUR),
        pytest.param("speed_5", ATAFanSpeed.FIVE),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_ata_set_fan_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    fan_mode: str,
    expected_speed: ATAFanSpeed,
) -> None:
    """Test setting fan speed on an ATA unit."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ATA_ENTITY_ID, ClimateServiceArgument.FAN_MODE: fan_mode},
        blocking=True,
    )

    mock_melcloud_client.control_ata_unit.assert_called_once_with(
        "ata-unit-uuid-1", set_fan_speed=expected_speed
    )


@pytest.mark.parametrize(
    ("apply_capabilities", "expected_fan_modes"),
    [
        pytest.param(
            lambda _: None,
            ["auto", "speed_1", "speed_2", "speed_3", "speed_4", "speed_5"],
            id="no_capabilities",
        ),
        pytest.param(
            lambda caps: {**caps, "hasAutomaticFanSpeed": None},
            ["auto", "speed_1", "speed_2", "speed_3", "speed_4", "speed_5"],
            id="unknown_automatic_fan_speed",
        ),
        pytest.param(
            lambda caps: {**caps, "numberOfFanSpeeds": 3},
            ["auto", "speed_1", "speed_2", "speed_3"],
            id="three_speeds",
        ),
        pytest.param(
            lambda caps: {**caps, "hasAutomaticFanSpeed": False},
            ["speed_1", "speed_2", "speed_3", "speed_4", "speed_5"],
            id="no_automatic_fan_speed",
        ),
    ],
)
async def test_ata_fan_modes(
    hass: HomeAssistant,
    mock_melcloud_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    apply_capabilities: Callable[[dict[str, Any]], dict[str, Any] | None],
    expected_fan_modes: list[str],
) -> None:
    """Test ATA fan modes follow the unit's capabilities."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    ata_unit = context["buildings"][0]["airToAirUnits"][0]
    ata_unit["capabilities"] = apply_capabilities(ata_unit["capabilities"])
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ATA_ENTITY_ID))
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES]
        == expected_fan_modes
    )


@pytest.mark.parametrize(
    ("apply_capabilities", "expected_features"),
    [
        pytest.param(
            lambda _: None,
            ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.SWING_HORIZONTAL_MODE,
            id="no_capabilities",
        ),
        pytest.param(
            lambda caps: {**caps, "hasAirDirection": False},
            ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.SWING_HORIZONTAL_MODE,
            id="swing_only",
        ),
        pytest.param(
            lambda caps: {**caps, "hasSwing": False},
            ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.SWING_HORIZONTAL_MODE,
            id="air_direction_only",
        ),
        pytest.param(
            lambda caps: {**caps, "hasAirDirection": False, "hasSwing": False},
            ClimateEntityFeature(0),
            id="no_vanes",
        ),
    ],
)
async def test_ata_swing_features(
    hass: HomeAssistant,
    mock_melcloud_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    apply_capabilities: Callable[[dict[str, Any]], dict[str, Any] | None],
    expected_features: ClimateEntityFeature,
) -> None:
    """Test ATA swing features follow the unit's capabilities."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    ata_unit = context["buildings"][0]["airToAirUnits"][0]
    ata_unit["capabilities"] = apply_capabilities(ata_unit["capabilities"])
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ATA_ENTITY_ID))
    swing_features = (
        ClimateEntityFeature.SWING_MODE | ClimateEntityFeature.SWING_HORIZONTAL_MODE
    )
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] & swing_features
        == expected_features
    )


@pytest.mark.parametrize(
    ("swing_mode", "expected_vane"),
    [
        pytest.param("auto", ATAVaneVertical.AUTO),
        pytest.param("swing", ATAVaneVertical.SWING),
        pytest.param("position_1", ATAVaneVertical.ONE),
        pytest.param("position_2", ATAVaneVertical.TWO),
        pytest.param("position_3", ATAVaneVertical.THREE),
        pytest.param("position_4", ATAVaneVertical.FOUR),
        pytest.param("position_5", ATAVaneVertical.FIVE),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_ata_set_swing_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    swing_mode: str,
    expected_vane: ATAVaneVertical,
) -> None:
    """Test setting vertical vane direction on an ATA unit."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {
            TargetKey.ENTITY_ID: ATA_ENTITY_ID,
            ClimateServiceArgument.SWING_MODE: swing_mode,
        },
        blocking=True,
    )

    mock_melcloud_client.control_ata_unit.assert_called_once_with(
        "ata-unit-uuid-1", vane_vertical_direction=expected_vane
    )


@pytest.mark.parametrize(
    ("swing_mode", "expected_vane"),
    [
        pytest.param("auto", ATAVaneHorizontal.AUTO),
        pytest.param("swing", ATAVaneHorizontal.SWING),
        pytest.param("left", ATAVaneHorizontal.LEFT),
        pytest.param("left_centre", ATAVaneHorizontal.LEFT_CENTRE),
        pytest.param("centre", ATAVaneHorizontal.CENTRE),
        pytest.param("right_centre", ATAVaneHorizontal.RIGHT_CENTRE),
        pytest.param("right", ATAVaneHorizontal.RIGHT),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_ata_set_swing_horizontal_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    swing_mode: str,
    expected_vane: ATAVaneHorizontal,
) -> None:
    """Test setting horizontal vane direction on an ATA unit."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_HORIZONTAL_MODE,
        {
            TargetKey.ENTITY_ID: ATA_ENTITY_ID,
            ClimateServiceArgument.SWING_HORIZONTAL_MODE: swing_mode,
        },
        blocking=True,
    )

    mock_melcloud_client.control_ata_unit.assert_called_once_with(
        "ata-unit-uuid-1", vane_horizontal_direction=expected_vane
    )


@pytest.mark.usefixtures("mock_melcloud_client")
async def test_ata_set_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
) -> None:
    """Test setting target temperature on an ATA unit."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ATA_ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 22.5},
        blocking=True,
    )

    mock_melcloud_client.control_ata_unit.assert_called_once_with(
        "ata-unit-uuid-1", set_temperature=22.5
    )


@pytest.mark.parametrize(
    ("service", "expected_kwargs"),
    [
        pytest.param(ClimateService.TURN_ON, {"power": True}),
        pytest.param(ClimateService.TURN_OFF, {"power": False}),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_ata_turn_on_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    service: str,
    expected_kwargs: dict,
) -> None:
    """Test turning an ATA unit on and off."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ATA_ENTITY_ID},
        blocking=True,
    )

    mock_melcloud_client.control_ata_unit.assert_called_once_with(
        "ata-unit-uuid-1", **expected_kwargs
    )


@pytest.mark.parametrize(
    ("entity_id", "hvac_mode", "expected_kwargs"),
    [
        pytest.param(
            ATW_ZONE1_ENTITY_ID, HVACMode.OFF, {"power": False}, id="zone1_off"
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            HVACMode.HEAT,
            {"power": True, "operation_mode_zone1": ATWZoneMode.HEAT_ROOM_TEMPERATURE},
            id="zone1_heat",
        ),
        pytest.param(
            ATW_ZONE2_ENTITY_ID,
            HVACMode.HEAT,
            {"power": True, "operation_mode_zone2": ATWZoneMode.HEAT_ROOM_TEMPERATURE},
            id="zone2_heat",
        ),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_atw_set_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    entity_id: str,
    hvac_mode: HVACMode,
    expected_kwargs: dict,
) -> None:
    """Test setting HVAC mode on an ATW zone."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.HVAC_MODE: hvac_mode},
        blocking=True,
    )

    mock_melcloud_client.control_atw_unit.assert_called_once_with(
        "atw-unit-uuid-1", **expected_kwargs
    )


@pytest.mark.parametrize(
    ("entity_id", "power", "zone_mode", "hvac_mode", "expected_kwargs"),
    [
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "True",
            "HeatCurve",
            HVACMode.HEAT,
            {"operation_mode_zone1": ATWZoneMode.HEAT_CURVE},
            id="heat_curve_kept",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "False",
            "HeatFlowTemperature",
            HVACMode.HEAT,
            {"operation_mode_zone1": ATWZoneMode.HEAT_FLOW_TEMPERATURE},
            id="off_to_heat_keeps_flow",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "True",
            "CoolRoomTemperature",
            HVACMode.HEAT,
            {"operation_mode_zone1": ATWZoneMode.HEAT_ROOM_TEMPERATURE},
            id="cool_room_to_heat",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "True",
            "CoolFlowTemperature",
            HVACMode.HEAT,
            {"operation_mode_zone1": ATWZoneMode.HEAT_FLOW_TEMPERATURE},
            id="cool_flow_to_heat",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "True",
            "HeatFlowTemperature",
            HVACMode.COOL,
            {"operation_mode_zone1": ATWZoneMode.COOL_FLOW_TEMPERATURE},
            id="heat_flow_to_cool",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "True",
            "HeatCurve",
            HVACMode.COOL,
            {"operation_mode_zone1": ATWZoneMode.COOL_ROOM_TEMPERATURE},
            id="heat_curve_to_cool",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "False",
            "CoolFlowTemperature",
            HVACMode.COOL,
            {"operation_mode_zone1": ATWZoneMode.COOL_FLOW_TEMPERATURE},
            id="off_to_cool_keeps_flow",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "True",
            "Unknown",
            HVACMode.HEAT,
            {"operation_mode_zone1": ATWZoneMode.HEAT_ROOM_TEMPERATURE},
            id="unknown_to_heat",
        ),
        pytest.param(
            ATW_ZONE2_ENTITY_ID,
            "True",
            "HeatFlowTemperature",
            HVACMode.COOL,
            {"operation_mode_zone2": ATWZoneMode.COOL_FLOW_TEMPERATURE},
            id="zone2_heat_flow_to_cool",
        ),
    ],
)
async def test_atw_set_hvac_mode_keeps_strategy(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    entity_id: str,
    power: str,
    zone_mode: str,
    hvac_mode: HVACMode,
    expected_kwargs: dict[str, ATWZoneMode],
) -> None:
    """Test setting the HVAC mode keeps the zone's room, flow or curve control."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    settings = {
        setting["name"]: setting
        for setting in context["buildings"][0]["airToWaterUnits"][0]["settings"]
    }
    settings["Power"]["value"] = power
    settings["OperationModeZone1"]["value"] = zone_mode
    settings["OperationModeZone2"]["value"] = zone_mode
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.HVAC_MODE: hvac_mode},
        blocking=True,
    )

    mock_melcloud_client.control_atw_unit.assert_called_once_with(
        "atw-unit-uuid-1", power=True, **expected_kwargs
    )


@pytest.mark.parametrize(
    ("entity_id", "expected_kwargs"),
    [
        pytest.param(ATW_ZONE1_ENTITY_ID, {"set_temperature_zone1": 23.0}, id="zone1"),
        pytest.param(ATW_ZONE2_ENTITY_ID, {"set_temperature_zone2": 23.0}, id="zone2"),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_atw_set_temperature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    entity_id: str,
    expected_kwargs: dict,
) -> None:
    """Test setting target temperature on an ATW zone."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 23.0},
        blocking=True,
    )

    mock_melcloud_client.control_atw_unit.assert_called_once_with(
        "atw-unit-uuid-1", **expected_kwargs
    )


@pytest.mark.parametrize(
    ("service", "expected_kwargs"),
    [
        pytest.param(ClimateService.TURN_ON, {"power": True}),
        pytest.param(ClimateService.TURN_OFF, {"power": False}),
    ],
)
@pytest.mark.usefixtures("mock_melcloud_client")
async def test_atw_turn_on_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    service: str,
    expected_kwargs: dict,
) -> None:
    """Test turning an ATW zone on and off."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ATW_ZONE1_ENTITY_ID},
        blocking=True,
    )

    mock_melcloud_client.control_atw_unit.assert_called_once_with(
        "atw-unit-uuid-1", **expected_kwargs
    )


@pytest.mark.parametrize(
    ("power", "operation_mode", "expected_min", "expected_max"),
    [
        pytest.param("True", "Cool", 16.0, 31.0, id="cool"),
        pytest.param("True", "Automatic", 16.0, 31.0, id="auto"),
        pytest.param("True", "Fan", 7, 35, id="fan_only"),
        pytest.param("False", "Heat", 10.0, 31.0, id="off_heat"),
        pytest.param("False", "Cool", 16.0, 31.0, id="off_cool"),
    ],
)
async def test_ata_temperature_range_by_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    power: str,
    operation_mode: str,
    expected_min: float,
    expected_max: float,
) -> None:
    """Test ATA min/max temperature follows the operation mode, also while off."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    settings = {
        setting["name"]: setting
        for setting in context["buildings"][0]["airToAirUnits"][0]["settings"]
    }
    settings["Power"]["value"] = power
    settings["OperationMode"]["value"] = operation_mode
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ATA_ENTITY_ID))
    assert state.attributes["min_temp"] == expected_min
    assert state.attributes["max_temp"] == expected_max


async def test_ata_no_capabilities_temperature_range(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
) -> None:
    """Test fallback temperature range and hvac_modes when ATA unit has no capabilities."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    context["buildings"][0]["airToAirUnits"][0]["capabilities"] = None
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ATA_ENTITY_ID))
    assert state.attributes["min_temp"] == 7
    assert state.attributes["max_temp"] == 35
    assert ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP not in state.attributes
    assert HVACMode.FAN_ONLY in state.attributes["hvac_modes"]


@pytest.mark.parametrize(
    ("units_key", "capability", "entity_id"),
    [
        pytest.param(
            "airToAirUnits", "hasHalfDegreeIncrements", ATA_ENTITY_ID, id="ata"
        ),
        pytest.param(
            "airToWaterUnits", "hasHalfDegrees", ATW_ZONE1_ENTITY_ID, id="atw"
        ),
    ],
)
@pytest.mark.parametrize(
    ("apply_capabilities", "expected_step"),
    [
        pytest.param(lambda caps, flag: {**caps, flag: True}, 0.5, id="half_degrees"),
        pytest.param(lambda caps, flag: {**caps, flag: False}, 1.0, id="whole_degrees"),
        pytest.param(lambda caps, flag: {**caps, flag: None}, None, id="flag_missing"),
        pytest.param(lambda caps, flag: None, None, id="capabilities_missing"),
    ],
)
async def test_target_temperature_step(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    units_key: str,
    capability: str,
    entity_id: str,
    apply_capabilities: Callable[[dict[str, Any], str], dict[str, Any] | None],
    expected_step: float | None,
) -> None:
    """Test the target temperature step follows the unit's capabilities."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    unit = context["buildings"][0][units_key][0]
    unit["capabilities"] = apply_capabilities(unit["capabilities"], capability)
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(entity_id))
    assert (
        state.attributes.get(ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP)
        == expected_step
    )


async def test_atw_zone_temperature_range(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
) -> None:
    """Test ATW zone min/max temperature read from unit capabilities."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    context["buildings"][0]["airToWaterUnits"][0]["capabilities"].update(
        {
            "minSetTemperatureZone1": 10.0,
            "maxSetTemperatureZone1": 30.0,
            "minSetTemperatureZone2": 12.0,
            "maxSetTemperatureZone2": 28.0,
        }
    )
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state1 := hass.states.get(ATW_ZONE1_ENTITY_ID))
    assert state1.attributes["min_temp"] == 10.0
    assert state1.attributes["max_temp"] == 30.0

    assert (state2 := hass.states.get(ATW_ZONE2_ENTITY_ID))
    assert state2.attributes["min_temp"] == 12.0
    assert state2.attributes["max_temp"] == 28.0


@pytest.mark.parametrize(
    ("overrides", "expected_action"),
    [
        pytest.param({"OperationMode": "Stop"}, HVACAction.IDLE, id="idle"),
        pytest.param({"OperationMode": "HotWater"}, HVACAction.IDLE, id="hot_water"),
        pytest.param({"OperationMode": "Heat"}, HVACAction.HEATING, id="heat"),
        pytest.param(
            {"OperationMode": "HeatZones"}, HVACAction.HEATING, id="heat_zones"
        ),
        pytest.param({"OperationMode": "Cool"}, HVACAction.COOLING, id="cool"),
        pytest.param({"OperationMode": "Heating"}, HVACAction.HEATING, id="heating"),
        pytest.param(
            {"OperationMode": "FreezeStat"}, HVACAction.HEATING, id="freeze_stat"
        ),
        pytest.param({"OperationMode": "Cooling"}, HVACAction.COOLING, id="cooling"),
        pytest.param(
            {"OperationMode": "LegionellaPrevention"},
            HVACAction.IDLE,
            id="legionella_prevention",
        ),
        pytest.param({"OperationMode": "Unknown"}, None, id="unknown"),
        pytest.param(
            {"OperationMode": "Heat", "Power": "False"}, HVACAction.OFF, id="off"
        ),
    ],
)
async def test_atw_zone_hvac_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    overrides: dict[str, str],
    expected_action: HVACAction | None,
) -> None:
    """Test the ATW zone HVAC action follows the unit's operation mode."""
    context: dict[str, Any] = await async_load_json_object_fixture(
        hass, "context.json", DOMAIN
    )
    settings = {
        setting["name"]: setting
        for setting in context["buildings"][0]["airToWaterUnits"][0]["settings"]
    }
    for name, value in overrides.items():
        settings[name]["value"] = value
    mock_melcloud_client.get_context.return_value = UserContext.model_validate(context)

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(ATW_ZONE1_ENTITY_ID))
    assert (
        state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION) == expected_action
    )


@pytest.mark.parametrize(
    ("entity_id", "method", "service", "service_data"),
    [
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            id="ata_set_hvac_mode",
        ),
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 23.0},
            id="ata_set_temperature",
        ),
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: "auto"},
            id="ata_set_fan_mode",
        ),
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.SET_SWING_MODE,
            {ClimateServiceArgument.SWING_MODE: "auto"},
            id="ata_set_swing_mode",
        ),
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.SET_SWING_HORIZONTAL_MODE,
            {ClimateServiceArgument.SWING_HORIZONTAL_MODE: "auto"},
            id="ata_set_swing_horizontal_mode",
        ),
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.TURN_ON,
            {},
            id="ata_turn_on",
        ),
        pytest.param(
            ATA_ENTITY_ID,
            "control_ata_unit",
            ClimateService.TURN_OFF,
            {},
            id="ata_turn_off",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "control_atw_unit",
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            id="atw_set_hvac_mode",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "control_atw_unit",
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 23.0},
            id="atw_set_temperature",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "control_atw_unit",
            ClimateService.TURN_ON,
            {},
            id="atw_turn_on",
        ),
        pytest.param(
            ATW_ZONE1_ENTITY_ID,
            "control_atw_unit",
            ClimateService.TURN_OFF,
            {},
            id="atw_turn_off",
        ),
    ],
)
@pytest.mark.parametrize(
    ("raise_exception", "translation_key"),
    [
        (MelCloudHomeAuthenticationError, "invalid_auth"),
        (MelCloudHomeConnectionError, "cannot_connect"),
        (MelCloudHomeTimeoutError, "timeout_connect"),
        (MelCloudHomeNotFoundError, "api_error"),
    ],
)
async def test_action_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
    entity_id: str,
    method: str,
    service: str,
    service_data: dict[str, Any],
    raise_exception: type[Exception],
    translation_key: str,
) -> None:
    """Test climate actions raise translated errors on client errors."""
    await setup_integration(hass, mock_config_entry)

    getattr(mock_melcloud_client, method).side_effect = raise_exception

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: entity_id, **service_data},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key


async def test_action_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_melcloud_client: AsyncMock,
) -> None:
    """Test an authentication error during an action starts reauthentication."""
    await setup_integration(hass, mock_config_entry)

    mock_melcloud_client.control_ata_unit.side_effect = MelCloudHomeAuthenticationError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ATA_ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
