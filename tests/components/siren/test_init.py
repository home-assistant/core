"""The tests for the siren component."""

from enum import StrEnum
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import import_and_test_deprecated_constant_enum

from homeassistant.components import siren
from homeassistant.components.siren import (
    SirenEntity,
    SirenEntityCapabilityAttribute,
    SirenEntityDescription,
    SirenService,
    SirenServiceArgument,
    process_turn_on_params,
)
from homeassistant.components.siren.const import SirenEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError


class MockSirenEntity(SirenEntity):
    """Mock siren device to use in tests."""

    _attr_is_on = True

    def __init__(
        self,
        supported_features=0,
        available_tones_as_attr=None,
        available_tones_in_desc=None,
    ) -> None:
        """Initialize mock siren entity."""
        self._attr_supported_features = supported_features
        if available_tones_as_attr is not None:
            self._attr_available_tones = available_tones_as_attr
        elif available_tones_in_desc is not None:
            self.entity_description = SirenEntityDescription(
                "mock", available_tones=available_tones_in_desc
            )


async def test_sync_turn_on(hass: HomeAssistant) -> None:
    """Test if async turn_on calls sync turn_on."""
    siren = MockSirenEntity()
    siren.hass = hass

    siren.turn_on = MagicMock()
    await siren.async_turn_on()

    assert siren.turn_on.called


async def test_sync_turn_off(hass: HomeAssistant) -> None:
    """Test if async turn_off calls sync turn_off."""
    siren = MockSirenEntity()
    siren.hass = hass

    siren.turn_off = MagicMock()
    await siren.async_turn_off()

    assert siren.turn_off.called


async def test_no_available_tones(hass: HomeAssistant) -> None:
    """Test ServiceValidationError when siren advertises tones but has no available_tones."""
    siren = MockSirenEntity(SirenEntityFeature.TONES)
    siren.hass = hass
    with pytest.raises(ServiceValidationError):
        process_turn_on_params(siren, {"tone": "test"})


async def test_available_tones_list(hass: HomeAssistant) -> None:
    """Test that valid tones from tone list will get passed in."""
    siren = MockSirenEntity(
        SirenEntityFeature.TONES, available_tones_as_attr=["a", "b"]
    )
    siren.hass = hass
    assert process_turn_on_params(siren, {"tone": "a"}) == {"tone": "a"}


async def test_available_tones(hass: HomeAssistant) -> None:
    """Test different available tones scenarios."""
    siren = MockSirenEntity(
        SirenEntityFeature.TONES, available_tones_in_desc=["a", "b"]
    )
    assert siren.available_tones == ["a", "b"]
    siren = MockSirenEntity(SirenEntityFeature.TONES)
    assert siren.available_tones is None


async def test_available_tones_dict(hass: HomeAssistant) -> None:
    """Test that valid tones from available_tones dict will get passed in."""
    siren = MockSirenEntity(SirenEntityFeature.TONES, {1: "a", 2: "b"})
    siren.hass = hass
    assert process_turn_on_params(siren, {"tone": "a"}) == {"tone": 1}
    assert process_turn_on_params(siren, {"tone": 1}) == {"tone": 1}


async def test_missing_tones_list(hass: HomeAssistant) -> None:
    """Test ServiceValidationError when setting a tone that is missing from available_tones list."""
    siren = MockSirenEntity(SirenEntityFeature.TONES, ["a", "b"])
    siren.hass = hass
    with pytest.raises(ServiceValidationError):
        process_turn_on_params(siren, {"tone": "test"})


async def test_missing_tones_dict(hass: HomeAssistant) -> None:
    """Test ServiceValidationError when setting a tone that is missing from available_tones dict."""
    siren = MockSirenEntity(SirenEntityFeature.TONES, {1: "a", 2: "b"})
    siren.hass = hass
    with pytest.raises(ServiceValidationError):
        process_turn_on_params(siren, {"tone": 3})


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(siren, id="siren"),
        pytest.param(siren.const, id="siren.const"),
    ],
)
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(
            SirenEntityCapabilityAttribute.AVAILABLE_TONES, id="ATTR_AVAILABLE_TONES"
        ),
        pytest.param(SirenServiceArgument.DURATION, id="ATTR_DURATION"),
        pytest.param(SirenServiceArgument.TONE, id="ATTR_TONE"),
        pytest.param(SirenServiceArgument.VOLUME_LEVEL, id="ATTR_VOLUME_LEVEL"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, "ATTR_", "2028.2.0"
    )


@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(SirenService.TOGGLE, id="SERVICE_TOGGLE"),
        pytest.param(SirenService.TURN_OFF, id="SERVICE_TURN_OFF"),
        pytest.param(SirenService.TURN_ON, id="SERVICE_TURN_ON"),
    ],
)
def test_deprecated_core_constant_reexports(
    caplog: pytest.LogCaptureFixture,
    replacement: StrEnum,
) -> None:
    """Test the deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, siren, replacement, "SERVICE_", "2028.2.0"
    )
