"""Tests for the Hisense climate platform."""

from datetime import timedelta
import time
from unittest.mock import AsyncMock, MagicMock, patch

from connectlife_cloud import DeviceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntityFeature,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.hisense_connectlife.climate import HisenseClimate
from homeassistant.components.hisense_connectlife.const import (
    FAN_MEDIUM_LOW,
    FAN_ULTRA_HIGH,
    FAN_ULTRA_LOW,
    StatusKey,
)
from homeassistant.const import ATTR_TEMPERATURE, TargetKey, UnitOfTemperature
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
    coordinator.data = {DEVICE_ID: mock_device}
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


async def test_parser_requires_device_id(mock_coordinator, mock_device) -> None:
    """Test the parser is not resolved from puid when device_id is missing."""
    mock_device.device_id = None
    mock_coordinator.api_client.parsers = {
        PUID: mock_coordinator.api_client.parsers[DEVICE_ID]
    }

    entity = HisenseClimate(mock_coordinator, mock_device)

    assert entity._parser is None
    assert entity.unique_id is None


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
    assert entity.hvac_mode is HVACMode.HEAT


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
    assert entity.hvac_mode is HVACMode.OFF


async def test_turn_off_replaces_cached_mode(entity: HisenseClimate) -> None:
    """Test turn off is shown during the command cooldown."""
    entity._cache_command_state(hvac_mode=HVACMode.HEAT)

    await entity.async_turn_off()

    assert entity.hvac_mode is HVACMode.OFF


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
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: "climate.test_ac", ATTR_TEMPERATURE: 22},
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
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_ac",
            ATTR_TEMPERATURE: 21,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )

    properties = [
        call.kwargs["properties"]
        for call in mock_api_client.async_control_device.await_args_list
    ]
    assert {StatusKey.MODE: "1"} in properties
    assert {StatusKey.TARGET_TEMP: "21.0"} in properties


async def test_set_temperature_from_fan_only_can_select_heat(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
    mock_device: MagicMock,
) -> None:
    """Test a combined heat and temperature call works while the device is fan-only."""
    _install_parser(mock_api_client)
    mock_device.status[StatusKey.MODE] = "3"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test_ac")
    assert state is not None
    assert state.state == HVACMode.FAN_ONLY
    assert ClimateEntityFeature.TARGET_TEMPERATURE in ClimateEntityFeature(
        state.attributes["supported_features"]
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: "climate.test_ac",
            ATTR_TEMPERATURE: 21,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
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
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: "climate.test_ac",
                ClimateServiceArgument.FAN_MODE: FAN_MEDIUM,
            },
            blocking=True,
        )


async def test_underscore_fan_descriptions(entity: HisenseClimate) -> None:
    """Test underscore fan names map to the same speeds as spaced names."""
    fan_attr = entity._parser.attributes[StatusKey.FAN_SPEED]
    fan_attr.value_map = {"4": "ultra_low", "5": "ultra_high"}
    entity._setup_fan_modes()

    assert FAN_ULTRA_LOW in entity.fan_modes
    assert FAN_ULTRA_HIGH in entity.fan_modes
    await entity.async_set_fan_mode(FAN_ULTRA_LOW)

    entity.coordinator.async_control_device.assert_awaited_with(
        puid=PUID, properties={StatusKey.FAN_SPEED: "4"}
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

    entity.coordinator.async_control_device.assert_not_awaited()


async def test_set_temperature_rejects_incompatible_hvac_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test a rejected setpoint does not change the HVAC mode."""
    _install_parser(mock_api_client)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: "climate.test_ac",
                ATTR_TEMPERATURE: 21,
                ClimateServiceArgument.HVAC_MODE: HVACMode.FAN_ONLY,
            },
            blocking=True,
        )

    mock_api_client.async_control_device.assert_not_awaited()
    state = hass.states.get("climate.test_ac")
    assert state is not None
    assert state.state == HVACMode.COOL


async def test_set_temperature_rejects_unavailable_hvac_mode(
    entity: HisenseClimate,
) -> None:
    """Test a combined temperature request cannot select an unsupported mode."""
    entity._attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL]

    with pytest.raises(ServiceValidationError):
        await entity.async_set_temperature(
            **{ATTR_TEMPERATURE: 21, ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT}
        )


async def test_fahrenheit_temperature_range(mock_coordinator, mock_device) -> None:
    """Test a Fahrenheit device uses the second temperature range."""
    mock_device.status[StatusKey.T_TEMP_TYPE] = "1"
    temp_attr = mock_coordinator.api_client.parsers[DEVICE_ID].attributes[
        StatusKey.TARGET_TEMP
    ]
    temp_attr.value_range = "16~30,61~90"

    climate = HisenseClimate(mock_coordinator, mock_device)

    assert climate.temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert climate.min_temp == 61
    assert climate.max_temp == 90


async def test_fahrenheit_fallback_without_range(
    mock_coordinator: MagicMock, mock_device: MagicMock
) -> None:
    """Test Fahrenheit is kept when the device publishes no temperature range."""
    mock_device.status[StatusKey.T_TEMP_TYPE] = "1"
    mock_coordinator.api_client.parsers[DEVICE_ID].attributes[
        StatusKey.TARGET_TEMP
    ].value_range = None

    climate = HisenseClimate(mock_coordinator, mock_device)

    assert climate.temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert climate.min_temp == 61
    assert climate.max_temp == 86
    assert climate.current_temperature == 25.0


async def test_fahrenheit_fallback_without_parser(
    mock_coordinator: MagicMock, mock_device: MagicMock
) -> None:
    """Test Fahrenheit is kept when the device has no parser."""
    mock_device.status[StatusKey.T_TEMP_TYPE] = "1"
    mock_coordinator.api_client.parsers = {}

    climate = HisenseClimate(mock_coordinator, mock_device)

    assert climate.temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert climate.min_temp == 61
    assert climate.max_temp == 86
    assert climate.current_temperature == 25.0


async def test_temperature_unit_follows_device_update(entity: HisenseClimate) -> None:
    """Test a later unit change updates the displayed range."""
    entity._device.status[StatusKey.T_TEMP_TYPE] = "1"
    entity._parser.attributes[StatusKey.TARGET_TEMP].value_range = "16~30,61~90"

    entity._handle_coordinator_update()

    assert entity.temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert entity.min_temp == 61
    assert entity.max_temp == 90

    entity._device.status[StatusKey.T_TEMP_TYPE] = "0"
    entity._handle_coordinator_update()

    assert entity.temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.min_temp == 16
    assert entity.max_temp == 30


async def test_heat_mode_omitted_when_disabled(mock_coordinator, mock_device) -> None:
    """Test heat is hidden when the device static data disables it."""
    mock_coordinator.api_client.static_data[DEVICE_ID]["Mode_settings"] = "0"

    climate = HisenseClimate(mock_coordinator, mock_device)

    assert HVACMode.HEAT not in climate.hvac_modes


async def test_invalid_mode_string_is_skipped(entity: HisenseClimate) -> None:
    """Test an unrecognized mode string is ignored."""
    with patch(
        "homeassistant.components.hisense_connectlife.climate._ha_mode_string",
        return_value="nope",
    ):
        entity._setup_hvac_modes()
        assert entity.hvac_mode is HVACMode.OFF

    assert entity.hvac_modes == [HVACMode.OFF]


async def test_fan_modes_filtered_for_fewer_gears(entity: HisenseClimate) -> None:
    """Test medium gears are removed when the device does not advertise them."""
    entity.static_data["Wind_speed_gear_selection"] = "7"
    fan_attr = entity._parser.attributes[StatusKey.FAN_SPEED]
    fan_attr.value_map = {**fan_attr.value_map, "8": "medium low", "9": "medium high"}

    entity._setup_fan_modes()

    assert FAN_MEDIUM_LOW not in entity.fan_modes


async def test_setup_modes_without_parser(entity: HisenseClimate) -> None:
    """Test mode setup returns when the device has no parser."""
    entity._parser = None
    entity._attr_fan_modes = [FAN_LOW]

    entity._setup_fan_modes()
    entity._setup_swing_modes()

    assert entity._attr_fan_modes == [FAN_LOW]


async def test_feature_199_swing_is_vertical_only(entity: HisenseClimate) -> None:
    """Test feature 199 does not advertise horizontal swing."""
    entity._current_feature_code = "199"
    horizontal = MagicMock()
    horizontal.value_map = {"0": "off", "1": "on"}
    entity._parser.attributes[StatusKey.HORIZONTAL_SWING] = horizontal

    entity._setup_swing_modes()

    assert entity.swing_modes == [SWING_OFF, SWING_VERTICAL]


async def test_horizontal_and_both_swing_modes(entity: HisenseClimate) -> None:
    """Test horizontal swing is added beside vertical swing."""
    horizontal = MagicMock()
    horizontal.value_map = {"0": "off", "1": "on"}
    entity._parser.attributes[StatusKey.HORIZONTAL_SWING] = horizontal

    entity._setup_swing_modes()

    assert entity.swing_modes == [
        SWING_OFF,
        SWING_VERTICAL,
        SWING_HORIZONTAL,
        SWING_BOTH,
    ]


async def test_horizontal_swing_without_vertical(entity: HisenseClimate) -> None:
    """Test a device that can only swing horizontally."""
    entity.static_data["Upper_and_lower_damper_control"] = "0"
    horizontal = MagicMock()
    horizontal.value_map = {"0": "off", "1": "on"}
    entity._parser.attributes[StatusKey.HORIZONTAL_SWING] = horizontal

    entity._setup_swing_modes()

    assert entity.swing_modes == [SWING_OFF, SWING_HORIZONTAL]


async def test_state_when_device_is_missing(entity: HisenseClimate) -> None:
    """Test properties when the coordinator no longer has the device."""
    entity.coordinator.data.pop(entity._device_id, None)

    assert entity.available is False
    assert entity.current_temperature is None
    assert entity.target_temperature is None
    assert entity.hvac_mode is HVACMode.OFF
    assert entity.fan_mode is None
    assert entity.swing_mode is None


async def test_state_without_device_id(entity: HisenseClimate) -> None:
    """Test the device is absent when the id is missing."""
    entity._device_id = None

    assert entity.available is False


async def test_hvac_mode_without_mode_value(entity: HisenseClimate) -> None:
    """Test a powered device with no mode reports off."""
    entity._device.status[StatusKey.MODE] = None

    assert entity.hvac_mode is HVACMode.OFF


async def test_fan_mode_defaults_and_raw_fallback(entity: HisenseClimate) -> None:
    """Test a missing fan speed defaults to auto and an unknown value is kept."""
    entity._device.status[StatusKey.FAN_SPEED] = None
    assert entity.fan_mode == FAN_AUTO

    entity._parser = None
    entity._device.status[StatusKey.FAN_SPEED] = "9"
    assert entity.fan_mode == "9"


async def test_fan_only_hides_auto(entity: HisenseClimate) -> None:
    """Test fan-only removes auto, and other modes restore it."""
    entity._cached_hvac_mode = HVACMode.FAN_ONLY
    entity._last_command_time = time.monotonic()

    assert FAN_AUTO not in entity.fan_modes

    entity._last_command_time = 0.0
    entity._attr_fan_modes = [FAN_LOW]
    entity.has_auto = True

    assert FAN_AUTO in entity.fan_modes


@pytest.mark.parametrize(
    ("vertical", "horizontal", "expected"),
    [
        ("1", "0", SWING_VERTICAL),
        ("0", "1", SWING_HORIZONTAL),
        ("1", "1", SWING_BOTH),
    ],
)
async def test_swing_mode_from_status(
    entity: HisenseClimate, vertical: str, horizontal: str, expected: str
) -> None:
    """Test swing state is derived from both damper statuses."""
    entity._device.status[StatusKey.SWING] = vertical
    entity._device.status[StatusKey.HORIZONTAL_SWING] = horizontal

    assert entity.swing_mode == expected


async def test_feature_199_ignores_horizontal_status(entity: HisenseClimate) -> None:
    """Test feature 199 reports off when only the horizontal damper is on."""
    entity._current_feature_code = "199"
    entity._device.status[StatusKey.SWING] = "0"
    entity._device.status[StatusKey.HORIZONTAL_SWING] = "1"

    assert entity.swing_mode == SWING_OFF


async def test_set_temperature_without_value(entity: HisenseClimate) -> None:
    """Test a call without a temperature does not send a command."""
    await entity.async_set_temperature()

    entity.coordinator.async_control_device.assert_not_awaited()


async def test_commands_without_device_id(entity: HisenseClimate) -> None:
    """Test commands return when the control id is missing."""
    entity._puid = None

    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 20})
    await entity.async_set_hvac_mode(HVACMode.COOL)
    await entity.async_set_fan_mode(FAN_LOW)
    await entity.async_set_swing_mode(SWING_VERTICAL)
    await entity.async_turn_on()
    await entity.async_turn_off()

    entity.coordinator.async_control_device.assert_not_awaited()


async def test_set_temperature_errors(entity: HisenseClimate) -> None:
    """Test temperature command failures propagate from the coordinator."""
    entity.coordinator.async_control_device.side_effect = HomeAssistantError("failed")

    with pytest.raises(HomeAssistantError):
        await entity.async_set_temperature(**{ATTR_TEMPERATURE: 20})


async def test_set_hvac_mode_turns_device_on(entity: HisenseClimate) -> None:
    """Test selecting a mode while off turns the device on and sets the mode."""
    entity._device.status[StatusKey.POWER] = "0"

    await entity.async_set_hvac_mode(HVACMode.COOL)

    properties = [
        call.kwargs["properties"]
        for call in entity.coordinator.async_control_device.await_args_list
    ]
    assert {StatusKey.POWER: "1"} in properties
    assert {StatusKey.POWER: "1", StatusKey.MODE: "0"} in properties


async def test_command_errors(entity: HisenseClimate) -> None:
    """Test command failures are raised as Home Assistant errors."""
    entity.coordinator.async_control_device.side_effect = HomeAssistantError("failed")

    with pytest.raises(HomeAssistantError):
        await entity.async_set_hvac_mode(HVACMode.HEAT)
    assert entity.hvac_mode is HVACMode.COOL
    assert not entity._command_pending()
    with pytest.raises(HomeAssistantError):
        await entity.async_set_fan_mode(FAN_LOW)
    assert entity.fan_mode == FAN_AUTO
    with pytest.raises(HomeAssistantError):
        await entity.async_set_swing_mode(SWING_VERTICAL)
    assert entity.swing_mode == SWING_OFF
    with pytest.raises(HomeAssistantError):
        await entity.async_turn_on()
    with pytest.raises(HomeAssistantError):
        await entity.async_turn_off()


async def test_swing_without_parser_does_not_send(entity: HisenseClimate) -> None:
    """Test swing is not sent when the device has no parser."""
    entity._parser = None

    await entity.async_set_swing_mode(SWING_VERTICAL)

    entity.coordinator.async_control_device.assert_not_awaited()


async def test_remove_cancels_cooldown(
    hass: HomeAssistant, entity: HisenseClimate
) -> None:
    """Test removing the entity cancels the cooldown callback."""
    entity._cache_command_state(fan_mode=FAN_LOW)
    assert entity._cooldown_unsub is not None

    await entity.async_will_remove_from_hass()

    assert entity._cooldown_unsub is None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
