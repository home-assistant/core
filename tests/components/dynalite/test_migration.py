"""Test the migration to one device per Dynalite area."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.dynalite.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component

ROOM = {"template": "room", "room_on": "1", "room_off": "4", "nodefault": True}
ON_OFF = {"1": {"name": "On"}, "4": {"name": "Off"}}
AREAS = {
    # An on/off area, whose presets are not entities, and a channel
    "12": {"name": "Kids room", **ROOM, "channel": {"3": {"name": "Downlights"}}},
    "23": {"name": "Plant room", **ROOM},
    "29": {"name": "Carport", **ROOM},
    "040": {"name": "Garage", **ROOM, "channel": {"1": {}}},
    "93": {
        "name": "TV volume",
        "nodefault": True,
        "preset": {"1": {"name": "Set"}, "4": {"name": "Null"}},
    },
    "150": {"name": "Gate", "nodefault": True, "preset": ON_OFF},
}


@pytest.fixture(autouse=True)
def mock_connection():
    """Use the library without a gateway."""
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        yield


@pytest.fixture(autouse=True)
def areas_and_labels(
    area_registry: ar.AreaRegistry, label_registry: lr.LabelRegistry
) -> None:
    """Create the Home Assistant areas and labels that devices use."""
    for name in ("Bedroom", "Conservatory", "Yard"):
        area_registry.async_create(name)
    label_registry.async_create("bedtime")


def create_entry(hass: HomeAssistant, **data: Any) -> MockConfigEntry:
    """Create a config entry from before the migration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="network1",
        title="Dynet",
        version=1,
        data={CONF_HOST: "1.2.3.4", "area": AREAS, **data},
    )
    entry.add_to_hass(hass)
    return entry


class OldLayout:
    """Registers entities with a device each, as version 1.1 did."""

    def __init__(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """Initialize the layout."""
        self.dev_reg = dr.async_get(hass)
        self.ent_reg = er.async_get(hass)
        self.entry = entry
        self.device_ids: dict[str, str] = {}
        self.entity_ids: dict[str, str] = {}

    def add(self, platform: str, item: str, name: str, **device_changes: Any) -> None:
        """Register an entity and its device."""
        unique_id = f"dynalite_{item}"
        device = self.dev_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={(DOMAIN, unique_id)},
            manufacturer="Dynalite",
            name=name,
        )
        self.dev_reg.async_update_device(device.id, **device_changes)
        self.device_ids[item] = device.id
        self.add_entity(platform, item, None, device.id)

    def add_entity(
        self, platform: str, item: str, name: str | None, device_id: str | None
    ) -> None:
        """Register an entity."""
        disabled = device_id and self.dev_reg.async_get(device_id).disabled
        self.entity_ids[item] = self.ent_reg.async_get_or_create(
            platform,
            DOMAIN,
            f"dynalite_{item}",
            config_entry=self.entry,
            device_id=device_id,
            has_entity_name=True,
            original_name=name,
            suggested_object_id=f"old_{item}",
            disabled_by=er.RegistryEntryDisabler.DEVICE if disabled else None,
        ).entity_id

    def entity(self, item: str) -> er.RegistryEntry:
        """Return the current entry of an entity, which kept its entity ID."""
        entity = self.ent_reg.async_get(self.entity_ids[item])
        assert entity
        assert entity.unique_id == f"network1_{item}"
        return entity

    def area_device(self, area: int) -> dr.ChildDeviceEntry:
        """Return the device of an area, which is part of the network device."""
        network = self.dev_reg.async_get_device_by_identifier(
            (DOMAIN, "network"), self.entry.entry_id
        )
        assert network
        assert network.name == "Dynet"
        assert network.entry_type is dr.DeviceEntryType.SERVICE
        device = self.dev_reg.async_get_child_device_by_identifier(
            (DOMAIN, f"area_{area}"), self.entry.entry_id
        )
        assert device
        assert device.identifiers == {(DOMAIN, f"area_{area}")}
        assert device.parent_device_id == network.id
        return device


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the entry like after a restart, which migrates it."""
    dr.async_get(hass).async_config_entry_unloaded(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (2, 1)


async def test_room_switch_device_is_reused(hass: HomeAssistant) -> None:
    """Test an area takes over the device of its room switch."""
    old = OldLayout(hass, create_entry(hass))
    old.add("switch", "area_12_room_switch", "Kids room")
    old.add(
        "light",
        "area_12_channel_3",
        "Kids room Downlights",
        area_id="bedroom",
        labels={"bedtime"},
        name_by_user="Kids room Stars",
    )
    old.add(
        "switch",
        "area_23_room_switch",
        "Plant room",
        name_by_user="Plants",
        area_id="conservatory",
    )
    entity_count = len(old.ent_reg.entities)
    await setup_entry(hass, old.entry)
    # Every entity was found again, so none was added twice
    assert {
        entity.entity_id
        for entity in er.async_entries_for_config_entry(old.ent_reg, "network1")
    } >= set(old.entity_ids.values())
    assert entity_count == 3
    assert hass.states.get("light.old_area_12_channel_3")

    kids_room = old.area_device(12)
    assert kids_room.id == old.device_ids["area_12_room_switch"]
    assert kids_room.name == "Kids room"
    assert kids_room.area_id is None
    assert old.entity("area_12_room_switch").device_id == kids_room.id
    # What the user set on the channel's device moved to the channel
    channel = old.entity("area_12_channel_3")
    assert channel.device_id == kids_room.id
    assert channel.area_id == "bedroom"
    assert channel.labels == {"bedtime"}
    assert channel.name == "Stars"
    assert channel.original_name == "Downlights"

    plant_room = old.area_device(23)
    assert plant_room.id == old.device_ids["area_23_room_switch"]
    assert plant_room.name_by_user == "Plants"
    assert plant_room.area_id == "conservatory"
    assert old.entity("area_23_room_switch").name is None


async def test_area_without_room_switch(hass: HomeAssistant) -> None:
    """Test an area takes over the device of its first entity."""
    old = OldLayout(hass, create_entry(hass, autodiscover=True))
    old.add("switch", "area_93_preset_1", "TV volume Set", name_by_user="Volume up")
    old.add("switch", "area_93_preset_4", "TV volume Null")
    old.add("switch", "area_150_preset_1", "Gate On", area_id="yard")
    old.add("switch", "area_150_preset_4", "Gate Off", area_id="yard")
    # An area that was found on the bus, and is not in the config
    old.add("light", "area_7_channel_1", "Area 7 Channel 1")
    await setup_entry(hass, old.entry)

    volume = old.area_device(93)
    assert volume.id == old.device_ids["area_93_preset_1"]
    assert volume.name == "TV volume"
    # The custom name was for the preset, not for the area
    assert volume.name_by_user is None
    assert old.entity("area_93_preset_1").name == "Volume up"
    # It shares a device now, so Home Assistant puts the device's name before it
    state = hass.states.get("switch.old_area_93_preset_1")
    assert state.attributes["friendly_name"] == "TV volume Volume up"
    assert old.entity("area_93_preset_4").device_id == volume.id

    assert old.area_device(150).area_id == "yard"
    assert old.entity("area_150_preset_4").area_id is None

    assert old.area_device(7).name == "Area 7"
    assert old.entity("area_7_channel_1").original_name == "Channel 1"


async def test_labels_move_to_entity(hass: HomeAssistant) -> None:
    """Test a label keeps applying to one entity when the area gets its device."""
    old = OldLayout(hass, create_entry(hass))
    old.add("switch", "area_12_room_switch", "Kids room", labels={"bedtime"})
    old.add("light", "area_12_channel_3", "Kids room Downlights")
    old.add("switch", "area_150_preset_1", "Gate On", labels={"bedtime"})
    old.add("switch", "area_150_preset_4", "Gate Off")
    await setup_entry(hass, old.entry)

    for area, labelled, other in (
        (12, "area_12_room_switch", "area_12_channel_3"),
        (150, "area_150_preset_1", "area_150_preset_4"),
    ):
        assert old.area_device(area).id == old.device_ids[labelled]
        assert old.area_device(area).labels == set()
        assert old.entity(labelled).labels == {"bedtime"}
        assert old.entity(other).labels == set()


async def test_disabled_device_of_only_channel(hass: HomeAssistant) -> None:
    """Test enabling the area's device also enables its only entity."""
    old = OldLayout(hass, create_entry(hass, area={"5": {"channel": {"1": {}}}}))
    old.add(
        "light",
        "area_5_channel_1",
        "Area 5 Channel 1",
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    await setup_entry(hass, old.entry)
    device = old.area_device(5)
    assert device.id == old.device_ids["area_5_channel_1"]
    assert device.disabled
    assert old.entity("area_5_channel_1").disabled_by is er.RegistryEntryDisabler.DEVICE

    old.dev_reg.async_update_child_device(device.id, disabled_by=None)
    await hass.async_block_till_done()
    assert old.entity("area_5_channel_1").disabled_by is None


async def test_disabled_devices(hass: HomeAssistant) -> None:
    """Test a disabled device does not disable the rest of its area."""
    old = OldLayout(hass, create_entry(hass))
    disabled = dr.DeviceEntryDisabler.USER
    old.add("switch", "area_29_room_switch", "Carport", disabled_by=disabled)
    old.add(
        "switch",
        "area_40_room_switch",
        "Garage",
        disabled_by=disabled,
        area_id="yard",
    )
    old.add("light", "area_40_channel_1", "Garage Channel 1", area_id="bedroom")
    await setup_entry(hass, old.entry)

    # The only entity of its area, so all of it stays disabled
    carport = old.area_device(29)
    assert carport.id == old.device_ids["area_29_room_switch"]
    assert carport.disabled
    assert (
        old.entity("area_29_room_switch").disabled_by is er.RegistryEntryDisabler.DEVICE
    )

    garage = old.area_device(40)
    assert garage.id not in old.device_ids.values()
    assert not garage.disabled
    assert garage.area_id == "yard"
    assert (
        old.entity("area_40_room_switch").disabled_by is er.RegistryEntryDisabler.USER
    )
    channel = old.entity("area_40_channel_1")
    assert channel.disabled_by is None
    assert channel.area_id == "bedroom"


@pytest.mark.parametrize("custom_name", [None, "Shutter"])
async def test_replaced_area_entity(
    hass: HomeAssistant, custom_name: str | None
) -> None:
    """Test an area gets the device of its cover, not of its former room switch."""
    cover = {"name": "Blind", "template": "time_cover", "channel_cover": 1}
    old = OldLayout(hass, create_entry(hass, area={"5": cover}))
    old.add("switch", "area_5_room_switch", "Blind", area_id="yard")
    old.add(
        "cover",
        "area_5_time_cover",
        "Blind",
        area_id="bedroom",
        name_by_user=custom_name,
    )
    await setup_entry(hass, old.entry)
    assert old.ent_reg.async_get(old.entity_ids["area_5_room_switch"]) is None
    device = old.area_device(5)
    assert device.id == old.device_ids["area_5_time_cover"]
    assert device.area_id == "bedroom"
    assert device.name_by_user == custom_name
    assert old.entity("area_5_time_cover").device_id == device.id


async def test_replaced_channel_entity(hass: HomeAssistant) -> None:
    """Test a channel's switch gets what was set on the device of its former light."""
    area = {"name": "Den", "channel": {"1": {"name": "Fan", "type": "switch"}}}
    old = OldLayout(hass, create_entry(hass, area={"5": area}))
    old.add(
        "light",
        "area_5_channel_1",
        "Den Fan",
        name_by_user="Big fan",
        labels={"bedtime"},
    )
    light = old.entity_ids["area_5_channel_1"]
    # Both have the same unique ID, so they shared a device
    old.add_entity(
        "switch", "area_5_channel_1", None, old.device_ids["area_5_channel_1"]
    )
    await setup_entry(hass, old.entry)
    assert old.ent_reg.async_get(light) is None
    switch = old.entity("area_5_channel_1")
    assert switch.domain == "switch"
    assert switch.device_id == old.device_ids["area_5_channel_1"]
    assert switch.name == "Big fan"
    assert switch.labels == {"bedtime"}


async def test_settings_of_removed_entity(hass: HomeAssistant) -> None:
    """Test a removed channel gets back what was set on its old device."""
    area = {"name": "Den", "channel": {"1": {"name": "Lamp"}}}
    entry = create_entry(hass, area={"5": area})
    old = OldLayout(hass, entry)
    old.add("light", "area_5_channel_1", "Den Lamp")
    old.add(
        "light",
        "area_5_channel_2",
        "Den Spots",
        name_by_user="Stars",
        area_id="bedroom",
        labels={"bedtime"},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    await setup_entry(hass, entry)
    assert old.ent_reg.async_get(old.entity_ids["area_5_channel_2"]) is None

    channels = {"1": {"name": "Lamp"}, "2": {"name": "Spots"}}
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "area": {"5": {**area, "channel": channels}}}
    )
    await hass.async_block_till_done()
    channel = old.entity("area_5_channel_2")
    assert channel.device_id == old.area_device(5).id
    assert channel.name == "Stars"
    assert channel.area_id == "bedroom"
    assert channel.labels == {"bedtime"}
    assert channel.disabled_by is er.RegistryEntryDisabler.USER


async def test_device_and_entity_named(hass: HomeAssistant) -> None:
    """Test an entity keeps its own custom name and the one of its device."""
    old = OldLayout(hass, create_entry(hass))
    # The first preset's device becomes the area's, and the other one moves to it
    for preset, name in (("1", "Desk"), ("4", "TV volume Shelf")):
        item = f"area_93_preset_{preset}"
        old.add("switch", item, f"TV volume {preset}", name_by_user=name)
        old.ent_reg.async_update_entity(old.entity_ids[item], name="Reading")
    await setup_entry(hass, old.entry)
    assert old.area_device(93).name_by_user is None
    assert old.entity("area_93_preset_1").name == "Desk Reading"
    assert old.entity("area_93_preset_4").name == "Shelf Reading"


async def test_entity_without_device(hass: HomeAssistant) -> None:
    """Test an entity whose device is gone gets its area's device."""
    old = OldLayout(hass, create_entry(hass))
    old.add_entity("switch", "area_23_room_switch", None, None)
    await setup_entry(hass, old.entry)
    assert old.entity("area_23_room_switch").device_id == old.area_device(23).id


class InterruptedMigrationError(Exception):
    """Raised to interrupt the migration."""


def fail_moving_entities() -> Any:
    """Make the registry fail when an entity is moved to another device."""
    update_entity = er.EntityRegistry.async_update_entity

    def async_update_entity(
        self: er.EntityRegistry, entity_id: str, **changes: Any
    ) -> er.RegistryEntry:
        if "device_id" in changes:
            raise InterruptedMigrationError
        return update_entity(self, entity_id, **changes)

    return patch.object(er.EntityRegistry, "async_update_entity", async_update_entity)


def fail_reusing_devices() -> Any:
    """Make the registry fail when an old device becomes an area's device."""
    update_device = dr.DeviceRegistry.async_update_device

    def async_update_device(
        self: dr.DeviceRegistry, device_id: str, **changes: Any
    ) -> dr.DeviceEntry | None:
        if "new_identifiers" in changes:
            raise InterruptedMigrationError
        return update_device(self, device_id, **changes)

    return patch.object(dr.DeviceRegistry, "async_update_device", async_update_device)


def fail_adding_area_devices() -> Any:
    """Make the registry fail when an area's device is added."""
    return patch.object(
        dr.DeviceRegistry,
        "async_get_or_create_child",
        side_effect=InterruptedMigrationError,
    )


@pytest.mark.parametrize(
    "failure", [fail_moving_entities, fail_reusing_devices, fail_adding_area_devices]
)
async def test_interrupted_migration(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    failure: Callable[[], Any],
) -> None:
    """Test a migration that failed halfway is completed the next time."""
    entry = create_entry(hass)
    old = OldLayout(hass, entry)
    old.add(
        "switch",
        "area_12_room_switch",
        "Kids room",
        name_by_user="Den",
        area_id="bedroom",
        labels={"bedtime"},
    )
    old.add(
        "light",
        "area_12_channel_3",
        "Kids room Downlights",
        name_by_user="Stars",
        area_id="yard",
    )
    # Like after a restart, as devices that are in use can't become child devices
    old.dev_reg.async_config_entry_unloaded(entry.entry_id)
    with failure():
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert isinstance(caplog.records[-1].exc_info[1], InterruptedMigrationError)
    assert entry.version == 1
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await setup_entry(hass, entry)

    device = old.area_device(12)
    assert device.id == old.device_ids["area_12_room_switch"]
    assert device.name_by_user == "Den"
    assert device.area_id == "bedroom"
    room_switch = old.entity("area_12_room_switch")
    assert room_switch.device_id == device.id
    assert room_switch.name is None
    assert room_switch.labels == {"bedtime"}
    channel = old.entity("area_12_channel_3")
    assert channel.device_id == device.id
    assert channel.name == "Stars"
    assert channel.area_id == "yard"
    assert channel.labels == set()


@pytest.mark.parametrize(
    ("entity_name", "migrated_name"),
    [(None, "Volume up"), ("Fast", "Volume up Fast")],
)
@pytest.mark.parametrize(
    "failure", [fail_moving_entities, fail_reusing_devices, fail_adding_area_devices]
)
async def test_interrupted_migration_without_room_switch(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    failure: Callable[[], Any],
    entity_name: str | None,
    migrated_name: str,
) -> None:
    """Test a preset whose device the area took over keeps its name and labels."""
    entry = create_entry(hass)
    old = OldLayout(hass, entry)
    old.add(
        "switch",
        "area_93_preset_1",
        "TV volume Set",
        name_by_user="Volume up",
        labels={"bedtime"},
    )
    old.ent_reg.async_update_entity(
        old.entity_ids["area_93_preset_1"], name=entity_name
    )
    old.add("switch", "area_93_preset_4", "TV volume Null")
    # Like after a restart, as devices that are in use can't become child devices
    old.dev_reg.async_config_entry_unloaded(entry.entry_id)
    with failure():
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert isinstance(caplog.records[-1].exc_info[1], InterruptedMigrationError)
    assert entry.version == 1
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await setup_entry(hass, entry)

    device = old.area_device(93)
    assert device.id == old.device_ids["area_93_preset_1"]
    assert device.name_by_user is None
    assert device.labels == set()
    preset = old.entity("area_93_preset_1")
    assert preset.name == migrated_name
    assert preset.labels == {"bedtime"}
    assert old.entity("area_93_preset_4").device_id == device.id


@pytest.mark.parametrize("user", ["automations", "scripts"])
async def test_leftover_devices(hass: HomeAssistant, user: str) -> None:
    """Test empty devices are removed, unless an automation or script uses them."""
    old = OldLayout(hass, create_entry(hass))
    old.add("switch", "area_150_preset_1", "Gate On")
    old.add("switch", "area_150_preset_4", "Gate Off")
    old.add("light", "area_12_channel_3", "Kids room Downlights")
    old.add("switch", "area_12_room_switch", "Kids room")
    used = old.device_ids["area_150_preset_4"]
    unused = old.device_ids["area_12_channel_3"]

    target = f"homeassistant.components.dynalite.devices.{user}_with_device"
    with patch(
        target, side_effect=lambda hass, device_id: ["x.y"] * (device_id == used)
    ):
        await setup_entry(hass, old.entry)
    assert old.dev_reg.async_get(unused) is None
    assert old.dev_reg.async_get(used)

    # It is removed at the next start after the automation changed
    assert await hass.config_entries.async_reload(old.entry.entry_id)
    await hass.async_block_till_done()
    assert old.dev_reg.async_get(used) is None
    assert old.area_device(150).id == old.device_ids["area_150_preset_1"]


@pytest.mark.parametrize("domain", ["automation", "script"])
async def test_leftover_devices_with_disabled_user(
    hass: HomeAssistant, domain: str
) -> None:
    """Test old devices stay while it is unknown if something uses them."""
    old = OldLayout(hass, create_entry(hass))
    old.add("switch", "area_150_preset_1", "Gate On")
    old.add("switch", "area_150_preset_4", "Gate Off")
    leftover = old.device_ids["area_150_preset_4"]
    user = old.ent_reg.async_get_or_create(
        domain, domain, "1", disabled_by=er.RegistryEntryDisabler.USER
    )
    await setup_entry(hass, old.entry)
    assert old.dev_reg.async_get(leftover)

    # Automations or scripts that are not loaded at all are unknown too
    old.ent_reg.async_update_entity(user.entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(old.entry.entry_id)
    await hass.async_block_till_done()
    assert old.dev_reg.async_get(leftover)

    assert await async_setup_component(hass, domain, {})
    assert await hass.config_entries.async_reload(old.entry.entry_id)
    await hass.async_block_till_done()
    assert old.dev_reg.async_get(leftover) is None


@pytest.mark.parametrize(
    ("domain", "config"),
    [
        (
            "automation",
            {"id": "1", "alias": "Broken", "actions": [{"action": "not valid"}]},
        ),
        ("script", {"broken": {"sequence": [{"action": "not valid"}]}}),
    ],
)
async def test_leftover_devices_with_invalid_user(
    hass: HomeAssistant, domain: str, config: dict[str, Any]
) -> None:
    """Test old devices stay while an automation or script is not valid."""
    old = OldLayout(hass, create_entry(hass))
    old.add("switch", "area_150_preset_1", "Gate On")
    old.add("switch", "area_150_preset_4", "Gate Off")
    leftover = old.device_ids["area_150_preset_4"]
    assert await async_setup_component(hass, domain, {domain: config})
    await hass.async_block_till_done()
    assert hass.states.get(f"{domain}.broken").state == STATE_UNAVAILABLE
    await setup_entry(hass, old.entry)
    assert old.dev_reg.async_get(leftover)

    with patch("homeassistant.config.load_yaml_config_file", return_value={}):
        await hass.services.async_call(domain, "reload", blocking=True)
    assert await hass.config_entries.async_reload(old.entry.entry_id)
    await hass.async_block_till_done()
    assert old.dev_reg.async_get(leftover) is None


async def test_two_networks(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test two networks can have the same areas."""
    for host in ("1.2.3.4", "5.6.7.8"):
        entry = MockConfigEntry(
            domain=DOMAIN, version=2, data={CONF_HOST: host, "area": AREAS}
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entity_registry.async_get_entity_id(
            "light", DOMAIN, f"{entry.entry_id}_area_12_channel_3"
        )
