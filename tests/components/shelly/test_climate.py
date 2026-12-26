"""Tests for Shelly climate platform."""

from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, Mock, PropertyMock

from aioshelly.const import (
    BLU_TRV_IDENTIFIER,
    MODEL_BLU_GATEWAY_G3,
    MODEL_VALVE,
    MODEL_WALL_DISPLAY,
)
from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError
import pytest
from pytest_homeassistant.common import (
    async_load_json_object_fixture,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_LOW,
    PRESET_NONE,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN, SceneService
from homeassistant.components.shelly.climate import (
    PRESET_FROST_PROTECTION,
    ShellyClimateExtraStoredData,
)
from homeassistant.components.shelly.const import (
    DOMAIN,
    MODEL_LINKEDGO_ST802_THERMOSTAT,
    MODEL_LINKEDGO_ST1820_THERMOSTAT,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import (
    MOCK_MAC,
    init_integration,
    mutate_rpc_device_status,
    patch_platforms,
    register_device,
    register_entity,
)
from .conftest import MOCK_STATUS_COAP

SENSOR_BLOCK_ID = 3
DEVICE_BLOCK_ID = 4
EMETER_BLOCK_ID = 5
GAS_VALVE_BLOCK_ID = 6
ENTITY_ID = f"{CLIMATE_DOMAIN}.test_name"


@pytest.fixture(autouse=True)
def fixture_platforms():
    """Limit platforms under test."""
    with patch_platforms([Platform.CLIMATE, Platform.SWITCH]):
        yield


async def test_climate_hvac_mode(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test climate hvac mode service."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(
        mock_block_device.blocks[SENSOR_BLOCK_ID],
        "sensor_ids",
        {"battery": 98, "valvePos": 50, "targetTemp": 21.0},
    )
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    await init_integration(hass, 1, sleep_period=1000, model=MODEL_VALVE)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Test initial hvac mode - off
    assert hass.states.get(ENTITY_ID) == snapshot(name=f"{ENTITY_ID}-state")

    assert entity_registry.async_get(ENTITY_ID) == snapshot(name=f"{ENTITY_ID}-entry")

    # Test set hvac mode heat
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_block_device.set_thermostat_state.assert_called_once_with(
        0, target_t_enabled=1, target_t=20.0
    )

    monkeypatch.setattr(mock_block_device.blocks[SENSOR_BLOCK_ID], "targetTemp", 20.0)
    mock_block_device.mock_update()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.HEAT

    # Test set hvac mode off
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )

    mock_block_device.set_thermostat_state.assert_called_with(
        0, target_t_enabled=1, target_t=4.0
    )

    monkeypatch.setattr(mock_block_device.blocks[SENSOR_BLOCK_ID], "targetTemp", 4.0)
    mock_block_device.mock_update()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.OFF

    # Test unavailable on error
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 1)
    mock_block_device.mock_update()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "target_temp",
    [pytest.param(22, id="int"), pytest.param(22.5, id="float")],
)
async def test_climate_hvac_mode_off_remembers_target(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    target_temp: float,
) -> None:
    """Test turning off remembers the target reported by the device for heat."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    await init_integration(hass, 1, sleep_period=1000, model=MODEL_VALVE)
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    monkeypatch.setattr(
        mock_block_device.blocks[SENSOR_BLOCK_ID], "targetTemp", target_temp
    )
    mock_block_device.mock_update()

    for hvac_mode in (HVACMode.OFF, HVACMode.HEAT):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: hvac_mode,
            },
            blocking=True,
        )

    mock_block_device.set_thermostat_state.assert_called_with(
        0, target_t_enabled=1, target_t=target_temp
    )


async def test_climate_set_temperature(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test climate set temperature service."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    await init_integration(hass, 1, sleep_period=1000)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == HVACMode.OFF
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 4

    # Test set temperature
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 23},
        blocking=True,
    )

    mock_block_device.set_thermostat_state.assert_called_once_with(
        0, target_t_enabled=1, target_t=23.0
    )
    mock_block_device.set_thermostat_state.reset_mock()

    # Test conversion from C to F
    monkeypatch.setattr(
        mock_block_device,
        "settings",
        {
            "thermostats": [
                {"target_t": {"units": "F"}},
            ]
        },
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 20},
        blocking=True,
    )

    mock_block_device.set_thermostat_state.assert_called_once_with(
        0, target_t_enabled=1, target_t=68.0
    )


async def test_climate_set_preset_mode(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test climate set preset mode service."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "mode", None)
    await init_integration(hass, 1, sleep_period=1000, model=MODEL_VALVE)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_NONE

    # Test set Profile2
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: "Profile2",
        },
        blocking=True,
    )

    mock_block_device.set_thermostat_state.assert_called_once_with(
        0, schedule=1, schedule_profile=2
    )

    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "mode", 2)
    mock_block_device.mock_update()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == "Profile2"

    # Set preset to none
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    assert len(mock_block_device.set_thermostat_state.mock_calls) == 2
    mock_block_device.set_thermostat_state.assert_called_with(0, schedule=0)

    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "mode", 0)
    mock_block_device.mock_update()

    assert (state := hass.states.get(ENTITY_ID))
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_NONE


async def test_block_restored_climate(
    hass: HomeAssistant,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored climate."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    # Non-climate entities of the entry are skipped when restoring
    register_entity(
        hass, SWITCH_DOMAIN, "test_switch", "relay_0", entry, device_id=device.id
    )
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )
    attrs = {"current_temperature": 20.5, "temperature": 4.0}
    extra_data = {"last_target_temp": 22.0}
    mock_restore_cache_with_extra_data(
        hass, ((State(entity_id, HVACMode.OFF, attributes=attrs), extra_data),)
    )

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 4.0

    # Partial update, should not change state
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 4.0

    # Make device online
    monkeypatch.setattr(mock_block_device, "initialized", True)
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 4.0

    # Test set hvac mode heat, target temp should be set to last target temp (22)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_block_device.set_thermostat_state.assert_called_once_with(
        0, target_t_enabled=1, target_t=22.0
    )

    monkeypatch.setattr(mock_block_device.blocks[SENSOR_BLOCK_ID], "targetTemp", 22.0)
    mock_block_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 22.0


async def test_block_restored_climate_us_customary(
    hass: HomeAssistant,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored climate with US CUSTOMARY unit system."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )
    attrs = {"current_temperature": 67, "temperature": 39}
    extra_data = {"last_target_temp": 10.0}
    mock_restore_cache_with_extra_data(
        hass, ((State(entity_id, HVACMode.OFF, attributes=attrs), extra_data),)
    )

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 39
    assert state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) == 67

    # Partial update, should not change state
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 39
    assert state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) == 67

    # Make device online
    monkeypatch.setattr(mock_block_device, "initialized", True)
    monkeypatch.setattr(mock_block_device.blocks[SENSOR_BLOCK_ID], "targetTemp", 4.0)
    monkeypatch.setattr(mock_block_device.blocks[SENSOR_BLOCK_ID], "temp", 18.2)
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 39
    assert state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) == 65

    # Test set hvac mode heat, target temp should be set to last target temp (10.0/50)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_block_device.set_thermostat_state.assert_called_once_with(
        0, target_t_enabled=1, target_t=10.0
    )

    monkeypatch.setattr(mock_block_device.blocks[SENSOR_BLOCK_ID], "targetTemp", 10.0)
    mock_block_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 50


# Extra data saved before 2026.11 only holds the last target temperature
_LEGACY_EXTRA_DATA = {"last_target_temp": 15.0}


@pytest.mark.parametrize(
    (
        "unit_system",
        "attrs",
        "extra_data",
        "expected_target",
        "expected_current",
        "expected_heat_target",
    ),
    [
        pytest.param(
            METRIC_SYSTEM,
            {
                "current_temperature": 64.4,
                "temperature": 68,
                "temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            _LEGACY_EXTRA_DATA,
            20.0,
            18.0,
            20.0,
            id="fahrenheit_restored_on_metric",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {
                "current_temperature": 18.0,
                "temperature": 20.0,
                "temperature_unit": UnitOfTemperature.CELSIUS,
            },
            _LEGACY_EXTRA_DATA,
            68,
            64,
            20.0,
            id="celsius_restored_on_us_customary",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {"current_temperature": 18.0, "temperature": 20},
            _LEGACY_EXTRA_DATA,
            20.0,
            18.0,
            20.0,
            id="legacy_without_unit_metric",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {"current_temperature": 64.4, "temperature": 68},
            _LEGACY_EXTRA_DATA,
            68,
            64,
            20.0,
            id="legacy_without_unit_us_customary",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {
                "current_temperature": 18.0,
                "temperature": 20.0,
                "temperature_unit": "invalid",
            },
            _LEGACY_EXTRA_DATA,
            None,
            None,
            15.0,
            id="invalid_unit",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {
                "native_current_temperature": 18.0,
                "native_target_temperature": None,
                "native_target_temperature_high": None,
                "native_target_temperature_low": None,
                "native_temperature_unit": UnitOfTemperature.CELSIUS,
                "last_target_temp": 15.0,
            },
            None,
            18.0,
            15.0,
            id="extra_data",
        ),
    ],
)
async def test_block_restored_climate_temperature_unit(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
    unit_system: UnitSystem,
    attrs: dict[str, Any],
    extra_data: dict[str, Any],
    expected_target: float | None,
    expected_current: float | None,
    expected_heat_target: float,
) -> None:
    """Test restored temperatures are converted from the stored unit."""
    hass.config.units = unit_system
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )
    mock_restore_cache_with_extra_data(
        hass,
        ((State(entity_id, HVACMode.HEAT, attributes=attrs), extra_data),),
    )

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT
    assert (
        state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE)
        == expected_target
    )
    assert (
        state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE)
        == expected_current
    )

    # Turning off while asleep stores the restored target for the next HEAT
    for hvac_mode in (HVACMode.OFF, HVACMode.HEAT):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.HVAC_MODE: hvac_mode,
            },
            blocking=True,
        )
    mock_block_device.set_thermostat_state.assert_called_with(
        0, target_t_enabled=1, target_t=expected_heat_target
    )

    # The last target is saved along with the climate temperatures
    await async_mock_restore_state_shutdown_restart(hass)
    saved = {
        item["state"]["entity_id"]: item["extra_data"]
        for item in hass_storage[RESTORE_STATE_KEY]["data"]
    }
    assert saved[entity_id]["last_target_temp"] == expected_heat_target


def test_extra_stored_data_without_last_target_temp() -> None:
    """Test extra stored data without the last target temperature is rejected."""
    assert (
        ShellyClimateExtraStoredData.from_dict(
            {
                "native_current_temperature": 18.0,
                "native_target_temperature": 20.0,
                "native_target_temperature_high": None,
                "native_target_temperature_low": None,
                "native_temperature_unit": UnitOfTemperature.CELSIUS,
            }
        )
        is None
    )


async def test_block_restored_climate_no_last_state(
    hass: HomeAssistant,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test restored climate without a stored state."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) is None
    assert state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) is None


async def test_block_restored_climate_unavailable(
    hass: HomeAssistant,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored climate unavailable state."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )
    mock_restore_cache(hass, [State(entity_id, STATE_UNAVAILABLE)])

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF


async def test_block_restored_climate_set_preset_before_online(
    hass: HomeAssistant,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored climate set preset before device is online."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )
    mock_restore_cache(hass, [State(entity_id, HVACMode.HEAT)])

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "Profile1",
            },
            blocking=True,
        )

    mock_block_device.http_request.assert_not_called()


async def test_block_set_mode_connection_error(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device set mode connection error."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.setattr(
        mock_block_device,
        "set_thermostat_state",
        AsyncMock(side_effect=DeviceConnectionError),
    )
    await init_integration(hass, 1, sleep_period=1000)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    with pytest.raises(
        HomeAssistantError,
        match="Device communication error occurred while calling action"
        " for climate.test_name of Test name",
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )


async def test_block_set_mode_auth_error(
    hass: HomeAssistant, mock_block_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test block device set mode authentication error."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[GAS_VALVE_BLOCK_ID], "targetTemp")
    monkeypatch.delattr(mock_block_device.blocks[EMETER_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    monkeypatch.setattr(
        mock_block_device,
        "set_thermostat_state",
        AsyncMock(side_effect=InvalidAuthError),
    )
    entry = await init_integration(hass, 1, sleep_period=1000)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_block_restored_climate_auth_error(
    hass: HomeAssistant,
    mock_block_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block restored climate with authentication error during init."""
    monkeypatch.delattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "targetTemp")
    monkeypatch.setattr(mock_block_device.blocks[DEVICE_BLOCK_ID], "valveError", 0)
    entry = await init_integration(hass, 1, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        CLIMATE_DOMAIN,
        "test_name",
        "sensor_0",
        entry,
        device_id=device.id,
    )
    mock_restore_cache(hass, [State(entity_id, HVACMode.HEAT)])

    monkeypatch.setattr(mock_block_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Make device online with auth error
    monkeypatch.setattr(mock_block_device, "initialized", True)
    type(mock_block_device).settings = PropertyMock(
        return_value={}, side_effect=InvalidAuthError
    )
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_device_not_calibrated(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test to create an issue when the device is not calibrated."""
    entry = await init_integration(hass, 1, sleep_period=1000, model=MODEL_VALVE)

    # Make device online
    mock_block_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_status = MOCK_STATUS_COAP.copy()
    mock_status["calibrated"] = False
    monkeypatch.setattr(
        mock_block_device,
        "status",
        mock_status,
    )
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert (
        issue := issue_registry.async_get_issue(
            domain=DOMAIN, issue_id=f"not_calibrated_{MOCK_MAC}"
        )
    )
    assert issue.config_entry_id == entry.entry_id

    # The device has been calibrated
    monkeypatch.setattr(
        mock_block_device,
        "status",
        MOCK_STATUS_COAP,
    )
    mock_block_device.mock_update()
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=f"not_calibrated_{MOCK_MAC}"
    )


async def test_rpc_climate_hvac_mode(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test climate hvac mode service."""
    entity_id = "climate.test_name"

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(entity_id)) == snapshot(name=f"{entity_id}-state")

    assert entity_registry.async_get(entity_id) == snapshot(name=f"{entity_id}-entry")

    monkeypatch.setitem(mock_rpc_device.status["thermostat:0"], "output", False)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_HUMIDITY] == 44.4

    monkeypatch.setitem(mock_rpc_device.status["thermostat:0"], "enable", False)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    mock_rpc_device.mock_update()

    mock_rpc_device.climate_set_hvac_mode.assert_called_once_with(0, str(HVACMode.OFF))
    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF


async def test_rpc_climate_without_humidity(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test climate entity without the humidity value."""
    entity_id = "climate.test_name"
    new_status = deepcopy(mock_rpc_device.status)
    new_status.pop("humidity:0")
    monkeypatch.setattr(mock_rpc_device, "status", new_status)

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 12.3
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.HEATING
    )
    assert ClimateEntityStateAttribute.CURRENT_HUMIDITY not in state.attributes

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-thermostat:0"


async def test_rpc_climate_set_temperature(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test climate set target temperature."""
    entity_id = "climate.test_name"

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 23

    monkeypatch.setitem(mock_rpc_device.status["thermostat:0"], "target_C", 28)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 28},
        blocking=True,
    )
    mock_rpc_device.mock_update()

    mock_rpc_device.climate_set_target_temperature.assert_called_once_with(0, 28)
    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 28


async def test_rpc_climate_hvac_mode_cool(
    hass: HomeAssistant, mock_rpc_device: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test climate with hvac mode cooling."""
    entity_id = "climate.test_name"
    new_config = deepcopy(mock_rpc_device.config)
    new_config["thermostat:0"]["type"] = "cooling"
    monkeypatch.setattr(mock_rpc_device, "config", new_config)

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.COOL
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.COOLING
    )


@pytest.mark.parametrize(
    ("thermostat_type", "invert_output", "output", "expected_action"),
    [
        ("heating", False, True, HVACAction.HEATING),
        ("heating", False, False, HVACAction.IDLE),
        ("heating", True, True, HVACAction.IDLE),
        ("heating", True, False, HVACAction.HEATING),
        ("cooling", True, True, HVACAction.IDLE),
        ("cooling", True, False, HVACAction.COOLING),
    ],
)
async def test_rpc_climate_hvac_action_inverted_output(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    thermostat_type: str,
    invert_output: bool,
    output: bool,
    expected_action: HVACAction,
) -> None:
    """Test climate hvac action with inverted output."""
    entity_id = "climate.test_name"

    new_config = deepcopy(mock_rpc_device.config)
    new_config["thermostat:0"]["type"] = thermostat_type
    new_config["thermostat:0"]["invert_output"] = invert_output
    monkeypatch.setattr(mock_rpc_device, "config", new_config)
    monkeypatch.setitem(mock_rpc_device.status["thermostat:0"], "output", output)

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == expected_action


async def test_wall_display_thermostat_mode(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test Wall Display in thermostat mode."""
    climate_entity_id = "climate.test_name"
    switch_entity_id = "switch.test_name_test_switch_0"

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    # the switch entity should be removed
    assert hass.states.get(switch_entity_id) is None
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 0

    # the climate entity should be created
    state = hass.states.get(climate_entity_id)
    assert state == snapshot(name=f"{climate_entity_id}-state")
    assert len(hass.states.async_entity_ids(CLIMATE_DOMAIN)) == 1

    entry = entity_registry.async_get(climate_entity_id)
    assert entry == snapshot(name=f"{climate_entity_id}-entry")


async def test_wall_display_thermostat_mode_external_actuator(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test Wall Display in thermostat mode with an external actuator."""
    climate_entity_id = "climate.test_name"
    switch_entity_id = "switch.test_name_test_switch_0"

    new_status = deepcopy(mock_rpc_device.status)
    new_status["sys"]["relay_in_thermostat"] = False
    new_status.pop("cover:0")
    monkeypatch.setattr(mock_rpc_device, "status", new_status)

    await init_integration(hass, 2, model=MODEL_WALL_DISPLAY)

    # the switch entity should be created
    assert (state := hass.states.get(switch_entity_id))
    assert state.state == STATE_ON
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 1

    # the climate entity should be created
    assert (state := hass.states.get(climate_entity_id))
    assert state.state == HVACMode.HEAT
    assert len(hass.states.async_entity_ids(CLIMATE_DOMAIN)) == 1

    assert (entry := entity_registry.async_get(climate_entity_id))
    assert entry.unique_id == "123456789ABC-thermostat:0"


async def test_blu_trv_climate_set_temperature(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test BLU TRV set target temperature."""

    entity_id = "climate.trv_name"
    monkeypatch.delitem(mock_blu_trv.status, "thermostat:0")

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    assert (state := hass.states.get(entity_id)) == snapshot(name=f"{entity_id}-state")

    assert entity_registry.async_get(entity_id) == snapshot(name=f"{entity_id}-entry")

    monkeypatch.setitem(
        mock_blu_trv.status[f"{BLU_TRV_IDENTIFIER}:200"], "target_C", 28
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 28},
        blocking=True,
    )
    mock_blu_trv.mock_update()

    mock_blu_trv.blu_trv_set_target_temperature.assert_called_once_with(200, 28.0)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 28


@pytest.mark.parametrize(
    ("service", "data"),
    [
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
        ),
        (ClimateService.TURN_ON, {}),
    ],
)
async def test_blu_trv_climate_heat_mode(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    service: str,
    data: dict[str, Any],
) -> None:
    """Accept the fixed heat mode without sending a device command."""
    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)
    mock_blu_trv.reset_mock()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "climate.trv_name", **data},
        blocking=True,
    )

    assert not mock_blu_trv.mock_calls
    assert (state := hass.states.get("climate.trv_name"))
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 17.1


@pytest.mark.parametrize("hvac_mode", [HVACMode.OFF, HVACMode.COOL, HVACMode.AUTO])
async def test_blu_trv_climate_unsupported_mode(
    hass: HomeAssistant, mock_blu_trv: Mock, hvac_mode: HVACMode
) -> None:
    """Reject modes the thermostat does not support."""
    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)
    mock_blu_trv.reset_mock()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: "climate.trv_name",
                ClimateServiceArgument.HVAC_MODE: hvac_mode,
            },
            blocking=True,
        )

    assert not mock_blu_trv.mock_calls


async def test_blu_trv_climate_scene(hass: HomeAssistant, mock_blu_trv: Mock) -> None:
    """Restore a scene's temperature after accepting its heat mode."""
    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)
    assert await async_setup_component(hass, SCENE_DOMAIN, {})
    await hass.async_block_till_done()

    await hass.services.async_call(
        SCENE_DOMAIN,
        SceneService.APPLY,
        {
            "entities": {
                "climate.trv_name": {"state": HVACMode.HEAT, "temperature": 19.5}
            }
        },
        blocking=True,
    )

    mock_blu_trv.blu_trv_set_target_temperature.assert_awaited_once_with(200, 19.5)


async def test_blu_trv_climate_disabled(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test BLU TRV disabled."""

    entity_id = "climate.trv_name"
    monkeypatch.delitem(mock_blu_trv.status, "thermostat:0")

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 17.1

    monkeypatch.setitem(
        mock_blu_trv.config[f"{BLU_TRV_IDENTIFIER}:200"], "enable", False
    )
    mock_blu_trv.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] is None


async def test_blu_trv_climate_hvac_action(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test BLU TRV is heating."""

    entity_id = "climate.trv_name"
    monkeypatch.delitem(mock_blu_trv.status, "thermostat:0")

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE

    monkeypatch.setitem(mock_blu_trv.status[f"{BLU_TRV_IDENTIFIER}:200"], "pos", 10)
    mock_blu_trv.mock_update()

    assert (state := hass.states.get(entity_id))
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.HEATING
    )


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while calling action"
            " for climate.trv_name of Test name",
        ),
        (
            RpcCallError(999),
            "RPC call error occurred while calling action"
            " for climate.trv_name of Test name",
        ),
    ],
)
async def test_blu_trv_set_target_temp_exc(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    exception: Exception,
    error: str,
) -> None:
    """BLU TRV target temperature setting test with excepton."""
    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_set_target_temperature.side_effect = exception

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: "climate.trv_name",
                ClimateServiceArgument.TEMPERATURE: 28,
            },
            blocking=True,
        )


async def test_blu_trv_set_target_temp_auth_error(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
) -> None:
    """BLU TRV target temperature setting test with authentication error."""
    entry = await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_set_target_temperature.side_effect = InvalidAuthError

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.trv_name",
            ClimateServiceArgument.TEMPERATURE: 28,
        },
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_rpc_linkedgo_st802_thermostat(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test LINKEDGO ST802 thermostat climate."""
    entity_id = "climate.test_name"

    device_fixture = await async_load_json_object_fixture(
        hass, "st802_gen3.json", DOMAIN
    )
    monkeypatch.setattr(mock_rpc_device, "shelly", device_fixture["shelly"])
    monkeypatch.setattr(mock_rpc_device, "status", device_fixture["status"])
    monkeypatch.setattr(mock_rpc_device, "config", device_fixture["config"])

    await init_integration(hass, 3, model=MODEL_LINKEDGO_ST802_THERMOSTAT)

    assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")

    assert entity_registry.async_get(entity_id) == snapshot(name=f"{entity_id}-entry")

    # Test HVAC mode cool
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["enum:201"], "value", "cool")
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(201, True)
    mock_rpc_device.enum_set.assert_called_once_with(201, "cool")
    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.COOL

    # Test set temperature
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["number:203"], "value", 25)
    mock_rpc_device.mock_update()

    mock_rpc_device.number_set.assert_called_once_with(203, 25.0)
    assert (state := hass.states.get(entity_id))
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 25

    # Test set humidity
    mock_rpc_device.number_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.HUMIDITY: 66},
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["number:202"], "value", 66)
    mock_rpc_device.mock_update()

    mock_rpc_device.number_set.assert_called_once_with(202, 66.0)
    assert (state := hass.states.get(entity_id))
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_HUMIDITY) == 66

    # Anti-Freeze preset mode
    mock_rpc_device.boolean_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_FROST_PROTECTION,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["boolean:200"], "value", True)
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(200, True)
    assert (state := hass.states.get(entity_id))
    assert (
        state.attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == PRESET_FROST_PROTECTION
    )

    # Test set fan mode
    mock_rpc_device.enum_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.FAN_MODE: FAN_LOW},
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["enum:200"], "value", "low")
    mock_rpc_device.mock_update()

    mock_rpc_device.enum_set.assert_called_once_with(200, "low")
    assert (state := hass.states.get(entity_id))
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) == FAN_LOW

    # Test HVAC mode off
    mock_rpc_device.boolean_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["boolean:201"], "value", False)
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(201, False)
    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF

    # Test current temperature update
    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 25.1

    mutate_rpc_device_status(monkeypatch, mock_rpc_device, "number:201", "value", 22.4)
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 22.4

    # Test HVAC mode heat (not floor_heating)
    mock_rpc_device.boolean_set.reset_mock()
    mock_rpc_device.enum_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["boolean:201"], "value", True)
    monkeypatch.setitem(mock_rpc_device.status["enum:201"], "value", "heat")
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(201, True)
    mock_rpc_device.enum_set.assert_called_once_with(201, "heat")
    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT


async def test_rpc_linkedgo_st802_thermostat_floor_heating(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test LINKEDGO ST802 thermostat in floor heating mode."""
    entity_id = "climate.test_name"

    device_fixture = await async_load_json_object_fixture(
        hass, "st802_gen3.json", DOMAIN
    )
    device_info = device_fixture["shelly"]
    config = device_fixture["config"]
    status = device_fixture["status"]

    config["enum:201"]["options"] = [
        "cool",
        "dry",
        "ventilation",
        "floor_heating",
    ]
    status["enum:201"]["value"] = "floor_heating"
    monkeypatch.setattr(mock_rpc_device, "shelly", device_info)
    monkeypatch.setattr(mock_rpc_device, "status", status)
    monkeypatch.setattr(mock_rpc_device, "config", config)

    await init_integration(hass, 3, model=MODEL_LINKEDGO_ST802_THERMOSTAT)

    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT
    assert state.attributes[ClimateEntityCapabilityAttribute.HVAC_MODES] == [
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.HEAT,
    ]

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["enum:201"], "value", "floor_heating")
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(201, True)
    mock_rpc_device.enum_set.assert_called_once_with(201, "floor_heating")
    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.HEAT


async def test_rpc_linkedgo_st1820_thermostat(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
) -> None:
    """Test LINKEDGO ST1820 thermostat climate."""
    entity_id = "climate.test_name"

    device_fixture = await async_load_json_object_fixture(
        hass, "st1820_gen3.json", DOMAIN
    )
    monkeypatch.setattr(mock_rpc_device, "shelly", device_fixture["shelly"])
    monkeypatch.setattr(mock_rpc_device, "status", device_fixture["status"])
    monkeypatch.setattr(mock_rpc_device, "config", device_fixture["config"])

    await init_integration(hass, 3, model=MODEL_LINKEDGO_ST1820_THERMOSTAT)

    assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")

    assert entity_registry.async_get(entity_id) == snapshot(name=f"{entity_id}-entry")

    # Test set temperature
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["number:202"], "value", 25)
    mock_rpc_device.mock_update()

    mock_rpc_device.number_set.assert_called_once_with(202, 25.0)
    assert (state := hass.states.get(entity_id))
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 25

    # Anti-Freeze preset mode
    mock_rpc_device.boolean_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_FROST_PROTECTION,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["boolean:200"], "value", True)
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(200, True)
    assert (state := hass.states.get(entity_id))
    assert (
        state.attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == PRESET_FROST_PROTECTION
    )

    # Test HVAC mode off
    mock_rpc_device.boolean_set.reset_mock()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    monkeypatch.setitem(mock_rpc_device.status["boolean:202"], "value", False)
    mock_rpc_device.mock_update()

    mock_rpc_device.boolean_set.assert_called_once_with(202, False)
    assert (state := hass.states.get(entity_id))
    assert state.state == HVACMode.OFF


@pytest.mark.parametrize(
    ("enabled", "relay_closed", "expected_action", "expected_action_after_toggle"),
    [
        (True, True, HVACAction.HEATING, HVACAction.IDLE),
        (True, False, HVACAction.IDLE, HVACAction.HEATING),
        (False, False, HVACAction.OFF, HVACAction.HEATING),
        (False, True, HVACAction.HEATING, HVACAction.OFF),
    ],
)
async def test_rpc_linkedgo_st1820_thermostat_hvac_action(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    relay_closed: bool,
    expected_action: HVACAction,
    expected_action_after_toggle: HVACAction,
) -> None:
    """Test LINKEDGO ST1820 thermostat hvac action with relay status."""
    entity_id = "climate.test_name"

    device_fixture = await async_load_json_object_fixture(
        hass, "st1820_gen3.json", DOMAIN
    )
    device_fixture["status"]["boolean:202"]["value"] = enabled
    device_fixture["status"]["boolean:203"]["value"] = relay_closed
    monkeypatch.setattr(mock_rpc_device, "shelly", device_fixture["shelly"])
    monkeypatch.setattr(mock_rpc_device, "status", device_fixture["status"])
    monkeypatch.setattr(mock_rpc_device, "config", device_fixture["config"])

    await init_integration(hass, 3, model=MODEL_LINKEDGO_ST1820_THERMOSTAT)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == expected_action
    assert sorted(hass.states.async_entity_ids()) == [
        "climate.test_name",
        "switch.test_name_child_lock",
    ]

    monkeypatch.setitem(
        mock_rpc_device.status["boolean:203"], "value", not relay_closed
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION]
        == expected_action_after_toggle
    )


async def test_rpc_linkedgo_st1820_thermostat_no_relay_status(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test LINKEDGO ST1820 thermostat with firmware without relay status."""
    device_fixture = await async_load_json_object_fixture(
        hass, "st1820_gen3.json", DOMAIN
    )
    del device_fixture["config"]["boolean:203"]
    del device_fixture["status"]["boolean:203"]
    monkeypatch.setattr(mock_rpc_device, "shelly", device_fixture["shelly"])
    monkeypatch.setattr(mock_rpc_device, "status", device_fixture["status"])
    monkeypatch.setattr(mock_rpc_device, "config", device_fixture["config"])

    await init_integration(hass, 3, model=MODEL_LINKEDGO_ST1820_THERMOSTAT)

    assert (state := hass.states.get("climate.test_name"))
    assert state.state == HVACMode.HEAT
    assert ClimateEntityStateAttribute.HVAC_ACTION not in state.attributes
