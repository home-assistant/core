"""Test Zamg component init."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.weather import DOMAIN as WEATHER_DOMAIN
from homeassistant.components.zamg.const import CONF_STATION_ID, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import FIXTURE_CONFIG_ENTRY
from .conftest import (
    TEST_STATION_ID,
    TEST_STATION_ID_2,
    TEST_STATION_NAME,
    TEST_STATION_NAME_2,
)


@pytest.mark.parametrize(
    ("entitydata", "old_unique_id", "new_unique_id", "station_id"),
    [
        (
            {
                "domain": WEATHER_DOMAIN,
                "platform": DOMAIN,
                "unique_id": f"{TEST_STATION_NAME}_{TEST_STATION_ID}",
                "suggested_object_id": f"Zamg {TEST_STATION_NAME}",
                "disabled_by": None,
            },
            f"{TEST_STATION_NAME}_{TEST_STATION_ID}",
            TEST_STATION_ID,
            TEST_STATION_ID,
        ),
        (
            {
                "domain": WEATHER_DOMAIN,
                "platform": DOMAIN,
                "unique_id": f"{TEST_STATION_NAME_2}_{TEST_STATION_ID_2}",
                "suggested_object_id": f"Zamg {TEST_STATION_NAME_2}",
                "disabled_by": None,
            },
            f"{TEST_STATION_NAME_2}_{TEST_STATION_ID_2}",
            TEST_STATION_ID_2,
            TEST_STATION_ID_2,
        ),
        (
            {
                "domain": SENSOR_DOMAIN,
                "platform": DOMAIN,
                "unique_id": f"{TEST_STATION_NAME_2}_{TEST_STATION_ID_2}_temperature",
                "suggested_object_id": f"Zamg {TEST_STATION_NAME_2}",
                "disabled_by": None,
            },
            f"{TEST_STATION_NAME_2}_{TEST_STATION_ID_2}_temperature",
            f"{TEST_STATION_NAME_2}_{TEST_STATION_ID_2}_temperature",
            TEST_STATION_ID_2,
        ),
    ],
)
@pytest.mark.usefixtures("mock_zamg_coordinator")
async def test_migrate_unique_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entitydata: dict,
    old_unique_id: str,
    new_unique_id: str,
    station_id: str,
) -> None:
    """Test successful migration of entity unique_ids."""
    FIXTURE_CONFIG_ENTRY["data"][CONF_STATION_ID] = station_id
    mock_config_entry = MockConfigEntry(**FIXTURE_CONFIG_ENTRY)
    mock_config_entry.add_to_hass(hass)

    entity: er.RegistryEntry = entity_registry.async_get_or_create(
        **entitydata,
        config_entry=mock_config_entry,
    )

    assert entity.unique_id == old_unique_id

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_migrated = entity_registry.async_get(entity.entity_id)
    assert entity_migrated
    assert entity_migrated.unique_id == new_unique_id


@pytest.mark.parametrize(
    ("entitydata", "old_unique_id", "new_unique_id", "station_id"),
    [
        (
            {
                "domain": WEATHER_DOMAIN,
                "platform": DOMAIN,
                "unique_id": f"{TEST_STATION_NAME}_{TEST_STATION_ID}",
                "suggested_object_id": f"Zamg {TEST_STATION_NAME}",
                "disabled_by": None,
            },
            f"{TEST_STATION_NAME}_{TEST_STATION_ID}",
            TEST_STATION_ID,
            TEST_STATION_ID,
        ),
    ],
)
@pytest.mark.usefixtures("mock_zamg_coordinator")
async def test_dont_migrate_unique_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entitydata: dict,
    old_unique_id: str,
    new_unique_id: str,
    station_id: str,
) -> None:
    """Test successful migration of entity unique_ids."""
    FIXTURE_CONFIG_ENTRY["data"][CONF_STATION_ID] = station_id
    mock_config_entry = MockConfigEntry(**FIXTURE_CONFIG_ENTRY)
    mock_config_entry.add_to_hass(hass)

    # create existing entry with new_unique_id
    existing_entity = entity_registry.async_get_or_create(
        WEATHER_DOMAIN,
        DOMAIN,
        unique_id=TEST_STATION_ID,
        suggested_object_id=f"Zamg {TEST_STATION_NAME}",
        config_entry=mock_config_entry,
    )

    entity: er.RegistryEntry = entity_registry.async_get_or_create(
        **entitydata,
        config_entry=mock_config_entry,
    )

    assert entity.unique_id == old_unique_id

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_migrated = entity_registry.async_get(entity.entity_id)
    assert entity_migrated
    assert entity_migrated.unique_id == old_unique_id

    entity_not_changed = entity_registry.async_get(existing_entity.entity_id)
    assert entity_not_changed
    assert entity_not_changed.unique_id == new_unique_id

    assert entity_migrated != entity_not_changed


@pytest.mark.parametrize(
    ("entitydata", "unique_id"),
    [
        (
            {
                "domain": WEATHER_DOMAIN,
                "platform": DOMAIN,
                "unique_id": TEST_STATION_ID,
                "suggested_object_id": f"Zamg {TEST_STATION_NAME}",
                "disabled_by": None,
            },
            TEST_STATION_ID,
        ),
    ],
)
@pytest.mark.usefixtures("mock_zamg_coordinator")
async def test_unload_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entitydata: dict,
    unique_id: str,
) -> None:
    """Test unload entity unique_ids."""
    mock_config_entry = MockConfigEntry(**FIXTURE_CONFIG_ENTRY)
    mock_config_entry.add_to_hass(hass)

    entity_registry.async_get_or_create(
        WEATHER_DOMAIN,
        DOMAIN,
        unique_id=TEST_STATION_ID,
        suggested_object_id=f"Zamg {TEST_STATION_NAME}",
        config_entry=mock_config_entry,
    )

    entity: er.RegistryEntry = entity_registry.async_get_or_create(
        **entitydata,
        config_entry=mock_config_entry,
    )

    assert entity.unique_id == unique_id

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(unique_id) is None


@pytest.mark.usefixtures("mock_zamg_coordinator")
async def test_entity_names(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entities are named after the station, which is their device."""
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        title=TEST_STATION_NAME,
        data={CONF_STATION_ID: TEST_STATION_ID},
        unique_id=TEST_STATION_ID,
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for domain, unique_id, entity_id, name in (
        (WEATHER_DOMAIN, TEST_STATION_ID, "weather.graz_flughafen", TEST_STATION_NAME),
        (
            SENSOR_DOMAIN,
            f"{TEST_STATION_ID}_wind_speed",
            "sensor.graz_flughafen_wind_speed",
            f"{TEST_STATION_NAME} Wind Speed",
        ),
    ):
        assert entity_registry.async_get_entity_id(domain, DOMAIN, unique_id) == (
            entity_id
        )
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.name == name
