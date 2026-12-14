"""Test the Met Éireann integration init."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.met_eireann.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_ELEVATION,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from . import init_integration


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test successful unload of entry."""
    entry = await init_integration(hass)

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


async def test_device_identifiers(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test the device is identified by domain and config entry ID."""
    entry = await init_integration(hass)

    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, entry.entry_id)}


async def test_migrate_entry(hass: HomeAssistant) -> None:
    """Test entry migration."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "test",
            CONF_LATITUDE: 0,
            CONF_LONGITUDE: 0,
            CONF_ELEVATION: 0,
        },
        version=1,
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.met_eireann.coordinator.meteireann.WeatherData.fetching_data",
        return_value=True,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    assert entry.version == 2
    assert entry.minor_version == 2
    assert entry.data == {
        CONF_NAME: "test",
        CONF_LOCATION: {
            CONF_LATITUDE: 0,
            CONF_LONGITUDE: 0,
        },
        CONF_ELEVATION: 0,
    }


@pytest.mark.parametrize(
    "coordinates",
    [
        pytest.param([(0, 0)], id="single_entry"),
        pytest.param([(0, 0), (1, 1)], id="multiple_entries"),
    ],
)
async def test_migrate_device_identifiers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
    coordinates: list[tuple[int, int]],
) -> None:
    """Test the legacy device identifier is migrated in place."""
    area = area_registry.async_create("Garden")
    legacy: dict[str, tuple[MockConfigEntry, dr.DeviceEntry, er.RegistryEntry]] = {}
    for latitude, longitude in coordinates:
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_LOCATION: {CONF_LATITUDE: latitude, CONF_LONGITUDE: longitude},
                CONF_ELEVATION: 0,
            },
            version=2,
            minor_version=1,
        )
        entry.add_to_hass(hass)
        device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN,)},
            name="Forecast",
        )
        device = device_registry.async_update_device(
            device.id, name_by_user=f"Weather {latitude}", area_id=area.id
        )
        entity = entity_registry.async_get_or_create(
            "weather",
            DOMAIN,
            f"{latitude}-{longitude}",
            config_entry=entry,
            device_id=device.id,
        )
        legacy[entry.entry_id] = (entry, device, entity)

    with patch(
        "homeassistant.components.met_eireann.coordinator.meteireann.WeatherData.fetching_data",
        return_value=True,
    ):
        await hass.config_entries.async_setup(next(iter(legacy)))
        await hass.async_block_till_done()

    assert len(device_registry.devices) == len(coordinates)
    for entry_id, (entry, old_device, old_entity) in legacy.items():
        assert entry.state is ConfigEntryState.LOADED
        assert entry.minor_version == 2
        devices = dr.async_entries_for_config_entry(device_registry, entry_id)
        assert len(devices) == 1
        assert devices[0].id == old_device.id
        assert devices[0].identifiers == {(DOMAIN, entry_id)}
        assert devices[0].name_by_user == old_device.name_by_user
        assert devices[0].area_id == area.id
        entity = entity_registry.async_get(old_entity.entity_id)
        assert entity is not None
        assert entity.device_id == old_device.id
