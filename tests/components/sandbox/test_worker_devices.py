"""Devices that an integration registers itself, with real workers."""

import asyncio

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        from homeassistant.helpers import device_registry as dr

        async def async_setup_entry(hass, entry):
            registry = dr.async_get(hass)
            hub = registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={("worker_test", "hub")},
                connections={(dr.CONNECTION_NETWORK_MAC, "AA:BB:CC:00:11:22")},
                manufacturer="Acme",
                name="Hub",
                suggested_area="Hallway",
                sw_version="1.0",
            )
            registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={("worker_test", "taken")},
                name="Taken over",
            )
            entry.runtime_data = hub.id

            async def update(call):
                registry.async_update_device(hub.id, sw_version="2.0")

            hass.services.async_register("worker_test", "update", update)
            await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
            return True

        async def async_unload_entry(hass, entry):
            hass.services.async_remove("worker_test", "update")
            return await hass.config_entries.async_unload_platforms(entry, ["sensor"])
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "sensor.py": """
        from homeassistant.components.sensor import SensorEntity
        from homeassistant.helpers.device_registry import DeviceInfo

        class Probe(SensorEntity):
            _attr_name = "Probe"
            _attr_unique_id = "probe"
            _attr_native_value = 1

            def __init__(self, hub_id):
                self._attr_device_info = DeviceInfo(
                    identifiers={("worker_test", "probe")},
                    name="Probe",
                    suggested_area="Garden",
                    via_device_id=hub_id,
                )

        async def async_setup_entry(hass, entry, async_add_entities):
            async_add_entities([Probe(entry.runtime_data)])
    """,
}


async def test_hub_without_entities(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    start_worker: StartWorker,
) -> None:
    """A hub appears on the host with its details, and devices link to it."""

    def get(name: str) -> dr.DeviceEntry | None:
        devices = device_registry.async_get_devices(identifiers={(WORKER_DOMAIN, name)})
        return devices[0] if devices else None

    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=other.entry_id,
        identifiers={(WORKER_DOMAIN, "taken")},
        name="Not yours",
    )
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async with asyncio.timeout(10):
        while not (
            hass.states.get("sensor.garden_probe")
            and hass.services.has_service(WORKER_DOMAIN, "update")
        ):
            await asyncio.sleep(0.02)

    hub = get("hub")
    assert hub is not None
    assert hub.config_entry_id == entry.entry_id
    assert hub.connections == {(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:11:22")}
    assert (hub.name, hub.manufacturer, hub.sw_version) == ("Hub", "Acme", "1.0")
    assert area_registry.async_get_area(hub.area_id).name == "Hallway"
    probe = get("probe")
    assert probe.via_device_id == hub.id
    assert area_registry.async_get_area(probe.area_id).name == "Garden"
    assert entity_registry.async_get("sensor.garden_probe").device_id == probe.id
    # A device of an integration outside the worker is left alone.
    assert get("taken").config_entry_id == other.entry_id
    assert get("taken").name == "Not yours"

    device_registry.async_update_device(hub.id, area_id=None, name_by_user="My hub")
    await hass.services.async_call(WORKER_DOMAIN, "update", blocking=True)
    async with asyncio.timeout(10):
        while get("hub").sw_version != "2.0":
            await asyncio.sleep(0.02)
    assert get("hub").id == hub.id
    assert get("hub").area_id is None
    assert get("hub").name_by_user == "My hub"

    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert get("hub").id == hub.id
