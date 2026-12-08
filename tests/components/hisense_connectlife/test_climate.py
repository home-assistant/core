"""Tests for the Hisense climate platform."""

from datetime import timedelta
import time
from unittest.mock import AsyncMock, MagicMock, patch

from connectlife_cloud import DeviceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_MEDIUM,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_TEMPERATURE,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.components.hisense_connectlife.climate import HisenseClimate
from homeassistant.components.hisense_connectlife.const import FAN_ULTRA_LOW, StatusKey
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util

from .const import DEVICE_ID, PUID


@pytest.fixture
def mock_device():
    """Mock a Hisense device."""
    mock_dev = MagicMock(spec=DeviceInfo)
    mock_dev.device_id = DEVICE_ID
    mock_dev.puid = PUID
    mock_dev.name = "Test AC"
    mock_dev.type_code = "009"
    mock_dev.feature_code = "19901"
    mock_dev.type_name = "Air Conditioner"
    mock_dev.feature_name = "Standard"
    mock_dev.is_online = True
    mock_dev.is_supported = MagicMock(return_value=True)
    mock_dev.status = {
        StatusKey.POWER: "1",
        StatusKey.MODE: "0",
        StatusKey.TEMPERATURE: "25",
        StatusKey.TARGET_TEMP: "24",
        StatusKey.FAN_SPEED: "0",
        StatusKey.SWING: "0",
    }

    def get_status_value(key):
        return mock_dev.status.get(key)

    mock_dev.get_status_value = get_status_value
    mock_dev.get_device_type = MagicMock(
        return_value=MagicMock(type_code="009", feature_code="19901")
    )
    return mock_dev


@pytest.fixture
def mock_coordinator(mock_device):
    """Mock a coordinator."""
    coordinator = MagicMock()
    coordinator.data = {PUID: mock_device}
    coordinator.get_device = MagicMock(return_value=mock_device)
    coordinator.async_control_device = AsyncMock()
    coordinator.api_client = MagicMock()

    mock_attr_mode = MagicMock()
    mock_attr_mode.value_map = {
        "0": "cool",
        "1": "heat",
        "2": "dry",
        "3": "fan_only",
        "4": "auto",
    }

    mock_attr_fan = MagicMock()
    mock_attr_fan.value_map = {"0": "auto", "1": "low", "2": "medium", "3": "high"}

    mock_attr_swing = MagicMock()
    mock_attr_swing.value_map = {"0": "off", "1": "vertical"}

    mock_attr_temp = MagicMock()
    mock_attr_temp.value_range = "16~30"

    mock_parser = MagicMock()
    mock_parser.attributes = {
        StatusKey.MODE: mock_attr_mode,
        StatusKey.FAN_SPEED: mock_attr_fan,
        StatusKey.SWING: mock_attr_swing,
        StatusKey.TARGET_TEMP: mock_attr_temp,
    }

    coordinator.api_client.parsers = {DEVICE_ID: mock_parser}
    coordinator.api_client.static_data = {
        DEVICE_ID: {
            "Mode_settings": "1",
            "Wind_speed_gear_selection": "9",
            "Left_and_right_damper_control": "1",
            "Upper_and_lower_damper_control": "1",
        }
    }
    return coordinator


@pytest.fixture
async def entity(hass: HomeAssistant, mock_coordinator, mock_device):
    """Create a test climate entity."""
    entity = HisenseClimate(mock_coordinator, mock_device)
    entity.hass = hass

    entity.entity_id = "climate.test_ac_device"
    return entity


async def test_climate_initialization(entity: HisenseClimate) -> None:
    """Test climate entity initialization."""
    assert entity.unique_id == DEVICE_ID
    assert entity.name is None
    assert entity.available is True
    assert entity.temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.min_temp == 16
    assert entity.max_temp == 30


async def test_climate_initialization_falls_back_to_puid_for_parser(
    mock_coordinator, mock_device
) -> None:
    """Test parser lookup falls back to the device puid when device_id is missing."""
    mock_device.device_id = None
    mock_coordinator.api_client.parsers = {
        PUID: mock_coordinator.api_client.parsers[DEVICE_ID]
    }

    entity = HisenseClimate(mock_coordinator, mock_device)

    assert entity._parser is mock_coordinator.api_client.parsers[PUID]


async def test_current_temperature(entity) -> None:
    """Test current temperature."""
    assert entity.current_temperature == 25.0


async def test_target_temperature(entity) -> None:
    """Test target temperature."""
    assert entity.target_temperature == 24.0


async def test_hvac_mode(entity) -> None:
    """Test HVAC mode."""
    assert entity.hvac_mode == HVACMode.COOL
    entity._device.status[StatusKey.POWER] = "0"
    assert entity.hvac_mode == HVACMode.OFF


async def test_fan_mode(entity) -> None:
    """Test fan mode."""
    assert entity.fan_mode == FAN_AUTO


async def test_swing_mode(entity) -> None:
    """Test swing mode."""
    assert entity.swing_mode == SWING_OFF


async def test_supported_features(entity) -> None:
    """Test supported features."""
    features = entity.supported_features
    assert ClimateEntityFeature.TARGET_TEMPERATURE in features
    assert ClimateEntityFeature.FAN_MODE in features
    assert ClimateEntityFeature.SWING_MODE in features


async def test_async_set_temperature(entity) -> None:
    """Test setting target temperature."""
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 26})
    entity.coordinator.async_control_device.assert_awaited_once_with(
        puid=PUID, properties={StatusKey.TARGET_TEMP: "26"}
    )


async def test_async_set_hvac_mode(entity) -> None:
    """Test setting HVAC mode."""
    await entity.async_set_hvac_mode(HVACMode.HEAT)
    assert entity.coordinator.async_control_device.await_count >= 1


async def test_async_set_fan_mode(entity) -> None:
    """Test setting fan mode."""
    await entity.async_set_fan_mode(FAN_MEDIUM)
    entity.coordinator.async_control_device.assert_awaited()


async def test_async_set_swing_mode(entity) -> None:
    """Test setting swing mode."""
    await entity.async_set_swing_mode(SWING_VERTICAL)
    entity.coordinator.async_control_device.assert_awaited()


async def test_async_turn_on_off(entity) -> None:
    """Test turn on and off."""
    await entity.async_turn_on()
    entity.coordinator.async_control_device.assert_awaited_with(
        puid=PUID, properties={StatusKey.POWER: "1"}
    )

    await entity.async_turn_off()
    entity.coordinator.async_control_device.assert_awaited_with(
        puid=PUID, properties={StatusKey.POWER: "0"}
    )


async def test_async_setup_entry_no_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test setup when no devices exist."""
    mock_api_client.async_get_devices.return_value = {}
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids("climate") == []


async def test_async_setup_entry_no_supported_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    mock_device: MagicMock,
) -> None:
    """Test setup when devices are not supported."""
    mock_device.is_supported.return_value = False
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids("climate") == []


async def test_async_setup_entry_adds_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test setup adds supported climate entities."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("climate.test_ac") is not None


async def test_handle_coordinator_update_no_device_id(entity) -> None:
    """Test coordinator update does nothing when device_id is missing."""
    entity._device_id = None
    entity._handle_coordinator_update()


async def test_handle_coordinator_update_under_cooldown(
    hass: HomeAssistant, entity: HisenseClimate
) -> None:
    """Test a cloud update during the cooldown is published when it ends."""
    entity._device_id = "test_id"
    entity.coordinator.get_device.return_value = MagicMock()
    entity._last_command_time = time.monotonic()
    entity.wait_time = 5
    entity._cooldown_unsub = lambda: None

    with patch(
        "homeassistant.helpers.update_coordinator.CoordinatorEntity._handle_coordinator_update"
    ) as mock_super:
        entity._handle_coordinator_update()
        mock_super.assert_not_called()

        entity._cache_command_state(fan_mode=FAN_MEDIUM)
        entity._handle_coordinator_update()
        mock_super.assert_not_called()

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
        await hass.async_block_till_done()
        mock_super.assert_called_once()


async def test_handle_coordinator_update_after_cooldown(entity) -> None:
    """Test update runs after cooldown."""
    entity._device_id = "test_id"
    entity.coordinator.get_device.return_value = MagicMock()

    entity._last_command_time = 0.0
    entity.wait_time = 5

    with patch(
        "homeassistant.helpers.update_coordinator.CoordinatorEntity._handle_coordinator_update"
    ) as mock_super:
        entity._handle_coordinator_update()
        mock_super.assert_called_once()


def _install_parser(mock_api_client: MagicMock) -> None:
    """Attach a device parser so setup exposes climate modes."""
    mode = MagicMock()
    mode.value_map = {
        "0": "cool",
        "1": "heat",
        "2": "dry",
        "3": "fan_only",
        "4": "auto",
    }
    fan = MagicMock()
    fan.value_map = {
        "0": "auto",
        "1": "low",
        "2": "medium",
        "3": "high",
        "4": "ultra_low",
    }
    swing = MagicMock()
    swing.value_map = {"0": "off", "1": "vertical"}
    temp = MagicMock()
    temp.value_range = "16~30"
    parser = MagicMock()
    parser.attributes = {
        StatusKey.MODE: mode,
        StatusKey.FAN_SPEED: fan,
        StatusKey.SWING: swing,
        StatusKey.TARGET_TEMP: temp,
    }
    mock_api_client.parsers = {DEVICE_ID: parser}
    mock_api_client.static_data = {
        DEVICE_ID: {
            "Mode_settings": "1",
            "Wind_speed_gear_selection": "9",
            "Left_and_right_damper_control": "1",
            "Upper_and_lower_damper_control": "1",
        }
    }


async def test_set_temperature_while_off_through_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    mock_device: MagicMock,
) -> None:
    """Test the climate service can store a setpoint while the device is off."""
    mock_device.status[StatusKey.POWER] = "0"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: "climate.test_ac", ATTR_TEMPERATURE: 22},
        blocking=True,
    )

    mock_api_client.async_control_device.assert_awaited_with(
        puid=PUID, properties={StatusKey.TARGET_TEMP: "22.0"}
    )


async def test_set_temperature_applies_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test set_temperature changes HVAC mode before the setpoint."""
    _install_parser(mock_api_client)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: "climate.test_ac",
            ATTR_TEMPERATURE: 21,
            ATTR_HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )

    properties = [
        call.kwargs["properties"]
        for call in mock_api_client.async_control_device.await_args_list
    ]
    assert {StatusKey.MODE: "1"} in properties
    assert {StatusKey.TARGET_TEMP: "21.0"} in properties


async def test_set_fan_mode_rejected_without_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test fan actions are rejected when the device exposes no fan modes."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test_ac")
    assert state is not None
    assert ClimateEntityFeature.FAN_MODE not in ClimateEntityFeature(
        state.attributes["supported_features"]
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_FAN_MODE,
            {ATTR_ENTITY_ID: "climate.test_ac", "fan_mode": FAN_MEDIUM},
            blocking=True,
        )


async def test_ultra_low_fan_mode_stays_distinct(entity: HisenseClimate) -> None:
    """Test ultra-low is not sent as medium-low."""
    fan_attr = entity._parser.attributes[StatusKey.FAN_SPEED]
    fan_attr.value_map = {**fan_attr.value_map, "5": "ultra low"}
    entity._setup_fan_modes()

    assert FAN_ULTRA_LOW in entity.fan_modes
    await entity.async_set_fan_mode(FAN_ULTRA_LOW)

    entity.coordinator.async_control_device.assert_awaited_with(
        puid=PUID, properties={StatusKey.FAN_SPEED: "5"}
    )


async def test_set_temperature_rejects_fan_only(entity: HisenseClimate) -> None:
    """Test a fan-only mode does not accept a temperature."""
    entity._cached_hvac_mode = HVACMode.FAN_ONLY
    entity._last_command_time = time.monotonic()

    with pytest.raises(ServiceValidationError):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 26})
