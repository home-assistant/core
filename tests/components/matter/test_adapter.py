"""Test the adapter."""

from typing import Any
from unittest.mock import MagicMock, patch

from matter_server.client.models.node import MatterNode
from matter_server.common.models import EventType
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from homeassistant.components import automation
from homeassistant.components.matter.adapter import get_suggested_area
from homeassistant.components.matter.const import DOMAIN, ID_TYPE_DEVICE_ID
from homeassistant.components.matter.helpers import get_child_device_id, get_device_id
from homeassistant.components.matter.semantic_tags import (
    POSITION_BOTTOM,
    POSITION_LEFT,
    POSITION_RIGHT,
    POSITION_TOP,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component

from .common import (
    EVE_ENERGY_LIGHT_PART_ATTRIBUTES,
    MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS,
    MOCK_COMPOSED_BRIDGE_OUTLETS,
    MOCK_COMPOSED_BRIDGE_PHASE_SENSORS,
    TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
    create_node_from_fixture,
    load_and_parse_node_fixture,
    set_node_attribute,
    set_node_attribute_and_notify,
)

FABRIC_ID = "00000000000004D2"


def node_identifier(node_id: int, fabric_id: str = FABRIC_ID) -> tuple[str, str]:
    """Return the device registry identifier of a node's device."""
    return (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{fabric_id}-{node_id:016X}-MatterNodeDevice")


def create_node_with_id(node_fixture: str, node_id: int) -> MatterNode:
    """Create a node from a fixture with another node ID."""
    node = create_node_from_fixture(node_fixture)
    node.node_data.node_id = node_id
    return node


@pytest.fixture(name="merged_config_entry")
def merged_config_entry_fixture(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry, not set up, to add merged devices to."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)
    return config_entry


def identifier_for(
    matter_client: MagicMock, node: MatterNode, endpoint_id: int
) -> tuple[str, str]:
    """Return the device registry identifier for a node endpoint."""
    device_id = get_device_id(matter_client.server_info, node.endpoints[endpoint_id])
    return (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{device_id}")


def fire_endpoint_event(
    matter_client: MagicMock, event: EventType, node: MatterNode, endpoint_id: int
) -> None:
    """Fire an endpoint added/removed event for a node endpoint."""
    callback = next(
        call.kwargs["callback"]
        for call in reversed(matter_client.subscribe_events.call_args_list)
        if call.kwargs["event_filter"] == event
    )
    callback(event, {"node_id": node.node_id, "endpoint_id": endpoint_id})


def remove_endpoint(
    matter_client: MagicMock, node: MatterNode, endpoint_id: int
) -> None:
    """Remove an endpoint the way the client does.

    The client calls the ENDPOINT_REMOVED subscribers first and then drops the
    endpoint together with its composed parts and their compose relations.
    """
    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, node, endpoint_id)
    node._remove_endpoint(endpoint_id)


def fire_node_removed_event(matter_client: MagicMock, node: MatterNode) -> None:
    """Fire a node removed event for a node."""
    callback = next(
        call.kwargs["callback"]
        for call in reversed(matter_client.subscribe_events.call_args_list)
        if call.kwargs["event_filter"] == EventType.NODE_REMOVED
    )
    callback(EventType.NODE_REMOVED, node.node_id)


def fire_node_updated_event(matter_client: MagicMock, node: MatterNode) -> None:
    """Fire a node updated event for a node."""
    # The adapter's node-updated handler subscribes without a node_filter, unlike
    # the per-entity subscriptions that also listen for NODE_UPDATED.
    callback = next(
        call.kwargs["callback"]
        for call in reversed(matter_client.subscribe_events.call_args_list)
        if call.kwargs["event_filter"] == EventType.NODE_UPDATED
        and call.kwargs.get("node_filter") is None
    )
    callback(EventType.NODE_UPDATED, node)


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize(
    ("node_fixture", "unique_id", "name"),
    [
        ("mock_onoff_light", "000000000000001E", "Mock OnOff Light"),
        ("mock_onoff_light_alt_name", "000000000000001B", "Mock OnOff Light"),
        ("mock_onoff_light_no_name", "000000000000001C", "Mock Light"),
    ],
)
async def test_device_registry_single_node_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    unique_id: str,
    name: str,
) -> None:
    """Test bridge devices are set up correctly with via_device."""
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"deviceid_00000000000004D2-{unique_id}-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    # the serial number is not unique across devices, so it is no identifier
    assert entry.identifiers == {
        (DOMAIN, f"deviceid_00000000000004D2-{unique_id}-MatterNodeDevice")
    }

    assert entry.name == name
    assert entry.manufacturer == "Nabu Casa"
    assert entry.model == "Mock Light"
    assert entry.model_id == "32768"
    assert entry.hw_version == "v1.0"
    assert entry.sw_version == "v1.0"
    assert entry.serial_number == "12345678"


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["mock_on_off_plugin_unit"])
async def test_device_registry_single_node_device_alt(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test additional device with different attribute values."""
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001A-MatterNodeDevice"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert entry is not None

    # test name is derived from productName (because nodeLabel is absent)
    assert entry.name == "Mock OnOffPluginUnit"

    assert entry.serial_number is None


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_devices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a multi-socket plug splits into a parent and per-socket child devices.

    The Eve Energy dual outlet exposes two On/Off Plug-in Unit endpoints (labeled
    ``top`` and ``bottom``). Each becomes its own child device of the node device,
    and its socket switch entity is placed on the child, not on the parent.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {"Top", "Bottom"}
    children_by_name = {child.name: child for child in children}

    for name, endpoint_id, switch_entity_id in (
        ("Top", 1, "switch.eve_energy_20ecn4101_top"),
        ("Bottom", 2, "switch.eve_energy_20ecn4101_bottom"),
    ):
        child = children_by_name[name]
        assert child.parent_device_id == parent.id
        child_device_id = get_child_device_id(
            matter_client.server_info, matter_node.endpoints[endpoint_id]
        )
        assert (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{child_device_id}") in child.identifiers
        # The socket switch entity lives on the child device, not the parent.
        switch_entry = entity_registry.async_get(switch_entity_id)
        assert switch_entry is not None
        assert switch_entry.device_id == child.id


@pytest.mark.parametrize("node_fixture", ["tp_link_smart_outdoor_plug"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "1/64/0": [{"0": "Position", "1": "Garden"}],
            "2/64/0": [{"0": "Position", "1": "Patio"}],
        }
    ],
)
async def test_endpoint_child_devices_literal_names(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test vendor labels that aren't numbers or positions name child devices as is."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {"Garden", "Patio"}
    switch_entry = entity_registry.async_get("switch.smart_outdoor_plug_garden")
    assert switch_entry is not None
    assert switch_entry.device_id == next(
        child.id for child in children if child.name == "Garden"
    )


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_device_removed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing a split endpoint removes only its child device."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    assert len(dr.async_entries_for_parent_device(device_registry, parent.id)) == 2

    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 1)

    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {"Bottom"}
    # The parent node device is untouched.
    assert (
        device_registry.async_get_device_by_identifier(
            identifier_for(matter_client, matter_node, 0), entry_id
        )
        is not None
    )


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_node_removed_removes_child_devices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing the node removes the node device and all its child devices."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    assert len(dr.async_entries_for_parent_device(device_registry, parent.id)) == 2

    fire_node_removed_event(matter_client, matter_node)

    # The node device and both of its child devices are gone.
    assert (
        device_registry.async_get_device_by_identifier(
            identifier_for(matter_client, matter_node, 0), entry_id
        )
        is None
    )
    for endpoint_id in (1, 2):
        child_device_id = get_child_device_id(
            matter_client.server_info, matter_node.endpoints[endpoint_id]
        )
        assert (
            device_registry.async_get_child_device_by_identifier(
                (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{child_device_id}"), entry_id
            )
            is None
        )


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_devices_pruned_on_setup(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test stale child devices are pruned when an endpoint no longer needs one."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    assert len(dr.async_entries_for_parent_device(device_registry, parent.id)) == 2

    # Drop one socket so the remaining socket no longer has a same-type sibling
    # and stops needing its own child device, then re-run node setup.
    matter_node.endpoints.pop(2)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    # Both child devices are pruned. The surviving socket's switch moves back to
    # the node device, while the removed socket's switch is deleted.
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)
    surviving_switch = entity_registry.async_get("switch.eve_energy_20ecn4101_top")
    assert surviving_switch is not None
    assert surviving_switch.device_id == parent.id
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_bottom") is None


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_devices_pruned_when_unnamed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a group that can no longer be named stops splitting on node update.

    The config entry is reloaded, so the moved entities get the suffixed names
    of endpoints that don't split.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    assert len(dr.async_entries_for_parent_device(device_registry, parent.id)) == 2

    # Drop the orientation label of the bottom socket, so it can't be named.
    set_node_attribute(matter_node, 2, 64, 0, [{"0": "id", "1": "2"}])
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    # Both child devices are pruned and both switches move to the node device.
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)
    for entity_id, name in (
        ("switch.eve_energy_20ecn4101_top", "Eve Energy 20ECN4101 Switch (top)"),
        ("switch.eve_energy_20ecn4101_bottom", "Eve Energy 20ECN4101 Switch (2)"),
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.device_id == parent.id
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.name == name


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
@pytest.mark.parametrize("attributes", [{"1/319486977/319422472": None}])
async def test_endpoint_child_devices_pruned_with_new_entity(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a node update that stops a split and adds an entity reloads cleanly.

    The new entity is only created by the reload, not also by the node setup
    that schedules it, so its unique ID isn't added twice.
    """
    assert entity_registry.async_get("sensor.eve_energy_20ecn4101_voltage_top") is None

    # Drop the orientation label of the bottom socket, so it can't be named, and
    # report the voltage, which adds an entity.
    set_node_attribute(matter_node, 2, 64, 0, [{"0": "id", "1": "2"}])
    set_node_attribute(matter_node, 1, 319486977, 319422472, 123.0)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.eve_energy_20ecn4101_voltage_top")
    assert state is not None
    assert state.state == "123.0"
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_devices_pruned_on_reload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test stale child devices are pruned on setup without another reload."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    entry_id = entry.entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert len(children) == 2
    # An entity that setup doesn't add again stays on the child device until the
    # child is pruned.
    orphan = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        "orphan",
        config_entry=entry,
        device_id=next(child.id for child in children if child.name == "Bottom"),
    )

    # Drop the orientation label of the bottom socket, so it can't be named.
    set_node_attribute(matter_node, 2, 64, 0, [{"0": "id", "1": "2"}])
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        assert await hass.config_entries.async_reload(entry_id)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)
    orphan_entry = entity_registry.async_get(orphan.entity_id)
    assert orphan_entry is not None
    assert orphan_entry.device_id == parent.id


@pytest.mark.parametrize("node_fixture", ["lifx_switch_115"])
async def test_endpoint_child_devices_renamed_on_node_update(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test child devices are renamed when the names of a split group change.

    A child device is otherwise only renamed when one of its entities is added,
    which could leave siblings with names from different sources.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {
        "Channel 1",
        "Channel 2",
        "Channel 3",
        "Channel 4",
    }

    # E.g. a firmware update replaces the Common Number tags by positions.
    for endpoint_id, tags in (
        (41, (POSITION_TOP, POSITION_LEFT)),
        (42, (POSITION_TOP, POSITION_RIGHT)),
        (43, (POSITION_BOTTOM, POSITION_LEFT)),
        (44, (POSITION_BOTTOM, POSITION_RIGHT)),
    ):
        set_node_attribute(
            matter_node,
            endpoint_id,
            29,
            4,
            [{"0": None, "1": 8, "2": tag} for tag in tags],
        )
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {
        "Top left",
        "Top right",
        "Bottom left",
        "Bottom right",
    }


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_devices_collapsed_on_reload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a child device that collapsed while unloaded is pruned without a reload.

    The entities are created after the prune, so they already get the names of
    the node device.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    assert await hass.config_entries.async_unload(entry_id)
    matter_node.endpoints.pop(2)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        assert await hass.config_entries.async_setup(entry_id)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)
    state = hass.states.get("select.eve_energy_20ecn4101_top_power_on_behavior")
    assert state is not None
    assert state.name == "Eve Energy 20ECN4101 Power-on behavior (top)"


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
@pytest.mark.parametrize("attributes", [{"1/319486977/319422472": None}])
async def test_collapsed_with_new_entity_reloads_cleanly(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a node update that collapses a child and adds an entity reloads cleanly.

    The new entity is only created by the reload, not also by the node setup
    that schedules it, so its unique ID isn't added twice.
    """
    remove_endpoint(matter_client, matter_node, 2)
    set_node_attribute(matter_node, 1, 319486977, 319422472, 123.0)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.eve_energy_20ecn4101_voltage_top")
    assert state is not None
    assert state.state == "123.0"
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_collapsed_disabled_entities_dont_reload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test moving only disabled entities to the node device doesn't reload."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    for child in dr.async_entries_for_parent_device(device_registry, parent.id):
        for entity_entry in er.async_entries_for_device(entity_registry, child.id):
            entity_registry.async_update_entity(
                entity_entry.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        matter_node.endpoints.pop(2)
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_pruned_collapsed_child_preserves_disabled_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a disabled entity is migrated, not deleted, when its child collapses."""
    entity_registry.async_update_entity(
        "select.eve_energy_20ecn4101_top_power_on_behavior",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    # Collapse the top socket by removing its sibling, then re-run node setup.
    matter_node.endpoints.pop(2)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    migrated = entity_registry.async_get(
        "select.eve_energy_20ecn4101_top_power_on_behavior"
    )
    assert migrated is not None
    assert migrated.device_id == parent.id
    assert migrated.disabled_by is er.RegistryEntryDisabler.USER


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_pruned_user_disabled_child_keeps_entities_disabled(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities of a child device the user disabled stay disabled when moved."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    switch_entry = entity_registry.async_get("switch.eve_energy_20ecn4101_top")
    assert switch_entry is not None
    assert switch_entry.device_id is not None
    device_registry.async_update_child_device(
        switch_entry.device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()
    switch_entry = entity_registry.async_get("switch.eve_energy_20ecn4101_top")
    assert switch_entry is not None
    assert switch_entry.disabled_by is er.RegistryEntryDisabler.DEVICE

    matter_node.endpoints.pop(2)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    switch_entry = entity_registry.async_get("switch.eve_energy_20ecn4101_top")
    assert switch_entry is not None
    assert switch_entry.device_id == parent.id
    assert switch_entry.disabled_by is er.RegistryEntryDisabler.USER


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_pruned_disabled_entities_dont_reload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test moving only disabled entities to the node device doesn't reload."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    for child in dr.async_entries_for_parent_device(device_registry, parent.id):
        for entity_entry in er.async_entries_for_device(entity_registry, child.id):
            entity_registry.async_update_entity(
                entity_entry.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )

    # Drop the orientation label of the bottom socket, so it can't be named.
    set_node_attribute(matter_node, 2, 64, 0, [{"0": "id", "1": "2"}])
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    assert not dr.async_entries_for_parent_device(device_registry, parent.id)


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_device_readded_after_removal(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a split endpoint's entities are rediscovered after remove and re-add."""
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_top") is not None

    # Removing the endpoint deletes its child device and entities.
    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 1)
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_top") is None

    # Re-adding the endpoint rediscovers its entities instead of skipping them
    # until a reload.
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
    await hass.async_block_till_done()

    assert entity_registry.async_get("switch.eve_energy_20ecn4101_top") is not None


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
@pytest.mark.parametrize("attributes", [EVE_ENERGY_LIGHT_PART_ATTRIBUTES])
async def test_endpoint_child_device_with_part_removed_and_readded(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a split endpoint's parts are removed and re-added with it."""
    light_entity_id = "light.eve_energy_20ecn4101_top_light_3"
    assert entity_registry.async_get(light_entity_id) is not None

    remove_endpoint(matter_client, matter_node, 1)
    assert entity_registry.async_get(light_entity_id) is None

    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()
    matter_node.update(matter_node.node_data)
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
    await hass.async_block_till_done()

    switch_entry = entity_registry.async_get("switch.eve_energy_20ecn4101_top")
    assert switch_entry is not None
    light_entry = entity_registry.async_get(light_entity_id)
    assert light_entry is not None
    assert light_entry.device_id == switch_entry.device_id


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
@pytest.mark.parametrize("attributes", [EVE_ENERGY_LIGHT_PART_ATTRIBUTES])
async def test_endpoint_child_device_part_removed_first(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a split endpoint's part announced as removed first is removed."""
    light_entity_id = "light.eve_energy_20ecn4101_top_light_3"
    assert entity_registry.async_get(light_entity_id) is not None

    for endpoint_id in (3, 1):
        remove_endpoint(matter_client, matter_node, endpoint_id)
    assert entity_registry.async_get(light_entity_id) is None
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_top") is None


@pytest.mark.parametrize("node_fixture", ["wago_home_relay_6a"])
async def test_node_topology_entities_stay_on_node_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Node Topology power and energy entities stay off their split endpoint."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {"Channel 1", "Channel 2"}
    channel = next(child for child in children if child.name == "Channel 1")

    for entity_id in (
        "sensor.home_relay_6a_wi_fi_power",
        "sensor.home_relay_6a_wi_fi_energy",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.device_id == parent.id

    switch_entry = entity_registry.async_get("switch.home_relay_6a_wi_fi_channel_1")
    assert switch_entry is not None
    assert switch_entry.device_id == channel.id


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_node_device_cluster_entities_removed_with_endpoint(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Eve cluster entities stay on the node device and go with the endpoint."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    power_entity_id = "sensor.eve_energy_20ecn4101_power_top"
    power_entry = entity_registry.async_get(power_entity_id)
    assert power_entry is not None
    assert power_entry.device_id == parent.id

    remove_endpoint(matter_client, matter_node, 1)
    assert entity_registry.async_get(power_entity_id) is None
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    matter_node.update(matter_node.node_data)
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
    await hass.async_block_till_done()

    power_entry = entity_registry.async_get(power_entity_id)
    assert power_entry is not None
    assert power_entry.device_id == parent.id
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_node_device_cluster_entities_pruned_with_endpoint(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Eve cluster entities go with an endpoint that vanished while unloaded."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    assert entity_registry.async_get("sensor.eve_energy_20ecn4101_power_top")
    assert await hass.config_entries.async_unload(entry_id)
    matter_node.endpoints.pop(1)

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    for entity_id in (
        "sensor.eve_energy_20ecn4101_power_top",
        "switch.eve_energy_20ecn4101_child_lock_top",
        "switch.eve_energy_20ecn4101_top",
    ):
        assert entity_registry.async_get(entity_id) is None


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            **{
                f"2/319486977/{attribute_id}": value
                for path, value in load_and_parse_node_fixture("eve_energy_20ecn4101")[
                    "attributes"
                ].items()
                if path.startswith("1/319486977/")
                and (attribute_id := path.rsplit("/", 1)[1])
            },
            "2/29/1": [3, 4, 6, 29, 64, 319486977],
            "1/64/0": [{"0": "id", "1": "1"}],
            "2/64/0": [{"0": "id", "1": "2"}],
            # Name the outlets, so they split.
            "1/29/65532": 1,
            "2/29/65532": 1,
            "1/29/4": [{"0": None, "1": 7, "2": 1}],
            "2/29/4": [{"0": None, "1": 7, "2": 2}],
        }
    ],
)
async def test_node_device_cluster_entities_on_several_endpoints(
    hass: HomeAssistant,
    matter_node: MatterNode,
) -> None:
    """Test Eve cluster entities of several split endpoints keep endpoint suffixes."""
    names = {
        state.name
        for state in hass.states.async_all("sensor")
        if state.name.startswith("Eve Energy 20ECN4101 Power")
    }
    assert names == {
        "Eve Energy 20ECN4101 Power (1)",
        "Eve Energy 20ECN4101 Power (2)",
    }


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_device_readded_after_node_update(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test both sockets split again after one is removed and re-added.

    The client pops the endpoint after the ENDPOINT_REMOVED callbacks, and the
    server sends NODE_UPDATED after the removal and before ENDPOINT_ADDED.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 1)
    endpoint = matter_node.endpoints.pop(1)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    # The bottom socket no longer has a sibling, so it collapses onto the parent.
    bottom = entity_registry.async_get("switch.eve_energy_20ecn4101_bottom")
    assert bottom is not None
    assert bottom.device_id == parent.id

    matter_node.endpoints[1] = endpoint
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
    await hass.async_block_till_done()

    children = dr.async_entries_for_parent_device(device_registry, parent.id)
    assert {child.name for child in children} == {"Top", "Bottom"}
    for entity_id in (
        "switch.eve_energy_20ecn4101_top",
        "switch.eve_energy_20ecn4101_bottom",
    ):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.device_id in {child.id for child in children}


@pytest.mark.parametrize(
    ("node_fixture", "attributes", "endpoint_id"),
    [
        pytest.param("eve_energy_20ecn4101", {}, 1, id="split_endpoint"),
        pytest.param(
            "tapo_smart_wi_fi_power_strip",
            TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            7,
            id="power_topology",
        ),
    ],
)
async def test_endpoint_added_without_placement_change_does_not_reload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    endpoint_id: int,
) -> None:
    """Test adding an endpoint doesn't reload when all entities are in place."""
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        fire_endpoint_event(
            matter_client, EventType.ENDPOINT_ADDED, matter_node, endpoint_id
        )
        await hass.async_block_till_done()

    mock_reload.assert_not_called()


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_added_with_placement_change_reloads_once(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test re-adding a socket after its sibling collapsed reloads the entry once."""
    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 1)
    endpoint = matter_node.endpoints.pop(1)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()
    matter_node.endpoints[1] = endpoint

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        fire_node_updated_event(matter_client, matter_node)
        fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
        await hass.async_block_till_done()

    mock_reload.assert_called_once()


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_endpoint_child_devices_readded_after_consecutive_removal(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test both sockets are rediscovered after being removed one after the other.

    When the second socket is removed, it has no sibling left and no longer
    splits, but its entities are still removed with its child device.
    """
    endpoints = {}
    for endpoint_id in (1, 2):
        fire_endpoint_event(
            matter_client, EventType.ENDPOINT_REMOVED, matter_node, endpoint_id
        )
        endpoints[endpoint_id] = matter_node.endpoints.pop(endpoint_id)
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_top") is None
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_bottom") is None

    matter_node.endpoints.update(endpoints)
    for endpoint_id in (1, 2):
        fire_endpoint_event(
            matter_client, EventType.ENDPOINT_ADDED, matter_node, endpoint_id
        )
    await hass.async_block_till_done()

    assert entity_registry.async_get("switch.eve_energy_20ecn4101_top") is not None
    assert entity_registry.async_get("switch.eve_energy_20ecn4101_bottom") is not None


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_collapsed_endpoint_removed_keeps_node_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing an endpoint on the node device removes only its entities."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    for endpoint_id in (1, 2):
        fire_endpoint_event(
            matter_client, EventType.ENDPOINT_REMOVED, matter_node, endpoint_id
        )
        matter_node.endpoints.pop(endpoint_id)
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    assert entity_registry.async_get("switch.eve_energy_20ecn4101_bottom") is None
    assert device_registry.async_get(parent.id) is not None
    reboot_count = entity_registry.async_get("sensor.eve_energy_20ecn4101_reboot_count")
    assert reboot_count is not None
    assert reboot_count.device_id == parent.id


async def test_existing_endpoint_entities_move_to_child_devices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities registered on the node device move to their child device.

    Their entity IDs and customizations are kept, also for a disabled entity.
    """
    node = create_node_from_fixture("eve_energy_20ecn4101")
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "http://mock-matter-server-url"}
    )
    config_entry.add_to_hass(hass)
    parent = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={identifier_for(matter_client, node, 0)},
    )
    switch_entry = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        "00000000000004D2-00000000000000C7-MatterNodeDevice-1-MatterPlug-6-0",
        config_entry=config_entry,
        device_id=parent.id,
        suggested_object_id="eve_energy_20ecn4101_switch_1",
    )
    entity_registry.async_update_entity(switch_entry.entity_id, name="Kettle")
    power_entry = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "00000000000004D2-00000000000000C7-MatterNodeDevice-1-"
        "EveEnergySensorWatt-319486977-319422474",
        config_entry=config_entry,
        device_id=parent.id,
        suggested_object_id="eve_energy_20ecn4101_power_1",
    )
    child_lock_entry = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        "00000000000004D2-00000000000000C7-MatterNodeDevice-1-"
        "EveChildLock-319486977-319422481",
        config_entry=config_entry,
        device_id=parent.id,
        suggested_object_id="eve_energy_20ecn4101_child_lock_1",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    power_on_entry = entity_registry.async_get_or_create(
        "select",
        DOMAIN,
        "00000000000004D2-00000000000000C7-MatterNodeDevice-1-"
        "MatterStartUpOnOff-6-16387",
        config_entry=config_entry,
        device_id=parent.id,
        suggested_object_id="eve_energy_20ecn4101_power_on_behavior_1",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    matter_client.get_nodes.return_value = [node]
    matter_client.get_node.return_value = node

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    top = device_registry.async_get_child_device_by_identifier(
        (
            DOMAIN,
            f"{ID_TYPE_DEVICE_ID}_"
            f"{get_child_device_id(matter_client.server_info, node.endpoints[1])}",
        ),
        config_entry.entry_id,
    )
    assert top is not None
    assert top.parent_device_id == parent.id
    switch_entry = entity_registry.async_get(switch_entry.entity_id)
    assert switch_entry is not None
    assert switch_entry.entity_id == "switch.eve_energy_20ecn4101_switch_1"
    assert switch_entry.name == "Kettle"
    assert switch_entry.device_id == top.id
    power_on_entry = entity_registry.async_get(power_on_entry.entity_id)
    assert power_on_entry is not None
    assert power_on_entry.disabled_by is er.RegistryEntryDisabler.USER
    assert power_on_entry.device_id == top.id
    # The Eve cluster's entities cover the whole device and stay on it.
    power_entry = entity_registry.async_get(power_entry.entity_id)
    assert power_entry is not None
    assert power_entry.entity_id == "sensor.eve_energy_20ecn4101_power_1"
    assert power_entry.device_id == parent.id
    child_lock_entry = entity_registry.async_get(child_lock_entry.entity_id)
    assert child_lock_entry is not None
    assert child_lock_entry.disabled_by is er.RegistryEntryDisabler.USER
    assert child_lock_entry.device_id == parent.id


async def test_device_automation_follows_entity_to_child_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device automation set up on the bridged device keeps working.

    The outlet switch moves to a child device, but device triggers and
    actions run on the entity's registry ID.
    """
    node = create_node_from_fixture(
        "mock_composed_bridge", MOCK_COMPOSED_BRIDGE_OUTLETS
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "http://mock-matter-server-url"}
    )
    config_entry.add_to_hass(hass)
    bridged_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={identifier_for(matter_client, node, 2)},
    )
    switch_entry = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"{get_device_id(matter_client.server_info, node.endpoints[3])}"
        "-3-MatterPlug-6-0",
        config_entry=config_entry,
        device_id=bridged_device.id,
        suggested_object_id="kitchen_plug_switch_1",
    )
    matter_client.get_nodes.return_value = [node]
    matter_client.get_node.return_value = node
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    switch_entry = entity_registry.async_get(switch_entry.entity_id)
    assert switch_entry is not None
    child_device_id = get_child_device_id(matter_client.server_info, node.endpoints[3])
    outlet_child = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{child_device_id}"), config_entry.entry_id
    )
    assert outlet_child is not None
    assert outlet_child.parent_device_id == bridged_device.id
    assert switch_entry.device_id == outlet_child.id

    calls: list[ServiceCall] = async_mock_service(hass, "test", "automation")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "triggers": {
                    "platform": "device",
                    "domain": "switch",
                    "device_id": bridged_device.id,
                    "entity_id": switch_entry.id,
                    "type": "turned_on",
                },
                "actions": [
                    {"action": "test.automation"},
                    {
                        "domain": "switch",
                        "device_id": bridged_device.id,
                        "entity_id": switch_entry.id,
                        "type": "turn_off",
                    },
                ],
            }
        },
    )
    await hass.async_block_till_done()

    await set_node_attribute_and_notify(
        hass, matter_client, node, endpoint=3, cluster_id=6, attribute_id=0, value=True
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args.kwargs["endpoint_id"] == 3


TAPO_STRIP_SWITCH_1 = "switch.smart_wi_fi_power_strip_channel_1"
TAPO_STRIP_POWER_1 = "sensor.smart_wi_fi_power_strip_channel_1_power"


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_entities_on_measured_child_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a measurement endpoint's entities join the child of the outlet it measures.

    Each outlet (endpoints 1 to 6) of the power strip has an Electrical Sensor
    endpoint (7 to 12) whose Power Topology lists only that outlet.
    """
    switch_entry = entity_registry.async_get(TAPO_STRIP_SWITCH_1)
    assert switch_entry is not None
    child = device_registry.async_get(switch_entry.device_id)
    assert isinstance(child, dr.ChildDeviceEntry)
    child_device_id = get_child_device_id(
        matter_client.server_info, matter_node.endpoints[1]
    )
    assert (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{child_device_id}") in child.identifiers

    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == child.id
    # The unique ID still refers to the measurement endpoint.
    assert power_entry.unique_id.startswith(
        f"{get_device_id(matter_client.server_info, matter_node.endpoints[7])}-7-"
    )
    # No endpoint suffix, as the child device names the outlet.
    assert power_entry.original_name == "Power"


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_endpoint_removed_and_readded(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a measurement endpoint removes only its own entities."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 7)
    endpoint = matter_node.endpoints.pop(7)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    assert entity_registry.async_get(TAPO_STRIP_POWER_1) is None
    # The outlet, its child device and the node device are untouched.
    switch_entry = entity_registry.async_get(TAPO_STRIP_SWITCH_1)
    assert switch_entry is not None
    assert device_registry.async_get(switch_entry.device_id) is not None
    assert device_registry.async_get(parent.id) is not None
    assert len(dr.async_entries_for_parent_device(device_registry, parent.id)) == 6

    matter_node.endpoints[7] = endpoint
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 7)
    await hass.async_block_till_done()

    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == switch_entry.device_id


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_measured_endpoint_removed_and_readded(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the measurement entities follow their outlet when it returns."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    # Removing the outlet removes its child device, but the measurement entities
    # stay and move to the node device, also without a later node update.
    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 1)
    assert entity_registry.async_get(TAPO_STRIP_SWITCH_1) is None
    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == parent.id

    endpoint = matter_node.endpoints.pop(1)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == parent.id

    matter_node.endpoints[1] = endpoint
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
    await hass.async_block_till_done()

    switch_entry = entity_registry.async_get(TAPO_STRIP_SWITCH_1)
    assert switch_entry is not None
    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == switch_entry.device_id


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_entities_rediscovered_when_outlet_gone(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test measurement entities return on the node device when their outlet is gone.

    The outlet's child device is pruned with the measurement entities, which are
    then rediscovered in the same node setup.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    matter_node.endpoints.pop(2)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    power_entry = entity_registry.async_get(
        "sensor.smart_wi_fi_power_strip_channel_2_power"
    )
    assert power_entry is not None
    assert power_entry.device_id == parent.id


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_entities_follow_collapsed_child(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test measurement entities move back to the node device with their outlet."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None

    # Drop the other outlets so outlet 1 no longer splits.
    for endpoint_id in range(2, 7):
        matter_node.endpoints.pop(endpoint_id)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    assert not dr.async_entries_for_parent_device(device_registry, parent.id)
    for entity_id in (TAPO_STRIP_SWITCH_1, TAPO_STRIP_POWER_1):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.device_id == parent.id


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_entities_renamed_when_outlet_removed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test measurement entities moved off a removed outlet's child are renamed.

    They were created on the child device without a name suffix, so the entry is
    reloaded to recreate them with the suffixes of the node device.
    """
    for endpoint_id in (1, 2):
        remove_endpoint(matter_client, matter_node, endpoint_id)
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    for entity_id, name in (
        (TAPO_STRIP_POWER_1, "Smart Wi-Fi Power Strip Power (7)"),
        (
            "sensor.smart_wi_fi_power_strip_channel_2_power",
            "Smart Wi-Fi Power Strip Power (8)",
        ),
    ):
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.name == name


@pytest.mark.parametrize("node_fixture", ["eve_energy_20ecn4101"])
async def test_collapsed_endpoint_entities_renamed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the entities of an endpoint that stops splitting get its label."""
    remove_endpoint(matter_client, matter_node, 1)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    state = hass.states.get("select.eve_energy_20ecn4101_bottom_power_on_behavior")
    assert state is not None
    assert state.name == "Eve Energy 20ECN4101 Power-on behavior (bottom)"


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_outlet_readded_before_node_update(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test measurement entities return to an outlet that comes back at once.

    The server sends one node update for both changes, and ENDPOINT_ADDED after
    it, so the node update already has the outlet again.
    """
    remove_endpoint(matter_client, matter_node, 1)
    matter_node.update(matter_node.node_data)
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 1)
    await hass.async_block_till_done()

    switch_entry = entity_registry.async_get(TAPO_STRIP_SWITCH_1)
    assert switch_entry is not None
    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == switch_entry.device_id


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_disabled_entities_moved_dont_reload(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test moving only disabled measurement entities off an outlet doesn't reload."""
    unique_id_prefix = (
        f"{get_device_id(matter_client.server_info, matter_node.endpoints[7])}-7-"
    )
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    for entity_entry in er.async_entries_for_config_entry(entity_registry, entry_id):
        if entity_entry.unique_id.startswith(unique_id_prefix):
            entity_registry.async_update_entity(
                entity_entry.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        remove_endpoint(matter_client, matter_node, 1)
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.disabled_by is er.RegistryEntryDisabler.USER


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_user_disabled_outlet_removed(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test measurement entities of a removed outlet the user disabled stay disabled."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    switch_entry = entity_registry.async_get(TAPO_STRIP_SWITCH_1)
    assert switch_entry is not None
    assert switch_entry.device_id is not None
    device_registry.async_update_child_device(
        switch_entry.device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()

    remove_endpoint(matter_client, matter_node, 1)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    power_entry = entity_registry.async_get(TAPO_STRIP_POWER_1)
    assert power_entry is not None
    assert power_entry.device_id == parent.id
    assert power_entry.disabled_by is er.RegistryEntryDisabler.USER


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_user_disabled_outlet_gone(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test measurement entities of a gone outlet the user disabled stay disabled.

    The outlet's child device is pruned with its entities, and the measurement
    entities are restored on the node device.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    power_entity_id = "sensor.smart_wi_fi_power_strip_channel_2_power"
    power_entry = entity_registry.async_get(power_entity_id)
    assert power_entry is not None
    assert power_entry.device_id is not None
    device_registry.async_update_child_device(
        power_entry.device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()

    matter_node.endpoints.pop(2)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    power_entry = entity_registry.async_get(power_entity_id)
    assert power_entry is not None
    assert power_entry.device_id == parent.id
    assert power_entry.disabled_by is er.RegistryEntryDisabler.USER


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_endpoint_gone_while_unloaded(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities of a gone measurement endpoint aren't moved to the node device.

    Outlet 1 stops splitting and its measurement endpoint 7 is gone when the
    config entry is set up again.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    parent = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert parent is not None
    assert entity_registry.async_get(TAPO_STRIP_POWER_1) is not None

    for endpoint_id in (*range(2, 7), 7):
        matter_node.endpoints.pop(endpoint_id)
    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()

    assert not dr.async_entries_for_parent_device(device_registry, parent.id)
    assert entity_registry.async_get(TAPO_STRIP_POWER_1) is None
    switch_entry = entity_registry.async_get(TAPO_STRIP_SWITCH_1)
    assert switch_entry is not None
    assert switch_entry.device_id == parent.id


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            **MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS,
            "6/29/1": [29, 156, 1026],
            "6/1026/0": 2100,
        }
    ],
)
async def test_power_topology_part_gone_while_unloaded_on_bridge(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities of a gone measurement part aren't moved to the bridged device.

    Outlet 3 stops splitting and its measurement part 6 is gone when the config
    entry is set up again.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridged_device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 2), entry_id
    )
    assert bridged_device is not None
    outlet_child = device_registry.async_get_child_device_by_identifier(
        (
            DOMAIN,
            f"{ID_TYPE_DEVICE_ID}_"
            f"{get_child_device_id(matter_client.server_info, matter_node.endpoints[3])}",
        ),
        entry_id,
    )
    assert outlet_child is not None
    part_prefix = (
        f"{get_device_id(matter_client.server_info, matter_node.endpoints[6])}-6-"
    )
    outlet_prefix = (
        f"{get_device_id(matter_client.server_info, matter_node.endpoints[3])}-3-"
    )
    part_entries = [
        entry
        for entry in er.async_entries_for_device(entity_registry, outlet_child.id)
        if entry.unique_id.startswith(part_prefix)
    ]
    assert part_entries

    assert await hass.config_entries.async_unload(entry_id)
    for endpoint_id in (4, 5, 6):
        matter_node.endpoints.pop(endpoint_id)
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    assert not dr.async_entries_for_parent_device(device_registry, bridged_device.id)
    for entry in part_entries:
        assert entity_registry.async_get(entry.entity_id) is None
    outlet_entries = [
        entry
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
        if entry.unique_id.startswith(outlet_prefix)
    ]
    assert outlet_entries
    assert all(entry.device_id == bridged_device.id for entry in outlet_entries)


@pytest.mark.parametrize("node_fixture", ["tapo_smart_wi_fi_power_strip"])
@pytest.mark.parametrize("attributes", [TAPO_STRIP_NUMBER_TAG_ATTRIBUTES])
async def test_power_topology_outlet_removed_with_measurement_endpoint(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing an outlet with its measurement endpoint doesn't reload."""
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        for endpoint_id in (1, 7):
            remove_endpoint(matter_client, matter_node, endpoint_id)
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    assert entity_registry.async_get(TAPO_STRIP_SWITCH_1) is None
    assert entity_registry.async_get(TAPO_STRIP_POWER_1) is None


@pytest.mark.usefixtures("matter_node")
@pytest.mark.skip("Waiting for a new test fixture")
@pytest.mark.parametrize("node_fixture", ["fake_bridge_two_light"])
async def test_device_registry_bridge(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test bridge devices are set up correctly with via_device."""
    # Validate bridge
    bridge_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "mock-hub-id"), hass.config_entries.async_entries(DOMAIN)[0].entry_id
    )
    assert bridge_entry is not None

    assert bridge_entry.name == "My Mock Bridge"
    assert bridge_entry.manufacturer == "Mock Vendor"
    assert bridge_entry.model == "Mock Bridge"
    assert bridge_entry.hw_version == "TEST_VERSION"
    assert bridge_entry.sw_version == "123.4.5"

    # Device 1
    device1_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "mock-id-kitchen-ceiling"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert device1_entry is not None

    assert device1_entry.via_device_id == bridge_entry.id
    assert device1_entry.name == "Kitchen Ceiling"
    assert device1_entry.manufacturer == "Mock Vendor"
    assert device1_entry.model == "Mock Light"
    assert device1_entry.hw_version is None
    assert device1_entry.sw_version == "67.8.9"

    # Device 2
    device2_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "mock-id-living-room-ceiling"),
        hass.config_entries.async_entries(DOMAIN)[0].entry_id,
    )
    assert device2_entry is not None

    assert device2_entry.via_device_id == bridge_entry.id
    assert device2_entry.name == "Living Room Ceiling"
    assert device2_entry.manufacturer == "Mock Vendor"
    assert device2_entry.model == "Mock Light"
    assert device2_entry.hw_version is None
    assert device2_entry.sw_version == "1.49.1"


@pytest.mark.usefixtures("integration")
async def test_node_added_subscription(
    hass: HomeAssistant,
    matter_client: MagicMock,
) -> None:
    """Test subscription to new devices work."""
    assert matter_client.subscribe_events.call_count == 5
    assert (
        matter_client.subscribe_events.call_args.kwargs["event_filter"]
        == EventType.NODE_UPDATED
    )

    node_added_callback = matter_client.subscribe_events.call_args.kwargs["callback"]
    node = create_node_from_fixture("mock_onoff_light")

    entity_state = hass.states.get("light.mock_onoff_light")
    assert not entity_state

    node_added_callback(EventType.NODE_ADDED, node)
    await hass.async_block_till_done()

    entity_state = hass.states.get("light.mock_onoff_light")
    assert entity_state


async def test_endpoint_added_sets_up_bridge_before_child(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    integration: MockConfigEntry,
) -> None:
    """Test a bridged child endpoint resolves via_device_id set up out of order.

    The bridge device (endpoint 0) must be registered before a bridged child
    endpoint, even if the child's ENDPOINT_ADDED event is the only one that
    arrives (the bridge itself was never separately set up).
    """
    node = create_node_from_fixture("atios_knx_bridge")
    matter_client.get_node.return_value = node

    assert (
        device_registry.async_get_device_by_identifier(
            identifier_for(matter_client, node, 0), integration.entry_id
        )
        is None
    )

    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, node, 29)
    await hass.async_block_till_done()

    bridge_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, node, 0), integration.entry_id
    )
    assert bridge_entry is not None

    child_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, node, 29), integration.entry_id
    )
    assert child_entry is not None
    assert child_entry.via_device_id == bridge_entry.id


async def test_setup_node_sorts_bridge_before_child(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test initial node setup registers the bridge before a bridged child.

    Endpoints must be processed in endpoint-id order on the startup path
    (`_setup_node`), even when the bridged child endpoint precedes endpoint 0
    in the node's raw endpoint order, otherwise resolving the child's
    via_device_id would raise.
    """
    node = create_node_from_fixture("atios_knx_bridge")
    node.endpoints = {
        endpoint_id: node.endpoints[endpoint_id] for endpoint_id in (29, 1, 0)
    }

    matter_client.get_nodes.return_value = [node]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    bridge_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, node, 0), config_entry.entry_id
    )
    assert bridge_entry is not None

    child_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, node, 29), config_entry.entry_id
    )
    assert child_entry is not None
    assert child_entry.via_device_id == bridge_entry.id


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
async def test_device_registry_composed_bridged_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a composed device behind a bridge creates a single device entry.

    All endpoints of the composed device (the `BridgedNode` parent endpoint 2 and
    its part endpoints 3 and 4) must resolve to the same device entry, derived
    from the compose parent.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridge_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert bridge_entry is not None
    assert bridge_entry.name == "Mock Bridge"

    # the part endpoints 3 and 4 are represented by the device of their compose parent
    identifier = identifier_for(matter_client, matter_node, 2)
    assert identifier_for(matter_client, matter_node, 3) == identifier
    assert identifier_for(matter_client, matter_node, 4) == identifier

    device_entry = device_registry.async_get_device_by_identifier(identifier, entry_id)
    assert device_entry is not None
    assert device_entry.id != bridge_entry.id
    assert device_entry.via_device_id == bridge_entry.id
    assert device_entry.name == "Kitchen Plug"
    assert device_entry.model == "Mock Bridged Plug"
    assert device_entry.serial_number == "MBP-5678"

    assert len(device_registry.devices) == 2
    assert hass.states.get("switch.kitchen_plug")
    assert hass.states.get("sensor.kitchen_plug_temperature_4")


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
async def test_composed_bridged_device_child_endpoint_added(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a part endpoint of a composed bridged device keeps the via_device."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridge_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert bridge_entry is not None

    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 3)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 3), entry_id
    )
    assert device_entry is not None
    assert device_entry.via_device_id == bridge_entry.id


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
async def test_composed_bridged_device_endpoint_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the device of a composed bridged device is removed with its parent.

    Removing a single part endpoint must not remove the device entry that the
    other endpoints of the composed device are still represented by.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    identifier = identifier_for(matter_client, matter_node, 2)

    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 3)
    await hass.async_block_till_done()
    assert (
        device_registry.async_get_device_by_identifier(identifier, entry_id) is not None
    )

    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 2)
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier(identifier, entry_id) is None


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize("attributes", [MOCK_COMPOSED_BRIDGE_PHASE_SENSORS])
async def test_composed_child_device_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test removing a composed endpoint split into its own child device.

    A phase sensor composed under a bridged Electrical Meter (e.g. a Shelly
    Pro 3EM behind a Matter bridge) splits into its own child device. Removing
    it must remove only that child device, not its sibling's, and not the
    bridged device the phase sensors are composed under.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridged_device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 2), entry_id
    )
    assert bridged_device is not None
    children = dr.async_entries_for_parent_device(device_registry, bridged_device.id)
    assert {child.name for child in children} == {"Phase 1", "Phase 2", "Phase 3"}

    fire_endpoint_event(matter_client, EventType.ENDPOINT_REMOVED, matter_node, 4)
    await hass.async_block_till_done()

    children = dr.async_entries_for_parent_device(device_registry, bridged_device.id)
    assert {child.name for child in children} == {"Phase 2", "Phase 3"}
    assert (
        device_registry.async_get_device_by_identifier(
            identifier_for(matter_client, matter_node, 2), entry_id
        )
        is not None
    )


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize("attributes", [MOCK_COMPOSED_BRIDGE_PHASE_SENSORS])
async def test_node_removed_removes_composed_child_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test removing the node removes its composed phase sensor child devices."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridged_device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 2), entry_id
    )
    assert bridged_device is not None
    assert (
        len(dr.async_entries_for_parent_device(device_registry, bridged_device.id)) == 3
    )

    fire_node_removed_event(matter_client, matter_node)

    assert (
        device_registry.async_get_device_by_identifier(
            identifier_for(matter_client, matter_node, 2), entry_id
        )
        is None
    )
    for endpoint_id in (4, 5, 6):
        child_device_id = get_child_device_id(
            matter_client.server_info, matter_node.endpoints[endpoint_id]
        )
        assert (
            device_registry.async_get_child_device_by_identifier(
                (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{child_device_id}"), entry_id
            )
            is None
        )


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize("attributes", [MOCK_COMPOSED_BRIDGE_PHASE_SENSORS])
async def test_composed_child_devices_pruned_on_bridge(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test composed child devices on a bridge are pruned when they stop splitting.

    Before, pruning only looked at the children of the node (bridge) device, so
    a composed part's child device, parented to its compose parent's bridged
    device, was never found and stayed behind with its now-orphaned entities.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridged_device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 2), entry_id
    )
    assert bridged_device is not None
    children = dr.async_entries_for_parent_device(device_registry, bridged_device.id)
    assert {child.name for child in children} == {"Phase 1", "Phase 2", "Phase 3"}
    unique_ids_before = {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
    }

    # Drop the third phase sensor's tag, so the group can no longer be named.
    set_node_attribute(matter_node, 6, 29, 4, [])
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    assert not dr.async_entries_for_parent_device(device_registry, bridged_device.id)
    assert bridged_device is not None
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
    } == unique_ids_before
    for endpoint_id in (4, 5, 6):
        prefix = (
            f"{get_device_id(matter_client.server_info, matter_node.endpoints[endpoint_id])}"
            f"-{endpoint_id}-"
        )
        matching = [
            entry
            for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
            if entry.unique_id.startswith(prefix)
        ]
        assert matching
        assert all(entry.device_id == bridged_device.id for entry in matching)


@pytest.mark.parametrize(
    ("node_fixture", "attributes", "endpoint_id", "child_count"),
    [
        pytest.param("shelly_pro_3em", None, 464, 4, id="bridged_meter"),
        pytest.param(
            "tapo_smart_wi_fi_power_strip",
            TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            0,
            6,
            id="node_device",
        ),
    ],
)
async def test_child_devices_kept_for_nodes_sharing_serial_number(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    node_fixture: str,
    attributes: dict[str, Any] | None,
    endpoint_id: int,
    child_count: int,
) -> None:
    """Test nodes with the same serial number keep their own child devices."""
    node = create_node_from_fixture(node_fixture, attributes)
    other_node = create_node_from_fixture(node_fixture, attributes)
    other_node.node_data.node_id = 9999
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "http://mock-matter-server-url"}
    )
    config_entry.add_to_hass(hass)
    matter_client.get_nodes.return_value = [node, other_node]
    matter_client.get_node.side_effect = {
        node.node_id: node,
        other_node.node_id: other_node,
    }.__getitem__
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    parent_ids: set[str] = set()
    child_ids: dict[str, set[str]] = {}
    for parent_node in (node, other_node):
        parent_device = device_registry.async_get_device_by_identifier(
            identifier_for(matter_client, parent_node, endpoint_id),
            config_entry.entry_id,
        )
        assert parent_device is not None
        parent_ids.add(parent_device.id)
        child_ids[parent_device.id] = {
            child.id
            for child in dr.async_entries_for_parent_device(
                device_registry, parent_device.id
            )
        }
        assert len(child_ids[parent_device.id]) == child_count
    assert len(parent_ids) == 2
    entity_devices = {
        entry.entity_id: entry.device_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
    }

    for updated_node in (node, other_node):
        fire_node_updated_event(matter_client, updated_node)
        await hass.async_block_till_done()

        assert {
            parent_id: {
                child.id
                for child in dr.async_entries_for_parent_device(
                    device_registry, parent_id
                )
            }
            for parent_id in parent_ids
        } == child_ids
        assert {
            entry.entity_id: entry.device_id
            for entry in er.async_entries_for_config_entry(
                entity_registry, config_entry.entry_id
            )
        } == entity_devices


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "4/29/0": [{"0": 1296, "1": 1}],
            "4/29/4": [{"0": None, "1": 10, "2": 2}],
        }
    ],
)
async def test_placement_change_on_bridge_reloads(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a composed part on a bridge that starts to split reloads.

    Changing the type and tag of a sibling part makes the group splittable, so
    the entities already created on the bridged device must be recreated on
    their new child devices.
    """
    # A device type change only takes effect through a full endpoint snapshot.
    matter_node.node_data.attributes["5/29/0"] = [{"0": 1296, "1": 1}]
    matter_node.node_data.attributes["5/29/4"] = [{"0": None, "1": 10, "2": 3}]
    matter_node.update(matter_node.node_data)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        fire_node_updated_event(matter_client, matter_node)
        await hass.async_block_till_done()

    mock_reload.assert_called_once()


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
async def test_bridged_device_gone_while_unloaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a bridged device removed while not loaded is removed on setup."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridge_identifier = identifier_for(matter_client, matter_node, 0)
    identifier = identifier_for(matter_client, matter_node, 2)
    device = device_registry.async_get_device_by_identifier(identifier, entry_id)
    assert device is not None
    assert er.async_entries_for_device(entity_registry, device.id)

    assert await hass.config_entries.async_unload(entry_id)
    matter_node._remove_endpoint(2)
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(identifier, entry_id) is None
    assert not er.async_entries_for_device(
        entity_registry, device.id, include_disabled_entities=True
    )
    assert device_registry.async_get_device_by_identifier(bridge_identifier, entry_id)


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
async def test_bridged_device_gone_from_unavailable_node(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a gone bridged device is kept until its bridge is available."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    identifier = identifier_for(matter_client, matter_node, 2)

    assert await hass.config_entries.async_unload(entry_id)
    matter_node._remove_endpoint(2)
    matter_node.node_data.available = False
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier(identifier, entry_id)

    matter_node.node_data.available = True
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()
    assert device_registry.async_get_device_by_identifier(identifier, entry_id) is None


@pytest.mark.parametrize(
    ("node_fixture", "endpoint_id", "child_count"),
    [
        pytest.param("mock_composed_bridge", 2, 0, id="no_child_devices"),
        pytest.param("shelly_pro_3em", 463, 4, id="child_devices"),
    ],
)
async def test_bridged_device_gone_from_one_of_two_bridges_while_unloaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    node_fixture: str,
    endpoint_id: int,
    child_count: int,
) -> None:
    """Test only the device of the bridge that stops exposing it is removed."""
    node = create_node_from_fixture(node_fixture)
    other_node = create_node_from_fixture(node_fixture, {"0/40/15": "other"})
    other_node.node_data.node_id = 9999
    matter_client.get_nodes.return_value = [node, other_node]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)
    entry_id = config_entry.entry_id
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, node, endpoint_id), entry_id
    )
    other_device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, other_node, endpoint_id), entry_id
    )
    assert device is not None
    assert other_device is not None
    assert device.id != other_device.id
    child_ids, other_child_ids = (
        {
            child.id
            for child in dr.async_entries_for_parent_device(device_registry, parent_id)
        }
        for parent_id in (device.id, other_device.id)
    )
    assert len(child_ids) == len(other_child_ids) == child_count
    prefix, other_prefix = (
        f"{get_device_id(matter_client.server_info, bridge.endpoints[endpoint_id])}-"
        for bridge in (node, other_node)
    )
    unique_ids = {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
    }
    assert any(unique_id.startswith(prefix) for unique_id in unique_ids)
    assert any(unique_id.startswith(other_prefix) for unique_id in unique_ids)

    assert await hass.config_entries.async_unload(entry_id)
    other_node._remove_endpoint(endpoint_id)
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is not None
    assert device_registry.async_get(other_device.id) is None
    assert {
        child.id
        for child in dr.async_entries_for_parent_device(device_registry, device.id)
    } == child_ids
    assert all(device_registry.async_get(child) is None for child in other_child_ids)
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(entity_registry, entry_id)
    } == {
        unique_id for unique_id in unique_ids if not unique_id.startswith(other_prefix)
    }


async def test_bridged_device_endpoint_changed_while_unloaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    label_registry: lr.LabelRegistry,
    matter_client: MagicMock,
) -> None:
    """Test a bridged device that got a new endpoint ID gets a new device entry."""
    node = create_node_from_fixture("atios_knx_bridge", {"29/57/15": "bridged"})
    matter_client.get_nodes.return_value = [node]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)
    entry_id = config_entry.entry_id
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    entity_id = "sensor.electricity_monitor_ac_power"
    assert hass.states.get(entity_id)
    identifier = identifier_for(matter_client, node, 29)
    device = device_registry.async_get_device_by_identifier(identifier, entry_id)
    assert device is not None
    label = label_registry.async_create("Meter")
    device_registry.async_update_device(device.id, labels={label.label_id})

    assert await hass.config_entries.async_unload(entry_id)
    node.node_data.attributes = {
        f"129/{path.removeprefix('29/')}" if path.startswith("29/") else path: value
        for path, value in node.node_data.attributes.items()
    }
    for parts_list_path in ("0/29/3", "1/29/3"):
        node.node_data.attributes[parts_list_path] = [
            129 if endpoint_id == 29 else endpoint_id
            for endpoint_id in node.node_data.attributes[parts_list_path]
        ]
    new_node = MatterNode(node.node_data)
    matter_client.get_nodes.return_value = [new_node]
    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    updated_device = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, new_node, 129), entry_id
    )
    assert updated_device is not None
    assert updated_device.id != device.id
    assert not updated_device.labels
    assert device_registry.async_get(device.id) is None
    assert hass.states.get(entity_id)
    assert hass.states.get(f"{entity_id}_2") is None


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize(
    "removed_endpoint_ids",
    [
        pytest.param((4, 3, 2), id="parts_first"),
        pytest.param((2,), id="parent_only"),
    ],
)
async def test_bridged_device_readded_after_removal(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
    removed_endpoint_ids: tuple[int, ...],
) -> None:
    """Test a bridged device's entities are rediscovered after remove and re-add.

    The server announces the removal of the parts before their parent's.
    """
    for endpoint_id in removed_endpoint_ids:
        remove_endpoint(matter_client, matter_node, endpoint_id)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()
    assert entity_registry.async_get("switch.kitchen_plug") is None
    assert entity_registry.async_get("sensor.kitchen_plug_temperature_4") is None

    matter_node.update(matter_node.node_data)
    fire_node_updated_event(matter_client, matter_node)
    for endpoint_id in (2, 3, 4):
        fire_endpoint_event(
            matter_client, EventType.ENDPOINT_ADDED, matter_node, endpoint_id
        )
    await hass.async_block_till_done()

    assert entity_registry.async_get("switch.kitchen_plug") is not None
    assert entity_registry.async_get("sensor.kitchen_plug_temperature_4") is not None


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
async def test_bridged_device_part_removed_and_readded(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a part of a bridged device is removed and re-added on its own."""
    remove_endpoint(matter_client, matter_node, 3)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()
    assert entity_registry.async_get("switch.kitchen_plug") is None
    assert entity_registry.async_get("sensor.kitchen_plug_temperature_4") is not None

    matter_node.update(matter_node.node_data)
    fire_node_updated_event(matter_client, matter_node)
    fire_endpoint_event(matter_client, EventType.ENDPOINT_ADDED, matter_node, 3)
    await hass.async_block_till_done()

    assert entity_registry.async_get("switch.kitchen_plug") is not None
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize("attributes", [{"3/29/3": [4]}])
async def test_bridged_device_nested_part_readded_after_removal(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a part below another part is rediscovered after remove and re-add.

    Here the part is announced before its own part, which the client then drops
    with it.
    """
    assert matter_node.get_closest_compose_parent(4) == matter_node.endpoints[3]
    for endpoint_id in (3, 4, 2):
        remove_endpoint(matter_client, matter_node, endpoint_id)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()
    assert entity_registry.async_get("sensor.kitchen_plug_temperature_4") is None

    matter_node.update(matter_node.node_data)
    fire_node_updated_event(matter_client, matter_node)
    for endpoint_id in (2, 3, 4):
        fire_endpoint_event(
            matter_client, EventType.ENDPOINT_ADDED, matter_node, endpoint_id
        )
    await hass.async_block_till_done()

    assert entity_registry.async_get("switch.kitchen_plug") is not None
    assert entity_registry.async_get("sensor.kitchen_plug_temperature_4") is not None


@pytest.mark.parametrize("node_fixture", ["mock_air_purifier"])
async def test_composed_parts_removed_before_parent(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the parts of a composed device are removed when announced first."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    for endpoint_id in (2, 3, 4, 5, 1):
        remove_endpoint(matter_client, matter_node, endpoint_id)
    fire_node_updated_event(matter_client, matter_node)
    await hass.async_block_till_done()

    assert entity_registry.async_get("climate.mock_air_purifier") is None
    assert entity_registry.async_get("sensor.mock_air_purifier_temperature") is None
    # Only the root endpoint's entities are left.
    root_prefix = (
        f"{get_device_id(matter_client.server_info, matter_node.endpoints[0])}-0-"
    )
    for entity_entry in er.async_entries_for_config_entry(entity_registry, entry_id):
        assert entity_entry.unique_id.startswith(root_prefix)
    assert entity_registry.async_get("update.mock_air_purifier_firmware") is not None


async def test_migrate_unique_id_for_part_nested_below_another_part(
    hass: HomeAssistant,
    matter_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the unique_id of a part nested below another part is migrated.

    `get_compose_parent()` resolves to the top of a composition instead of the
    closest parent, so a part nested below another part of a bridge (here,
    endpoint 4 nested below endpoint 3, itself below the `BridgedNode` endpoint 2)
    gets a `-2-4-` unique_id postfix instead of the `-MatterNodeDevice-4-` postfix
    it got before. An existing entity registry entry using the old unique_id must
    be renamed to the new one so it is not orphaned.
    """
    node = create_node_from_fixture("mock_composed_bridge", {"3/29/3": [4]})
    matter_client.get_nodes.return_value = [node]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)

    legacy_entry = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "00000000000004D2-0000000000000063-MatterNodeDevice-4-TemperatureSensor-1026-0",
        config_entry=config_entry,
        suggested_object_id="nested_part_temperature",
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    migrated_entry = entity_registry.async_get(legacy_entry.entity_id)
    assert migrated_entry is not None
    assert (
        migrated_entry.unique_id
        == "00000000000004D2-0000000000000063-2-4-TemperatureSensor-1026-0"
    )
    assert hass.states.get(legacy_entry.entity_id) is not None


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["atios_knx_bridge"])
@pytest.mark.parametrize(
    "attributes", [{"29/57/15": "glg5mxh"}], ids=["bridge_serial_number"]
)
async def test_device_registry_bridged_device_with_bridge_serial_number(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a bridged device reporting the serial number of the bridge itself."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridge_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000003E-MatterNodeDevice"),
        entry_id,
    )
    assert bridge_entry is not None
    assert bridge_entry.serial_number == "glg5mxh"

    bridged_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000003E-29"), entry_id
    )
    assert bridged_entry is not None
    assert bridged_entry.id != bridge_entry.id
    assert bridged_entry.via_device_id == bridge_entry.id
    assert bridged_entry.serial_number is None


async def test_device_registry_bridged_device_merged_into_bridge(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a bridged device that was merged into the bridge's device is split off.

    A bridged device reporting the serial number of the bridge used to be merged
    into the bridge's device entry, which keeps resolving to it through the
    identifier that is left behind there.
    """
    node = create_node_from_fixture("atios_knx_bridge", {"29/57/15": "glg5mxh"})
    matter_client.get_nodes.return_value = [node]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)

    merged_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={
            (DOMAIN, "deviceid_00000000000004D2-000000000000003E-MatterNodeDevice"),
            (DOMAIN, "deviceid_00000000000004D2-000000000000003E-29"),
            (DOMAIN, "serial_glg5mxh"),
        },
    )
    entity_entry = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "00000000000004D2-000000000000003E-29-29-ElectricalPowerMeasurementWatt-144-8",
        config_entry=config_entry,
        device_id=merged_entry.id,
        suggested_object_id="electricity_monitor_ac_power",
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    bridge_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000003E-MatterNodeDevice"),
        config_entry.entry_id,
    )
    assert bridge_entry is not None
    assert bridge_entry.id == merged_entry.id
    assert (DOMAIN, "serial_glg5mxh") not in bridge_entry.identifiers

    bridged_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000003E-29"), config_entry.entry_id
    )
    assert bridged_entry is not None
    assert bridged_entry.id != bridge_entry.id
    assert bridged_entry.via_device_id == bridge_entry.id
    assert hass.states.get("sensor.electricity_monitor_ac_power")

    # the entities of the bridged device move to the device it is split off into
    assert (
        entity_registry.async_get(entity_entry.entity_id).device_id == bridged_entry.id
    )


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["mock_air_purifier"])
async def test_device_registry_single_node_composed_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test composed device in standalone node creates one device entry."""
    assert len(device_registry.devices) == 1


@pytest.mark.parametrize(
    ("endpoint_id", "area_name"),
    [
        (2, "Living Room"),
        (3, "Living Room"),
        (4, "Bedroom"),
        (5, None),
        (6, None),
        (7, None),
        (8, "Bedroom"),
    ],
    ids=[
        "plug_in_room",
        "other_vendor_in_same_room",
        "device_in_other_room",
        "device_without_room",
        "conflicting_room_names",
        "blank_room_name",
        "nul_padded_room_name",
    ],
)
async def test_get_suggested_area(endpoint_id: int, area_name: str | None) -> None:
    """Test get_suggested_area resolves Room groups advertised on the Actions cluster.

    Endpoints 2 and 3 (from different vendors) are grouped under the "Living Room" Room,
    endpoint 4 under "Bedroom", and endpoint 5 is only listed under a Zone group
    (type kZone, not kRoom), so it gets no suggestion. Endpoint 6 is listed under both
    "Living Room" and "Office", a conflict that also gets no suggestion. Endpoint 7's
    Room has a blank (NUL-only) name, and endpoint 8's Room name is NUL-padded and
    resolves to "Bedroom" once cleaned.
    """
    node = create_node_from_fixture("mock_bridge_rooms")
    assert get_suggested_area(node.endpoints[endpoint_id]) == area_name


async def test_get_suggested_area_composed_device_partial_room() -> None:
    """Test get_suggested_area resolves a composed device from a single part's Room.

    The composed device at endpoint 2 (parts 3 and 4) is only listed via part
    endpoint 3 in the "Office" Room, so it must still resolve through
    get_compose_child_ids() rather than only matching the parent endpoint.
    """
    node = create_node_from_fixture("mock_composed_bridge_room")
    assert get_suggested_area(node.endpoints[2]) == "Office"


@pytest.mark.parametrize(
    ("endpoint_id", "area_name"),
    [
        (2, "Staircase"),
        (3, "Staircase"),
        (6, "Living Room"),
    ],
    ids=["composed_device_parent", "composed_device_part", "simple_device"],
)
async def test_get_suggested_area_real_bridge_room_list_shape(
    endpoint_id: int, area_name: str
) -> None:
    """Test get_suggested_area against a Room list shaped like a real Hue Bridge's.

    Anonymized from a real Hue Bridge diagnostics download: unlike the hand-written
    fixtures above, its "Staircase" Room lists a composed motion sensor's parent
    endpoint (2) *and* its part endpoints (3, 4, 5) together, not just one or the
    other.
    """
    node = create_node_from_fixture("mock_bridge_rooms_diagnostics")
    assert get_suggested_area(node.endpoints[endpoint_id]) == area_name


@pytest.mark.parametrize("node_fixture", ["mock_bridge_rooms"])
@pytest.mark.parametrize(
    ("endpoint_id", "area_name"),
    [
        (2, "Living Room"),
        (3, "Living Room"),
        (4, "Bedroom"),
    ],
    ids=[
        "plug_in_room",
        "other_vendor_in_same_room",
        "device_in_other_room",
    ],
)
async def test_device_registry_suggested_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
    endpoint_id: int,
    area_name: str,
) -> None:
    """Test a bridged device is created with the area its bridge's Actions cluster suggests."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    device_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, endpoint_id), entry_id
    )
    assert device_entry is not None
    assert device_entry.area_id == area_registry.async_get_area_by_name(area_name).id


@pytest.mark.parametrize("node_fixture", ["mock_bridge_rooms"])
async def test_device_registry_no_suggested_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a device outside any Room gets no area, and no area is created for a Zone.

    Endpoint 5 is only listed under the "Ground Floor" Zone group (type kZone, not
    kRoom), so it must not get an area, and that Zone's name must not itself become
    an area.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    device_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 5), entry_id
    )
    assert device_entry is not None
    assert device_entry.area_id is None
    assert {area.name for area in area_registry.async_list_areas()} == {
        "Living Room",
        "Bedroom",
    }


async def test_bad_node_not_crash_integration(
    hass: HomeAssistant,
    matter_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a bad node does not crash the integration."""
    good_node = create_node_from_fixture("mock_onoff_light")
    bad_node = create_node_from_fixture("mock_onoff_light")
    del bad_node.endpoints[0].node
    matter_client.get_nodes.return_value = [good_node, bad_node]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "http://mock-matter-server-url"}
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert matter_client.get_nodes.call_count == 1
    assert hass.states.get("light.mock_onoff_light") is not None
    assert len(hass.states.async_all("light")) == 1
    assert "Error setting up node" in caplog.text


@pytest.mark.parametrize("node_fixture", ["mock_composed_bridge"])
@pytest.mark.parametrize(
    "attributes", [{"2/57/15": "MB-1234"}], ids=["bridge_serial_number"]
)
async def test_composed_bridged_device_with_bridge_serial_number(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a composed bridged device reporting the serial number of the bridge."""
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    bridge_entry = device_registry.async_get_device_by_identifier(
        identifier_for(matter_client, matter_node, 0), entry_id
    )
    assert bridge_entry is not None

    # the part endpoints 3 and 4 are represented by the device of their compose parent
    identifier = identifier_for(matter_client, matter_node, 2)
    assert identifier_for(matter_client, matter_node, 3) == identifier
    assert identifier_for(matter_client, matter_node, 4) == identifier

    device_entry = device_registry.async_get_device_by_identifier(identifier, entry_id)
    assert device_entry is not None
    assert device_entry.id != bridge_entry.id
    assert device_entry.via_device_id == bridge_entry.id
    assert device_entry.serial_number is None


async def test_device_registry_nodes_with_same_serial_number(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test nodes reporting the same serial number get a device each."""
    matter_client.get_nodes.return_value = [
        create_node_from_fixture("mock_onoff_light"),
        create_node_from_fixture("mock_dimmable_light", {"0/40/15": "12345678"}),
    ]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "ws://localhost:5580/ws"}
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    onoff_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000001E-MatterNodeDevice"),
        config_entry.entry_id,
    )
    dimmable_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deviceid_00000000000004D2-000000000000000D-MatterNodeDevice"),
        config_entry.entry_id,
    )
    assert onoff_entry is not None
    assert dimmable_entry is not None
    assert onoff_entry.id != dimmable_entry.id
    assert onoff_entry.serial_number == dimmable_entry.serial_number == "12345678"


@pytest.mark.parametrize("reverse", [False, True], ids=["in_order", "reversed"])
@pytest.mark.parametrize("old_available", [True, False], ids=["online", "offline"])
async def test_split_merged_nodes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    merged_config_entry: MockConfigEntry,
    old_available: bool,
    reverse: bool,
) -> None:
    """Test the node with the highest ID keeps the device of merged nodes."""
    old_node = create_node_with_id("mock_onoff_light", 2)
    old_node.node_data.available = old_available
    new_node = create_node_with_id("mock_onoff_light", 30)
    nodes = [old_node, new_node]
    matter_client.get_nodes.return_value = nodes[::-1] if reverse else nodes
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={
            node_identifier(2),
            node_identifier(30),
            (DOMAIN, "serial_12345678"),
        },
    )
    old_entity, new_entity = (
        entity_registry.async_get_or_create(
            "light",
            DOMAIN,
            f"{FABRIC_ID}-{node_id:016X}-MatterNodeDevice-1-MatterLight-6-0",
            config_entry=merged_config_entry,
            device_id=merged_device.id,
        )
        for node_id in (2, 30)
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    new_device = device_registry.async_get(merged_device.id)
    assert new_device is not None
    assert new_device.identifiers == {node_identifier(30)}
    old_device = device_registry.async_get_device_by_identifier(
        node_identifier(2), entry_id
    )
    assert old_device is not None
    assert old_device.id != new_device.id
    assert old_device.name == "Mock OnOff Light"
    assert entity_registry.async_get(new_entity.entity_id).device_id == new_device.id
    assert entity_registry.async_get(old_entity.entity_id).device_id == old_device.id


@pytest.mark.parametrize(
    "gone_identifier",
    [
        pytest.param(node_identifier(200), id="node"),
        pytest.param(node_identifier(1, "0000000000000001"), id="lower_fabric"),
        pytest.param(node_identifier(200, "FFFFFFFFFFFFFFFF"), id="higher_fabric"),
    ],
)
async def test_split_merged_node_that_no_longer_exists(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    merged_config_entry: MockConfigEntry,
    gone_identifier: tuple[str, str],
) -> None:
    """Test the only existing node keeps the device, without the gone node's entities."""
    node = create_node_with_id("eve_energy_20ecn4101", 30)
    matter_client.get_nodes.return_value = [node]
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={gone_identifier, node_identifier(30)},
    )
    gone_child = device_registry.async_get_or_create_child(
        config_entry_id=entry_id,
        identifiers={(DOMAIN, f"{gone_identifier[1]}-1")},
        name="Top",
        parent_device_id=merged_device.id,
    )
    gone_entity, kept_entity = (
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{identifier[1].removeprefix('deviceid_')}-0-Test-1-1",
            config_entry=merged_config_entry,
            device_id=merged_device.id,
        )
        for identifier in (gone_identifier, node_identifier(30))
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get(merged_device.id)
    assert device is not None
    assert device.identifiers == {node_identifier(30)}
    assert (
        device_registry.async_get_device_by_identifier(gone_identifier, entry_id)
        is None
    )
    assert device_registry.async_get(gone_child.id) is None
    assert entity_registry.async_get(gone_entity.entity_id) is None
    assert entity_registry.async_get(kept_entity.entity_id) is not None
    assert {
        identifier
        for child in dr.async_entries_for_parent_device(device_registry, device.id)
        for identifier in child.identifiers
    } == {(DOMAIN, f"{node_identifier(30)[1]}-{endpoint_id}") for endpoint_id in (1, 2)}


async def test_merged_device_without_existing_nodes_is_kept(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test a merged device is left as is when none of its nodes exist."""
    matter_client.get_nodes.return_value = []
    identifiers = {node_identifier(2), node_identifier(30)}
    merged_device = device_registry.async_get_or_create(
        config_entry_id=merged_config_entry.entry_id, identifiers=identifiers
    )

    assert await hass.config_entries.async_setup(merged_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get(merged_device.id)
    assert device is not None
    assert device.identifiers == identifiers


@pytest.mark.parametrize("reverse", [False, True], ids=["in_order", "reversed"])
async def test_split_merged_nodes_with_child_devices(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    merged_config_entry: MockConfigEntry,
    reverse: bool,
) -> None:
    """Test the child devices of merged nodes end up on the device of their node."""
    nodes = [
        create_node_with_id("eve_energy_20ecn4101", node_id) for node_id in (2, 30)
    ]
    matter_client.get_nodes.return_value = nodes[::-1] if reverse else nodes
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={node_identifier(2), node_identifier(30)},
    )
    children: dict[tuple[int, int], dr.ChildDeviceEntry] = {}
    switches: dict[tuple[int, int], str] = {}
    for node_id in (2, 30):
        for endpoint_id in (1, 2):
            child = device_registry.async_get_or_create_child(
                config_entry_id=entry_id,
                identifiers={(DOMAIN, f"{node_identifier(node_id)[1]}-{endpoint_id}")},
                name="Socket",
                parent_device_id=merged_device.id,
            )
            device_registry.async_update_child_device(
                child.id, name_by_user=f"Socket {node_id} {endpoint_id}"
            )
            children[(node_id, endpoint_id)] = child
            switches[(node_id, endpoint_id)] = entity_registry.async_get_or_create(
                "switch",
                DOMAIN,
                f"{FABRIC_ID}-{node_id:016X}-MatterNodeDevice-{endpoint_id}"
                "-MatterPlug-6-0",
                config_entry=merged_config_entry,
                device_id=child.id,
                suggested_object_id=f"socket_{node_id}_{endpoint_id}",
            ).entity_id

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    old_device = device_registry.async_get_device_by_identifier(
        node_identifier(2), entry_id
    )
    assert old_device is not None
    assert old_device.id != merged_device.id
    parent_ids = {2: old_device.id, 30: merged_device.id}
    for (node_id, endpoint_id), child in children.items():
        restored_child = device_registry.async_get(child.id)
        assert isinstance(restored_child, dr.ChildDeviceEntry)
        assert restored_child.parent_device_id == parent_ids[node_id]
        assert restored_child.name_by_user == f"Socket {node_id} {endpoint_id}"
        entity_id = switches[(node_id, endpoint_id)]
        assert hass.states.get(entity_id) is not None
        assert entity_registry.async_get(entity_id).device_id == child.id


async def test_split_disabled_merged_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test the node split off from a disabled device stays disabled."""
    matter_client.get_nodes.return_value = [
        create_node_with_id("mock_onoff_light", node_id) for node_id in (2, 30)
    ]
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={node_identifier(2), node_identifier(30)},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    old_entity = entity_registry.async_get_or_create(
        "light",
        DOMAIN,
        f"{FABRIC_ID}-{2:016X}-MatterNodeDevice-1-MatterLight-6-0",
        config_entry=merged_config_entry,
        device_id=merged_device.id,
        disabled_by=er.RegistryEntryDisabler.DEVICE,
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    old_device = device_registry.async_get_device_by_identifier(
        node_identifier(2), entry_id
    )
    assert old_device is not None
    assert old_device.id != merged_device.id
    assert old_device.disabled_by is dr.DeviceEntryDisabler.USER
    entity_entry = entity_registry.async_get(old_entity.entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == old_device.id
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.DEVICE
    assert not hass.states.async_all("light")


async def test_split_node_merged_with_bridged_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test a node that keeps the device is no longer linked to the bridge."""
    matter_client.get_nodes.return_value = [
        create_node_from_fixture("mock_bridge_rooms"),
        create_node_with_id("mock_onoff_light", 100),
    ]
    entry_id = merged_config_entry.entry_id
    bridge_device = device_registry.async_get_or_create(
        config_entry_id=entry_id, identifiers={node_identifier(0x46)}
    )
    bridged_identifier = (DOMAIN, f"deviceid_{FABRIC_ID}-0000000000000046-2")
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={bridged_identifier, node_identifier(100)},
        via_device_id=bridge_device.id,
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    node_device = device_registry.async_get(merged_device.id)
    assert node_device is not None
    assert node_device.identifiers == {node_identifier(100)}
    assert node_device.via_device_id is None
    bridged_device = device_registry.async_get_device_by_identifier(
        bridged_identifier, entry_id
    )
    assert bridged_device is not None
    assert bridged_device.id != merged_device.id
    assert bridged_device.via_device_id == bridge_device.id


async def test_split_node_with_child_devices_from_bridged_device(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test the child devices of a node follow it when a bridged device is kept."""
    matter_client.get_nodes.return_value = [
        create_node_from_fixture("mock_bridge_rooms"),
        create_node_with_id("eve_energy_20ecn4101", 30),
    ]
    entry_id = merged_config_entry.entry_id
    bridged_identifier = (DOMAIN, f"deviceid_{FABRIC_ID}-0000000000000046-2")
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={bridged_identifier, node_identifier(30)},
    )
    child_ids = {
        device_registry.async_get_or_create_child(
            config_entry_id=entry_id,
            identifiers={(DOMAIN, f"{node_identifier(30)[1]}-{endpoint_id}")},
            name="Socket",
            parent_device_id=merged_device.id,
        ).id
        for endpoint_id in (1, 2)
    }

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    bridged_device = device_registry.async_get(merged_device.id)
    assert bridged_device is not None
    assert bridged_device.identifiers == {bridged_identifier}
    assert not dr.async_entries_for_parent_device(device_registry, bridged_device.id)
    node_device = device_registry.async_get_device_by_identifier(
        node_identifier(30), entry_id
    )
    assert node_device is not None
    assert node_device.id != bridged_device.id
    assert {
        child.id
        for child in dr.async_entries_for_parent_device(device_registry, node_device.id)
    } == child_ids
    assert hass.states.get("switch.eve_energy_20ecn4101_top") is not None
    assert hass.states.get("switch.eve_energy_20ecn4101_bottom") is not None


async def test_split_merged_bridged_devices(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test the lowest endpoint ID keeps the device of merged bridged devices."""
    matter_client.get_nodes.return_value = [
        create_node_from_fixture("mock_bridge_rooms")
    ]
    entry_id = merged_config_entry.entry_id
    first_identifier = (DOMAIN, f"deviceid_{FABRIC_ID}-0000000000000046-2")
    second_identifier = (DOMAIN, f"deviceid_{FABRIC_ID}-0000000000000046-4")
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={first_identifier, second_identifier},
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    bridge_device = device_registry.async_get_device_by_identifier(
        node_identifier(0x46), entry_id
    )
    assert bridge_device is not None
    first_device = device_registry.async_get(merged_device.id)
    assert first_device is not None
    assert first_device.identifiers == {first_identifier}
    assert first_device.via_device_id == bridge_device.id
    second_device = device_registry.async_get_device_by_identifier(
        second_identifier, entry_id
    )
    assert second_device is not None
    assert second_device.id != merged_device.id
    assert second_device.via_device_id == bridge_device.id
    assert second_device.area_id == area_registry.async_get_area_by_name("Bedroom").id


async def test_split_merged_node_without_attributes(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test a node the server has not initialized yet counts as existing."""
    uninitialized_node = create_node_with_id("mock_onoff_light", 30)
    uninitialized_node.endpoints.clear()
    matter_client.get_nodes.return_value = [
        create_node_with_id("mock_onoff_light", 2),
        uninitialized_node,
    ]
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={node_identifier(2), node_identifier(30)},
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get(merged_device.id)
    assert device is not None
    assert device.identifiers == {node_identifier(30)}
    other_device = device_registry.async_get_device_by_identifier(
        node_identifier(2), entry_id
    )
    assert other_device is not None
    assert other_device.id != merged_device.id


async def test_split_off_node_without_attributes_gets_its_entities(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test the entities of a node move with it before it is initialized."""
    uninitialized_node = create_node_with_id("mock_onoff_light", 2)
    uninitialized_node.endpoints.clear()
    matter_client.get_nodes.return_value = [
        uninitialized_node,
        create_node_with_id("mock_onoff_light", 30),
    ]
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={node_identifier(2), node_identifier(30)},
    )
    entity = entity_registry.async_get_or_create(
        "light",
        DOMAIN,
        f"{FABRIC_ID}-{2:016X}-MatterNodeDevice-1-MatterLight-6-0",
        config_entry=merged_config_entry,
        device_id=merged_device.id,
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    split_device = device_registry.async_get_device_by_identifier(
        node_identifier(2), entry_id
    )
    assert split_device is not None
    assert split_device.id != merged_device.id
    entity_entry = entity_registry.async_get(entity.entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == split_device.id


async def test_split_merged_endpoint_missing_from_unavailable_bridge(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test an endpoint missing from an offline bridge is only removed once online."""
    bridge = create_node_from_fixture("mock_bridge_rooms")
    bridge.node_data.available = False
    bridge._remove_endpoint(2)
    # The bridge has the highest node ID, but the node known to exist keeps the device
    matter_client.get_nodes.return_value = [
        create_node_with_id("mock_onoff_light", 30),
        bridge,
    ]
    entry_id = merged_config_entry.entry_id
    bridge_device = device_registry.async_get_or_create(
        config_entry_id=entry_id, identifiers={node_identifier(0x46)}
    )
    bridged_identifier = (DOMAIN, f"deviceid_{FABRIC_ID}-0000000000000046-2")
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={bridged_identifier, node_identifier(30)},
    )
    entity = entity_registry.async_get_or_create(
        "light",
        DOMAIN,
        f"{FABRIC_ID}-0000000000000046-2-2-MatterLight-6-0",
        config_entry=merged_config_entry,
        device_id=merged_device.id,
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    node_device = device_registry.async_get(merged_device.id)
    assert node_device is not None
    assert node_device.identifiers == {node_identifier(30)}
    assert node_device.via_device_id is None
    bridged_device = device_registry.async_get_device_by_identifier(
        bridged_identifier, entry_id
    )
    assert bridged_device is not None
    assert bridged_device.via_device_id == bridge_device.id
    entity_entry = entity_registry.async_get(entity.entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == bridged_device.id

    bridge.node_data.available = True
    fire_node_updated_event(matter_client, bridge)
    await hass.async_block_till_done()

    assert device_registry.async_get(bridged_device.id) is None
    assert entity_registry.async_get(entity.entity_id) is None
    assert device_registry.async_get(merged_device.id) is not None


async def test_split_merged_bad_node_not_crash_integration(
    hass: HomeAssistant,
    matter_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    merged_config_entry: MockConfigEntry,
) -> None:
    """Test a bad node on a merged device does not prevent the split."""
    bad_node = create_node_with_id("mock_onoff_light", 30)
    del bad_node.endpoints[0].node
    matter_client.get_nodes.return_value = [
        bad_node,
        create_node_with_id("mock_onoff_light", 2),
    ]
    entry_id = merged_config_entry.entry_id
    merged_device = device_registry.async_get_or_create(
        config_entry_id=entry_id,
        identifiers={node_identifier(2), node_identifier(30)},
    )

    assert await hass.config_entries.async_setup(entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get(merged_device.id)
    assert device is not None
    assert device.identifiers == {node_identifier(30)}
    assert hass.states.get("light.mock_onoff_light") is not None
