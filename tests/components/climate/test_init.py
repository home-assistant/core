"""The tests for the climate component."""

from collections.abc import Callable
from enum import Enum, StrEnum
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, call

import probatio
from propcache.api import cached_property
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    async_mock_restore_state_shutdown_restart,
    async_mock_service,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    mock_restore_cache_with_extra_data,
    setup_test_component_platform,
)

from homeassistant.components import climate
from homeassistant.components.climate import (
    DOMAIN,
    ClimateEntity,
    ClimateExtraStoredData,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
    RestoreClimate,
)
from homeassistant.components.climate.const import (
    SWING_HORIZONTAL_OFF,
    SWING_HORIZONTAL_ON,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
)
from homeassistant.components.climate.services import (
    SET_TEMPERATURE_SCHEMA,
    _async_service_temperature_set,
)
from homeassistant.const import PRECISION_WHOLE, STATE_UNAVAILABLE, UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceCall, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.util.unit_conversion import TemperatureConverter
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)


async def test_set_temp_schema_no_req(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the set temperature schema with missing required data."""
    domain = "climate"
    service = "test_set_temperature"
    schema = SET_TEMPERATURE_SCHEMA
    calls = async_mock_service(hass, domain, service, schema)

    data = {"hvac_mode": "off", "entity_id": ["climate.test_id"]}
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(domain, service, data)
    await hass.async_block_till_done()

    assert len(calls) == 0


async def test_set_temp_schema(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the set temperature schema with ok required data."""
    domain = "climate"
    service = "test_set_temperature"
    schema = SET_TEMPERATURE_SCHEMA
    calls = async_mock_service(hass, domain, service, schema)

    data = {"temperature": 20.0, "hvac_mode": "heat", "entity_id": ["climate.test_id"]}
    await hass.services.async_call(domain, service, data)
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[-1].data == data


class MockClimateEntity(MockEntity, ClimateEntity):
    """Mock Climate device to use in tests."""

    _attr_supported_features = (
        ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.SWING_HORIZONTAL_MODE
    )
    _attr_preset_mode = "home"
    _attr_preset_modes = ["home", "away"]
    _attr_fan_mode = "auto"
    _attr_fan_modes = ["auto", "off"]
    _attr_swing_mode = "auto"
    _attr_swing_modes = ["auto", "off"]
    _attr_swing_horizontal_mode = "on"
    _attr_swing_horizontal_modes = [SWING_HORIZONTAL_ON, SWING_HORIZONTAL_OFF]
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_target_temperature = 20
    _attr_native_target_temperature_high = 25
    _attr_native_target_temperature_low = 15

    @property
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation ie. heat, cool mode.

        Need to be one of HVACMode.*.
        """
        return HVACMode.HEAT

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available hvac operation modes.

        Need to be a subset of HVAC_MODES.
        """
        return [HVACMode.OFF, HVACMode.HEAT]

    def set_preset_mode(self, preset_mode: str) -> None:
        """Set preset mode."""
        self._attr_preset_mode = preset_mode

    def set_fan_mode(self, fan_mode: str) -> None:
        """Set fan mode."""
        self._attr_fan_mode = fan_mode

    def set_swing_mode(self, swing_mode: str) -> None:
        """Set swing mode."""
        self._attr_swing_mode = swing_mode

    def set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Set horizontal swing mode."""
        self._attr_swing_horizontal_mode = swing_horizontal_mode

    def set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        self._attr_hvac_mode = hvac_mode

    def set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        if ClimateServiceArgument.TEMPERATURE in kwargs:
            self._attr_native_target_temperature = kwargs[
                ClimateServiceArgument.TEMPERATURE
            ]
        if ClimateServiceArgument.TARGET_TEMP_HIGH in kwargs:
            self._attr_native_target_temperature_high = kwargs[
                ClimateServiceArgument.TARGET_TEMP_HIGH
            ]
            self._attr_native_target_temperature_low = kwargs[
                ClimateServiceArgument.TARGET_TEMP_LOW
            ]


class MockClimateEntityTestMethods(MockClimateEntity):
    """Mock Climate device."""

    def turn_on(self) -> None:
        """Turn on."""

    def turn_off(self) -> None:
        """Turn off."""


async def test_sync_turn_on(hass: HomeAssistant) -> None:
    """Test if async turn_on calls sync turn_on."""
    climate = MockClimateEntityTestMethods()
    climate.hass = hass

    climate.turn_on = MagicMock()
    await climate.async_turn_on()

    assert climate.turn_on.called


async def test_sync_turn_off(hass: HomeAssistant) -> None:
    """Test if async turn_off calls sync turn_off."""
    climate = MockClimateEntityTestMethods()
    climate.hass = hass

    climate.turn_off = MagicMock()
    await climate.async_turn_off()

    assert climate.turn_off.called


def _create_tuples(enum: type[Enum], constant_prefix: str) -> list[tuple[Enum, str]]:
    return [
        (enum_field, constant_prefix)
        for enum_field in enum
        if enum_field
        not in [
            ClimateEntityFeature.TURN_ON,
            ClimateEntityFeature.TURN_OFF,
            ClimateEntityFeature.SWING_HORIZONTAL_MODE,
        ]
    ]


async def test_temperature_features_is_valid(
    hass: HomeAssistant,
    register_test_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test correct features for setting temperature."""

    class MockClimateTempEntity(MockClimateEntity):
        @property
        def supported_features(self) -> int:
            """Return supported features."""
            return ClimateEntityFeature.TARGET_TEMPERATURE_RANGE

    class MockClimateTempRangeEntity(MockClimateEntity):
        @property
        def supported_features(self) -> int:
            """Return supported features."""
            return ClimateEntityFeature.TARGET_TEMPERATURE

    climate_temp_entity = MockClimateTempEntity(
        name="test", entity_id="climate.test_temp"
    )
    climate_temp_range_entity = MockClimateTempRangeEntity(
        name="test", entity_id="climate.test_range"
    )

    setup_test_component_platform(
        hass,
        DOMAIN,
        entities=[climate_temp_entity, climate_temp_range_entity],
        from_config_entry=True,
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(
        ServiceValidationError,
        match=(
            "Set temperature action was used with the"
            " 'Target temperature' parameter but the"
            " entity does not support it"
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                "entity_id": "climate.test_temp",
                "temperature": 20,
            },
            blocking=True,
        )

    with pytest.raises(
        ServiceValidationError,
        match=(
            "Set temperature action was used with the"
            " 'Lower/Upper target temperature' parameter"
            " but the entity does not support it"
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                "entity_id": "climate.test_range",
                "target_temp_low": 20,
                "target_temp_high": 25,
            },
            blocking=True,
        )


async def test_mode_validation(
    hass: HomeAssistant,
    register_test_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test mode validation for hvac_mode, fan, swing and preset."""
    climate_entity = MockClimateEntity(name="test", entity_id="climate.test")

    setup_test_component_platform(
        hass, DOMAIN, entities=[climate_entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test")
    assert state.state == "heat"
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) == "home"
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) == "auto"
    assert state.attributes.get(ClimateEntityStateAttribute.SWING_MODE) == "auto"
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE) == "on"
    )

    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            "entity_id": "climate.test",
            "preset_mode": "away",
        },
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_SWING_MODE,
        {
            "entity_id": "climate.test",
            "swing_mode": "off",
        },
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_SWING_HORIZONTAL_MODE,
        {
            "entity_id": "climate.test",
            "swing_horizontal_mode": "off",
        },
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            "entity_id": "climate.test",
            "fan_mode": "off",
        },
        blocking=True,
    )
    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) == "away"
    assert state.attributes.get(ClimateEntityStateAttribute.FAN_MODE) == "off"
    assert state.attributes.get(ClimateEntityStateAttribute.SWING_MODE) == "off"
    assert (
        state.attributes.get(ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE) == "off"
    )

    with pytest.raises(
        ServiceValidationError,
        match="HVAC mode auto is not valid. Valid HVAC modes are: off, heat",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                "entity_id": "climate.test",
                "hvac_mode": "auto",
            },
            blocking=True,
        )
    assert (
        str(exc.value) == "HVAC mode auto is not valid. Valid HVAC modes are: off, heat"
    )
    assert exc.value.translation_key == "not_valid_hvac_mode"

    with pytest.raises(
        ServiceValidationError,
        match="Preset mode invalid is not valid. Valid preset modes are: home, away",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                "entity_id": "climate.test",
                "preset_mode": "invalid",
            },
            blocking=True,
        )
    assert (
        str(exc.value)
        == "Preset mode invalid is not valid. Valid preset modes are: home, away"
    )
    assert exc.value.translation_key == "not_valid_preset_mode"

    with pytest.raises(
        ServiceValidationError,
        match="Swing mode invalid is not valid. Valid swing modes are: auto, off",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_SWING_MODE,
            {
                "entity_id": "climate.test",
                "swing_mode": "invalid",
            },
            blocking=True,
        )
    assert (
        str(exc.value)
        == "Swing mode invalid is not valid. Valid swing modes are: auto, off"
    )
    assert exc.value.translation_key == "not_valid_swing_mode"

    with pytest.raises(
        ServiceValidationError,
        match=(
            "Horizontal swing mode invalid is not valid."
            " Valid horizontal swing modes are: on, off"
        ),
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_SWING_HORIZONTAL_MODE,
            {
                "entity_id": "climate.test",
                "swing_horizontal_mode": "invalid",
            },
            blocking=True,
        )
    assert (
        str(exc.value) == "Horizontal swing mode invalid is not valid."
        " Valid horizontal swing modes are: on, off"
    )
    assert exc.value.translation_key == "not_valid_horizontal_swing_mode"

    with pytest.raises(
        ServiceValidationError,
        match="Fan mode invalid is not valid. Valid fan modes are: auto, off",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                "entity_id": "climate.test",
                "fan_mode": "invalid",
            },
            blocking=True,
        )
    assert (
        str(exc.value)
        == "Fan mode invalid is not valid. Valid fan modes are: auto, off"
    )
    assert exc.value.translation_key == "not_valid_fan_mode"


async def test_turn_on_off_toggle(hass: HomeAssistant) -> None:
    """Test turn_on/turn_off/toggle methods."""

    class MockClimateEntityTest(MockClimateEntity):
        """Mock Climate device."""

        _attr_hvac_mode = HVACMode.OFF

        @property
        def hvac_mode(self) -> HVACMode:
            """Return hvac mode."""
            return self._attr_hvac_mode

        async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
            """Set new target hvac mode."""
            self._attr_hvac_mode = hvac_mode

    climate = MockClimateEntityTest()
    climate.hass = hass

    await climate.async_turn_on()
    assert climate.hvac_mode == HVACMode.HEAT

    await climate.async_turn_off()
    assert climate.hvac_mode == HVACMode.OFF

    await climate.async_toggle()
    assert climate.hvac_mode == HVACMode.HEAT
    await climate.async_toggle()
    assert climate.hvac_mode == HVACMode.OFF


async def test_sync_toggle(hass: HomeAssistant) -> None:
    """Test if async toggle calls sync toggle."""

    class MockClimateEntityTest(MockClimateEntity):
        """Mock Climate device."""

        _attr_supported_features = (
            ClimateEntityFeature.TURN_OFF | ClimateEntityFeature.TURN_ON
        )

        @property
        def hvac_mode(self) -> HVACMode:
            """Return hvac operation ie. heat, cool mode.

            Need to be one of HVACMode.*.
            """
            return HVACMode.HEAT

        @property
        def hvac_modes(self) -> list[HVACMode]:
            """Return the list of available hvac operation modes.

            Need to be a subset of HVAC_MODES.
            """
            return [HVACMode.OFF, HVACMode.HEAT]

        def turn_on(self) -> None:
            """Turn on."""

        def turn_off(self) -> None:
            """Turn off."""

        def toggle(self) -> None:
            """Toggle."""

    climate = MockClimateEntityTest()
    climate.hass = hass

    climate.toggle = Mock()
    await climate.async_toggle()

    assert climate.toggle.called


async def test_humidity_validation(
    hass: HomeAssistant,
    register_test_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test validation for humidity."""

    class MockClimateEntityHumidity(MockClimateEntity):
        """Mock climate class with mocked aux heater."""

        _attr_supported_features = ClimateEntityFeature.TARGET_HUMIDITY
        _attr_target_humidity = 50
        _attr_min_humidity = 50
        _attr_max_humidity = 60
        _attr_target_humidity_step = 5

        def set_humidity(self, humidity: int) -> None:
            """Set new target humidity."""
            self._attr_target_humidity = humidity

    test_climate = MockClimateEntityHumidity(
        name="Test",
        unique_id="unique_climate_test",
    )

    setup_test_component_platform(
        hass, DOMAIN, entities=[test_climate], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_HUMIDITY) == 50
    assert (
        state.attributes.get(ClimateEntityCapabilityAttribute.TARGET_HUMIDITY_STEP) == 5
    )

    with pytest.raises(
        ServiceValidationError,
        match="Provided humidity 1 is not valid. Accepted range is 50 to 60",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_HUMIDITY,
            {
                "entity_id": "climate.test",
                ClimateServiceArgument.HUMIDITY: "1",
            },
            blocking=True,
        )

    assert exc.value.translation_key == "humidity_out_of_range"
    assert "Check valid humidity 1 in range 50 - 60" in caplog.text

    with pytest.raises(
        ServiceValidationError,
        match="Provided humidity 70 is not valid. Accepted range is 50 to 60",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_HUMIDITY,
            {
                "entity_id": "climate.test",
                ClimateServiceArgument.HUMIDITY: "70",
            },
            blocking=True,
        )


async def test_temperature_validation(
    hass: HomeAssistant, register_test_integration: MockConfigEntry
) -> None:
    """Test validation for temperatures."""

    class MockClimateEntityTemp(MockClimateEntity):
        """Mock climate class with mocked aux heater."""

        _attr_supported_features = (
            ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.SWING_MODE
            | ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        )
        _attr_native_target_temperature = 15
        _attr_native_target_temperature_high = 18
        _attr_native_target_temperature_low = 10
        _attr_target_temperature_step = PRECISION_WHOLE

        def set_temperature(self, **kwargs: Any) -> None:
            """Set new target temperature."""
            if ClimateServiceArgument.TEMPERATURE in kwargs:
                self._attr_native_target_temperature = kwargs[
                    ClimateServiceArgument.TEMPERATURE
                ]
            if ClimateServiceArgument.TARGET_TEMP_HIGH in kwargs:
                self._attr_native_target_temperature_high = kwargs[
                    ClimateServiceArgument.TARGET_TEMP_HIGH
                ]
                self._attr_native_target_temperature_low = kwargs[
                    ClimateServiceArgument.TARGET_TEMP_LOW
                ]

    test_climate = MockClimateEntityTemp(
        name="Test",
        unique_id="unique_climate_test",
    )

    setup_test_component_platform(
        hass, DOMAIN, entities=[test_climate], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) is None
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MIN_TEMP) == 7
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MAX_TEMP) == 35

    with pytest.raises(
        ServiceValidationError,
        match="Provided temperature 40.0 is not valid. Accepted range is 7 to 35",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                "entity_id": "climate.test",
                ClimateServiceArgument.TEMPERATURE: "40",
            },
            blocking=True,
        )
    assert (
        str(exc.value)
        == "Provided temperature 40.0 is not valid. Accepted range is 7 to 35"
    )
    assert exc.value.translation_key == "temp_out_of_range"

    with pytest.raises(
        ServiceValidationError,
        match="Provided temperature 0.0 is not valid. Accepted range is 7 to 35",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                "entity_id": "climate.test",
                ClimateServiceArgument.TARGET_TEMP_HIGH: "25",
                ClimateServiceArgument.TARGET_TEMP_LOW: "0",
            },
            blocking=True,
        )
    assert (
        str(exc.value)
        == "Provided temperature 0.0 is not valid. Accepted range is 7 to 35"
    )
    assert exc.value.translation_key == "temp_out_of_range"

    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            "entity_id": "climate.test",
            ClimateServiceArgument.TARGET_TEMP_HIGH: "25",
            ClimateServiceArgument.TARGET_TEMP_LOW: "10",
        },
        blocking=True,
    )

    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMP_LOW) == 10
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMP_HIGH) == 25


async def test_temperature_validation_display_rounding(
    hass: HomeAssistant, register_test_integration: MockConfigEntry
) -> None:
    """Test that temperatures at the rounded limits shown in the UI are accepted."""

    class MockClimateEntityTemp(MockClimateEntity):
        """Mock climate class with a native unit different from the configured one."""

        _attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        )
        _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
        _attr_native_target_temperature = 72
        _attr_native_target_temperature_low = 68
        _attr_native_target_temperature_high = 77
        _attr_min_temp = 61.7
        _attr_max_temp = 89.5
        _attr_precision = PRECISION_WHOLE

        def set_temperature(self, **kwargs: Any) -> None:
            """Set new target temperature."""
            if ClimateServiceArgument.TEMPERATURE in kwargs:
                self._attr_native_target_temperature = kwargs[
                    ClimateServiceArgument.TEMPERATURE
                ]
            if ClimateServiceArgument.TARGET_TEMP_LOW in kwargs:
                self._attr_native_target_temperature_low = kwargs[
                    ClimateServiceArgument.TARGET_TEMP_LOW
                ]
                self._attr_native_target_temperature_high = kwargs[
                    ClimateServiceArgument.TARGET_TEMP_HIGH
                ]

    test_climate = MockClimateEntityTemp(
        name="Test",
        unique_id="unique_climate_test",
    )

    setup_test_component_platform(
        hass, DOMAIN, entities=[test_climate], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    # 61.7 °F is 16.5 °C and 89.5 °F is 31.9 °C, shown rounded to whole degrees
    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MIN_TEMP) == 16
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MAX_TEMP) == 32

    # 16 °C is 60.8 °F, below the native minimum, and is clamped to it
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {"entity_id": "climate.test", ClimateServiceArgument.TEMPERATURE: 16},
        blocking=True,
    )
    assert test_climate.native_target_temperature == 61.7

    # 32 °C is 89.6 °F, above the native maximum, and is clamped to it
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {"entity_id": "climate.test", ClimateServiceArgument.TEMPERATURE: 32},
        blocking=True,
    )
    assert test_climate.native_target_temperature == 89.5

    # The same applies to a temperature range
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            "entity_id": "climate.test",
            ClimateServiceArgument.TARGET_TEMP_LOW: 16,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 32,
        },
        blocking=True,
    )
    assert test_climate.native_target_temperature_low == 61.7
    assert test_climate.native_target_temperature_high == 89.5

    # Temperatures outside the shown limits are rejected
    for temperature in (15.5, 32.5):
        with pytest.raises(ServiceValidationError) as exc:
            await hass.services.async_call(
                DOMAIN,
                ClimateService.SET_TEMPERATURE,
                {
                    "entity_id": "climate.test",
                    ClimateServiceArgument.TEMPERATURE: temperature,
                },
                blocking=True,
            )
        assert exc.value.translation_key == "temp_out_of_range"
        assert exc.value.translation_placeholders == {
            "check_temp": str(temperature),
            "min_temp": "16",
            "max_temp": "32",
        }
    assert test_climate.native_target_temperature == 89.5

    # 62 °F is 16.7 °C, shown as 17 °C. Temperatures between the native and the
    # shown minimum are accepted as before.
    test_climate._attr_min_temp = 62
    test_climate.async_write_ha_state()
    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MIN_TEMP) == 17

    # 16.8 °C is 62.24 °F
    await hass.services.async_call(
        DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {"entity_id": "climate.test", ClimateServiceArgument.TEMPERATURE: 16.8},
        blocking=True,
    )
    assert test_climate.native_target_temperature == pytest.approx(62.24)

    # 16.5 °C is 61.7 °F, below both the native and the shown minimum
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {"entity_id": "climate.test", ClimateServiceArgument.TEMPERATURE: 16.5},
            blocking=True,
        )
    assert exc.value.translation_key == "temp_out_of_range"
    assert exc.value.translation_placeholders == {
        "check_temp": "16.5",
        "min_temp": "17",
        "max_temp": "32",
    }


async def test_target_temp_high_higher_than_low(
    hass: HomeAssistant, register_test_integration: MockConfigEntry
) -> None:
    """Test that target high is higher than target low."""

    class MockClimateEntityTemp(MockClimateEntity):
        """Mock climate class with mocked aux heater."""

        _attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        )
        _attr_native_current_temperature = 15
        _attr_native_target_temperature = 15
        _attr_native_target_temperature_high = 18
        _attr_native_target_temperature_low = 10
        _attr_target_temperature_step = PRECISION_WHOLE

        def set_temperature(self, **kwargs: Any) -> None:
            """Set new target temperature."""
            if ClimateServiceArgument.TEMPERATURE in kwargs:
                self._attr_native_target_temperature = kwargs[
                    ClimateServiceArgument.TEMPERATURE
                ]
            if ClimateServiceArgument.TARGET_TEMP_HIGH in kwargs:
                self._attr_native_target_temperature_high = kwargs[
                    ClimateServiceArgument.TARGET_TEMP_HIGH
                ]
                self._attr_native_target_temperature_low = kwargs[
                    ClimateServiceArgument.TARGET_TEMP_LOW
                ]

    test_climate = MockClimateEntityTemp(
        name="Test",
        unique_id="unique_climate_test",
    )

    setup_test_component_platform(
        hass, DOMAIN, entities=[test_climate], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test")
    assert state.attributes.get(ClimateEntityStateAttribute.CURRENT_TEMPERATURE) == 15
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MIN_TEMP) == 7
    assert state.attributes.get(ClimateEntityCapabilityAttribute.MAX_TEMP) == 35

    with pytest.raises(
        ServiceValidationError,
        match=(
            "'Lower target temperature' cannot be higher"
            " than 'Upper target temperature'"
        ),
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                "entity_id": "climate.test",
                ClimateServiceArgument.TARGET_TEMP_HIGH: "15",
                ClimateServiceArgument.TARGET_TEMP_LOW: "20",
            },
            blocking=True,
        )
    assert (
        str(exc.value)
        == "'Lower target temperature' cannot be higher than 'Upper target temperature'"
    )
    assert exc.value.translation_key == "low_temp_higher_than_high_temp"


class MockShimClimateEntity(MockClimateEntity):
    """Climate entity with every temperature feature and a wrong native baseline.

    The deprecated members under test must win over the baseline values.
    """

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    )
    _attr_native_current_temperature = 99.0
    _attr_native_target_temperature = 99.0
    _attr_native_target_temperature_high = 99.0
    _attr_native_target_temperature_low = 99.0


def _legacy_property(member: str, value: Any) -> type[MockShimClimateEntity]:
    """Return a subclass overriding the deprecated member with a plain property."""

    return type(
        "LegacyPropertyClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, member: property(lambda self: value)},
    )


def _legacy_cached_property(member: str, value: Any) -> type[MockShimClimateEntity]:
    """Return a subclass overriding the deprecated member with a cached property."""

    return type(
        "LegacyCachedPropertyClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, member: cached_property(lambda self: value)},
    )


def _legacy_class_value(member: str, value: Any) -> type[MockShimClimateEntity]:
    """Return a subclass overriding the deprecated member with a class attribute."""

    return type(
        "LegacyClassValueClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, member: value},
    )


def _legacy_class_attribute(member: str, value: Any) -> type[MockShimClimateEntity]:
    """Return a subclass setting the deprecated _attr_ member at class level."""

    return type(
        "LegacyClassAttributeClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, f"_attr_{member}": value},
    )


def _legacy_instance_attribute(member: str, value: Any) -> type[MockShimClimateEntity]:
    """Return a subclass setting the deprecated _attr_ member at runtime."""

    def __init__(self: MockShimClimateEntity, **values: Any) -> None:
        MockShimClimateEntity.__init__(self, **values)
        setattr(self, f"_attr_{member}", value)

    return type(
        "LegacyInstanceAttributeClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, "__init__": __init__},
    )


def _legacy_slots(member: str, value: Any) -> type[MockShimClimateEntity]:
    """Return a subclass declaring the deprecated member in __slots__."""

    def __init__(self: MockShimClimateEntity, **values: Any) -> None:
        MockShimClimateEntity.__init__(self, **values)
        setattr(self, member, value)

    return type(
        "LegacySlotsClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, "__slots__": (member,), "__init__": __init__},
    )


def _count_warnings(caplog: pytest.LogCaptureFixture, warning: str) -> int:
    """Return the number of logged records mentioning the warning."""
    return sum(warning in record.getMessage() for record in caplog.records)


def _replacement(name: str) -> str:
    """Return the replacement of a deprecated member name."""
    if name.startswith("_attr_"):
        return f"_attr_native_{name.removeprefix('_attr_')}"
    return f"native_{name}"


DECLARED_WARNING = (
    f"{__name__}::{{cls}} provides the deprecated {{name}}, this will stop working "
    "in Home Assistant 2027.11, use {replacement} instead"
)
USED_WARNING = (
    "Detected code that {action} the deprecated {cls}.{name}, use {replacement} "
    "instead. This will stop working in Home Assistant 2027.11"
)


def _warning(template: str, cls: str, name: str, action: str = "") -> str:
    """Return the expected warning for a deprecated member."""
    return template.format(
        cls=cls, name=name, replacement=_replacement(name), action=action
    )


DEPRECATED_MEMBERS = [
    pytest.param(
        "current_temperature",
        21.4,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
        21.4,
        id="current_temperature",
    ),
    pytest.param(
        "target_temperature",
        21.4,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE,
        21.4,
        id="target_temperature",
    ),
    pytest.param(
        "target_temperature_high",
        21.4,
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH,
        21.4,
        id="target_temperature_high",
    ),
    pytest.param(
        "target_temperature_low",
        21.4,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW,
        21.4,
        id="target_temperature_low",
    ),
    pytest.param(
        "temperature_unit",
        UnitOfTemperature.FAHRENHEIT,
        # The native unit is not published, it converts the published temperatures
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
        37.2,
        id="temperature_unit",
    ),
]

DEPRECATED_MEMBER_WRITES = [
    pytest.param("current_temperature", 21.4, 12.3, id="current_temperature"),
    pytest.param("target_temperature", 21.4, 12.3, id="target_temperature"),
    pytest.param("target_temperature_high", 21.4, 12.3, id="target_temperature_high"),
    pytest.param("target_temperature_low", 21.4, 12.3, id="target_temperature_low"),
    pytest.param(
        "temperature_unit",
        UnitOfTemperature.FAHRENHEIT,
        UnitOfTemperature.KELVIN,
        id="temperature_unit",
    ),
]

DEPRECATED_MEMBER_VALUES = [
    pytest.param("current_temperature", 21.4, id="current_temperature"),
    pytest.param("target_temperature", 21.4, id="target_temperature"),
    pytest.param("target_temperature_high", 21.4, id="target_temperature_high"),
    pytest.param("target_temperature_low", 21.4, id="target_temperature_low"),
    pytest.param(
        "temperature_unit", UnitOfTemperature.FAHRENHEIT, id="temperature_unit"
    ),
]

DEPRECATED_SHAPES = [
    pytest.param(_legacy_property, DECLARED_WARNING, "{member}", 0, id="property"),
    pytest.param(
        _legacy_cached_property,
        DECLARED_WARNING,
        "{member}",
        0,
        id="cached-property",
    ),
    pytest.param(
        _legacy_class_value, DECLARED_WARNING, "{member}", 0, id="class-value"
    ),
    pytest.param(
        _legacy_class_attribute,
        DECLARED_WARNING,
        "_attr_{member}",
        1,
        id="class-attribute",
    ),
    pytest.param(
        _legacy_instance_attribute,
        USED_WARNING,
        "_attr_{member}",
        1,
        id="instance-attribute",
    ),
    # Reading and writing a slot never reaches the deprecated alias
    pytest.param(_legacy_slots, DECLARED_WARNING, "{member}", 0, id="slots"),
]


@pytest.mark.parametrize(
    ("unit_system", "native_unit", "expected_temperature", "expected_unit"),
    [
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.CELSIUS,
            21.4,
            UnitOfTemperature.CELSIUS,
            id="metric-native-celsius",
        ),
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            -5.9,
            UnitOfTemperature.CELSIUS,
            id="metric-native-fahrenheit",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            71,
            UnitOfTemperature.FAHRENHEIT,
            id="us-customary-native-celsius",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            21,
            UnitOfTemperature.FAHRENHEIT,
            id="us-customary-native-fahrenheit",
        ),
    ],
)
async def test_native_temperature_unit_conversion(
    hass: HomeAssistant,
    register_test_integration: MockConfigEntry,
    unit_system: UnitSystem,
    native_unit: UnitOfTemperature,
    expected_temperature: float,
    expected_unit: UnitOfTemperature,
) -> None:
    """Test the native unit converts the published temperatures."""
    hass.config.units = unit_system
    entity = MockClimateEntity(name="Test", unique_id="unique_climate_test")
    entity._attr_native_temperature_unit = native_unit
    entity._attr_native_current_temperature = 21.4

    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    assert entity.native_temperature_unit == native_unit
    # The deprecated alias keeps returning the native unit, not the display unit
    assert entity.temperature_unit == native_unit

    state = hass.states.get("climate.test")
    assert (
        state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE]
        == expected_temperature
    )
    # The published unit is the one the published temperatures are converted to
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT]
        == expected_unit
    )


async def test_native_temperature_unit_property(hass: HomeAssistant) -> None:
    """Test an entity may provide the native unit through a property."""

    class NativePropertyClimateEntity(MockClimateEntity):
        """Climate entity overriding native_temperature_unit."""

        @property
        def native_temperature_unit(self) -> str:
            """Return the unit of measurement the entity reports temperatures in."""
            return UnitOfTemperature.FAHRENHEIT

    entity = NativePropertyClimateEntity()
    entity.hass = hass
    entity._attr_native_current_temperature = 68.0

    assert entity.native_temperature_unit == UnitOfTemperature.FAHRENHEIT
    # The deprecated alias dispatches to the override instead of reading the
    # storage the override bypasses
    assert entity.temperature_unit == UnitOfTemperature.FAHRENHEIT
    state_attributes = entity.state_attributes
    assert state_attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 20.0


@pytest.mark.parametrize(
    ("member", "value"),
    [
        pytest.param("current_temperature", 21.4, id="current_temperature"),
        pytest.param("target_temperature", 21.4, id="target_temperature"),
        pytest.param("target_temperature_high", 21.4, id="target_temperature_high"),
        pytest.param("target_temperature_low", 21.4, id="target_temperature_low"),
        pytest.param(
            "temperature_unit", UnitOfTemperature.FAHRENHEIT, id="temperature_unit"
        ),
    ],
)
async def test_native_attribute_invalidates_cache(
    hass: HomeAssistant, member: str, value: Any
) -> None:
    """Test writing a native _attr_ invalidates its cached property."""
    entity = MockShimClimateEntity()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") != value

    setattr(entity, f"_attr_native_{member}", value)

    assert getattr(entity, f"native_{member}") == value


@pytest.mark.parametrize(
    (
        "unit_system",
        "native_unit",
        "expected_min_temp",
        "expected_max_temp",
        "expected_capability_min_temp",
        "expected_capability_max_temp",
    ),
    [
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.CELSIUS,
            7,
            35,
            7.0,
            35.0,
            id="metric-native-celsius",
        ),
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            44.6,
            95,
            7.0,
            35.0,
            id="metric-native-fahrenheit",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            7,
            35,
            45,
            95,
            id="us-customary-native-celsius",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            44.6,
            95,
            45,
            95,
            id="us-customary-native-fahrenheit",
        ),
    ],
)
async def test_default_min_max_temp_use_native_unit(
    hass: HomeAssistant,
    unit_system: UnitSystem,
    native_unit: UnitOfTemperature,
    expected_min_temp: float,
    expected_max_temp: float,
    expected_capability_min_temp: float,
    expected_capability_max_temp: float,
) -> None:
    """Test the default min and max temperature are in the native unit."""
    hass.config.units = unit_system
    entity = MockClimateEntity()
    entity.hass = hass
    entity._attr_native_temperature_unit = native_unit

    assert entity.min_temp == pytest.approx(expected_min_temp, abs=0.01)
    assert entity.max_temp == pytest.approx(expected_max_temp, abs=0.01)

    capability_attributes = entity.capability_attributes
    assert (
        capability_attributes[ClimateEntityCapabilityAttribute.MIN_TEMP]
        == expected_capability_min_temp
    )
    assert (
        capability_attributes[ClimateEntityCapabilityAttribute.MAX_TEMP]
        == expected_capability_max_temp
    )


@pytest.mark.parametrize(
    ("unit_system", "native_unit", "service_temperature", "expected_temperature"),
    [
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.CELSIUS,
            20.0,
            20.0,
            id="metric-native-celsius",
        ),
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            20.0,
            68.0,
            id="metric-native-fahrenheit",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            68.0,
            20.0,
            id="us-customary-native-celsius",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            68.0,
            68.0,
            id="us-customary-native-fahrenheit",
        ),
    ],
)
async def test_set_temperature_service_converts_to_native_unit(
    hass: HomeAssistant,
    unit_system: UnitSystem,
    native_unit: UnitOfTemperature,
    service_temperature: float,
    expected_temperature: float,
) -> None:
    """Test the set temperature service converts to the entity native unit."""
    hass.config.units = unit_system

    class TargetTemperatureClimateEntity(MockClimateEntity):
        """Climate entity supporting a target temperature."""

        _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE

    entity = TargetTemperatureClimateEntity()
    entity.hass = hass
    entity._attr_native_temperature_unit = native_unit
    entity.async_set_temperature = AsyncMock()

    await _async_service_temperature_set(
        entity,
        ServiceCall(
            hass,
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: service_temperature},
        ),
    )

    assert entity.async_set_temperature.mock_calls == [
        call(temperature=expected_temperature)
    ]


@pytest.mark.parametrize(
    (
        "unit_system",
        "native_unit",
        "service_temperature",
        "step",
        "min_temp",
        "max_temp",
        "expected_temperature",
    ),
    [
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            76.0,
            0.5,
            0.0,
            100.0,
            24.5,
            id="step-halves",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            76.0,
            0.1,
            0.0,
            100.0,
            24.4,
            id="step-tenths",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            76.0,
            None,
            0.0,
            100.0,
            24.444444444444443,
            id="no-step",
        ),
        # A converted fallback minimum (44.6 °F) must not shift the grid:
        # 20 °C is exactly 68 °F and stays 68 °F with a step of 1.
        pytest.param(
            METRIC_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            20.0,
            1.0,
            44.6,
            95.0,
            68.0,
            id="fallback-minimum-does-not-shift-grid",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            131.0,
            0.5,
            0.0,
            100.0,
            55.0,
            id="exact-multiple-unchanged",
        ),
    ],
)
async def test_set_temperature_service_snaps_converted_to_step(
    hass: HomeAssistant,
    unit_system: UnitSystem,
    native_unit: UnitOfTemperature,
    service_temperature: float,
    step: float | None,
    min_temp: float,
    max_temp: float,
    expected_temperature: float,
) -> None:
    """Test a converted setpoint is snapped to target_temperature_step."""
    hass.config.units = unit_system

    class TargetTemperatureClimateEntity(MockClimateEntity):
        """Climate entity supporting a target temperature."""

        _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE

    entity = TargetTemperatureClimateEntity()
    entity.hass = hass
    entity._attr_native_temperature_unit = native_unit
    entity._attr_min_temp = min_temp
    entity._attr_max_temp = max_temp
    entity._attr_target_temperature_step = step
    entity.async_set_temperature = AsyncMock()

    await _async_service_temperature_set(
        entity,
        ServiceCall(
            hass,
            DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: service_temperature},
        ),
    )

    assert entity.async_set_temperature.mock_calls == [
        call(temperature=expected_temperature)
    ]


@pytest.mark.parametrize(
    ("member", "native_value", "state_attribute", "expected_state_value"),
    DEPRECATED_MEMBERS,
)
@pytest.mark.parametrize(
    ("entity_factory", "warning_template", "name_template", "expected_reads"),
    DEPRECATED_SHAPES,
)
async def test_deprecated_temperature_member(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_factory: Callable[[str, Any], type[MockShimClimateEntity]],
    warning_template: str,
    name_template: str,
    expected_reads: int,
    member: str,
    native_value: Any,
    state_attribute: str,
    expected_state_value: Any,
) -> None:
    """Test a deprecated temperature member still feeds the native property."""
    entity = entity_factory(member, native_value)()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == native_value
    # The deprecated member is a pure alias, it returns the native value unconverted
    assert getattr(entity, member) == native_value
    assert entity.state_attributes[state_attribute] == expected_state_value

    assert (
        _warning(
            warning_template,
            type(entity).__name__,
            name_template.format(member=member),
            "writes",
        )
        in caplog.text
    )
    assert _count_warnings(caplog, "reads the deprecated") == expected_reads


async def test_deprecated_temperature_unit_drives_conversion(
    hass: HomeAssistant,
) -> None:
    """Test the deprecated temperature_unit is used to convert for display."""
    entity = _legacy_property("temperature_unit", UnitOfTemperature.FAHRENHEIT)()
    entity.hass = hass
    entity._attr_native_current_temperature = 68.0

    assert entity.native_temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert entity.min_temp == pytest.approx(44.6, abs=0.01)
    assert entity.max_temp == pytest.approx(95, abs=0.01)

    state_attributes = entity.state_attributes
    assert state_attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 20.0


@pytest.mark.parametrize(
    ("member", "first_value", "second_value"), DEPRECATED_MEMBER_WRITES
)
async def test_deprecated_temperature_member_setter(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    member: str,
    first_value: Any,
    second_value: Any,
) -> None:
    """Test writing a deprecated temperature member at runtime."""
    warning = _warning(
        USED_WARNING, "MockShimClimateEntity", f"_attr_{member}", "writes"
    )
    entity = MockShimClimateEntity()
    entity.hass = hass

    def write(value: Any) -> None:
        """Write the deprecated member, always from the same call site."""
        setattr(entity, f"_attr_{member}", value)

    write(first_value)

    assert getattr(entity, f"_attr_{member}") == first_value
    assert getattr(entity, f"_attr_native_{member}") == first_value
    assert getattr(entity, f"native_{member}") == first_value
    assert caplog.text.count(warning) == 1

    write(second_value)

    assert getattr(entity, f"native_{member}") == second_value
    assert caplog.text.count(warning) == 1


@pytest.mark.parametrize(("member", "native_value"), DEPRECATED_MEMBER_VALUES)
@pytest.mark.parametrize(
    "declarations",
    [pytest.param({}, id="plain"), pytest.param({"_attr_{member}": None}, id="attr")],
)
async def test_deprecated_temperature_member_public_write_raises(
    hass: HomeAssistant, declarations: dict[str, Any], member: str, native_value: Any
) -> None:
    """Test a deprecated public member cannot be written.

    Only the _attr_ shorthands keep a setter. Below a deprecated _attr_ declaration a
    write to the public member would otherwise land in storage nothing reads.
    """
    entity = type(
        "PublicWriterClimateEntity",
        (MockShimClimateEntity,),
        {
            "__module__": __name__,
            **{name.format(member=member): v for name, v in declarations.items()},
        },
    )()
    entity.hass = hass

    with pytest.raises(AttributeError, match=f"property '{member}' .* has no setter"):
        setattr(entity, member, native_value)


@pytest.mark.parametrize(("member", "native_value"), DEPRECATED_MEMBER_VALUES)
async def test_deprecated_temperature_member_setter_reported_once_per_class(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    member: str,
    native_value: Any,
) -> None:
    """Test a deprecated write outside an integration is reported once per class.

    Without an integration frame there is no call site to report once, and a
    multi-zone entity class would otherwise report once per zone.
    """
    name = f"_attr_{member}"
    first = type(
        "FirstWriterClimateEntity", (MockShimClimateEntity,), {"__module__": __name__}
    )
    second = type(
        "SecondWriterClimateEntity", (MockShimClimateEntity,), {"__module__": __name__}
    )
    # A class attribute would be inherited, silencing a subclass of a reported class
    subclass = type("SubclassWriterClimateEntity", (first,), {"__module__": __name__})

    def write(entity_class: type[MockShimClimateEntity]) -> None:
        """Write the deprecated member on three fresh entities of the class."""
        for _ in range(3):
            entity = entity_class()
            entity.hass = hass
            setattr(entity, f"_attr_{member}", native_value)

    write(first)

    assert (
        _warning(USED_WARNING, "FirstWriterClimateEntity", name, "writes")
        in caplog.text
    )
    assert _count_warnings(caplog, "writes the deprecated") == 1

    write(second)

    assert (
        _warning(USED_WARNING, "SecondWriterClimateEntity", name, "writes")
        in caplog.text
    )
    assert _count_warnings(caplog, "writes the deprecated") == 2

    write(subclass)

    assert (
        _warning(USED_WARNING, "SubclassWriterClimateEntity", name, "writes")
        in caplog.text
    )
    assert _count_warnings(caplog, "writes the deprecated") == 3


@pytest.mark.parametrize(("member", "native_value"), DEPRECATED_MEMBER_VALUES)
@pytest.mark.parametrize("prefix", ["", "_attr_"], ids=["property", "attribute"])
async def test_deprecated_temperature_member_read(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    prefix: str,
    member: str,
    native_value: Any,
) -> None:
    """Test a deprecated read outside an integration is reported once per call site."""
    warning = _warning(
        USED_WARNING, "MigratedClimateEntity", f"{prefix}{member}", "reads"
    )
    entity_class = type(
        "MigratedClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, f"_attr_native_{member}": native_value},
    )
    entity = entity_class()
    entity.hass = hass

    def read(entity: MockShimClimateEntity) -> Any:
        """Read the deprecated member, always from the same call site."""
        return getattr(entity, f"{prefix}{member}")

    assert read(entity) == native_value

    assert _count_warnings(caplog, warning) == 1
    # Serving the read must not report a read of the storage it is served from
    assert _count_warnings(caplog, "reads the deprecated") == 1

    other = entity_class()
    other.hass = hass

    assert read(entity) == native_value
    assert read(other) == native_value

    assert _count_warnings(caplog, "reads the deprecated") == 1

    # Another call site is reported again
    assert getattr(entity, f"{prefix}{member}") == native_value

    assert _count_warnings(caplog, "reads the deprecated") == 2


@pytest.mark.parametrize(("member", "native_value"), DEPRECATED_MEMBER_VALUES)
async def test_deprecated_temperature_member_write_not_reported_as_read(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    member: str,
    native_value: Any,
) -> None:
    """Test writing a deprecated temperature member does not report a read of it."""
    entity = type(
        "WriteOnlyClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__},
    )()
    entity.hass = hass

    setattr(entity, f"_attr_{member}", native_value)

    assert getattr(entity, f"native_{member}") == native_value
    assert entity.state_attributes

    assert (
        _count_warnings(
            caplog,
            _warning(
                USED_WARNING, "WriteOnlyClimateEntity", f"_attr_{member}", "writes"
            ),
        )
        == 1
    )
    assert _count_warnings(caplog, "reads the deprecated") == 0


@pytest.mark.parametrize(("member", "native_value"), DEPRECATED_MEMBER_VALUES)
@pytest.mark.parametrize(
    ("entity_factory", "name_template"),
    [
        pytest.param(_legacy_property, "{member}", id="property"),
        pytest.param(_legacy_class_attribute, "_attr_{member}", id="class-attribute"),
    ],
)
async def test_deprecated_temperature_member_declaration_not_reported_as_read(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    entity_factory: Callable[[str, Any], type[MockShimClimateEntity]],
    name_template: str,
    member: str,
    native_value: Any,
) -> None:
    """Test serving a declared deprecated member does not report a read of it.

    The fallback reaching back into the declaration is the shim's own read; the class
    was already reported when it was created.
    """
    entity = entity_factory(member, native_value)()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == native_value
    assert entity.state_attributes

    assert (
        _count_warnings(
            caplog,
            _warning(
                DECLARED_WARNING,
                type(entity).__name__,
                name_template.format(member=member),
            ),
        )
        == 1
    )
    assert _count_warnings(caplog, "reads the deprecated") == 0


def _migrated_entity(class_name: str) -> MockShimClimateEntity:
    """Return an entity which has migrated to the native members."""
    return type(
        class_name,
        (MockShimClimateEntity,),
        {"__module__": __name__, "_attr_native_current_temperature": 21.4},
    )()


@pytest.mark.parametrize("integration_frame_path", ["custom_components/my_integration"])
@pytest.mark.usefixtures("mock_integration_frame")
async def test_deprecated_temperature_member_read_reports_the_reader(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a read is reported once per call site, against the code reading."""
    first = _migrated_entity("MigratedClimateEntity")
    second = _migrated_entity("OtherMigratedClimateEntity")
    first.hass = second.hass = hass

    assert first.current_temperature == 21.4
    assert second.current_temperature == 21.4

    assert (
        "Detected that custom integration 'my_integration' reads the deprecated "
        "MigratedClimateEntity.current_temperature, use native_current_temperature "
        "instead at custom_components/my_integration/light.py, line 23"
    ) in caplog.text
    # The call site was already reported, whichever entity it reads
    assert _count_warnings(caplog, "reads the deprecated") == 1
    assert f"{__name__}::MigratedClimateEntity" not in caplog.text


@pytest.mark.parametrize(("member", "native_value"), DEPRECATED_MEMBER_VALUES)
@pytest.mark.parametrize("prefix", ["", "_attr_"], ids=["property", "attribute"])
async def test_deprecated_temperature_member_core_declaration_raises(
    prefix: str, member: str, native_value: Any
) -> None:
    """Test a core integration still declaring a deprecated member raises."""
    with pytest.raises(
        RuntimeError,
        match=(
            "homeassistant.components.test.climate::CoreClimateEntity provides the "
            f"deprecated {prefix}{member},"
        ),
    ):
        type(
            "CoreClimateEntity",
            (MockShimClimateEntity,),
            {
                "__module__": "homeassistant.components.test.climate",
                f"{prefix}{member}": native_value,
            },
        )


@pytest.mark.parametrize("integration_frame_path", ["homeassistant/components/hue"])
@pytest.mark.usefixtures("mock_integration_frame")
async def test_deprecated_temperature_member_core_read_raises(
    hass: HomeAssistant,
) -> None:
    """Test a core integration reading a deprecated member raises."""
    entity = _migrated_entity("MigratedClimateEntity")
    entity.hass = hass

    with pytest.raises(
        RuntimeError,
        match=(
            "Detected that integration 'hue' reads the deprecated "
            "MigratedClimateEntity.current_temperature"
        ),
    ):
        _ = entity.current_temperature


@pytest.mark.parametrize(
    "integration_frame_path",
    [
        pytest.param("custom_components/my_integration", id="custom-integration"),
        pytest.param("some_library", id="no-integration"),
    ],
)
@pytest.mark.usefixtures("mock_integration_frame")
async def test_deprecated_temperature_member_read_without_frame_helper(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a read before the frame helper is set up is reported once per call site."""
    entity = _migrated_entity("EarlyReadClimateEntity")

    for _ in range(2):
        assert entity.current_temperature == 21.4

    assert (
        _warning(USED_WARNING, "EarlyReadClimateEntity", "current_temperature", "reads")
        in caplog.text
    )
    assert _count_warnings(caplog, "reads the deprecated") == 1


@pytest.mark.parametrize(
    ("member", "first_value", "second_value"), DEPRECATED_MEMBER_WRITES
)
async def test_deprecated_temperature_member_does_not_win_over_native(
    hass: HomeAssistant, member: str, first_value: Any, second_value: Any
) -> None:
    """Test a subclass providing both members keeps the native one."""
    entity = type(
        "BothMembersClimateEntity",
        (MockShimClimateEntity,),
        {
            "__module__": __name__,
            f"_attr_native_{member}": first_value,
            f"_attr_{member}": second_value,
        },
    )()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == first_value


@pytest.mark.parametrize(
    ("member", "native_value", "state_attribute", "expected_state_value"),
    DEPRECATED_MEMBERS,
)
async def test_deprecated_temperature_member_reads_native_override(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    member: str,
    native_value: Any,
    state_attribute: str,
    expected_state_value: Any,
) -> None:
    """Test the deprecated member serves an entity migrated to a native property.

    A migrated entity may compute native_<member> without ever assigning
    _attr_native_<member>, so a read of the deprecated member must dispatch to the
    override instead of returning the untouched storage.
    """
    entity = type(
        "NativeOverrideClimateEntity",
        (MockShimClimateEntity,),
        {
            "__module__": __name__,
            f"native_{member}": property(lambda self: native_value),
        },
    )()
    entity.hass = hass

    assert getattr(entity, member) == native_value
    assert entity.state_attributes[state_attribute] == expected_state_value
    # The read is reported, the class serving it from a native member is not
    assert (
        _count_warnings(
            caplog,
            _warning(USED_WARNING, "NativeOverrideClimateEntity", member, "reads"),
        )
        == 1
    )
    assert _count_warnings(caplog, "deprecated") == 1


async def test_deprecated_temperature_member_not_reported(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test no deprecation is reported for an entity using the native members."""

    class NativeClimateEntity(MockShimClimateEntity):
        """Climate entity using the native members only."""

        _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
        _attr_native_current_temperature = 68.0

    entity = NativeClimateEntity()
    entity.hass = hass
    entity._attr_native_target_temperature = 70.0

    assert entity.native_temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert entity.native_current_temperature == 68.0
    assert entity.native_target_temperature == 70.0
    assert entity._attr_native_current_temperature == 68.0
    assert (
        entity.state_attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 20.0
    )
    assert entity.capability_attributes
    assert _count_warnings(caplog, "deprecated") == 0


@pytest.mark.parametrize(
    ("member", "native_value", "state_attribute", "expected_state_value"),
    DEPRECATED_MEMBERS,
)
async def test_deprecated_temperature_member_on_mixin(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    member: str,
    native_value: Any,
    state_attribute: str,
    expected_state_value: Any,
) -> None:
    """Test a deprecated member declared by a mixin outside the entity ancestry.

    The entity class inheriting the mixin is reported, it is the one served from it.
    """
    mixin = type(
        "NotAnEntityMixin",
        (),
        {"__module__": __name__, member: property(lambda self: native_value)},
    )
    entity = type(
        "MixinClimateEntity",
        (mixin, MockShimClimateEntity),
        {"__module__": __name__},
    )()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == native_value
    assert entity.state_attributes[state_attribute] == expected_state_value
    assert _warning(DECLARED_WARNING, "MixinClimateEntity", member) in caplog.text


@pytest.mark.parametrize(
    ("member", "native_value", "state_attribute", "expected_state_value"),
    DEPRECATED_MEMBERS,
)
@pytest.mark.parametrize(
    "parent_member_template",
    ["{member}", "native_{member}"],
    ids=["deprecated-parent", "migrated-parent"],
)
async def test_deprecated_temperature_member_super_delegation(
    hass: HomeAssistant,
    parent_member_template: str,
    member: str,
    native_value: Any,
    state_attribute: str,
    expected_state_value: Any,
) -> None:
    """Test a subclass delegating the deprecated member to its parent."""
    parent = type(
        "ParentClimateEntity",
        (MockShimClimateEntity,),
        {
            "__module__": __name__,
            parent_member_template.format(member=member): property(
                lambda self: native_value
            ),
        },
    )
    child: type[MockShimClimateEntity] = type(
        "DelegatingClimateEntity",
        (parent,),
        {
            "__module__": __name__,
            member: property(lambda self: getattr(super(child, self), member)),
        },
    )
    entity = child()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == native_value
    assert entity.state_attributes[state_attribute] == expected_state_value


MIGRATED_PARENT_VALUES = {
    "current_temperature": 12.3,
    "target_temperature": 12.3,
    "target_temperature_high": 12.3,
    "target_temperature_low": 12.3,
    "temperature_unit": UnitOfTemperature.KELVIN,
}


def _custom_replaces(parent: type, member: str, value: Any, parent_value: Any) -> type:
    """Return a third party subclass replacing the deprecated member."""
    return type(
        "CustomReplacesClimateEntity",
        (parent,),
        {"__module__": __name__, member: property(lambda self: value)},
    )


def _custom_delegates(parent: type, member: str, value: Any, parent_value: Any) -> type:
    """Return a third party subclass transforming what its parent reports."""
    child: type = type(
        "CustomDelegatesClimateEntity",
        (parent,),
        {
            "__module__": __name__,
            member: property(
                lambda self: (
                    value
                    if getattr(super(child, self), member) == parent_value
                    else "did not delegate"
                )
            ),
        },
    )
    return child


CUSTOM_OVER_MIGRATED_SHAPES = [
    pytest.param(_custom_replaces, id="replaces"),
    pytest.param(_custom_delegates, id="delegates"),
]


@pytest.mark.parametrize(
    ("member", "native_value", "state_attribute", "expected_state_value"),
    DEPRECATED_MEMBERS,
)
@pytest.mark.parametrize("entity_factory", CUSTOM_OVER_MIGRATED_SHAPES)
async def test_deprecated_temperature_member_wins_over_migrated_parent(
    hass: HomeAssistant,
    entity_factory: Callable[[type, str, Any, Any], type[MockShimClimateEntity]],
    member: str,
    native_value: Any,
    state_attribute: str,
    expected_state_value: Any,
) -> None:
    """Test a subclass of a migrated class keeps serving its deprecated member.

    A third party integration may subclass a class which has migrated. Its deprecated
    member is more derived than the native member of the parent, so it must win,
    whether it replaces the value or transforms what the parent reports.
    """
    parent_value = MIGRATED_PARENT_VALUES[member]
    parent = type(
        "MigratedParentClimateEntity",
        (MockShimClimateEntity,),
        {
            "__module__": __name__,
            f"native_{member}": property(lambda self: parent_value),
        },
    )
    entity = entity_factory(parent, member, native_value, parent_value)()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == native_value
    assert getattr(entity, member) == native_value
    assert entity.state_attributes[state_attribute] == expected_state_value


@pytest.mark.parametrize(
    "member",
    [
        "current_temperature",
        "target_temperature",
        "target_temperature_high",
        "target_temperature_low",
    ],
)
async def test_deprecated_temperature_member_override_not_cached(
    hass: HomeAssistant, member: str
) -> None:
    """Test a deprecated override is read again on every native property read."""

    def _read(self: MockShimClimateEntity) -> float:
        self.reads += 1
        return float(self.reads)

    entity = type(
        "DynamicClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, member: property(_read)},
    )()
    entity.hass = hass
    entity.reads = 0

    assert [getattr(entity, f"native_{member}") for _ in range(3)] == [1.0, 2.0, 3.0]


@pytest.mark.parametrize(
    ("member", "native_value", "state_attribute", "expected_state_value"),
    DEPRECATED_MEMBERS,
)
@pytest.mark.parametrize("depth", [1, 2], ids=["child", "grandchild"])
async def test_migrated_child_wins_over_deprecated_parent_attribute(
    hass: HomeAssistant,
    depth: int,
    member: str,
    native_value: Any,
    state_attribute: str,
    expected_state_value: Any,
) -> None:
    """Test a class setting _attr_native_ wins over a parent's deprecated _attr_.

    The parent's deprecated storage gets a fallback installed, which the migrated
    class, and anything inheriting from it, must not keep serving.
    """
    entity_class = type(
        "LegacyParentClimateEntity",
        (MockShimClimateEntity,),
        {"__module__": __name__, f"_attr_{member}": MIGRATED_PARENT_VALUES[member]},
    )
    entity_class = type(
        "MigratedChildClimateEntity",
        (entity_class,),
        {"__module__": __name__, f"_attr_native_{member}": native_value},
    )
    for _ in range(depth - 1):
        entity_class = type(
            "GrandchildClimateEntity", (entity_class,), {"__module__": __name__}
        )
    entity = entity_class()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") == native_value
    assert getattr(entity, member) == native_value
    assert entity.state_attributes[state_attribute] == expected_state_value


@pytest.mark.parametrize("member", [p.values[0] for p in DEPRECATED_MEMBER_VALUES])
@pytest.mark.parametrize("depth", [1, 2], ids=["child", "grandchild"])
async def test_migrated_grandparent_property_wins_over_descendant_attributes(
    hass: HomeAssistant, depth: int, member: str
) -> None:
    """Test a native property authored above deprecated and native _attr_ wins.

    A property beats an _attr_ set further down, as it did for the deprecated names
    and as it does once every class has migrated.
    """
    grandparent_value = object()
    entity_class = type(
        "MigratedGrandparentClimateEntity",
        (MockShimClimateEntity,),
        {
            "__module__": __name__,
            f"native_{member}": property(lambda self: grandparent_value),
        },
    )
    entity_class = type(
        "LegacyParentClimateEntity",
        (entity_class,),
        {"__module__": __name__, f"_attr_{member}": MIGRATED_PARENT_VALUES[member]},
    )
    for _ in range(depth):
        entity_class = type(
            "MigratedChildClimateEntity",
            (entity_class,),
            {"__module__": __name__, f"_attr_native_{member}": 21.4},
        )
    entity = entity_class()
    entity.hass = hass

    assert getattr(entity, f"native_{member}") is grandparent_value
    assert getattr(entity, member) is grandparent_value


class MockRestoreClimate(MockClimateEntity, RestoreClimate):
    """Mock climate entity restoring its temperatures when added."""

    _attr_min_temp = 4
    _attr_max_temp = 30
    restored: ClimateExtraStoredData | None

    def __init__(self, validate_range: bool = False, **values: Any) -> None:
        """Initialize the entity."""
        super().__init__(**values)
        self._validate_range = validate_range

    async def async_added_to_hass(self) -> None:
        """Restore the temperatures."""
        await super().async_added_to_hass()
        self.restored = await self.async_get_last_climate_data(
            validate_range=self._validate_range
        )


@pytest.mark.parametrize(
    ("supported_features", "expected"),
    [
        pytest.param(
            ClimateEntityFeature.TARGET_TEMPERATURE,
            {
                "native_current_temperature": 21.5,
                "native_target_temperature": 20,
                "native_target_temperature_high": None,
                "native_target_temperature_low": None,
                "native_temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            id="target",
        ),
        pytest.param(
            ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
            {
                "native_current_temperature": 21.5,
                "native_target_temperature": 20,
                "native_target_temperature_high": 25,
                "native_target_temperature_low": 15,
                "native_temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            id="range",
        ),
    ],
)
async def test_restore_climate_save_state(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    register_test_integration: MockConfigEntry,
    supported_features: ClimateEntityFeature,
    expected: dict[str, Any],
) -> None:
    """Test RestoreClimate stores its temperatures in the native unit."""
    entity = MockRestoreClimate(name="test", entity_id="climate.test")
    entity._attr_supported_features = supported_features
    entity._attr_native_current_temperature = 21.5
    entity._attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    await async_mock_restore_state_shutdown_restart(hass)

    assert len(hass_storage[RESTORE_STATE_KEY]["data"]) == 1
    assert hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"] == expected


STORED_CELSIUS = {
    "native_current_temperature": 21.5,
    "native_target_temperature": 20,
    "native_target_temperature_high": 25,
    "native_target_temperature_low": 15,
    "native_temperature_unit": UnitOfTemperature.CELSIUS,
}
STORED_FAHRENHEIT = {
    "native_current_temperature": 50,
    "native_target_temperature": 68,
    "native_target_temperature_high": 77,
    "native_target_temperature_low": 59,
    "native_temperature_unit": UnitOfTemperature.FAHRENHEIT,
}
ATTRIBUTES_FAHRENHEIT = {
    ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 50,
    ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68,
    ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 77,
    ClimateEntityStateAttribute.TARGET_TEMP_LOW: 59,
}


def _restored(
    current: float | None, target: float | None, high: float | None, low: float | None
) -> ClimateExtraStoredData:
    """Return restored climate data in Celsius."""
    return ClimateExtraStoredData(
        native_current_temperature=current,
        native_target_temperature=target,
        native_target_temperature_high=high,
        native_target_temperature_low=low,
        native_temperature_unit=UnitOfTemperature.CELSIUS,
    )


@pytest.mark.parametrize(
    ("unit_system", "attributes", "extra_data", "validate_range", "expected"),
    [
        pytest.param(
            METRIC_SYSTEM,
            {},
            STORED_CELSIUS,
            False,
            _restored(21.5, 20, 25, 15),
            id="extra_data",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {**STORED_CELSIUS, "last_active_hvac_mode": HVACMode.COOL},
            False,
            _restored(21.5, 20, 25, 15),
            id="extra_data_with_subclass_fields",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            STORED_FAHRENHEIT,
            False,
            _restored(10, 20, 25, 15),
            id="extra_data_other_native_unit",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {
                **ATTRIBUTES_FAHRENHEIT,
                ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: (
                    UnitOfTemperature.FAHRENHEIT
                ),
            },
            STORED_CELSIUS,
            False,
            _restored(21.5, 20, 25, 15),
            id="extra_data_preferred_over_attributes",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {
                **ATTRIBUTES_FAHRENHEIT,
                ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: (
                    UnitOfTemperature.FAHRENHEIT
                ),
            },
            None,
            False,
            _restored(10, 20, 25, 15),
            id="attributes_with_unit",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {
                **ATTRIBUTES_FAHRENHEIT,
                ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: (
                    UnitOfTemperature.FAHRENHEIT
                ),
            },
            {"native_target_temperature": 21},
            False,
            _restored(10, 20, 25, 15),
            id="attributes_with_incomplete_extra_data",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            ATTRIBUTES_FAHRENHEIT,
            None,
            False,
            _restored(10, 20, 25, 15),
            id="attributes_without_unit_in_system_unit",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20},
            None,
            False,
            _restored(None, 20, None, None),
            id="attributes_without_unit_metric",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {**STORED_CELSIUS, "native_temperature_unit": "invalid"},
            False,
            None,
            id="invalid_unit_extra_data",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20,
                ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: "invalid",
            },
            None,
            False,
            None,
            id="invalid_unit_attributes",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {
                **STORED_CELSIUS,
                "native_current_temperature": 0,
                "native_target_temperature": "abc",
                "native_target_temperature_high": [],
                "native_target_temperature_low": "nan",
            },
            False,
            _restored(0, None, None, None),
            id="invalid_values",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {
                **STORED_CELSIUS,
                "native_current_temperature": "inf",
                "native_target_temperature": "21.5",
            },
            False,
            _restored(None, 21.5, 25, 15),
            id="numeric_strings",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {
                **STORED_CELSIUS,
                "native_current_temperature": 40,
                "native_target_temperature": 31,
                "native_target_temperature_high": 30,
                "native_target_temperature_low": 3,
            },
            False,
            _restored(40, 31, 30, 3),
            id="out_of_range_kept",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {
                **STORED_CELSIUS,
                "native_current_temperature": 40,
                "native_target_temperature": 31,
                "native_target_temperature_high": 30,
                "native_target_temperature_low": 3,
            },
            True,
            _restored(40, None, 30, None),
            id="out_of_range_validated",
        ),
        pytest.param(
            METRIC_SYSTEM,
            {},
            {
                **STORED_CELSIUS,
                "native_target_temperature": 30.4,
                "native_target_temperature_high": 30.5,
                "native_target_temperature_low": 3.4,
            },
            True,
            _restored(21.5, 30, 30, None),
            id="slightly_out_of_range_clamped",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 39},
            None,
            False,
            _restored(
                None,
                TemperatureConverter.convert(
                    39, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS
                ),
                None,
                None,
            ),
            id="rounded_attribute",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 39},
            None,
            True,
            _restored(None, 4, None, None),
            id="rounded_attribute_clamped",
        ),
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 38},
            None,
            True,
            _restored(None, None, None, None),
            id="attribute_out_of_range_validated",
        ),
    ],
)
async def test_restore_climate_restore_state(
    hass: HomeAssistant,
    register_test_integration: MockConfigEntry,
    unit_system: UnitSystem,
    attributes: dict[str, Any],
    extra_data: dict[str, Any] | None,
    validate_range: bool,
    expected: ClimateExtraStoredData | None,
) -> None:
    """Test RestoreClimate restores its temperatures in the native unit."""
    hass.config.units = unit_system
    mock_restore_cache_with_extra_data(
        hass, ((State("climate.test", HVACMode.HEAT, attributes), extra_data),)
    )
    entity = MockRestoreClimate(
        validate_range=validate_range, name="test", entity_id="climate.test"
    )
    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    assert entity.restored == expected


async def test_restore_climate_overflow(
    hass: HomeAssistant, register_test_integration: MockConfigEntry
) -> None:
    """Test RestoreClimate drops temperatures which overflow a float."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("climate.test", HVACMode.HEAT),
                {
                    **STORED_CELSIUS,
                    # Finite in Celsius, but infinite once converted to Fahrenheit
                    "native_current_temperature": 1e308,
                    "native_target_temperature": 10**400,
                },
            ),
        ),
    )
    entity = MockRestoreClimate(name="test", entity_id="climate.test")
    entity._attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    assert entity.restored is not None
    assert entity.restored.native_current_temperature is None
    assert entity.restored.native_target_temperature is None


async def test_restore_climate_round_trip(
    hass: HomeAssistant, register_test_integration: MockConfigEntry
) -> None:
    """Test saved temperatures are restored unchanged on a Fahrenheit system.

    The state attributes are rounded Fahrenheit values, restoring from them
    would drift the Celsius temperatures across restarts.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    entity = MockRestoreClimate(name="test", entity_id="climate.test")
    entity._attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    entity._attr_native_current_temperature = 21.4
    entity._attr_native_target_temperature = 20.3
    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(register_test_integration.entry_id)
    await async_mock_restore_state_shutdown_restart(hass)

    restored_entity = MockRestoreClimate(name="test", entity_id="climate.test")
    setup_test_component_platform(
        hass, DOMAIN, entities=[restored_entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    assert restored_entity.restored == _restored(21.4, 20.3, 25, 15)


async def test_restore_climate_no_last_state(
    hass: HomeAssistant, register_test_integration: MockConfigEntry
) -> None:
    """Test RestoreClimate restores nothing without a last state."""
    entity = MockRestoreClimate(name="test", entity_id="climate.test")
    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    assert entity.restored is None


async def test_temperature_unit_when_unavailable(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    register_test_integration: MockConfigEntry,
) -> None:
    """Test the temperature unit is kept when the entity is unavailable."""
    entity = MockClimateEntity(name="Test", unique_id="unique_climate_test")
    entity._attr_available = False

    setup_test_component_platform(
        hass, DOMAIN, entities=[entity], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.test")
    assert state.state == STATE_UNAVAILABLE
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT]
        == UnitOfTemperature.CELSIUS
    )
    # The entity registry restores the capabilities before the entity is added
    entry = entity_registry.async_get("climate.test")
    assert (
        entry.capabilities[ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT]
        == UnitOfTemperature.CELSIUS
    )


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(
            ClimateEntityStateAttribute.CURRENT_HUMIDITY,
            "ATTR_",
            id="ATTR_CURRENT_HUMIDITY",
        ),
        pytest.param(
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE,
            "ATTR_",
            id="ATTR_CURRENT_TEMPERATURE",
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.FAN_MODES, "ATTR_", id="ATTR_FAN_MODES"
        ),
        pytest.param(
            ClimateEntityStateAttribute.HVAC_ACTION, "ATTR_", id="ATTR_HVAC_ACTION"
        ),
        pytest.param(ClimateServiceArgument.HVAC_MODE, "ATTR_", id="ATTR_HVAC_MODE"),
        pytest.param(
            ClimateEntityCapabilityAttribute.HVAC_MODES, "ATTR_", id="ATTR_HVAC_MODES"
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.MAX_HUMIDITY,
            "ATTR_",
            id="ATTR_MAX_HUMIDITY",
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.MAX_TEMP, "ATTR_", id="ATTR_MAX_TEMP"
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.MIN_HUMIDITY,
            "ATTR_",
            id="ATTR_MIN_HUMIDITY",
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.MIN_TEMP, "ATTR_", id="ATTR_MIN_TEMP"
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.PRESET_MODES,
            "ATTR_",
            id="ATTR_PRESET_MODES",
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.SWING_HORIZONTAL_MODES,
            "ATTR_",
            id="ATTR_SWING_HORIZONTAL_MODES",
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.SWING_MODES, "ATTR_", id="ATTR_SWING_MODES"
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.TARGET_HUMIDITY_STEP,
            "ATTR_",
            id="ATTR_TARGET_HUMIDITY_STEP",
        ),
        pytest.param(
            ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP,
            "ATTR_",
            id="ATTR_TARGET_TEMP_STEP",
        ),
        pytest.param(
            ClimateService.SET_FAN_MODE, "SERVICE_", id="SERVICE_SET_FAN_MODE"
        ),
        pytest.param(
            ClimateService.SET_HUMIDITY, "SERVICE_", id="SERVICE_SET_HUMIDITY"
        ),
        pytest.param(
            ClimateService.SET_HVAC_MODE, "SERVICE_", id="SERVICE_SET_HVAC_MODE"
        ),
        pytest.param(
            ClimateService.SET_PRESET_MODE, "SERVICE_", id="SERVICE_SET_PRESET_MODE"
        ),
        pytest.param(
            ClimateService.SET_SWING_HORIZONTAL_MODE,
            "SERVICE_",
            id="SERVICE_SET_SWING_HORIZONTAL_MODE",
        ),
        pytest.param(
            ClimateService.SET_SWING_MODE, "SERVICE_", id="SERVICE_SET_SWING_MODE"
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE, "SERVICE_", id="SERVICE_SET_TEMPERATURE"
        ),
    ],
)
@pytest.mark.parametrize("module", [climate, climate.const])
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: Enum,
    constant_prefix: str,
    module: ModuleType,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(ClimateService.TOGGLE, "SERVICE_", id="SERVICE_TOGGLE"),
        pytest.param(ClimateService.TURN_OFF, "SERVICE_", id="SERVICE_TURN_OFF"),
        pytest.param(ClimateService.TURN_ON, "SERVICE_", id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture, replacement: Enum, constant_prefix: str
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, climate, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("module", "constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            climate,
            "ATTR_FAN_MODE",
            "ClimateEntityStateAttribute.FAN_MODE or ClimateServiceArgument.FAN_MODE",
            ClimateEntityStateAttribute.FAN_MODE,
            id="climate-ATTR_FAN_MODE",
        ),
        pytest.param(
            climate.const,
            "ATTR_FAN_MODE",
            "ClimateEntityStateAttribute.FAN_MODE or ClimateServiceArgument.FAN_MODE",
            ClimateEntityStateAttribute.FAN_MODE,
            id="climate.const-ATTR_FAN_MODE",
        ),
        pytest.param(
            climate,
            "ATTR_HUMIDITY",
            "ClimateEntityStateAttribute.TARGET_HUMIDITY or ClimateServiceArgument.HUMIDITY",
            ClimateEntityStateAttribute.TARGET_HUMIDITY,
            id="climate-ATTR_HUMIDITY",
        ),
        pytest.param(
            climate.const,
            "ATTR_HUMIDITY",
            "ClimateEntityStateAttribute.TARGET_HUMIDITY or ClimateServiceArgument.HUMIDITY",
            ClimateEntityStateAttribute.TARGET_HUMIDITY,
            id="climate.const-ATTR_HUMIDITY",
        ),
        pytest.param(
            climate,
            "ATTR_PRESET_MODE",
            "ClimateServiceArgument.PRESET_MODE or ClimateEntityStateAttribute.PRESET_MODE",
            ClimateServiceArgument.PRESET_MODE,
            id="climate-ATTR_PRESET_MODE",
        ),
        pytest.param(
            climate.const,
            "ATTR_PRESET_MODE",
            "ClimateServiceArgument.PRESET_MODE or ClimateEntityStateAttribute.PRESET_MODE",
            ClimateServiceArgument.PRESET_MODE,
            id="climate.const-ATTR_PRESET_MODE",
        ),
        pytest.param(
            climate,
            "ATTR_SWING_HORIZONTAL_MODE",
            "ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE or ClimateServiceArgument.SWING_HORIZONTAL_MODE",
            ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE,
            id="climate-ATTR_SWING_HORIZONTAL_MODE",
        ),
        pytest.param(
            climate.const,
            "ATTR_SWING_HORIZONTAL_MODE",
            "ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE or ClimateServiceArgument.SWING_HORIZONTAL_MODE",
            ClimateEntityStateAttribute.SWING_HORIZONTAL_MODE,
            id="climate.const-ATTR_SWING_HORIZONTAL_MODE",
        ),
        pytest.param(
            climate,
            "ATTR_SWING_MODE",
            "ClimateEntityStateAttribute.SWING_MODE or ClimateServiceArgument.SWING_MODE",
            ClimateEntityStateAttribute.SWING_MODE,
            id="climate-ATTR_SWING_MODE",
        ),
        pytest.param(
            climate.const,
            "ATTR_SWING_MODE",
            "ClimateEntityStateAttribute.SWING_MODE or ClimateServiceArgument.SWING_MODE",
            ClimateEntityStateAttribute.SWING_MODE,
            id="climate.const-ATTR_SWING_MODE",
        ),
        pytest.param(
            climate,
            "ATTR_TARGET_TEMP_HIGH",
            "ClimateServiceArgument.TARGET_TEMP_HIGH or ClimateEntityStateAttribute.TARGET_TEMP_HIGH",
            ClimateServiceArgument.TARGET_TEMP_HIGH,
            id="climate-ATTR_TARGET_TEMP_HIGH",
        ),
        pytest.param(
            climate.const,
            "ATTR_TARGET_TEMP_HIGH",
            "ClimateServiceArgument.TARGET_TEMP_HIGH or ClimateEntityStateAttribute.TARGET_TEMP_HIGH",
            ClimateServiceArgument.TARGET_TEMP_HIGH,
            id="climate.const-ATTR_TARGET_TEMP_HIGH",
        ),
        pytest.param(
            climate,
            "ATTR_TARGET_TEMP_LOW",
            "ClimateServiceArgument.TARGET_TEMP_LOW or ClimateEntityStateAttribute.TARGET_TEMP_LOW",
            ClimateServiceArgument.TARGET_TEMP_LOW,
            id="climate-ATTR_TARGET_TEMP_LOW",
        ),
        pytest.param(
            climate.const,
            "ATTR_TARGET_TEMP_LOW",
            "ClimateServiceArgument.TARGET_TEMP_LOW or ClimateEntityStateAttribute.TARGET_TEMP_LOW",
            ClimateServiceArgument.TARGET_TEMP_LOW,
            id="climate.const-ATTR_TARGET_TEMP_LOW",
        ),
        pytest.param(
            climate,
            "ATTR_TEMPERATURE",
            "ClimateServiceArgument.TEMPERATURE or ClimateEntityStateAttribute.TARGET_TEMPERATURE",
            ClimateServiceArgument.TEMPERATURE,
            id="climate-ATTR_TEMPERATURE",
        ),
    ],
)
def test_deprecated_constants_with_several_replacements(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    constant_name: str,
    replacement_name: str,
    replacement: StrEnum,
) -> None:
    """Test deprecated constants with several replacements."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )
