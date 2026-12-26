"""Test the Rabbit Air sensor platform."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from rabbitair import Quality

from homeassistant.components.rabbitair.const import DOMAIN
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_HOST,
    CONF_MAC,
    PERCENTAGE,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .test_config_flow import (
    TEST_HOST,
    TEST_MAC,
    TEST_TITLE,
    TEST_TOKEN,
    TEST_UNIQUE_ID,
    get_mock_state,
)

FILTER_LIFE_ENTITY_ID = "sensor.rabbit_air_filter_life"

pytestmark = pytest.mark.usefixtures("mock_async_zeroconf")


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a mock config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_ACCESS_TOKEN: TEST_TOKEN,
            CONF_MAC: TEST_MAC,
        },
        title=TEST_TITLE,
        unique_id=TEST_UNIQUE_ID,
    )
    entry.add_to_hass(hass)
    return entry


async def test_air_quality_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the air quality sensor."""
    with patch(
        "homeassistant.components.rabbitair.coordinator.Client.get_state",
        return_value=get_mock_state(quality=Quality.High),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.rabbit_air_air_quality")
    assert state
    assert state.state == "high"

    registry_entry = entity_registry.async_get("sensor.rabbit_air_air_quality")
    assert registry_entry
    assert registry_entry.unique_id == f"{TEST_UNIQUE_ID}_air_quality"


async def test_no_air_quality_sensor_when_quality_is_none(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the air quality sensor is not created when quality is unavailable."""
    with patch(
        "homeassistant.components.rabbitair.coordinator.Client.get_state",
        return_value=get_mock_state(quality=None),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.rabbit_air_air_quality") is None


async def test_filter_life_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the filter life sensor."""
    with patch(
        "homeassistant.components.rabbitair.coordinator.Client.get_state",
        return_value=get_mock_state(filter_life=87703, filter_timer=525600),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(FILTER_LIFE_ENTITY_ID)
    assert state
    assert state.state == "16"
    assert state.attributes["unit_of_measurement"] == PERCENTAGE

    registry_entry = entity_registry.async_get(FILTER_LIFE_ENTITY_ID)
    assert registry_entry
    assert registry_entry.unique_id == f"{TEST_UNIQUE_ID}_filter_life"
    assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize(
    ("filter_life", "filter_timer"),
    [
        pytest.param(None, 525600, id="no_filter_life"),
        pytest.param(87703, None, id="no_filter_timer"),
        pytest.param(87703, 0, id="zero_filter_timer"),
    ],
)
async def test_no_filter_life_sensor_when_not_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    filter_life: int | None,
    filter_timer: int | None,
) -> None:
    """Test the filter life sensor is not created when it can't be calculated."""
    with patch(
        "homeassistant.components.rabbitair.coordinator.Client.get_state",
        return_value=get_mock_state(filter_life=filter_life, filter_timer=filter_timer),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(FILTER_LIFE_ENTITY_ID) is None
