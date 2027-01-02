"""Test the Blink sensor platform."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.blink.const import DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

KEYS = ("temperature", "wifi_strength")


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ({}, False),
        ({"temperature_calibrated": 68.0, "wifi_strength": -60}, True),
    ],
)
@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_sensors_created_only_when_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    attributes: dict,
    expected: bool,
) -> None:
    """Test sensors are created only when the camera reports a value."""
    camera.attributes = {**camera.attributes, **attributes}
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for key in KEYS:
        entity_id = entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"12345-{key}"
        )
        assert (entity_id is not None) is expected


@pytest.mark.parametrize(("online", "removed"), [(True, True), (False, False)])
@pytest.mark.usefixtures("mock_blink_api", "mock_blink_auth_api")
async def test_unsupported_sensor_registry_cleanup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    online: bool,
    removed: bool,
) -> None:
    """Test stale entries are removed only for online cameras."""
    camera.online = online
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN, DOMAIN, "12345-wifi_strength", config_entry=mock_config_entry
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "12345-wifi_strength"
    )
    assert (entity_id is None) is removed
