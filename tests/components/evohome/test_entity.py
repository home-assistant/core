"""The tests for the devices of evohome's entities."""

from evohomeasync2 import ControlSystem
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.evohome.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import TEST_INSTALLS


@pytest.mark.parametrize("install", [*TEST_INSTALLS, "botched"])
@pytest.mark.usefixtures("evohome")
async def test_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the devices (and their parents) created after setup of evohome."""

    entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)

    parents = {d.id: next(iter(d.identifiers)) for d in devices}

    assert {
        next(iter(d.identifiers))[1]: {
            "manufacturer": d.manufacturer,
            "model": d.model,
            "name": d.name,
            "via_device": parents[d.via_device_id][1] if d.via_device_id else None,
        }
        for d in devices
    } == snapshot


@pytest.mark.parametrize(
    ("install", "num_children"),
    [
        pytest.param("default", 9, id="default"),
        pytest.param("h032585", 1, id="h032585"),
    ],
)
async def test_device_hierarchy(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    tcs: ControlSystem,
    num_children: int,
) -> None:
    """Test each zone/DHW is a child of its controller, and every entity has a device.

    The h032585 install has a zone with the same id as its controller.
    """

    entry: MockConfigEntry = hass.config_entries.async_entries(DOMAIN)[0]

    controller = device_registry.async_get_device_by_identifier(
        (DOMAIN, tcs.id), entry.entry_id
    )
    assert controller is not None
    assert controller.via_device_id is None

    children = [
        d
        for d in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        if d.id != controller.id
    ]
    assert len(children) == num_children
    assert all(d.via_device_id == controller.id for d in children)

    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert entities
    assert all(e.device_id is not None for e in entities)
