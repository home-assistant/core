"""The tests for the humidifier component."""

from enum import Enum
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    import_and_test_deprecated_constant,
    import_and_test_deprecated_constant_enum,
    setup_test_component_platform,
)

from homeassistant.components import humidifier as humidifier_module
from homeassistant.components.humidifier import (
    DOMAIN,
    MODE_ECO,
    MODE_NORMAL,
    HumidifierEntity,
    HumidifierEntityCapabilityAttribute,
    HumidifierEntityFeature,
    HumidifierEntityStateAttribute,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError


class MockHumidifierEntity(MockEntity, HumidifierEntity):
    """Mock Humidifier device to use in tests."""

    @property
    def supported_features(self) -> int:
        """Return the list of supported features."""
        return 0


async def test_sync_turn_on(hass: HomeAssistant) -> None:
    """Test if async turn_on calls sync turn_on."""
    humidifier = MockHumidifierEntity()
    humidifier.hass = hass

    humidifier.turn_on = MagicMock()
    await humidifier.async_turn_on()

    assert humidifier.turn_on.called


async def test_sync_turn_off(hass: HomeAssistant) -> None:
    """Test if async turn_off calls sync turn_off."""
    humidifier = MockHumidifierEntity()
    humidifier.hass = hass

    humidifier.turn_off = MagicMock()
    await humidifier.async_turn_off()

    assert humidifier.turn_off.called


async def test_humidity_validation(
    hass: HomeAssistant,
    register_test_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test validation for humidity."""

    class MockHumidifierEntityHumidity(MockEntity, HumidifierEntity):
        """Mock climate class with mocked aux heater."""

        _attr_supported_features = HumidifierEntityFeature.MODES
        _attr_available_modes = [MODE_NORMAL, MODE_ECO]
        _attr_mode = MODE_NORMAL
        _attr_target_humidity = 50
        _attr_min_humidity = 50
        _attr_max_humidity = 60

        def set_humidity(self, humidity: int) -> None:
            """Set new target humidity."""
            self._attr_target_humidity = humidity

    test_humidifier = MockHumidifierEntityHumidity(
        name="Test",
        unique_id="unique_humidifier_test",
    )

    setup_test_component_platform(
        hass, DOMAIN, entities=[test_humidifier], from_config_entry=True
    )
    await hass.config_entries.async_setup(register_test_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test")
    assert state.attributes.get(HumidifierEntityStateAttribute.HUMIDITY) == 50

    with pytest.raises(
        ServiceValidationError,
        match="Provided humidity 1 is not valid. Accepted range is 50 to 60",
    ) as exc:
        await hass.services.async_call(
            DOMAIN,
            HumidifierService.SET_HUMIDITY,
            {
                "entity_id": "humidifier.test",
                HumidifierServiceArgument.HUMIDITY: "1",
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
            HumidifierService.SET_HUMIDITY,
            {
                "entity_id": "humidifier.test",
                HumidifierServiceArgument.HUMIDITY: "70",
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        pytest.param(HumidifierEntityStateAttribute.ACTION, "ATTR_", id="ATTR_ACTION"),
        pytest.param(
            HumidifierEntityCapabilityAttribute.AVAILABLE_MODES,
            "ATTR_",
            id="ATTR_AVAILABLE_MODES",
        ),
        pytest.param(
            HumidifierEntityStateAttribute.CURRENT_HUMIDITY,
            "ATTR_",
            id="ATTR_CURRENT_HUMIDITY",
        ),
        pytest.param(
            HumidifierEntityCapabilityAttribute.MAX_HUMIDITY,
            "ATTR_",
            id="ATTR_MAX_HUMIDITY",
        ),
        pytest.param(
            HumidifierEntityCapabilityAttribute.MIN_HUMIDITY,
            "ATTR_",
            id="ATTR_MIN_HUMIDITY",
        ),
        pytest.param(
            HumidifierEntityCapabilityAttribute.TARGET_HUMIDITY_STEP,
            "ATTR_",
            id="ATTR_TARGET_HUMIDITY_STEP",
        ),
        pytest.param(
            HumidifierService.SET_HUMIDITY, "SERVICE_", id="SERVICE_SET_HUMIDITY"
        ),
        pytest.param(HumidifierService.SET_MODE, "SERVICE_", id="SERVICE_SET_MODE"),
    ],
)
@pytest.mark.parametrize("module", [humidifier_module, humidifier_module.const])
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
        pytest.param(HumidifierService.TOGGLE, "SERVICE_", id="SERVICE_TOGGLE"),
        pytest.param(HumidifierService.TURN_OFF, "SERVICE_", id="SERVICE_TURN_OFF"),
        pytest.param(HumidifierService.TURN_ON, "SERVICE_", id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture, replacement: Enum, constant_prefix: str
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, humidifier_module, replacement, constant_prefix, "2028.2.0"
    )


@pytest.mark.parametrize(
    ("module", "constant_name", "replacement_name", "replacement"),
    [
        pytest.param(
            humidifier_module,
            "ATTR_HUMIDITY",
            "HumidifierEntityStateAttribute.HUMIDITY or HumidifierServiceArgument.HUMIDITY",
            HumidifierEntityStateAttribute.HUMIDITY,
            id="humidifier-ATTR_HUMIDITY",
        ),
        pytest.param(
            humidifier_module.const,
            "ATTR_HUMIDITY",
            "HumidifierEntityStateAttribute.HUMIDITY or HumidifierServiceArgument.HUMIDITY",
            HumidifierEntityStateAttribute.HUMIDITY,
            id="humidifier.const-ATTR_HUMIDITY",
        ),
        pytest.param(
            humidifier_module,
            "ATTR_MODE",
            "HumidifierServiceArgument.MODE or HumidifierEntityStateAttribute.MODE",
            HumidifierServiceArgument.MODE,
            id="humidifier-ATTR_MODE",
        ),
    ],
)
def test_deprecated_constants_with_several_replacements(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    constant_name: str,
    replacement_name: str,
    replacement: Enum,
) -> None:
    """Test deprecated constants with several replacements."""
    import_and_test_deprecated_constant(
        caplog, module, constant_name, replacement_name, replacement, "2028.2.0"
    )
