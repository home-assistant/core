"""Tests for tplink climate platform."""

from datetime import timedelta

from kasa import Device, Feature, Module
from kasa.smart.modules.temperaturecontrol import ThermostatState
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from . import (
    _mocked_device,
    _mocked_feature,
    setup_platform_for_device,
    snapshot_platform,
)
from .const import DEVICE_ID

ENTITY_ID = "climate.thermostat"


@pytest.fixture
def thermostat_modules() -> list[str]:
    """Return the modules of the mocked thermostat."""
    return [Module.Thermostat]


@pytest.fixture
async def mocked_hub(hass: HomeAssistant, thermostat_modules: list[str]) -> Device:
    """Return mocked tplink hub."""

    features = [
        _mocked_feature(
            "temperature",
            type_=Feature.Type.Number,
            category=Feature.Category.Primary,
            unit="celsius",
        ),
        _mocked_feature(
            "target_temperature",
            type_=Feature.Type.Number,
            category=Feature.Category.Primary,
            unit="celsius",
        ),
    ]

    thermostat = _mocked_device(
        alias="thermostat",
        features=features,
        modules=thermostat_modules,
        device_type=Device.Type.Thermostat,
    )

    return _mocked_device(
        alias="hub", children=[thermostat], device_type=Device.Type.Hub
    )


async def test_climate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mocked_hub: Device,
) -> None:
    """Test initialization."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    entity = entity_registry.async_get(ENTITY_ID)
    assert entity
    assert entity.unique_id == f"{DEVICE_ID}_climate"

    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] is HVACAction.HEATING
    )
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 20.2
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22.2


async def test_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    mocked_hub: Device,
) -> None:
    """Snapshot test."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    await snapshot_platform(
        hass, entity_registry, device_registry, snapshot, mock_config_entry.entry_id
    )


async def test_device_does_not_link_via_self(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    mocked_hub: Device,
) -> None:
    """Test a child sharing its parent's device_id does not link to itself."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert devices
    for device in devices:
        assert device.via_device_id != device.id


@pytest.mark.parametrize(
    ("thermostat_modules", "expected_humidity"),
    [
        pytest.param([Module.Thermostat], None, id="without_humidity_sensor"),
        pytest.param(
            [Module.Thermostat, Module.HumiditySensor], 57, id="with_humidity_sensor"
        ),
    ],
)
async def test_current_humidity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mocked_hub: Device,
    expected_humidity: int | None,
) -> None:
    """Test current humidity is reported only for devices with a humidity sensor."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes.get(ClimateEntityStateAttribute.CURRENT_HUMIDITY)
        == expected_humidity
    )


async def test_set_temperature(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mocked_hub: Device
) -> None:
    """Test that set_temperature service calls the setter."""
    mocked_thermostat = mocked_hub.children[0]

    therm_module = mocked_thermostat.modules.get(Module.Thermostat)
    assert therm_module

    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 10},
        blocking=True,
    )

    therm_module.set_target_temperature.assert_called_with(10)


async def test_set_hvac_mode(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mocked_hub: Device
) -> None:
    """Test that set_hvac_mode service works."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    mocked_thermostat = mocked_hub.children[0]
    therm_module = mocked_thermostat.modules.get(Module.Thermostat)
    assert therm_module

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    therm_module.set_state.assert_called_with(False)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: [ENTITY_ID],
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    therm_module.set_state.assert_called_with(True)

    msg = "HVAC mode dry is not valid. Valid HVAC modes are: heat, off"
    with pytest.raises(ServiceValidationError, match=msg):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: [ENTITY_ID],
                ClimateServiceArgument.HVAC_MODE: HVACMode.DRY,
            },
            blocking=True,
        )


async def test_turn_on_and_off(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mocked_hub: Device
) -> None:
    """Test that turn_on and turn_off services work as expected."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    mocked_thermostat = mocked_hub.children[0]
    therm_module = mocked_thermostat.modules.get(Module.Thermostat)
    assert therm_module

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: [ENTITY_ID]},
        blocking=True,
    )

    therm_module.set_state.assert_called_with(False)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: [ENTITY_ID]},
        blocking=True,
    )

    therm_module.set_state.assert_called_with(True)


async def test_unknown_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mocked_hub: Device,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that unknown device modes log a warning and default to off."""
    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )

    mocked_thermostat = mocked_hub.children[0]
    therm_module = mocked_thermostat.modules.get(Module.Thermostat)
    assert therm_module

    therm_module.mode = ThermostatState.Unknown

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.OFF
    assert "Unknown thermostat state, defaulting to OFF" in caplog.text

    # Second update, make sure the warning is not logged again
    caplog.clear()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.OFF
    assert "Unknown thermostat state, defaulting to OFF" not in caplog.text


async def test_missing_feature_attributes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mocked_hub: Device,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a module missing the min/max and unit feature logs an error."""
    mocked_thermostat = mocked_hub.children[0]
    mocked_thermostat.features.pop("target_temperature")
    mocked_thermostat.features.pop("temperature")

    await setup_platform_for_device(
        hass, mock_config_entry, Platform.CLIMATE, mocked_hub
    )
    assert "Unable to get min/max target temperature" in caplog.text
    assert "Unable to get correct temperature unit" in caplog.text
