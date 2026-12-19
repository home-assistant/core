"""Tests for LG ThinQ entity naming."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.lg_thinq.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import PlatformData

from . import setup_integration


@pytest.mark.parametrize("device_fixture", ["kimchi_refrigerator"])
async def test_localized_location_names(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Use translated location names in entities with multiple compartments."""
    with patch(
        "homeassistant.components.lg_thinq.async_get_translations",
        return_value={
            "component.lg_thinq.common.location_middle": "Central",
            "component.lg_thinq.common.location_top": "Superior",
        },
    ) as mock_translations:
        await setup_integration(hass, mock_config_entry)

    mock_translations.assert_awaited_once_with(
        hass, hass.config.language, "common", {DOMAIN}
    )

    middle = entity_registry.async_get(
        "sensor.test_kimchi_refrigerator_middle_temperature"
    )
    top = entity_registry.async_get("sensor.test_kimchi_refrigerator_top_temperature")

    assert middle is not None
    assert middle.original_name == "Central temperature"
    assert top is not None
    assert top.original_name == "Superior temperature"
    assert middle.unique_id.endswith("_middle_target_temperature")
    assert top.unique_id.endswith("_top_target_temperature")


@pytest.mark.parametrize("device_fixture", ["kimchi_refrigerator"])
async def test_localized_location_preserves_object_id(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep raw location IDs when the configured language is German."""
    hass.config.language = "de"
    with (
        patch(
            "homeassistant.components.lg_thinq.async_get_translations",
            return_value={"component.lg_thinq.common.location_middle": "Mitte"},
        ),
        patch.object(
            PlatformData,
            "_async_get_translations",
            return_value={
                "component.lg_thinq.entity.sensor.target_temperature_for_location.name": "{location} Temperatur"  # codespell:ignore temperatur
            },
        ),
    ):
        await setup_integration(hass, mock_config_entry)

    middle = entity_registry.async_get(
        "sensor.test_kimchi_refrigerator_middle_temperatur"
    )
    assert middle is not None
    assert middle.original_name == "Mitte Temperatur"  # codespell:ignore temperatur
    assert entity_registry.async_regenerate_entity_id(middle) == middle.entity_id
    assert (
        entity_registry.async_get("sensor.test_kimchi_refrigerator_mitte_temperatur")
        is None
    )
