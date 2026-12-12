"""Tests for the AirTouch 5 climate platform."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.airtouch5.const import DOMAIN
from homeassistant.components.climate import ClimateEntityCapabilityAttribute
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("mock_airtouch5_client")
async def test_temperature_steps(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that zones expose half degrees and the AC keeps whole degrees."""
    await setup_integration(hass, mock_config_entry)

    ac_id = entity_registry.async_get_entity_id(Platform.CLIMATE, DOMAIN, "ac_1")
    zone_id = entity_registry.async_get_entity_id(Platform.CLIMATE, DOMAIN, "zone_2")
    assert ac_id is not None
    assert zone_id is not None
    ac = hass.states.get(ac_id)
    zone = hass.states.get(zone_id)
    assert ac is not None
    assert zone is not None
    assert ac.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 1
    assert zone.attributes[ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP] == 0.5
