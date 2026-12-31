"""The tests for evohome's entities and their devices."""

from copy import deepcopy
import logging
from unittest.mock import patch

from evohomeasync2 import ControlSystem
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.evohome.const import DOMAIN, SCAN_INTERVAL_DEFAULT
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import location_status_fixture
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


@pytest.mark.parametrize("install", ["botched"])
@pytest.mark.usefixtures("evohome")
async def test_invalid_zone_ignored(
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a zone of an unsupported type is logged, and has no entities."""

    assert (
        "homeassistant.components.evohome.climate",
        logging.WARNING,
        "Ignoring: zone_valves (sydney), id=3450734, name=Garage, location_id=2738909: "
        "unknown/invalid zone type, report as an issue if you feel this zone type "
        "should be supported",
    ) in [(r.name, r.levelno, r.getMessage()) for r in caplog.get_records("setup")]

    assert not entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "3450734")
    assert not entity_registry.async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, "3450734_reset"
    )


@pytest.mark.parametrize("install", ["minimal"])
@pytest.mark.parametrize(
    ("name_by_user", "friendly_name"),
    [
        pytest.param(None, "Lounge", id="device_name"),
        pytest.param("My zone", "My zone", id="name_by_user"),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_zone_rename(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    name_by_user: str | None,
    friendly_name: str,
) -> None:
    """Test a zone renamed in TCC renames its device, unless renamed by the user."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "3432576"), entry.entry_id
    )
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user=name_by_user)

    status = deepcopy(location_status_fixture(install))
    status["gateways"][0]["temperatureControlSystems"][0]["zones"][0]["name"] = "Lounge"  # type: ignore[index]

    with patch(
        "tests.components.evohome.conftest.location_status_fixture",
        return_value=status,
    ):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    device = device_registry.async_get(device.id)
    assert device is not None
    assert device.name == "Lounge"
    assert device.name_by_user == name_by_user

    # the entity_id is kept, but the friendly names follow the device's name
    state = hass.states.get("climate.main_room")
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == friendly_name

    state = hass.states.get("button.main_room_clear_override")
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == (
        f"{friendly_name} Clear override"
    )


@pytest.mark.parametrize("install", ["minimal"])
@pytest.mark.usefixtures("evohome")
async def test_zone_rename_climate_disabled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
) -> None:
    """Test a zone renamed in TCC renames its device, even if its climate is disabled."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    entity_registry.async_update_entity(
        "climate.main_room", disabled_by=er.RegistryEntryDisabler.USER
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.main_room") is None

    status = deepcopy(location_status_fixture(install))
    status["gateways"][0]["temperatureControlSystems"][0]["zones"][0]["name"] = "Lounge"  # type: ignore[index]

    with patch(
        "tests.components.evohome.conftest.location_status_fixture",
        return_value=status,
    ):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "3432576"), entry.entry_id
    )
    assert device is not None
    assert device.name == "Lounge"

    state = hass.states.get("button.main_room_clear_override")
    assert state is not None
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Lounge Clear override"
    )
