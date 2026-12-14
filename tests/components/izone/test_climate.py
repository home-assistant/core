"""Tests for iZone climate platform."""

import asyncio
import logging
from unittest.mock import AsyncMock, Mock, PropertyMock, _Call, call, patch

from freezegun.api import FrozenDateTimeFactory
from pizone import Controller, ControllerCommandError, DeviceReconfigurationError, Zone
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.izone.climate import ATTR_CONTROL_ZONE_SOURCE
from homeassistant.components.izone.const import DOMAIN
from homeassistant.components.izone.coordinator import UPDATE_INTERVAL
from homeassistant.components.izone.services import IZoneService, IZoneServiceArgument
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import homeassistant.helpers.device_registry as dr
import homeassistant.helpers.entity_registry as er
import homeassistant.helpers.issue_registry as ir
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from . import setup_integration
from .conftest import create_mock_controller, create_mock_zone

CONTROLLER_ENTITY = "climate.izone_controller_000000001"
ZONE_ENTITY = "climate.living_room"


def _raise_on_controller_property(
    mock_controller: Mock, name: str, message: str
) -> None:
    """Make a controller property raise ValueError without affecting other mocks."""
    # Unique type so PropertyMock does not affect other Mock instances.
    raising_type = type(
        f"Raising{name.title()}Controller_{id(mock_controller)}", (Mock,), {}
    )
    mock_controller.__class__ = raising_type
    setattr(type(mock_controller), name, PropertyMock(side_effect=ValueError(message)))


@pytest.mark.usefixtures("init_integration")
async def test_climate_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Controller and zone climate entities are created from the coordinator."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    # Snapshot covers registry + state payloads; also assert the stable entity_ids
    # used by the rest of this module still resolve after setup.
    assert hass.states.get(CONTROLLER_ENTITY) is not None
    assert hass.states.get(ZONE_ENTITY) is not None


@pytest.mark.usefixtures("init_integration")
async def test_zone_device_linked_to_controller(
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The zone device is linked to the controller device via via_device_id."""
    controller_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "000000001"), mock_config_entry.entry_id
    )
    zone_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "000000001", 0),  # type:ignore[arg-type]
        mock_config_entry.entry_id,
    )
    assert controller_device is not None
    assert zone_device is not None
    assert zone_device.via_device_id == controller_device.id


async def test_set_controller_temperature_when_controller_owns(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
) -> None:
    """Controller accepts target temperature commands when it owns the unit target."""
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 23.5,
        },
        blocking=True,
    )

    mock_controller.set_temp_setpoint.assert_awaited_once_with(23.5)


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(CONTROLLER_ENTITY, id="controller"),
        pytest.param(ZONE_ENTITY, id="zone"),
    ],
)
@pytest.mark.usefixtures("mock_create_discovery")
async def test_set_temperature_rejects_off_step_setpoint(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_controller: Mock,
    mock_zones: list[Mock],
    entity_id: str,
) -> None:
    """In-range setpoints that are not multiples of 0.5 raise before reaching pizone."""
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 24.3},
            blocking=True,
        )

    assert err.value.translation_key == "invalid_temperature_step"
    mock_controller.set_temp_setpoint.assert_not_awaited()
    mock_zones[0].set_temp_setpoint.assert_not_awaited()


@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(CONTROLLER_ENTITY, id="controller"),
        pytest.param(ZONE_ENTITY, id="zone"),
    ],
)
@pytest.mark.usefixtures("mock_create_discovery")
async def test_set_temperature_normalizes_fahrenheit_setpoint(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_controller: Mock,
    mock_zones: list[Mock],
    entity_id: str,
) -> None:
    """Fahrenheit conversion noise is snapped to the 0.5 °C step."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)
    setters = {
        CONTROLLER_ENTITY: mock_controller.set_temp_setpoint,
        ZONE_ENTITY: mock_zones[0].set_temp_setpoint,
    }

    # 74.3 °F converts to 23.499999999999996 °C.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 74.3},
        blocking=True,
    )

    setters[entity_id].assert_awaited_once_with(23.5)


@pytest.mark.parametrize(
    ("is_on", "hvac_mode", "expected_calls"),
    [
        pytest.param(
            False,
            HVACMode.HEAT,
            [
                call.set_on(True),
                call.set_mode(Controller.Mode.HEAT),
                call.set_temp_setpoint(21.0),
            ],
            id="turns_on",
        ),
        pytest.param(
            True,
            HVACMode.HEAT,
            [call.set_mode(Controller.Mode.HEAT), call.set_temp_setpoint(21.0)],
            id="already_on",
        ),
        pytest.param(
            True,
            HVACMode.OFF,
            [call.set_on(False), call.set_temp_setpoint(21.0)],
            id="turns_off",
        ),
    ],
)
@pytest.mark.usefixtures("mock_create_discovery")
async def test_set_controller_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_controller: Mock,
    is_on: bool,
    hvac_mode: HVACMode,
    expected_calls: list[_Call],
) -> None:
    """The controller switches mode before applying the temperature."""
    mock_controller.is_on = is_on
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)
    mock_controller.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 21,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    assert mock_controller.method_calls == expected_calls


@pytest.mark.parametrize(
    ("hvac_mode", "expected_calls"),
    [
        pytest.param(HVACMode.HEAT_COOL, [call.set_temp_setpoint(21.0)], id="auto"),
        pytest.param(
            HVACMode.FAN_ONLY,
            [call.set_temp_setpoint(21.0), call.set_mode(Zone.Mode.OPEN)],
            id="open",
        ),
        pytest.param(
            HVACMode.OFF,
            [call.set_temp_setpoint(21.0), call.set_mode(Zone.Mode.CLOSE)],
            id="close",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_set_zone_temperature_with_hvac_mode(
    hass: HomeAssistant,
    mock_zones: list[Mock],
    hvac_mode: HVACMode,
    expected_calls: list[_Call],
) -> None:
    """A zone's mode goes last, as setting its temperature selects auto."""
    mock_zones[0].reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ZONE_ENTITY,
            ClimateServiceArgument.TEMPERATURE: 21,
            ClimateServiceArgument.HVAC_MODE: hvac_mode,
        },
        blocking=True,
    )

    assert mock_zones[0].method_calls == expected_calls


@pytest.mark.parametrize(
    ("entity_id", "temperature", "hvac_mode", "translation_key"),
    [
        pytest.param(
            CONTROLLER_ENTITY,
            21,
            HVACMode.AUTO,
            "not_valid_hvac_mode",
            id="controller_mode",
        ),
        pytest.param(
            CONTROLLER_ENTITY,
            24.3,
            HVACMode.HEAT,
            "invalid_temperature_step",
            id="controller_temperature",
        ),
        pytest.param(
            ZONE_ENTITY, 21, HVACMode.HEAT, "not_valid_hvac_mode", id="zone_mode"
        ),
        pytest.param(
            ZONE_ENTITY,
            24.3,
            HVACMode.OFF,
            "invalid_temperature_step",
            id="zone_temperature",
        ),
    ],
)
@pytest.mark.usefixtures("mock_create_discovery")
async def test_set_temperature_with_hvac_mode_rejects_before_sending(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_controller: Mock,
    mock_zones: list[Mock],
    entity_id: str,
    temperature: float,
    hvac_mode: HVACMode,
    translation_key: str,
) -> None:
    """An invalid mode or temperature sends neither to the device."""
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)
    mock_controller.reset_mock()
    mock_zones[0].reset_mock()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.TEMPERATURE: temperature,
                ClimateServiceArgument.HVAC_MODE: hvac_mode,
            },
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    assert mock_controller.method_calls == []
    assert mock_zones[0].method_calls == []


@pytest.mark.usefixtures("init_integration")
async def test_set_controller_hvac_and_fan(
    hass: HomeAssistant,
    mock_controller: Mock,
) -> None:
    """HVAC and fan mode services call through to the controller."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_controller.set_mode.assert_awaited_once_with(Controller.Mode.HEAT)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.FAN_MODE: "high",
        },
        blocking=True,
    )
    mock_controller.set_fan.assert_awaited_once_with(Controller.Fan.HIGH)


async def test_unknown_fan_mode_reports_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown SysFan from the library surfaces as display-only fan_mode unknown."""
    mock_controller.zones = mock_zones
    _raise_on_controller_property(mock_controller, "fan", "quiet")

    with caplog.at_level(logging.WARNING):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get(CONTROLLER_ENTITY)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE
    assert state.attributes[ClimateEntityStateAttribute.FAN_MODE] == "unknown"
    assert "unknown" not in (
        state.attributes.get(ClimateEntityCapabilityAttribute.FAN_MODES) or []
    )
    assert "Unknown SysFan from iZone controller" in caplog.text
    assert "quiet" in caplog.text
    assert "attach diagnostics" in caplog.text


async def test_unknown_mode_keeps_entity_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown SysMode leaves HVAC state unknown without marking unavailable."""
    mock_controller.zones = mock_zones
    _raise_on_controller_property(mock_controller, "mode", "turbo")

    with caplog.at_level(logging.WARNING):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get(CONTROLLER_ENTITY)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE]
        == mock_controller.temp_return
    )
    assert "Unknown SysMode from iZone controller" in caplog.text
    assert "turbo" in caplog.text
    assert "attach diagnostics" in caplog.text


@pytest.mark.usefixtures("init_integration")
async def test_set_zone_mode(
    hass: HomeAssistant,
    mock_zones: list[Mock],
) -> None:
    """Zone HVAC mode changes call the zone library API."""
    zone = mock_zones[0]
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ZONE_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    zone.set_mode.assert_awaited_once_with(Zone.Mode.CLOSE)


@pytest.mark.parametrize(
    ("mock_zones", "service", "expected_mode"),
    [
        pytest.param(
            [create_mock_zone(index=0, name="Living Room")],
            ClimateService.TURN_ON,
            Zone.Mode.AUTO,
            id="turn_on_auto_zone",
        ),
        pytest.param(
            [create_mock_zone(index=0, name="Living Room", zone_type=Zone.Type.OPCL)],
            ClimateService.TURN_ON,
            Zone.Mode.OPEN,
            id="turn_on_open_close_zone",
        ),
        pytest.param(
            [create_mock_zone(index=0, name="Living Room")],
            ClimateService.TURN_OFF,
            Zone.Mode.CLOSE,
            id="turn_off",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_zone_turn_on_off(
    hass: HomeAssistant,
    mock_zones: list[Mock],
    service: str,
    expected_mode: Zone.Mode,
) -> None:
    """Turning a zone on uses its type's open mode; turning it off closes it."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ZONE_ENTITY},
        blocking=True,
    )
    mock_zones[0].set_mode.assert_awaited_once_with(expected_mode)


@pytest.mark.usefixtures("init_integration")
async def test_controller_turn_on(
    hass: HomeAssistant,
    mock_controller: Mock,
) -> None:
    """Turning the controller on switches the system on."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: CONTROLLER_ENTITY},
        blocking=True,
    )
    mock_controller.set_on.assert_awaited_once_with(True)


@pytest.mark.parametrize(
    ("preset_mode", "expected_free_air"),
    [
        pytest.param(PRESET_ECO, True, id="eco"),
        pytest.param(PRESET_NONE, False, id="none"),
    ],
)
async def test_set_preset_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    preset_mode: str,
    expected_free_air: bool,
) -> None:
    """The eco preset switches free air on, and none switches it off."""
    mock_controller.free_air_enabled = True
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.PRESET_MODE: preset_mode,
        },
        blocking=True,
    )
    mock_controller.set_free_air.assert_awaited_once_with(expected_free_air)


@pytest.mark.parametrize(
    "mock_controller",
    [create_mock_controller(free_air_enabled=True, free_air=True, zones_total=1)],
)
async def test_free_air_shows_fan_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """Free air shows as fan only with the eco preset, and only off/fan only remain."""
    mock_controller.zones = mock_zones
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(CONTROLLER_ENTITY)
    assert state is not None
    assert state.state == HVACMode.FAN_ONLY
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.FAN_ONLY,
    ]
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_ECO


@pytest.mark.parametrize(
    ("zone_mode", "expected_hvac_mode", "has_target_temperature"),
    [
        pytest.param(Zone.Mode.AUTO, HVACMode.HEAT_COOL, True, id="auto"),
        pytest.param(Zone.Mode.OPEN, HVACMode.FAN_ONLY, False, id="open"),
        pytest.param(Zone.Mode.CLOSE, HVACMode.OFF, False, id="close"),
    ],
)
async def test_auto_zone_target_temperature_follows_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_zones: list[Mock],
    zone_mode: Zone.Mode,
    expected_hvac_mode: HVACMode,
    has_target_temperature: bool,
) -> None:
    """An auto zone only offers a setpoint while it is in auto mode."""
    mock_zones[0].mode = zone_mode
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ZONE_ENTITY)
    assert state is not None
    assert state.state == expected_hvac_mode
    assert (
        bool(
            state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
            & ClimateEntityFeature.TARGET_TEMPERATURE
        )
        is has_target_temperature
    )
    assert (
        ClimateEntityStateAttribute.TARGET_TEMPERATURE in state.attributes
    ) is has_target_temperature


async def test_target_temperature_when_controller_owns(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
) -> None:
    """TARGET_TEMPERATURE is enabled when the controller owns the unit target."""
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert (
        entity.attributes["supported_features"]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    ) == ClimateEntityFeature.TARGET_TEMPERATURE


async def test_target_temperature_when_zone_owns(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """TARGET_TEMPERATURE stays off when a zone owns the unit target."""
    mock_controller.control_setpoint_owner = mock_zones[0]
    mock_controller.control_setpoint = mock_zones[0].temp_setpoint
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert (
        entity.attributes["supported_features"]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    ) == 0


async def test_target_temperature_feature_follows_live_ownership(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """TARGET_TEMPERATURE tracks ownership changes after setup."""
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert (
        entity.attributes["supported_features"]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    ) == ClimateEntityFeature.TARGET_TEMPERATURE

    mock_controller.control_setpoint_owner = mock_zones[0]
    mock_controller.control_setpoint = mock_zones[0].temp_setpoint
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert (
        entity.attributes["supported_features"]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    ) == 0
    assert entity.attributes[ATTR_CONTROL_ZONE_SOURCE] == ZONE_ENTITY

    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert (
        entity.attributes["supported_features"]
        & ClimateEntityFeature.TARGET_TEMPERATURE
    ) == ClimateEntityFeature.TARGET_TEMPERATURE
    assert ATTR_CONTROL_ZONE_SOURCE not in entity.attributes


async def test_control_zone_extra_attributes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """Legacy extras report the active zone; source points at its climate entity."""
    mock_controller.zone_ctrl = 0
    mock_zones[0].name = "Kitchen"
    mock_zones[0].temp_current = 19.4
    mock_zones[0].temp_setpoint = 22.5
    mock_controller.control_setpoint_owner = mock_zones[0]
    mock_controller.control_setpoint = 22.5
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert entity.attributes["control_zone"] == 0
    assert entity.attributes["control_zone_name"] == "Kitchen"
    assert entity.attributes["control_zone_setpoint"] == 22.5
    assert entity.attributes[ATTR_CONTROL_ZONE_SOURCE] == "climate.kitchen"
    assert entity.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 19.4
    # TARGET_TEMPERATURE feature is off; target is only on the legacy extra.
    assert ClimateEntityStateAttribute.TARGET_TEMPERATURE not in entity.attributes


async def test_control_zone_source_controller_owner(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
) -> None:
    """Source is omitted when the controller owns control; current uses return air."""
    mock_controller.control_setpoint_owner = mock_controller
    mock_controller.control_setpoint = mock_controller.temp_setpoint
    mock_controller.temp_return = 21.0
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert ATTR_CONTROL_ZONE_SOURCE not in entity.attributes
    assert entity.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 21.0
    assert entity.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 24.0


@pytest.mark.parametrize(
    "zone_ctrl",
    [
        pytest.param(99, id="unmatched_index"),
        pytest.param(None, id="missing_ctrlzone"),
    ],
)
async def test_control_zone_source_unmatched_owner(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    zone_ctrl: int | None,
) -> None:
    """Source is omitted when no owner matches; current uses return air."""
    mock_controller.zone_ctrl = zone_ctrl
    mock_controller.control_setpoint_owner = None
    mock_controller.control_setpoint = None
    mock_controller.temp_return = 21.0
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert ATTR_CONTROL_ZONE_SOURCE not in entity.attributes
    assert entity.attributes["control_zone"] == zone_ctrl
    assert entity.attributes["control_zone_name"] is None
    assert entity.attributes["control_zone_setpoint"] is None
    assert entity.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 21.0


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled_zone"),
        pytest.param(er.RegistryEntryDisabler.USER, id="disabled_zone"),
    ],
)
async def test_control_zone_source_follows_entity_id_rename(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Source tracks the zone climate entity_id after a rename."""
    entity_registry.async_get_or_create(
        CLIMATE_DOMAIN,
        DOMAIN,
        "000000001_z1",
        suggested_object_id="living_room",
        disabled_by=disabled_by,
    )
    mock_controller.control_setpoint_owner = mock_zones[0]
    mock_controller.control_setpoint = mock_zones[0].temp_setpoint
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert entity.attributes[ATTR_CONTROL_ZONE_SOURCE] == ZONE_ENTITY

    entity_registry.async_update_entity(
        ZONE_ENTITY, new_entity_id="climate.renamed_zone"
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert entity.attributes[ATTR_CONTROL_ZONE_SOURCE] == "climate.renamed_zone"


async def test_control_zone_source_follows_library_zone_owner(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
) -> None:
    """Source maps the library zone owner even when a CONST sibling has no temp."""
    kitchen = create_mock_zone(index=0, name="Kitchen", temp_current=19.4)
    mock_controller.zones_total = 2
    mock_controller.zones = [
        kitchen,
        create_mock_zone(
            index=1,
            name="Bypass",
            temp_current=None,
            zone_type=Zone.Type.CONST,
        ),
    ]
    mock_controller.control_setpoint_owner = kitchen
    mock_controller.control_setpoint = kitchen.temp_setpoint
    await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert entity.attributes[ATTR_CONTROL_ZONE_SOURCE] == "climate.kitchen"
    assert entity.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 19.4


async def test_const_control_zone_current_temperature_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """CONST CtrlZone is unexpected: current unknown, source still set, log once."""
    bypass = create_mock_zone(
        index=1,
        name="Bypass",
        temp_current=None,
        zone_type=Zone.Type.CONST,
    )
    mock_controller.zones_total = 2
    mock_controller.zones = [
        create_mock_zone(index=0, name="Kitchen", temp_current=19.4),
        bypass,
    ]
    mock_controller.zone_ctrl = 1
    mock_controller.control_setpoint_owner = bypass
    mock_controller.control_setpoint = None
    mock_controller.temp_return = 22.0

    with caplog.at_level(logging.WARNING):
        await setup_integration(hass, mock_config_entry)

    entity = hass.states.get(CONTROLLER_ENTITY)
    assert entity is not None
    assert entity.attributes[ATTR_CONTROL_ZONE_SOURCE] == "climate.bypass"
    assert (
        entity.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) is None
    )
    assert "Unexpected iZone control zone" in caplog.text
    assert "attach diagnostics" in caplog.text
    assert caplog.text.count("Unexpected iZone control zone") == 1

    with caplog.at_level(logging.WARNING):
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert caplog.text.count("Unexpected iZone control zone") == 1


@pytest.mark.usefixtures("init_integration")
async def test_refresh_failure_makes_entities_unavailable(
    hass: HomeAssistant,
    mock_controller: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Coordinator refresh failure marks controller and zone unavailable."""
    mock_controller.refresh_all = AsyncMock(side_effect=ConnectionError("offline"))
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(ZONE_ENTITY).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("refresh_error", "connected"),
    [
        pytest.param(ConnectionError("offline"), True, id="bridge_unreachable"),
        pytest.param(None, False, id="system_offline"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_unavailable_logged_once_until_reconnect(
    hass: HomeAssistant,
    mock_controller: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    refresh_error: Exception | None,
    connected: bool,
) -> None:
    """Entities go unavailable with one log line, and one more on recovery."""
    assert hass.states.get(CONTROLLER_ENTITY).state == HVACMode.COOL
    assert hass.states.get(ZONE_ENTITY).state == HVACMode.HEAT_COOL

    mock_controller.refresh_all.side_effect = refresh_error
    mock_controller.connected = connected
    # Repeated failed polls must not log again.
    for _ in range(3):
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(ZONE_ENTITY).state == STATE_UNAVAILABLE
    assert caplog.text.count("Error fetching izone 000000001 data") == 1

    mock_controller.refresh_all.side_effect = None
    mock_controller.connected = True
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(CONTROLLER_ENTITY).state == HVACMode.COOL
    assert hass.states.get(ZONE_ENTITY).state == HVACMode.HEAT_COOL
    assert (
        "homeassistant.components.izone.coordinator",
        logging.INFO,
        "Fetching izone 000000001 data recovered",
    ) in caplog.record_tuples


@pytest.mark.parametrize(
    ("command_error", "expect_unavailable", "translation_key"),
    [
        pytest.param(
            ControllerCommandError("rejected"),
            False,
            "command_rejected",
            id="command_error_stays_available",
        ),
        pytest.param(
            ConnectionError("disconnected"),
            True,
            "unable_to_connect",
            id="connection_error_marks_unavailable",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_controller_command_error_handling(
    hass: HomeAssistant,
    mock_controller: Mock,
    command_error: Exception,
    expect_unavailable: bool,
    translation_key: str,
) -> None:
    """Rejected and transport failures raise HomeAssistantError; only transport clears availability."""
    assert hass.states.get(CONTROLLER_ENTITY).state == HVACMode.COOL

    mock_controller.set_fan = AsyncMock(side_effect=command_error)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
                ClimateServiceArgument.FAN_MODE: "low",
            },
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key
    is_unavailable = hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE
    assert is_unavailable is expect_unavailable


@pytest.mark.usefixtures("init_integration")
async def test_command_on_reconfigured_system_reloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_controller: Mock,
) -> None:
    """Commands refused because the system was reprogrammed reload the entry once."""
    mock_controller.set_fan = AsyncMock(
        side_effect=DeviceReconfigurationError({"NoOfZones": (1, 2)})
    )
    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        results = await asyncio.gather(
            *(
                hass.services.async_call(
                    CLIMATE_DOMAIN,
                    ClimateService.SET_FAN_MODE,
                    {
                        TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
                        ClimateServiceArgument.FAN_MODE: fan_mode,
                    },
                    blocking=True,
                )
                for fan_mode in ("low", "high")
            ),
            return_exceptions=True,
        )

    assert all(
        isinstance(result, HomeAssistantError)
        and result.translation_key == "system_reconfigured"
        for result in results
    )
    mock_schedule_reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("init_integration")
async def test_controller_rejected_command_does_not_log_warning(
    hass: HomeAssistant,
    mock_controller: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rejected commands raise HomeAssistantError without a duplicate warning log."""
    mock_controller.set_fan = AsyncMock(side_effect=ControllerCommandError("rejected"))
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
                ClimateServiceArgument.FAN_MODE: "low",
            },
            blocking=True,
        )

    assert err.value.translation_key == "command_rejected"
    assert not any(
        record.name.startswith("homeassistant.components.izone")
        for record in caplog.records
    )


@pytest.mark.parametrize(
    ("command_error", "expect_unavailable", "translation_key"),
    [
        pytest.param(
            ControllerCommandError("rejected"),
            False,
            "command_rejected",
            id="command_error_stays_available",
        ),
        pytest.param(
            ConnectionError("disconnected"),
            True,
            "unable_to_connect",
            id="connection_error_marks_unavailable",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_zone_command_error_handling(
    hass: HomeAssistant,
    mock_zones: list[Mock],
    command_error: Exception,
    expect_unavailable: bool,
    translation_key: str,
) -> None:
    """Zone command errors raise HomeAssistantError; only transport clears availability."""
    assert hass.states.get(CONTROLLER_ENTITY).state == HVACMode.COOL
    assert hass.states.get(ZONE_ENTITY) is not None

    mock_zones[0].set_mode = AsyncMock(side_effect=command_error)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ZONE_ENTITY,
                ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
            },
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key
    assert (
        hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE
    ) is expect_unavailable
    assert (
        hass.states.get(ZONE_ENTITY).state == STATE_UNAVAILABLE
    ) is expect_unavailable


@pytest.mark.parametrize(
    "mock_controller",
    [
        create_mock_controller(
            free_air_enabled=True,
            free_air=True,
            zone_ctrl=1,
            zones_total=1,
        )
    ],
)
async def test_set_hvac_mode_free_air_noop_when_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """Free-air fan_only does not send commands when the system is already on."""
    mock_controller.zones = mock_zones
    await setup_integration(hass, mock_config_entry)

    mock_controller.set_mode = AsyncMock()
    mock_controller.set_on = AsyncMock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY,
        },
        blocking=True,
    )

    mock_controller.set_mode.assert_not_called()
    mock_controller.set_on.assert_not_called()


@pytest.mark.parametrize(
    "mock_controller",
    [
        create_mock_controller(
            free_air_enabled=True,
            free_air=True,
            zone_ctrl=1,
            zones_total=1,
        )
    ],
)
async def test_set_hvac_mode_free_air_noop_when_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """Free-air fan_only while unavailable must not restore availability."""
    mock_controller.zones = mock_zones
    await setup_integration(hass, mock_config_entry)

    mock_controller.set_fan = AsyncMock(side_effect=ConnectionError("disconnected"))
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
                ClimateServiceArgument.FAN_MODE: "low",
            },
            blocking=True,
        )
    assert hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE

    mock_controller.set_mode = AsyncMock()
    mock_controller.set_on = AsyncMock()

    # Service calls are rejected for unavailable entities; call the entity method
    # directly so the free-air early-return path is still covered.
    entity = hass.data[CLIMATE_DOMAIN].get_entity(CONTROLLER_ENTITY)
    assert entity is not None
    await entity.async_set_hvac_mode(HVACMode.FAN_ONLY)

    mock_controller.set_mode.assert_not_called()
    mock_controller.set_on.assert_not_called()
    assert hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "mock_controller",
    [
        create_mock_controller(
            free_air_enabled=True,
            free_air=True,
            is_on=False,
            zone_ctrl=1,
            zones_total=1,
        )
    ],
)
async def test_set_hvac_mode_free_air_turns_on_when_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """Free-air fan_only turns the system on before skipping the mode change."""
    mock_controller.zones = mock_zones
    await setup_integration(hass, mock_config_entry)

    mock_controller.set_on = AsyncMock()
    mock_controller.set_mode = AsyncMock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY,
        },
        blocking=True,
    )

    mock_controller.set_on.assert_awaited_once_with(True)
    mock_controller.set_mode.assert_not_called()


@pytest.mark.parametrize(
    "mock_controller",
    [
        create_mock_controller(
            free_air_enabled=True,
            free_air=True,
            zone_ctrl=1,
            zones_total=1,
        )
    ],
)
async def test_set_hvac_mode_off_while_free_air(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """Off is sent before the free-air early return."""
    mock_controller.zones = mock_zones
    await setup_integration(hass, mock_config_entry)

    mock_controller.set_on = AsyncMock()
    mock_controller.set_mode = AsyncMock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    mock_controller.set_on.assert_awaited_once_with(False)
    mock_controller.set_mode.assert_not_called()


@pytest.mark.parametrize(
    "mock_controller",
    [create_mock_controller(is_on=False, zone_ctrl=1, zones_total=1)],
)
async def test_set_hvac_mode_connection_error_on_turn_on_skips_set_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_create_discovery: AsyncMock,
    mock_controller: Mock,
    mock_zones: list[Mock],
) -> None:
    """A transport failure turning on does not continue to set_mode."""
    mock_controller.zones = mock_zones
    await setup_integration(hass, mock_config_entry)

    mock_controller.set_on = AsyncMock(side_effect=ConnectionError("disconnected"))
    mock_controller.set_mode = AsyncMock()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
                ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )

    mock_controller.set_on.assert_awaited_once_with(True)
    mock_controller.set_mode.assert_not_called()
    assert hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_command_connection_error_recovers_on_coordinator_refresh(
    hass: HomeAssistant,
    mock_controller: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Entities recover when a later coordinator refresh succeeds after a transport failure."""
    mock_controller.set_fan = AsyncMock(side_effect=ConnectionError("disconnected"))
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: CONTROLLER_ENTITY,
                ClimateServiceArgument.FAN_MODE: "low",
            },
            blocking=True,
        )

    assert hass.states.get(CONTROLLER_ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(ZONE_ENTITY).state == STATE_UNAVAILABLE

    mock_controller.refresh_all = AsyncMock()
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(CONTROLLER_ENTITY).state == HVACMode.COOL
    assert hass.states.get(ZONE_ENTITY).state == HVACMode.HEAT_COOL


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("service", "setter"),
    [
        pytest.param(IZoneService.AIRFLOW_MIN, "set_airflow_min", id="min"),
        pytest.param(IZoneService.AIRFLOW_MAX, "set_airflow_max", id="max"),
    ],
)
async def test_deprecated_airflow_action_still_works_and_raises_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_zones: list[Mock],
    service: str,
    setter: str,
) -> None:
    """Deprecated airflow actions still set the limit and raise a repair issue."""
    await hass.services.async_call(
        DOMAIN,
        service,
        {
            CommonServiceArgument.ENTITY_ID: ZONE_ENTITY,
            IZoneServiceArgument.AIRFLOW: 40,
        },
        blocking=True,
    )

    getattr(mock_zones[0], setter).assert_awaited_once_with(40)
    issue = issue_registry.async_get_issue(DOMAIN, f"deprecated_action_{service}")
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.6.0"
    assert issue.translation_placeholders == {"action": f"{DOMAIN}.{service}"}


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("service", "airflow"),
    [
        pytest.param(IZoneService.AIRFLOW_MIN, 41, id="min-int"),
        pytest.param(IZoneService.AIRFLOW_MAX, 41, id="max-int"),
        pytest.param(IZoneService.AIRFLOW_MIN, 40.9, id="min-float"),
        pytest.param(IZoneService.AIRFLOW_MAX, 40.9, id="max-float"),
    ],
)
async def test_airflow_rejects_non_multiples_of_five(
    hass: HomeAssistant,
    mock_zones: list[Mock],
    service: str,
    airflow: float,
) -> None:
    """Airflow services reject values that are not multiples of 5."""
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                CommonServiceArgument.ENTITY_ID: ZONE_ENTITY,
                IZoneServiceArgument.AIRFLOW: airflow,
            },
            blocking=True,
        )

    mock_zones[0].set_airflow_min.assert_not_called()
    mock_zones[0].set_airflow_max.assert_not_called()


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "service",
    [
        pytest.param(IZoneService.AIRFLOW_MIN, id="min"),
        pytest.param(IZoneService.AIRFLOW_MAX, id="max"),
    ],
)
async def test_airflow_rejects_controller(
    hass: HomeAssistant,
    mock_zones: list[Mock],
    service: str,
) -> None:
    """Airflow services reject the controller entity."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                CommonServiceArgument.ENTITY_ID: CONTROLLER_ENTITY,
                IZoneServiceArgument.AIRFLOW: 40,
            },
            blocking=True,
        )

    assert err.value.translation_key == "airflow_zone_only"
    mock_zones[0].set_airflow_min.assert_not_called()
    mock_zones[0].set_airflow_max.assert_not_called()
