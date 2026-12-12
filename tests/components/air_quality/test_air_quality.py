"""The tests for the Air Quality component."""

from types import ModuleType

import pytest
from pytest_homeassistant.common import import_and_test_deprecated_constant

from homeassistant.components import air_quality
from homeassistant.components.air_quality import DOMAIN, AirQualityEntityStateAttribute
from homeassistant.const import EntityStateAttribute, UnitOfDensity
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
async def setup_homeassistant(hass: HomeAssistant):
    """Set up the homeassistant integration."""
    await async_setup_component(hass, "homeassistant", {})


async def test_state(hass: HomeAssistant) -> None:
    """Test Air Quality state."""
    config = {"air_quality": {"platform": "demo"}}

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    state = hass.states.get("air_quality.demo_air_quality_home")
    assert state is not None

    assert state.state == "14"


async def test_attributes(hass: HomeAssistant) -> None:
    """Test Air Quality attributes."""
    config = {"air_quality": {"platform": "demo"}}

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    state = hass.states.get("air_quality.demo_air_quality_office")
    assert state is not None

    data = state.attributes
    assert data.get(AirQualityEntityStateAttribute.PARTICULATE_MATTER_10) == 16
    assert data.get(AirQualityEntityStateAttribute.NITROGEN_OXIDE) is None
    assert data.get(AirQualityEntityStateAttribute.OZONE) is None
    assert data.get(EntityStateAttribute.ATTRIBUTION) == "Powered by Home Assistant"
    assert (
        data.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfDensity.MICROGRAMS_PER_CUBIC_METER
    )


@pytest.mark.parametrize(
    ("constant_name", "replacement"),
    [
        ("ATTR_AQI", AirQualityEntityStateAttribute.AIR_QUALITY_INDEX),
        ("ATTR_CO", AirQualityEntityStateAttribute.CARBON_MONOXIDE),
        ("ATTR_CO2", AirQualityEntityStateAttribute.CARBON_DIOXIDE),
        ("ATTR_N2O", AirQualityEntityStateAttribute.NITROGEN_OXIDE),
        ("ATTR_NO", AirQualityEntityStateAttribute.NITROGEN_MONOXIDE),
        ("ATTR_NO2", AirQualityEntityStateAttribute.NITROGEN_DIOXIDE),
        ("ATTR_OZONE", AirQualityEntityStateAttribute.OZONE),
        ("ATTR_PM_0_1", AirQualityEntityStateAttribute.PARTICULATE_MATTER_0_1),
        ("ATTR_PM_10", AirQualityEntityStateAttribute.PARTICULATE_MATTER_10),
        ("ATTR_PM_2_5", AirQualityEntityStateAttribute.PARTICULATE_MATTER_2_5),
        ("ATTR_SO2", AirQualityEntityStateAttribute.SULPHUR_DIOXIDE),
    ],
)
@pytest.mark.parametrize("module", [air_quality, air_quality.const])
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    constant_name: str,
    replacement: AirQualityEntityStateAttribute,
    module: ModuleType,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant(
        caplog,
        module,
        constant_name,
        f"AirQualityEntityStateAttribute.{replacement.name}",
        replacement,
        "2028.2.0",
    )
