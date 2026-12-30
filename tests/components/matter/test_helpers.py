"""Test the Matter helpers."""

from typing import Any
from unittest.mock import MagicMock, patch

from chip.clusters import Objects as clusters
from matter_server.client.models.node import MatterNode
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.matter.const import DOMAIN
from homeassistant.components.matter.helpers import (
    endpoint_requires_child_device,
    get_child_device_owner,
    get_device_id,
    get_entity_child_device_owner,
    get_node_from_device_entry,
    write_error_status,
)
from homeassistant.components.matter.semantic_tags import (
    POSITION_BOTTOM,
    POSITION_LEFT,
    POSITION_RIGHT,
    POSITION_TOP,
    VENDOR_LABELING_LIST,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .common import (
    TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
    create_node_from_fixture,
    set_node_attribute,
    setup_integration_with_node_fixture,
)


@pytest.mark.parametrize(
    ("node_fixture", "endpoint_id", "expected"),
    [
        # Root endpoint always maps to the node (parent) device.
        ("eve_energy_20ecn4101", 0, False),
        # Each socket of the dual-socket plug (same device type) splits off,
        # named from its vendor label.
        ("eve_energy_20ecn4101", 1, True),
        ("eve_energy_20ecn4101", 2, True),
        ("tp_link_smart_outdoor_plug", 1, True),
        # Each relay named from its Common Number semantic tag splits off.
        ("lifx_switch_115", 41, True),
        # Sockets without semantic tags or vendor labels naming them don't split.
        ("tapo_smart_wi_fi_power_strip", 1, False),
        ("dewenwils_3_zone_transformer", 1, False),
        # Endpoints sharing a primary attribute but of different device types are
        # the same physical unit, so they are not split.
        ("inovelli_vtm31", 1, False),
        # Generic Switch (button) endpoints of a node whose outputs don't split
        # stay on the node device.
        ("haojai_switch", 1, False),
        # Next to outputs that split, buttons named by their position split too.
        ("zimi_smarter_switch_6_gang", 1, True),
        ("zimi_smarter_switch_6_gang", 5, True),
        # A nested composed endpoint collapses onto its compose parent device.
        ("silabs_refrigerator", 2, False),
        # A bridge's endpoints are never split into child devices; their bridged
        # devices are already separate HA devices.
        ("mock_composed_bridge", 3, False),
    ],
)
def test_endpoint_requires_child_device(
    node_fixture: str, endpoint_id: int, expected: bool
) -> None:
    """Test which endpoints are represented as their own child device."""
    node = create_node_from_fixture(node_fixture)

    assert endpoint_requires_child_device(node.endpoints[endpoint_id]) is expected


def test_buttons_colliding_with_outputs_stay_on_node() -> None:
    """Test buttons named like an output stay on the node device."""
    node = create_node_from_fixture("zimi_smarter_switch_6_gang")
    # Button 5 gets the position tags of output 1 (top left)
    set_node_attribute(node, 5, 29, 4, node.node_data.attributes["1/29/4"])

    assert endpoint_requires_child_device(node.endpoints[1]) is True
    assert endpoint_requires_child_device(node.endpoints[5]) is False
    assert endpoint_requires_child_device(node.endpoints[6]) is False


def test_buttons_named_by_another_source_stay_on_node() -> None:
    """Test buttons stay on the node device unless the outputs' source names them."""
    # A node from before Matter 1.3: the outputs are named by their position tags
    # and their vendor labels read the same, but the button only has a label.
    attributes: dict[str, Any] = {
        "0/40/21": 0x01020000,
        "5/29/4": [],
        "5/64/0": [{"0": "label", "1": "Middle"}],
        # Endpoint 6 is no button here
        "6/29/0": [{"0": 1296, "1": 1}],
    }
    for endpoint_id, (tag, label) in {
        1: (POSITION_TOP, "Top"),
        2: (POSITION_BOTTOM, "Bottom"),
        3: (POSITION_LEFT, "Left"),
        4: (POSITION_RIGHT, "Right"),
    }.items():
        attributes[f"{endpoint_id}/29/4"] = [{"0": None, "1": 8, "2": tag}]
        attributes[f"{endpoint_id}/64/0"] = [{"0": "label", "1": label}]
    with patch.dict(VENDOR_LABELING_LIST, {5410: {4166: ["label"]}}):
        node = create_node_from_fixture("zimi_smarter_switch_6_gang", attributes)

        assert endpoint_requires_child_device(node.endpoints[1]) is True
        assert endpoint_requires_child_device(node.endpoints[5]) is False


EVE_ENERGY_COMPOSED_PART_ATTRIBUTES = {
    "0/29/3": [1, 2, 3],
    "1/29/3": [3],
    "3/29/0": [{"0": 770, "1": 1}],
    "3/29/1": [29, 1026],
    "3/29/2": [],
    "3/29/3": [],
    "3/1026/0": 2100,
}


@pytest.mark.parametrize(
    ("node_fixture", "attributes", "endpoint_id", "expected_owner_id"),
    [
        pytest.param(
            "tapo_smart_wi_fi_power_strip",
            TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            7,
            1,
            id="set_single_first",
        ),
        pytest.param(
            "tapo_smart_wi_fi_power_strip",
            TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            12,
            6,
            id="set_single_last",
        ),
        pytest.param(
            "tapo_smart_wi_fi_power_strip",
            TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            1,
            1,
            id="split_outlet",
        ),
        pytest.param(
            "tapo_smart_wi_fi_power_strip",
            TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
            0,
            None,
            id="root",
        ),
        pytest.param(
            "tapo_smart_wi_fi_plug_265", None, 2, None, id="set_outlet_not_split"
        ),
        pytest.param("silabs_dishwasher", None, 2, None, id="set_several_endpoints"),
        pytest.param("inovelli_vtm30", None, 7, None, id="node_topology"),
        pytest.param("aqara_thermostat_w500", None, 0, None, id="node_topology_root"),
        pytest.param(
            "eve_energy_20ecn4101",
            EVE_ENERGY_COMPOSED_PART_ATTRIBUTES,
            3,
            1,
            id="composed_part_of_split_endpoint",
        ),
    ],
)
def test_get_child_device_owner(
    node_fixture: str,
    attributes: dict[str, Any] | None,
    endpoint_id: int,
    expected_owner_id: int | None,
) -> None:
    """Test which endpoint's child device holds an endpoint's entities."""
    node = create_node_from_fixture(node_fixture, attributes)

    owner = get_child_device_owner(node.endpoints[endpoint_id])

    assert owner is node.endpoints.get(expected_owner_id)


@pytest.mark.parametrize(
    ("endpoint_id", "primary_attribute", "expected_owner_id"),
    [
        pytest.param(
            1,
            clusters.OnOff.Attributes.OnOff,
            1,
            id="relay_switch_splits_with_its_endpoint",
        ),
        pytest.param(
            1,
            clusters.ElectricalPowerMeasurement.Attributes.ActivePower,
            None,
            id="node_topology_power_stays_on_node_device",
        ),
        pytest.param(
            1,
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyImported,
            None,
            id="node_topology_energy_stays_on_node_device",
        ),
        pytest.param(
            2,
            clusters.OnOff.Attributes.OnOff,
            2,
            id="sibling_relay_without_electrical_sensor_splits_normally",
        ),
    ],
)
def test_get_entity_child_device_owner_node_topology(
    endpoint_id: int,
    primary_attribute: type[clusters.ClusterAttributeDescriptor],
    expected_owner_id: int | None,
) -> None:
    """Test the Power Topology Node Topology feature keeps entities off a split.

    A multi-relay module (WAGO Home Relay 6A Wi-Fi) has a single Electrical
    Sensor endpoint, reporting Node Topology, for the whole module's power and
    energy; that endpoint also hosts one of the module's relays. Splitting that
    relay into its own child device must not also move its power and energy
    readings there, since they cover the whole module, not just that relay.
    """
    node = create_node_from_fixture("wago_home_relay_6a")

    owner = get_entity_child_device_owner(
        node.endpoints[endpoint_id], primary_attribute
    )

    assert owner is node.endpoints.get(expected_owner_id)


@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_get_device_id(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test get_device_id."""
    device_id = get_device_id(matter_client.server_info, matter_node.endpoints[0])

    assert device_id == "00000000000004D2-00000000000003ED-MatterNodeDevice"


async def test_get_node_from_device_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    matter_client: MagicMock,
) -> None:
    """Test get_node_from_device_entry."""
    other_domain = "other_domain"
    other_config_entry = MockConfigEntry(domain=other_domain)
    other_config_entry.add_to_hass(hass)
    other_device_entry = device_registry.async_get_or_create(
        config_entry_id=other_config_entry.entry_id,
        identifiers={(other_domain, "1234")},
    )
    node = await setup_integration_with_node_fixture(
        hass, "device_diagnostics", matter_client
    )
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    device_entry = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )[0]
    assert device_entry
    node_from_device_entry = get_node_from_device_entry(hass, device_entry)

    assert node_from_device_entry is node

    # test non-Matter device returns None
    assert get_node_from_device_entry(hass, other_device_entry) is None

    matter_client.server_info = None

    # test non-initialized server raises RuntimeError
    with pytest.raises(RuntimeError) as runtime_error:
        node_from_device_entry = get_node_from_device_entry(hass, device_entry)

    assert "Matter server information is not available" in str(runtime_error.value)


SUCCESS = clusters.Globals.Enums.status.kSuccess
CONSTRAINT_ERROR = clusters.Globals.Enums.status.kConstraintError
BUSY = clusters.Globals.Enums.status.kBusy


def _write_result(attribute_id: int, status: int) -> dict:
    """Return one path's result, as the Matter Server answers a write."""
    return {
        "Path": {"EndpointId": 1, "ClusterId": 513, "AttributeId": attribute_id},
        "Status": status,
    }


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(None, None, id="no_result"),
        pytest.param([], None, id="empty"),
        pytest.param([_write_result(19, SUCCESS)], None, id="success"),
        pytest.param(
            [_write_result(19, SUCCESS), _write_result(20, SUCCESS)],
            None,
            id="all_success",
        ),
        pytest.param(
            [_write_result(19, CONSTRAINT_ERROR)], CONSTRAINT_ERROR, id="failure"
        ),
        pytest.param(
            [_write_result(19, SUCCESS), _write_result(20, CONSTRAINT_ERROR)],
            CONSTRAINT_ERROR,
            id="success_then_failure",
        ),
        pytest.param(
            [_write_result(19, CONSTRAINT_ERROR), _write_result(20, SUCCESS)],
            CONSTRAINT_ERROR,
            id="failure_then_success",
        ),
        pytest.param(
            [_write_result(19, BUSY), _write_result(20, CONSTRAINT_ERROR)],
            BUSY,
            id="first_failure_wins",
        ),
        pytest.param([{"Path": {}}, "unexpected"], None, id="no_status"),
    ],
)
def test_write_error_status(result: object, expected: int | None) -> None:
    """Test the first unsuccessful status of a write response is returned."""
    assert write_error_status(result) == expected
