"""The tests for the mqtt climate component."""

import copy
import json
from typing import Any
from unittest.mock import call, patch

import probatio
import pytest
from pytest_homeassistant.common import async_fire_mqtt_message
from pytest_homeassistant.components.mqtt.common import (
    help_custom_config,
    help_test_availability_when_connection_lost,
    help_test_availability_without_topic,
    help_test_custom_availability_payload,
    help_test_default_availability_payload,
    help_test_discovery_broken,
    help_test_discovery_removal,
    help_test_discovery_update,
    help_test_discovery_update_attr,
    help_test_discovery_update_unchanged,
    help_test_encoding_subscribable_topics,
    help_test_entity_debug_info_message,
    help_test_entity_device_info_remove,
    help_test_entity_device_info_update,
    help_test_entity_device_info_with_connection,
    help_test_entity_device_info_with_identifier,
    help_test_entity_icon_and_entity_picture,
    help_test_entity_id_update_discovery_update,
    help_test_entity_id_update_subscriptions,
    help_test_publishing_with_custom_encoding,
    help_test_reloadable,
    help_test_setting_attribute_via_mqtt_json_message,
    help_test_setting_attribute_with_template,
    help_test_setting_blocked_attribute_via_mqtt_json_message,
    help_test_skipped_async_ha_write_state,
    help_test_unique_id,
    help_test_unload_config_entry_with_platform,
    help_test_update_with_json_attrs_bad_json,
    help_test_update_with_json_attrs_not_dict,
)
from pytest_homeassistant.typing import MqttMockHAClientGenerator, MqttMockPahoClient

from homeassistant.components import climate
from homeassistant.components.climate import (
    DEFAULT_MAX_HUMIDITY,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_HUMIDITY,
    DEFAULT_MIN_TEMP,
    PRESET_ECO,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    HVACAction,
    HVACMode,
)
from homeassistant.components.mqtt.climate import (
    MQTT_CLIMATE_ATTRIBUTES_BLOCKED,
    VALUE_TEMPLATE_KEYS,
)
from homeassistant.components.mqtt.const import (
    DEFAULT_CLIMATE_INITIAL_TEMPERATURE as DEFAULT_INITIAL_TEMPERATURE,
    DOMAIN,
)
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from tests.components.climate import common

ENTITY_CLIMATE = "climate.test"

DEFAULT_CONFIG = {
    DOMAIN: {
        climate.DOMAIN: {
            "name": "test",
            "mode_command_topic": "mode-topic",
            "target_humidity_command_topic": "humidity-topic",
            "temperature_command_topic": "temperature-topic",
            "temperature_low_command_topic": "temperature-low-topic",
            "temperature_high_command_topic": "temperature-high-topic",
            "fan_mode_command_topic": "fan-mode-topic",
            "swing_mode_command_topic": "swing-mode-topic",
            "swing_horizontal_mode_command_topic": "swing-horizontal-mode-topic",
            "preset_mode_command_topic": "preset-mode-topic",
            "preset_modes": [
                "eco",
                "away",
                "boost",
                "comfort",
                "home",
                "sleep",
                "activity",
            ],
        }
    }
}


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_setup_params(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the initial parameters."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 21
    assert state.attributes.get("fan_mode") == "low"
    assert state.attributes.get("swing_mode") == "off"
    assert state.attributes.get("swing_horizontal_mode") == "off"
    assert state.state == "off"
    assert state.attributes.get("min_temp") == DEFAULT_MIN_TEMP
    assert state.attributes.get("max_temp") == DEFAULT_MAX_TEMP
    assert state.attributes.get("min_humidity") == DEFAULT_MIN_HUMIDITY
    assert state.attributes.get("max_humidity") == DEFAULT_MAX_HUMIDITY
    assert (
        state.attributes.get("supported_features")
        == ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.TARGET_HUMIDITY
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.SWING_HORIZONTAL_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"preset_modes": ["auto", "home", "none"]},),
        )
    ],
)
async def test_preset_none_in_preset_modes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test the preset mode payload reset configuration."""
    assert await mqtt_mock_entry()
    assert "preset_modes must not include preset mode 'none'" in caplog.text


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["on", "off"]},))],
)
async def test_invalid_hvac_mode_in_modes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test an invalid hvac mode in the modes list is rejected."""
    assert await mqtt_mock_entry()
    assert hass.states.get(ENTITY_CLIMATE) is None
    assert "expected HVACMode or one of" in caplog.text
    assert "at 'modes[0]'" in caplog.text


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_supported_features(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the supported_features."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    support = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.SWING_HORIZONTAL_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.TARGET_HUMIDITY
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )

    assert state.attributes.get("supported_features") == support


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_get_hvac_modes(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test that the operation list returns the correct modes."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    modes = state.attributes.get("hvac_modes")
    assert modes == [
        HVACMode.AUTO,
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.HEAT,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
    ]


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_operation_bad_attr_and_state(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting operation mode without required attribute.

    Also check the state.
    """
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    with pytest.raises(probatio.Invalid) as excinfo:
        await common.async_set_hvac_mode(hass, None, ENTITY_CLIMATE)  # type:ignore[arg-type]
    assert (
        "expected HVACMode or one of 'off', 'heat', 'cool', 'heat_cool', 'auto', 'dry',"
        " 'fan_only' at 'hvac_mode'" in str(excinfo.value)
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_operation(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of new operation mode."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"
    mqtt_mock.async_publish.assert_called_once_with(
        "mode-topic", "cool", 0, False, message_expiry_interval=None
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN, DEFAULT_CONFIG, ({"mode_state_topic": "mode-state"},)
        )
    ],
)
async def test_set_operation_pessimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting operation mode in pessimistic mode."""
    await hass.async_block_till_done()
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == STATE_UNKNOWN

    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == STATE_UNKNOWN

    async_fire_mqtt_message(hass, "mode-state", "cool")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"

    async_fire_mqtt_message(hass, "mode-state", "bogus mode")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"

    # Ignored
    async_fire_mqtt_message(hass, "mode-state", "")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"

    # Reset with `None`
    async_fire_mqtt_message(hass, "mode-state", "None")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"mode_state_topic": "mode-state", "optimistic": True},),
        )
    ],
)
async def test_set_operation_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting operation mode in optimistic mode."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"

    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"

    async_fire_mqtt_message(hass, "mode-state", "heat")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "heat"

    async_fire_mqtt_message(hass, "mode-state", "bogus mode")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "heat"


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN, DEFAULT_CONFIG, ({"power_command_topic": "power-command"},)
        )
    ],
)
async def test_set_operation_with_power_command(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of new operation mode with power command enabled."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"
    mqtt_mock.async_publish.assert_has_calls(
        [call("mode-topic", "cool", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_set_hvac_mode(hass, HVACMode.OFF, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    mqtt_mock.async_publish.assert_has_calls(
        [call("mode-topic", "off", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_turn_on(hass, ENTITY_CLIMATE)
    # the hvac_mode is not updated optimistically as this is not supported
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    mqtt_mock.async_publish.assert_has_calls(
        [call("power-command", "ON", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_turn_off(hass, ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_has_calls(
        [call("power-command", "OFF", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"power_command_topic": "power-command", "optimistic": True},),
        )
    ],
)
async def test_turn_on_and_off_optimistic_with_power_command(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of turn on/off with power command enabled."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"
    mqtt_mock.async_publish.assert_has_calls(
        [call("mode-topic", "cool", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()
    await common.async_set_hvac_mode(hass, HVACMode.OFF, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"

    await common.async_turn_on(hass, ENTITY_CLIMATE)
    # the hvac_mode is not updated optimistically as this is not supported
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    mqtt_mock.async_publish.assert_has_calls(
        [call("power-command", "ON", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()

    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"
    await common.async_turn_off(hass, ENTITY_CLIMATE)
    # the hvac_mode is updated optimistically
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"
    mqtt_mock.async_publish.assert_has_calls(
        [call("power-command", "OFF", 0, False, message_expiry_interval=None)]
    )
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    ("hass_config", "initial_state", "climate_on", "climate_off"),
    [
        (
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["heat", "cool"]},)
            ),
            "heat",
            "heat",
            None,
        ),
        (
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["off", "cool"]},)
            ),
            "off",
            "cool",
            "off",
        ),
    ],
)
async def test_turn_on_and_off_without_power_command(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    initial_state: str,
    climate_on: str | None,
    climate_off: str | None,
) -> None:
    """Test setting of turn on/off with power command enabled."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == initial_state

    await common.async_turn_on(hass, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert climate_on is None or state.state == climate_on
    if climate_on:
        mqtt_mock.async_publish.assert_has_calls(
            [call("mode-topic", climate_on, 0, False, message_expiry_interval=None)]
        )
    else:
        mqtt_mock.async_publish.assert_has_calls([])

    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"
    mqtt_mock.async_publish.reset_mock()

    if climate_off:
        await common.async_turn_off(hass, ENTITY_CLIMATE)
        state = hass.states.get(ENTITY_CLIMATE)
        assert climate_off is None or state.state == climate_off
        assert state.state == "off"
        mqtt_mock.async_publish.assert_has_calls(
            [call("mode-topic", "off", 0, False, message_expiry_interval=None)]
        )
    else:
        assert state.state == "cool"
        mqtt_mock.async_publish.assert_has_calls([])
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    ("hass_config", "expected_state"),
    [
        pytest.param(
            help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["auto"]},)),
            "auto",
            id="only-auto",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["heat", "cool"]},)
            ),
            "heat",
            id="first-mode",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["cool", "heat", "off"]},)
            ),
            "off",
            id="off-preferred",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                (
                    {
                        "modes": ["cool", "heat"],
                        "mode_state_topic": "mode-state-topic",
                        "optimistic": True,
                    },
                ),
            ),
            "cool",
            id="optimistic-first-mode",
        ),
        pytest.param(
            help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"modes": []},)),
            "unknown",
            id="no-modes",
        ),
    ],
)
async def test_initial_hvac_mode_without_state_topic(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    expected_state: str,
) -> None:
    """Test the initial hvac mode falls back to a mode from the modes list."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == expected_state


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_fan_mode_bad_attr(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting fan mode without required attribute."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "low"
    with pytest.raises(probatio.Invalid) as excinfo:
        await common.async_set_fan_mode(hass, None, ENTITY_CLIMATE)  # type:ignore[arg-type]
    assert "string value is None at 'fan_mode'" in str(excinfo.value)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "low"


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN, DEFAULT_CONFIG, ({"fan_mode_state_topic": "fan-state"},)
        )
    ],
)
async def test_set_fan_mode_pessimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of new fan mode in pessimistic mode."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") is None

    await common.async_set_fan_mode(hass, "high", ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") is None

    async_fire_mqtt_message(hass, "fan-state", "high")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "high"

    async_fire_mqtt_message(hass, "fan-state", "bogus mode")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "high"


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"fan_mode_state_topic": "fan-state", "optimistic": True},),
        )
    ],
)
async def test_set_fan_mode_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of new fan mode in optimistic mode."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "low"

    await common.async_set_fan_mode(hass, "high", ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "high"

    async_fire_mqtt_message(hass, "fan-state", "low")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "low"

    async_fire_mqtt_message(hass, "fan-state", "bogus mode")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "low"


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_fan_mode(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of new fan mode."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "low"
    await common.async_set_fan_mode(hass, "high", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "fan-mode-topic", "high", 0, False, message_expiry_interval=None
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "high"


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_swing_mode_bad_attr(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting swing mode without required attribute."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "off"
    with pytest.raises(probatio.Invalid) as excinfo:
        await common.async_set_swing_mode(hass, None, ENTITY_CLIMATE)  # type:ignore[arg-type]
    assert "string value is None at 'swing_mode'" in str(excinfo.value)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "off"

    assert state.attributes.get("swing_horizontal_mode") == "off"
    with pytest.raises(probatio.Invalid) as excinfo:
        await common.async_set_swing_horizontal_mode(hass, None, ENTITY_CLIMATE)  # type:ignore[arg-type]
    assert "string value is None at 'swing_horizontal_mode'" in str(excinfo.value)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "off"


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "swing_mode_state_topic": "swing-state",
                    "swing_horizontal_mode_state_topic": "swing-horizontal-state",
                },
            ),
        )
    ],
)
async def test_set_swing_pessimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting swing mode in pessimistic mode."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") is None
    assert state.attributes.get("swing_horizontal_mode") is None

    await common.async_set_swing_mode(hass, "on", ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") is None

    await common.async_set_swing_horizontal_mode(hass, "on", ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") is None

    async_fire_mqtt_message(hass, "swing-state", "on")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "on"

    async_fire_mqtt_message(hass, "swing-horizontal-state", "on")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "on"

    async_fire_mqtt_message(hass, "swing-state", "bogus state")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "on"

    async_fire_mqtt_message(hass, "swing-horizontal-state", "bogus state")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "on"


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "swing_mode_state_topic": "swing-state",
                    "swing_horizontal_mode_state_topic": "swing-horizontal-state",
                    "optimistic": True,
                },
            ),
        )
    ],
)
async def test_set_swing_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting swing mode in optimistic mode."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "off"
    assert state.attributes.get("swing_horizontal_mode") == "off"

    await common.async_set_swing_mode(hass, "on", ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "on"

    await common.async_set_swing_horizontal_mode(hass, "on", ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "on"

    async_fire_mqtt_message(hass, "swing-state", "off")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "off"

    async_fire_mqtt_message(hass, "swing-horizontal-state", "off")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "off"

    async_fire_mqtt_message(hass, "swing-state", "bogus state")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "off"

    async_fire_mqtt_message(hass, "swing-horizontal-state", "bogus state")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "off"


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_swing(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of new swing mode."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "off"
    await common.async_set_swing_mode(hass, "on", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "swing-mode-topic", "on", 0, False, message_expiry_interval=None
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "on"
    mqtt_mock.reset_mock()

    assert state.attributes.get("swing_horizontal_mode") == "off"
    await common.async_set_swing_horizontal_mode(hass, "on", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "swing-horizontal-mode-topic", "on", 0, False, message_expiry_interval=None
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "on"


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_target_temperature(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target temperature."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 21
    await common.async_set_hvac_mode(hass, HVACMode.HEAT, ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "heat"
    mqtt_mock.async_publish.assert_called_once_with(
        "mode-topic", "heat", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    await common.async_set_temperature(hass, temperature=35, entity_id=ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 35
    mqtt_mock.async_publish.assert_called_once_with(
        "temperature-topic", "35.0", 0, False, message_expiry_interval=None
    )

    # also test directly supplying the operation mode to set_temperature
    mqtt_mock.async_publish.reset_mock()
    await common.async_set_temperature(
        hass, temperature=21, hvac_mode="cool", entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"
    assert state.attributes.get("temperature") == 21
    mqtt_mock.async_publish.assert_has_calls(
        [
            call("mode-topic", "cool", 0, False, message_expiry_interval=None),
            call("temperature-topic", "21.0", 0, False, message_expiry_interval=None),
        ]
    )
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_target_humidity(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target humidity."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") is None
    await common.async_set_humidity(hass, humidity=82, entity_id=ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 82
    mqtt_mock.async_publish.assert_called_once_with(
        "humidity-topic", "82", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"temperature_state_topic": "temperature-state"},),
        )
    ],
)
async def test_set_target_temperature_pessimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target temperature."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") is None
    await common.async_set_hvac_mode(hass, HVACMode.HEAT, ENTITY_CLIMATE)
    await common.async_set_temperature(hass, temperature=35, entity_id=ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") is None

    async_fire_mqtt_message(hass, "temperature-state", "1701")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 1701

    async_fire_mqtt_message(hass, "temperature-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 1701


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"temperature_state_topic": "temperature-state", "optimistic": True},),
        )
    ],
)
async def test_set_target_temperature_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target temperature optimistic."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 21
    await common.async_set_hvac_mode(hass, HVACMode.HEAT, ENTITY_CLIMATE)
    await common.async_set_temperature(hass, temperature=17, entity_id=ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 17

    async_fire_mqtt_message(hass, "temperature-state", "18")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 18

    async_fire_mqtt_message(hass, "temperature-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 18


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_target_temperature_low_high(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the low/high target temperature."""
    mqtt_mock = await mqtt_mock_entry()

    await common.async_set_temperature(
        hass, target_temp_low=20, target_temp_high=23, entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 20
    assert state.attributes.get("target_temp_high") == 23
    mqtt_mock.async_publish.assert_any_call(
        "temperature-low-topic", "20.0", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.assert_any_call(
        "temperature-high-topic", "23.0", 0, False, message_expiry_interval=None
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "temperature_low_state_topic": "temperature-low-state",
                    "temperature_high_state_topic": "temperature-high-state",
                },
            ),
        )
    ],
)
async def test_set_target_temperature_low_highpessimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the low/high target temperature."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") is None
    assert state.attributes.get("target_temp_high") is None
    await common.async_set_temperature(
        hass, target_temp_low=20, target_temp_high=23, entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") is None
    assert state.attributes.get("target_temp_high") is None

    async_fire_mqtt_message(hass, "temperature-low-state", "1701")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 1701
    assert state.attributes.get("target_temp_high") is None

    async_fire_mqtt_message(hass, "temperature-high-state", "1703")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 1701
    assert state.attributes.get("target_temp_high") == 1703

    async_fire_mqtt_message(hass, "temperature-low-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 1701

    async_fire_mqtt_message(hass, "temperature-high-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_high") == 1703


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "temperature_low_state_topic": "temperature-low-state",
                    "temperature_high_state_topic": "temperature-high-state",
                    "optimistic": True,
                },
            ),
        )
    ],
)
async def test_set_target_temperature_low_high_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the low/high target temperature optimistic."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 21
    assert state.attributes.get("target_temp_high") == 21
    await common.async_set_temperature(
        hass, target_temp_low=20, target_temp_high=23, entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 20
    assert state.attributes.get("target_temp_high") == 23

    async_fire_mqtt_message(hass, "temperature-low-state", "15")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 15
    assert state.attributes.get("target_temp_high") == 23

    async_fire_mqtt_message(hass, "temperature-high-state", "25")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 15
    assert state.attributes.get("target_temp_high") == 25

    async_fire_mqtt_message(hass, "temperature-low-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 15

    async_fire_mqtt_message(hass, "temperature-high-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_high") == 25


SETPOINT_STATE_TOPICS = {
    "temperature_state_topic": "temperature-state",
    "temperature_low_state_topic": "temperature-low-state",
    "temperature_high_state_topic": "temperature-high-state",
}


@pytest.mark.parametrize(
    ("hass_config", "expected"),
    [
        pytest.param(
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["heat_cool", "heat"]},)
            ),
            [(19, None, None), (None, 20, 23), (18, None, None)],
            id="heat_cool_and_heat",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["heat_cool", "cool"]},)
            ),
            [(19, None, None), (None, 20, 23), (18, None, None)],
            id="heat_cool_and_cool",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, ({"modes": ["off", "heat_cool"]},)
            ),
            [(19, 21, 21), (19, 20, 23), (18, 20, 23)],
            id="heat_cool_only",
        ),
        pytest.param(
            DEFAULT_CONFIG,
            [(19, 21, 21), (19, 20, 23), (18, 20, 23)],
            id="default_modes",
        ),
    ],
)
async def test_set_temperature_resets_other_setpoints_optimistic(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    expected: list[tuple[float | None, float | None, float | None]],
) -> None:
    """Test setting a single or range setpoint resets the other optimistically."""
    await mqtt_mock_entry()

    def setpoints() -> tuple[float | None, float | None, float | None]:
        state = hass.states.get(ENTITY_CLIMATE)
        return (
            state.attributes.get("temperature"),
            state.attributes.get("target_temp_low"),
            state.attributes.get("target_temp_high"),
        )

    await common.async_set_temperature(hass, temperature=19, entity_id=ENTITY_CLIMATE)
    assert setpoints() == expected[0]

    await common.async_set_temperature(
        hass, target_temp_low=20, target_temp_high=23, entity_id=ENTITY_CLIMATE
    )
    assert setpoints() == expected[1]

    await common.async_set_temperature(hass, temperature=18, entity_id=ENTITY_CLIMATE)
    assert setpoints() == expected[2]


@pytest.mark.parametrize(
    ("hass_config", "messages", "expected"),
    [
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({**SETPOINT_STATE_TOPICS, "modes": ["heat_cool", "heat"]},),
            ),
            [
                ("temperature-low-state", "18"),
                ("temperature-high-state", "25"),
                ("temperature-state", "19"),
            ],
            (19, None, None),
            id="single_resets_range",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({**SETPOINT_STATE_TOPICS, "modes": ["heat_cool", "cool"]},),
            ),
            [("temperature-state", "19"), ("temperature-low-state", "18")],
            (None, 18, None),
            id="low_resets_single",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({**SETPOINT_STATE_TOPICS, "modes": ["heat_cool", "cool"]},),
            ),
            [("temperature-state", "19"), ("temperature-high-state", "25")],
            (None, None, 25),
            id="high_resets_single",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({**SETPOINT_STATE_TOPICS, "modes": ["heat_cool", "heat"]},),
            ),
            [
                ("temperature-low-state", "18"),
                ("temperature-high-state", "25"),
                ("temperature-state", "None"),
            ],
            (None, 18, 25),
            id="none_does_not_reset",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({**SETPOINT_STATE_TOPICS, "modes": ["off", "heat_cool"]},),
            ),
            [
                ("temperature-low-state", "18"),
                ("temperature-high-state", "25"),
                ("temperature-state", "19"),
            ],
            (19, 18, 25),
            id="heat_cool_only",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN, DEFAULT_CONFIG, (SETPOINT_STATE_TOPICS,)
            ),
            [
                ("temperature-low-state", "18"),
                ("temperature-high-state", "25"),
                ("temperature-state", "19"),
            ],
            (19, 18, 25),
            id="default_modes",
        ),
    ],
)
async def test_received_setpoint_resets_other_setpoints(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    messages: list[tuple[str, str]],
    expected: tuple[float | None, float | None, float | None],
) -> None:
    """Test a received single or range setpoint resets the other."""
    await mqtt_mock_entry()

    for topic, payload in messages:
        async_fire_mqtt_message(hass, topic, payload)
    state = hass.states.get(ENTITY_CLIMATE)
    assert (
        state.attributes.get("temperature"),
        state.attributes.get("target_temp_low"),
        state.attributes.get("target_temp_high"),
    ) == expected


SWAP_MODES = {"modes": ["off", "auto", "heat_cool", "heat", "cool"]}


def _setpoints(hass: HomeAssistant) -> tuple[float | None, float | None, float | None]:
    """Return the single and range setpoints of the climate entity."""
    state = hass.states.get(ENTITY_CLIMATE)
    return (
        state.attributes.get("temperature"),
        state.attributes.get("target_temp_low"),
        state.attributes.get("target_temp_high"),
    )


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, (SWAP_MODES,))],
)
async def test_set_hvac_mode_swaps_setpoints_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test inactive optimistic setpoints are parked and restored on mode changes."""
    await mqtt_mock_entry()
    assert _setpoints(hass) == (21, 21, 21)

    await common.async_set_hvac_mode(hass, HVACMode.HEAT, ENTITY_CLIMATE)
    assert _setpoints(hass) == (21, None, None)

    await common.async_set_temperature(hass, temperature=19, entity_id=ENTITY_CLIMATE)
    await common.async_set_hvac_mode(hass, HVACMode.HEAT_COOL, ENTITY_CLIMATE)
    assert _setpoints(hass) == (None, 21, 21)

    await common.async_set_temperature(
        hass, target_temp_low=20, target_temp_high=23, entity_id=ENTITY_CLIMATE
    )
    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    assert _setpoints(hass) == (19, None, None)

    # Modes without specific setpoint logic leave the setpoints untouched
    await common.async_set_hvac_mode(hass, HVACMode.OFF, ENTITY_CLIMATE)
    assert _setpoints(hass) == (19, None, None)

    await common.async_set_hvac_mode(hass, HVACMode.HEAT_COOL, ENTITY_CLIMATE)
    assert _setpoints(hass) == (None, 20, 23)

    await common.async_set_hvac_mode(hass, HVACMode.HEAT, ENTITY_CLIMATE)
    assert _setpoints(hass) == (19, None, None)

    await common.async_set_hvac_mode(hass, HVACMode.AUTO, ENTITY_CLIMATE)
    assert _setpoints(hass) == (19, None, None)

    # Setpoints reset by a temperature command are parked as well
    await common.async_set_hvac_mode(hass, HVACMode.HEAT_COOL, ENTITY_CLIMATE)
    await common.async_set_temperature(
        hass, target_temp_low=21, target_temp_high=24, entity_id=ENTITY_CLIMATE
    )
    await common.async_set_hvac_mode(hass, HVACMode.AUTO, ENTITY_CLIMATE)
    await common.async_set_temperature(hass, temperature=18, entity_id=ENTITY_CLIMATE)
    assert _setpoints(hass) == (18, None, None)

    await common.async_set_hvac_mode(hass, HVACMode.HEAT_COOL, ENTITY_CLIMATE)
    assert _setpoints(hass) == (None, 21, 24)


@pytest.mark.parametrize(
    ("hass_config", "messages", "expected"),
    [
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({**SETPOINT_STATE_TOPICS, **SWAP_MODES, "optimistic": True},),
            ),
            [],
            [(21, None, None), (None, 21, 21)],
            id="optimistic_with_state_topics",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                (
                    {
                        "temperature_low_state_topic": "temperature-low-state",
                        "temperature_high_state_topic": "temperature-high-state",
                        **SWAP_MODES,
                    },
                ),
            ),
            [("temperature-low-state", "18"), ("temperature-high-state", "25")],
            [(21, 18, 25), (None, 18, 25)],
            id="range_from_device",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({"temperature_state_topic": "temperature-state", **SWAP_MODES},),
            ),
            [("temperature-state", "19")],
            [(19, None, None), (19, 21, 21)],
            id="single_from_device",
        ),
        pytest.param(
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                ({"mode_state_topic": "mode-state", **SWAP_MODES},),
            ),
            [],
            [(21, 21, 21), (21, 21, 21)],
            id="mode_from_device",
        ),
    ],
)
async def test_set_hvac_mode_keeps_setpoints(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    messages: list[tuple[str, str]],
    expected: list[tuple[float | None, float | None, float | None]],
) -> None:
    """Test mode changes only swap setpoints that are optimistic and apply."""
    await mqtt_mock_entry()
    for topic, payload in messages:
        async_fire_mqtt_message(hass, topic, payload)

    await common.async_set_hvac_mode(hass, HVACMode.HEAT, ENTITY_CLIMATE)
    assert _setpoints(hass) == expected[0]

    await common.async_set_hvac_mode(hass, HVACMode.HEAT_COOL, ENTITY_CLIMATE)
    assert _setpoints(hass) == expected[1]


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"target_humidity_state_topic": "humidity-state", "optimistic": True},),
        )
    ],
)
async def test_set_target_humidity_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target humidity optimistic."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") is None
    await common.async_set_humidity(hass, humidity=52, entity_id=ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 52

    async_fire_mqtt_message(hass, "humidity-state", "53")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 53

    async_fire_mqtt_message(hass, "humidity-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 53


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"target_humidity_state_topic": "humidity-state"},),
        )
    ],
)
async def test_set_target_humidity_pessimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target humidity."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") is None
    await common.async_set_humidity(hass, humidity=50, entity_id=ENTITY_CLIMATE)
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") is None

    async_fire_mqtt_message(hass, "humidity-state", "80")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 80

    async_fire_mqtt_message(hass, "humidity-state", "not a number")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 80


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"current_temperature_topic": "current_temperature"},),
        )
    ],
)
async def test_receive_mqtt_temperature(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test getting the current temperature via MQTT."""
    await mqtt_mock_entry()

    async_fire_mqtt_message(hass, "current_temperature", "47")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_temperature") == 47


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"current_humidity_topic": "current_humidity"},),
        )
    ],
)
async def test_receive_mqtt_humidity(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test getting the current humidity via MQTT."""
    await mqtt_mock_entry()

    async_fire_mqtt_message(hass, "current_humidity", "35")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_humidity") == 35


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"target_humidity_state_topic": "humidity-state"},),
        )
    ],
)
async def test_handle_target_humidity_received(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting the target humidity via MQTT."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") is None

    async_fire_mqtt_message(hass, "humidity-state", "65")

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 65


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"action_topic": "action"},))],
)
async def test_handle_action_received(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test getting the action received via MQTT."""
    await mqtt_mock_entry()

    # Cycle through valid modes
    # Redefine actions according to https://contributors.home-assistant.io/core/entities/climate/#hvac-actions
    actions = [
        "off",
        "preheating",
        "defrosting",
        "heating",
        "cooling",
        "drying",
        "idle",
        "fan",
    ]
    assert all(elem in actions for elem in HVACAction)
    for action in actions:
        async_fire_mqtt_message(hass, "action", action)
        state = hass.states.get(ENTITY_CLIMATE)
        hvac_action = state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION)
        assert hvac_action == action

    # Check empty payload is ignored (last action == "fan")
    async_fire_mqtt_message(hass, "action", "")
    state = hass.states.get(ENTITY_CLIMATE)
    hvac_action = state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION)
    assert hvac_action == "fan"

    # Check "None" payload is resetting the action
    async_fire_mqtt_message(hass, "action", "None")
    state = hass.states.get(ENTITY_CLIMATE)
    hvac_action = state.attributes.get(ClimateEntityStateAttribute.HVAC_ACTION)
    assert hvac_action is None


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_set_preset_mode_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of the preset mode."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    await common.async_set_preset_mode(hass, "away", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "away", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "away"

    await common.async_set_preset_mode(hass, "eco", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "eco", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "eco"

    await common.async_set_preset_mode(hass, "none", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "none", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    await common.async_set_preset_mode(hass, "comfort", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "comfort", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "comfort"

    with pytest.raises(ServiceValidationError) as excinfo:
        await common.async_set_preset_mode(hass, "invalid", ENTITY_CLIMATE)
    assert "Preset mode invalid is not valid." in str(excinfo.value)


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"preset_mode_state_topic": "preset-mode-state", "optimistic": True},),
        )
    ],
)
async def test_set_preset_mode_explicit_optimistic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting of the preset mode."""
    mqtt_mock = await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    await common.async_set_preset_mode(hass, "away", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "away", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "away"

    await common.async_set_preset_mode(hass, "eco", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "eco", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "eco"

    await common.async_set_preset_mode(hass, "none", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "none", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    await common.async_set_preset_mode(hass, "comfort", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "preset-mode-topic", "comfort", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "comfort"

    with pytest.raises(ServiceValidationError) as excinfo:
        await common.async_set_preset_mode(hass, "invalid", ENTITY_CLIMATE)
    assert "Preset mode invalid is not valid." in str(excinfo.value)


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            ({"preset_mode_state_topic": "preset-mode-state"},),
        )
    ],
)
async def test_set_preset_mode_pessimistic(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setting of the preset mode."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    async_fire_mqtt_message(hass, "preset-mode-state", "away")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "away"

    async_fire_mqtt_message(hass, "preset-mode-state", "eco")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "eco"

    async_fire_mqtt_message(hass, "preset-mode-state", "none")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    async_fire_mqtt_message(hass, "preset-mode-state", "comfort")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "comfort"

    async_fire_mqtt_message(hass, "preset-mode-state", "")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "comfort"

    async_fire_mqtt_message(hass, "preset-mode-state", "None")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "none"

    async_fire_mqtt_message(hass, "preset-mode-state", "home")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "home"

    async_fire_mqtt_message(hass, "preset-mode-state", "nonsense")
    assert (
        "'nonsense' received on topic preset-mode-state."
        " 'nonsense' is not a valid preset mode" in caplog.text
    )

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "home"


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_availability_when_connection_lost(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability after MQTT disconnection."""
    await help_test_availability_when_connection_lost(
        hass, mqtt_mock_entry, climate.DOMAIN
    )


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_availability_without_topic(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability without defined availability topic."""
    await help_test_availability_without_topic(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_default_availability_payload(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability by default payload with defined topic."""
    await help_test_default_availability_payload(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_custom_availability_payload(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test availability by custom payload with defined topic."""
    await help_test_custom_availability_payload(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "temperature_low_state_topic": "temperature-state",
                    "temperature_high_state_topic": "temperature-state",
                    "temperature_low_state_template": "{{ value_json.temp_low }}",
                    "temperature_high_state_template": "{{ value_json.temp_high }}",
                },
            ),
        )
    ],
)
async def test_get_target_temperature_low_high_with_templates(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test getting temperature high/low with templates."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)

    # Temperature - with valid value
    assert state.attributes.get("target_temp_low") is None
    assert state.attributes.get("target_temp_high") is None

    async_fire_mqtt_message(
        hass, "temperature-state", '{"temp_low": "1031", "temp_high": "1032"}'
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 1031
    assert state.attributes.get("target_temp_high") == 1032

    # Temperature - with invalid value
    async_fire_mqtt_message(
        hass, "temperature-state", '{"temp_low": "INVALID", "temp_high": "INVALID"}'
    )
    state = hass.states.get(ENTITY_CLIMATE)
    # make sure, the invalid value gets logged...
    assert "Could not parse temperature_low_state_template from" in caplog.text
    assert "Could not parse temperature_high_state_template from" in caplog.text
    # ... but the actual value stays unchanged.
    assert state.attributes.get("target_temp_low") == 1031
    assert state.attributes.get("target_temp_high") == 1032

    # Reset the high and low values using a "None" of JSON null value
    async_fire_mqtt_message(
        hass, "temperature-state", '{"temp_low": "None", "temp_high": null}'
    )
    state = hass.states.get(ENTITY_CLIMATE)

    assert state.attributes.get("target_temp_low") is None
    assert state.attributes.get("target_temp_high") is None

    # Test ignoring an empty state works okay
    caplog.clear()
    async_fire_mqtt_message(
        hass, "temperature-state", '{"temp_low": "", "temp_high": "21"}'
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") is None
    assert state.attributes.get("target_temp_high") == 21.0
    async_fire_mqtt_message(
        hass, "temperature-state", '{"temp_low": "18", "temp_high": ""}'
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 18.0
    assert state.attributes.get("target_temp_high") == 21.0
    assert "Could not parse temperature_low_state_template from" not in caplog.text
    assert "Could not parse temperature_high_state_template from" not in caplog.text


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                climate.DOMAIN: {
                    "name": "test",
                    "mode_command_topic": "mode-topic",
                    "target_humidity_command_topic": "humidity-topic",
                    "temperature_command_topic": "temperature-topic",
                    "temperature_low_command_topic": "temperature-low-topic",
                    "temperature_high_command_topic": "temperature-high-topic",
                    "fan_mode_command_topic": "fan-mode-topic",
                    "swing_horizontal_mode_command_topic": (
                        "swing-horizontal-mode-topic"
                    ),
                    "swing_mode_command_topic": "swing-mode-topic",
                    "preset_mode_command_topic": "preset-mode-topic",
                    "preset_modes": [
                        "eco",
                        "away",
                        "boost",
                        "comfort",
                        "home",
                        "sleep",
                        "activity",
                    ],
                    # By default, just unquote the JSON-strings
                    "value_template": "{{ value_json }}",
                    "action_template": "{{ value_json }}",
                    "current_humidity_template": "{{ value_json }}",
                    "current_temperature_template": "{{ value_json }}",
                    "temperature_state_template": "{{ value_json }}",
                    # Rendering preset_mode
                    "preset_mode_value_template": "{{ value_json.attribute }}",
                    "action_topic": "action",
                    "mode_state_topic": "mode-state",
                    "fan_mode_state_topic": "fan-state",
                    "swing_horizontal_mode_state_topic": "swing-horizontal-state",
                    "swing_mode_state_topic": "swing-state",
                    "temperature_state_topic": "temperature-state",
                    "target_humidity_state_topic": "humidity-state",
                    "current_temperature_topic": "current-temperature",
                    "current_humidity_topic": "current-humidity",
                    "preset_mode_state_topic": "current-preset-mode",
                }
            }
        }
    ],
)
async def test_get_with_templates(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test getting various attributes with templates."""
    await mqtt_mock_entry()

    # Operation Mode
    state = hass.states.get(ENTITY_CLIMATE)
    async_fire_mqtt_message(hass, "mode-state", '"cool"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"

    # Fan Mode
    assert state.attributes.get("fan_mode") is None
    async_fire_mqtt_message(hass, "fan-state", '"high"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "high"

    # Swing Mode
    assert state.attributes.get("swing_mode") is None
    async_fire_mqtt_message(hass, "swing-state", '"on"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "on"

    # Swing Horizontal Mode
    assert state.attributes.get("swing_horizontal_mode") is None
    async_fire_mqtt_message(hass, "swing-horizontal-state", '"on"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "on"

    # Temperature - with valid value
    assert state.attributes.get("temperature") is None
    async_fire_mqtt_message(hass, "temperature-state", '"1031"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 1031

    # Temperature - with invalid value
    async_fire_mqtt_message(hass, "temperature-state", '"-INVALID-"')
    state = hass.states.get(ENTITY_CLIMATE)
    # make sure, the invalid value gets logged...
    assert "Could not parse temperature_state_template from -INVALID-" in caplog.text
    # ... but the actual value stays unchanged.
    assert state.attributes.get("temperature") == 1031

    # Temperature - with JSON null value
    async_fire_mqtt_message(hass, "temperature-state", "null")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") is None

    # Humidity - with valid value
    assert state.attributes.get("humidity") is None
    async_fire_mqtt_message(hass, "humidity-state", '"82"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 82

    # Humidity - with invalid value
    async_fire_mqtt_message(hass, "humidity-state", '"-INVALID-"')
    state = hass.states.get(ENTITY_CLIMATE)
    # make sure, the invalid value gets logged...
    assert (
        "Could not parse target_humidity_state_template from -INVALID-" in caplog.text
    )
    # ... but the actual value stays unchanged.
    assert state.attributes.get("humidity") == 82

    # reset the humidity
    async_fire_mqtt_message(hass, "humidity-state", "null")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") is None

    # Preset Mode
    assert state.attributes.get("preset_mode") == "none"
    async_fire_mqtt_message(hass, "current-preset-mode", '{"attribute": "eco"}')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "eco"
    # Test with an empty json
    async_fire_mqtt_message(
        hass, "current-preset-mode", '{"other_attribute": "some_value"}'
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == "eco"

    # Current temperature
    async_fire_mqtt_message(hass, "current-temperature", '"74656"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_temperature") == 74656
    # Test resetting the current temperature using a JSON null value
    async_fire_mqtt_message(hass, "current-temperature", "null")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_temperature") is None

    # Current humidity
    async_fire_mqtt_message(hass, "current-humidity", '"35"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_humidity") == 35
    async_fire_mqtt_message(hass, "current-humidity", "null")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_humidity") is None

    # Action
    async_fire_mqtt_message(hass, "action", '"cooling"')
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("hvac_action") == "cooling"

    # Test ignoring empty values
    async_fire_mqtt_message(hass, "action", "")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("hvac_action") == "cooling"

    # Test resetting with null values
    async_fire_mqtt_message(hass, "action", "null")
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("hvac_action") is None


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                climate.DOMAIN: {
                    "name": "test",
                    "mode_command_topic": "mode-topic",
                    "power_command_topic": "power-topic",
                    "target_humidity_command_topic": "humidity-topic",
                    "temperature_command_topic": "temperature-topic",
                    "temperature_low_command_topic": "temperature-low-topic",
                    "temperature_high_command_topic": "temperature-high-topic",
                    "fan_mode_command_topic": "fan-mode-topic",
                    "swing_horizontal_mode_command_topic": (
                        "swing-horizontal-mode-topic"
                    ),
                    "swing_mode_command_topic": "swing-mode-topic",
                    "preset_mode_command_topic": "preset-mode-topic",
                    "preset_modes": [
                        "eco",
                        "away",
                        "boost",
                        "comfort",
                        "home",
                        "sleep",
                        "activity",
                    ],
                    # Create simple templates
                    "fan_mode_command_template": "fan_mode: {{ value }}",
                    "power_command_template": "power: {{ value }}",
                    "preset_mode_command_template": "preset_mode: {{ value }}",
                    "mode_command_template": "mode: {{ value }}",
                    "swing_horizontal_mode_command_template": (
                        "swing_horizontal_mode: {{ value }}"
                    ),
                    "swing_mode_command_template": "swing_mode: {{ value }}",
                    "temperature_command_template": "temp: {{ value }}",
                    "temperature_high_command_template": "temp_hi: {{ value }}",
                    "temperature_low_command_template": "temp_lo: {{ value }}",
                    "target_humidity_command_template": "humidity: {{ value }}",
                }
            }
        }
    ],
)
async def test_set_and_templates(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setting various attributes with templates."""
    mqtt_mock = await mqtt_mock_entry()

    # Fan Mode
    await common.async_set_fan_mode(hass, "high", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "fan-mode-topic", "fan_mode: high", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("fan_mode") == "high"

    # Preset Mode
    await common.async_set_preset_mode(hass, PRESET_ECO, ENTITY_CLIMATE)
    assert mqtt_mock.async_publish.call_count == 1
    mqtt_mock.async_publish.assert_any_call(
        "preset-mode-topic", "preset_mode: eco", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("preset_mode") == PRESET_ECO

    # Mode
    await common.async_set_hvac_mode(hass, HVACMode.COOL, ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_any_call(
        "mode-topic", "mode: cool", 0, False, message_expiry_interval=None
    )
    assert mqtt_mock.async_publish.call_count == 1
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "cool"

    await common.async_set_hvac_mode(hass, HVACMode.OFF, ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_any_call(
        "mode-topic", "mode: off", 0, False, message_expiry_interval=None
    )
    assert mqtt_mock.async_publish.call_count == 1
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"

    # Power
    await common.async_turn_on(hass, ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_any_call(
        "power-topic", "power: ON", 0, False, message_expiry_interval=None
    )
    # Only power command is sent
    # the mode is not updated when power_command_topic is set
    assert mqtt_mock.async_publish.call_count == 1
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"

    await common.async_turn_off(hass, ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_any_call(
        "power-topic", "power: OFF", 0, False, message_expiry_interval=None
    )
    # Only power command is sent
    # the mode is not updated when power_command_topic is set
    assert mqtt_mock.async_publish.call_count == 1
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.state == "off"

    # Swing Horizontal Mode
    await common.async_set_swing_horizontal_mode(hass, "on", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "swing-horizontal-mode-topic",
        "swing_horizontal_mode: on",
        0,
        False,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_horizontal_mode") == "on"

    # Swing Mode
    await common.async_set_swing_mode(hass, "on", ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "swing-mode-topic", "swing_mode: on", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("swing_mode") == "on"

    # Temperature
    await common.async_set_temperature(hass, temperature=35, entity_id=ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "temperature-topic", "temp: 35.0", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 35

    # Temperature Low/High
    await common.async_set_temperature(
        hass, target_temp_low=20, target_temp_high=23, entity_id=ENTITY_CLIMATE
    )
    mqtt_mock.async_publish.assert_any_call(
        "temperature-low-topic", "temp_lo: 20.0", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.assert_any_call(
        "temperature-high-topic",
        "temp_hi: 23.0",
        0,
        False,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("target_temp_low") == 20
    assert state.attributes.get("target_temp_high") == 23

    # Humidity
    await common.async_set_humidity(hass, humidity=82, entity_id=ENTITY_CLIMATE)
    mqtt_mock.async_publish.assert_called_once_with(
        "humidity-topic", "humidity: 82", 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("humidity") == 82


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"min_temp": 26},))],
)
async def test_min_temp_custom(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a custom min temp."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    min_temp = state.attributes.get("min_temp")

    assert isinstance(min_temp, float)
    assert state.attributes.get("min_temp") == 26


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"max_temp": 60},))],
)
async def test_max_temp_custom(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a custom max temp."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    max_temp = state.attributes.get("max_temp")

    assert isinstance(max_temp, float)
    assert max_temp == 60


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"min_humidity": 42},))],
)
async def test_min_humidity_custom(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a custom min humidity."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    min_humidity = state.attributes.get("min_humidity")

    assert isinstance(min_humidity, float)
    assert state.attributes.get("min_humidity") == 42


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"max_humidity": 58},))],
)
async def test_max_humidity_custom(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a custom max humidity."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    max_humidity = state.attributes.get("max_humidity")

    assert isinstance(max_humidity, float)
    assert max_humidity == 58


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"temp_step": 0.01},))],
)
async def test_temp_step_custom(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test a custom temp step."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    temp_step = state.attributes.get("target_temp_step")

    assert isinstance(temp_step, float)
    assert temp_step == 0.01


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "temperature_unit": "F",
                    "current_temperature_topic": "current_temperature",
                },
            ),
        )
    ],
)
async def test_temperature_unit(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test that setting temperature unit converts temperature values."""
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == DEFAULT_INITIAL_TEMPERATURE
    assert state.attributes.get("min_temp") == DEFAULT_MIN_TEMP
    assert state.attributes.get("max_temp") == DEFAULT_MAX_TEMP

    async_fire_mqtt_message(hass, "current_temperature", "77")

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_temperature") == 25


@pytest.mark.parametrize(
    ("hass_config", "units", "initial", "min", "max", "current"),
    [
        (
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                (
                    {
                        "temperature_unit": "F",
                        "current_temperature_topic": "current_temperature",
                    },
                ),
            ),
            METRIC_SYSTEM,
            DEFAULT_INITIAL_TEMPERATURE,
            DEFAULT_MIN_TEMP,
            DEFAULT_MAX_TEMP,
            25,
        ),
        (
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                (
                    {
                        "initial": 68.9,  # 20.5 °C
                        "temperature_unit": "F",
                        "current_temperature_topic": "current_temperature",
                    },
                ),
            ),
            METRIC_SYSTEM,
            20.5,
            DEFAULT_MIN_TEMP,
            DEFAULT_MAX_TEMP,
            25,
        ),
        (
            help_custom_config(
                climate.DOMAIN,
                DEFAULT_CONFIG,
                (
                    {
                        "temperature_unit": "F",
                        "current_temperature_topic": "current_temperature",
                    },
                ),
            ),
            US_CUSTOMARY_SYSTEM,
            70,
            45,
            95,
            77,
        ),
    ],
)
async def test_alt_temperature_unit(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    units: UnitSystem,
    initial: float,
    min: float,
    max: float,
    current: float,
) -> None:
    """Test deriving the systems temperature unit."""
    hass.config.units = units
    await mqtt_mock_entry()

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == initial
    assert state.attributes.get("min_temp") == min
    assert state.attributes.get("max_temp") == max

    async_fire_mqtt_message(hass, "current_temperature", "77")

    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("current_temperature") == current


async def test_setting_attribute_via_mqtt_json_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_attribute_via_mqtt_json_message(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_setting_blocked_attribute_via_mqtt_json_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_blocked_attribute_via_mqtt_json_message(
        hass,
        mqtt_mock_entry,
        climate.DOMAIN,
        DEFAULT_CONFIG,
        MQTT_CLIMATE_ATTRIBUTES_BLOCKED,
    )


async def test_setting_attribute_with_template(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test the setting of attribute via MQTT with JSON payload."""
    await help_test_setting_attribute_with_template(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_update_with_json_attrs_not_dict(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test attributes get extracted from a JSON result."""
    await help_test_update_with_json_attrs_not_dict(
        hass, mqtt_mock_entry, caplog, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_update_with_json_attrs_bad_json(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test attributes get extracted from a JSON result."""
    await help_test_update_with_json_attrs_bad_json(
        hass, mqtt_mock_entry, caplog, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_discovery_update_attr(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test update of discovered MQTTAttributes."""
    await help_test_discovery_update_attr(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                climate.DOMAIN: [
                    {
                        "name": "Test 1",
                        "mode_state_topic": "test_topic1/state",
                        "mode_command_topic": "test_topic1/command",
                        "unique_id": "TOTALLY_UNIQUE",
                    },
                    {
                        "name": "Test 2",
                        "mode_state_topic": "test_topic2/state",
                        "mode_command_topic": "test_topic2/command",
                        "unique_id": "TOTALLY_UNIQUE",
                    },
                ]
            }
        }
    ],
)
async def test_unique_id(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test unique id option only creates one climate per unique_id."""
    await help_test_unique_id(hass, mqtt_mock_entry, climate.DOMAIN)


@pytest.mark.parametrize(
    ("topic", "value", "attribute", "attribute_value"),
    [
        ("action_topic", "heating", ClimateEntityStateAttribute.HVAC_ACTION, "heating"),
        ("action_topic", "cooling", ClimateEntityStateAttribute.HVAC_ACTION, "cooling"),
        (
            "current_temperature_topic",
            "22.1",
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
            22.1,
        ),
        (
            "current_humidity_topic",
            "60.4",
            ClimateEntityStateAttribute.CURRENT_HUMIDITY,
            60.4,
        ),
        ("fan_mode_state_topic", "low", ClimateEntityStateAttribute.FAN_MODE, "low"),
        ("mode_state_topic", "cool", None, None),
        ("mode_state_topic", "fan_only", None, None),
        (
            "swing_horizontal_mode_state_topic",
            "on",
            ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE,
            "on",
        ),
        ("swing_mode_state_topic", "on", ClimateEntityStateAttribute.SWING_MODE, "on"),
        (
            "temperature_low_state_topic",
            "19.1",
            ClimateEntityStateAttribute.TARGET_TEMP_LOW,
            19.1,
        ),
        (
            "temperature_high_state_topic",
            "22.9",
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH,
            22.9,
        ),
        (
            "temperature_state_topic",
            "19.9",
            ClimateEntityStateAttribute.TARGET_TEMPERATURE,
            19.9,
        ),
        (
            "target_humidity_state_topic",
            "82.6",
            ClimateEntityStateAttribute.TARGET_HUMIDITY,
            82.6,
        ),
    ],
)
async def test_encoding_subscribable_topics(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    topic: str,
    value: str,
    attribute: str | None,
    attribute_value: Any,
) -> None:
    """Test handling of incoming encoded payload."""
    config = copy.deepcopy(DEFAULT_CONFIG[DOMAIN][climate.DOMAIN])
    await help_test_encoding_subscribable_topics(
        hass,
        mqtt_mock_entry,
        climate.DOMAIN,
        config,
        topic,
        value,
        attribute,
        attribute_value,
    )


async def test_discovery_removal_climate(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test removal of discovered climate."""
    data = json.dumps(DEFAULT_CONFIG[DOMAIN][climate.DOMAIN])
    await help_test_discovery_removal(hass, mqtt_mock_entry, climate.DOMAIN, data)


async def test_discovery_update_climate(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test update of discovered climate."""
    config1 = {"name": "Beer"}
    config2 = {"name": "Milk"}
    await help_test_discovery_update(
        hass, mqtt_mock_entry, climate.DOMAIN, config1, config2
    )


async def test_discovery_update_unchanged_climate(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test update of discovered climate."""
    data1 = '{ "name": "Beer" }'
    with patch(
        "homeassistant.components.mqtt.climate.MqttClimate.discovery_update"
    ) as discovery_update:
        await help_test_discovery_update_unchanged(
            hass, mqtt_mock_entry, climate.DOMAIN, data1, discovery_update
        )


@pytest.mark.no_fail_on_log_exception
async def test_discovery_broken(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test handling of bad discovery message."""
    data1 = '{ "name": "Beer", "power_command_topic": "test_topic#" }'
    data2 = '{ "name": "Milk", "power_command_topic": "test_topic" }'
    await help_test_discovery_broken(
        hass, mqtt_mock_entry, climate.DOMAIN, data1, data2
    )


async def test_entity_device_info_with_connection(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT climate device registry integration."""
    await help_test_entity_device_info_with_connection(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_entity_device_info_with_identifier(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT climate device registry integration."""
    await help_test_entity_device_info_with_identifier(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_entity_device_info_update(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test device registry update."""
    await help_test_entity_device_info_update(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_entity_device_info_remove(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test device registry remove."""
    await help_test_entity_device_info_remove(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_entity_id_update_subscriptions(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT subscriptions are managed when entity_id is updated."""
    config = {
        DOMAIN: {
            climate.DOMAIN: {
                "name": "test",
                "mode_state_topic": "test-topic",
                "availability_topic": "avty-topic",
            }
        }
    }
    await help_test_entity_id_update_subscriptions(
        hass, mqtt_mock_entry, climate.DOMAIN, config, ["test-topic", "avty-topic"]
    )


async def test_entity_id_update_discovery_update(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT discovery update when entity_id is updated."""
    await help_test_entity_id_update_discovery_update(
        hass, mqtt_mock_entry, climate.DOMAIN, DEFAULT_CONFIG
    )


async def test_entity_debug_info_message(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test MQTT debug info."""
    config = {
        DOMAIN: {
            climate.DOMAIN: {
                "name": "test",
                "mode_command_topic": "command-topic",
                "mode_state_topic": "test-topic",
            }
        }
    }
    await help_test_entity_debug_info_message(
        hass,
        mqtt_mock_entry,
        climate.DOMAIN,
        config,
        ClimateService.TURN_ON,
        command_topic="command-topic",
        command_payload="heat",
        state_topic="test-topic",
    )


@pytest.mark.parametrize("hass_config", [DEFAULT_CONFIG])
async def test_precision_default(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test that setting precision to tenths works as intended."""
    mqtt_mock = await mqtt_mock_entry()

    await common.async_set_temperature(
        hass, temperature=23.67, entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 23.7
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"precision": 0.5},))],
)
async def test_precision_halves(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test that setting precision to halves works as intended."""
    mqtt_mock = await mqtt_mock_entry()

    await common.async_set_temperature(
        hass, temperature=23.67, entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 23.5
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    "hass_config",
    [help_custom_config(climate.DOMAIN, DEFAULT_CONFIG, ({"precision": 1.0},))],
)
async def test_precision_whole(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test that setting precision to whole works as intended."""
    mqtt_mock = await mqtt_mock_entry()

    await common.async_set_temperature(
        hass, temperature=23.67, entity_id=ENTITY_CLIMATE
    )
    state = hass.states.get(ENTITY_CLIMATE)
    assert state.attributes.get("temperature") == 24.0
    mqtt_mock.async_publish.reset_mock()


@pytest.mark.parametrize(
    ("service", "topic", "parameters", "payload", "template"),
    [
        (ClimateService.TURN_ON, "power_command_topic", {}, "ON", None),
        (ClimateService.TURN_OFF, "power_command_topic", {}, "OFF", None),
        (
            ClimateService.SET_HVAC_MODE,
            "mode_command_topic",
            {"hvac_mode": "cool"},
            "cool",
            "mode_command_template",
        ),
        (
            ClimateService.SET_PRESET_MODE,
            "preset_mode_command_topic",
            {"preset_mode": "sleep"},
            "sleep",
            "preset_mode_command_template",
        ),
        (
            ClimateService.SET_FAN_MODE,
            "fan_mode_command_topic",
            {"fan_mode": "medium"},
            "medium",
            "fan_mode_command_template",
        ),
        (
            ClimateService.SET_SWING_HORIZONTAL_MODE,
            "swing_horizontal_mode_command_topic",
            {"swing_horizontal_mode": "on"},
            "on",
            "swing_horizontal_mode_command_template",
        ),
        (
            ClimateService.SET_SWING_MODE,
            "swing_mode_command_topic",
            {"swing_mode": "on"},
            "on",
            "swing_mode_command_template",
        ),
        (
            ClimateService.SET_TEMPERATURE,
            "temperature_command_topic",
            {"temperature": "20.1"},
            20.1,
            "temperature_command_template",
        ),
        (
            ClimateService.SET_TEMPERATURE,
            "temperature_low_command_topic",
            {
                "temperature": "20.1",
                "target_temp_low": "15.1",
                "target_temp_high": "29.8",
            },
            15.1,
            "temperature_low_command_template",
        ),
        (
            ClimateService.SET_TEMPERATURE,
            "temperature_high_command_topic",
            {
                "temperature": "20.1",
                "target_temp_low": "15.1",
                "target_temp_high": "29.8",
            },
            29.8,
            "temperature_high_command_template",
        ),
        (
            ClimateService.SET_HUMIDITY,
            "target_humidity_command_topic",
            {"humidity": "82"},
            82,
            "target_humidity_command_template",
        ),
    ],
)
async def test_publishing_with_custom_encoding(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    service: str,
    topic: str,
    parameters: dict[str, Any],
    payload: str,
    template: str | None,
) -> None:
    """Test publishing MQTT payload with different encoding."""
    domain = climate.DOMAIN
    config = copy.deepcopy(DEFAULT_CONFIG)
    if topic != "preset_mode_command_topic":
        del config[DOMAIN][domain]["preset_mode_command_topic"]
        del config[DOMAIN][domain]["preset_modes"]

    await help_test_publishing_with_custom_encoding(
        hass,
        mqtt_mock_entry,
        caplog,
        domain,
        config,
        service,
        topic,
        parameters,
        payload,
        template,
    )


@pytest.mark.parametrize(
    ("hass_config", "valid"),
    [
        (  # test_valid_humidity_min_max
            {
                DOMAIN: {
                    climate.DOMAIN: {
                        "name": "test",
                        "min_humidity": 20,
                        "max_humidity": 80,
                    },
                }
            },
            True,
        ),
        (  # test_invalid_humidity_min_max_1
            {
                DOMAIN: {
                    climate.DOMAIN: {
                        "name": "test",
                        "min_humidity": 0,
                        "max_humidity": 101,
                    },
                }
            },
            False,
        ),
        (  # test_invalid_humidity_min_max_2
            {
                DOMAIN: {
                    climate.DOMAIN: {
                        "name": "test",
                        "max_humidity": 20,
                        "min_humidity": 40,
                    },
                }
            },
            False,
        ),
        (  # test_valid_humidity_state
            {
                DOMAIN: {
                    climate.DOMAIN: {
                        "name": "test",
                        "target_humidity_state_topic": "humidity-state",
                        "target_humidity_command_topic": "humidity-command",
                    },
                }
            },
            True,
        ),
        (  # test_invalid_humidity_state
            {
                DOMAIN: {
                    climate.DOMAIN: {
                        "name": "test",
                        "target_humidity_state_topic": "humidity-state",
                    },
                }
            },
            False,
        ),
    ],
)
async def test_humidity_configuration_validity(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator, valid: bool
) -> None:
    """Test the validity of humidity configurations."""
    assert await mqtt_mock_entry()
    state = hass.states.get("climate.test")
    assert (state is not None) == valid


async def test_reloadable(
    hass: HomeAssistant, mqtt_client_mock: MqttMockPahoClient
) -> None:
    """Test reloading the MQTT platform."""
    domain = climate.DOMAIN
    config = DEFAULT_CONFIG
    await help_test_reloadable(hass, mqtt_client_mock, domain, config)


@pytest.mark.parametrize(
    "hass_config",
    [DEFAULT_CONFIG, {"mqtt": [DEFAULT_CONFIG["mqtt"]]}],
    ids=["platform_key", "listed"],
)
async def test_setup_manual_entity_from_yaml(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test setup manual configured MQTT entity."""
    await mqtt_mock_entry()
    platform = climate.DOMAIN
    assert hass.states.get(f"{platform}.test")


async def test_unload_entry(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator
) -> None:
    """Test unloading the config entry."""
    domain = climate.DOMAIN
    config = DEFAULT_CONFIG
    await help_test_unload_config_entry_with_platform(
        hass, mqtt_mock_entry, domain, config
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    "availability_topic": "availability-topic",
                    "json_attributes_topic": "json-attributes-topic",
                    "action_topic": "action-topic",
                    "fan_mode_state_topic": "fan-mode-state-topic",
                    "mode_state_topic": "mode-state-topic",
                    "current_humidity_topic": "current-humidity-topic",
                    "current_temperature_topic": "current-temperature-topic",
                    "preset_mode_state_topic": "preset-mode-state-topic",
                    "preset_modes": ["eco", "away"],
                    "swing_horizontal_mode_state_topic": (
                        "swing-horizontal-mode-state-topic"
                    ),
                    "swing_mode_state_topic": "swing-mode-state-topic",
                    "target_humidity_state_topic": "target-humidity-state-topic",
                    "temperature_high_state_topic": "temperature-high-state-topic",
                    "temperature_low_state_topic": "temperature-low-state-topic",
                    "temperature_state_topic": "temperature-state-topic",
                },
            ),
        )
    ],
)
@pytest.mark.parametrize(
    ("topic", "payload1", "payload2"),
    [
        ("availability-topic", "online", "offline"),
        ("json-attributes-topic", '{"attr1": "val1"}', '{"attr1": "val2"}'),
        ("action-topic", "cooling", "heating"),
        ("fan-mode-state-topic", "low", "medium"),
        ("mode-state-topic", "cool", "heat"),
        ("current-humidity-topic", "45", "46"),
        ("current-temperature-topic", "18.0", "18.1"),
        ("preset-mode-state-topic", "eco", "away"),
        ("swing-horizontal-mode-state-topic", "on", "off"),
        ("swing-mode-state-topic", "on", "off"),
        ("target-humidity-state-topic", "45", "50"),
        ("temperature-state-topic", "18", "19"),
        ("temperature-low-state-topic", "18", "19"),
        ("temperature-high-state-topic", "18", "19"),
    ],
)
async def test_skipped_async_ha_write_state(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    topic: str,
    payload1: str,
    payload2: str,
) -> None:
    """Test a write state command is only called when there is change."""
    await mqtt_mock_entry()
    await help_test_skipped_async_ha_write_state(hass, topic, payload1, payload2)


@pytest.mark.parametrize(
    "hass_config",
    [
        help_custom_config(
            climate.DOMAIN,
            DEFAULT_CONFIG,
            (
                {
                    value_template.replace("_value", "_state").replace(
                        "_template", "_topic"
                    ): "test-topic",
                    value_template: "{{ value_json.some_var * 1 }}",
                },
            ),
        )
        for value_template in VALUE_TEMPLATE_KEYS
    ],
    ids=VALUE_TEMPLATE_KEYS,
)
async def test_value_template_fails(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the rendering of MQTT value template fails."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, "test-topic", '{"some_var": null }')
    assert (
        "TypeError: unsupported operand type(s) for *:"
        " 'NoneType' and 'int' rendering template" in caplog.text
    )


async def test_entity_icon_and_entity_picture(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
) -> None:
    """Test the entity name setup."""
    domain = climate.DOMAIN
    config = DEFAULT_CONFIG
    await help_test_entity_icon_and_entity_picture(
        hass, mqtt_mock_entry, domain, config
    )
