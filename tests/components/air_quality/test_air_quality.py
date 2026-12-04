"""The tests for the Air Quality component."""

import pytest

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
