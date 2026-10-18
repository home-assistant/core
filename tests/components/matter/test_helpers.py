"""Test the Matter helpers."""

from typing import Any
from unittest.mock import MagicMock

from chip.clusters import Objects as clusters
from matter_server.client.models.node import MatterNode
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.matter.const import DOMAIN
from homeassistant.components.matter.helpers import (
    MissingNode,
    endpoint_requires_child_device,
    get_child_device_owner,
    get_device_endpoints,
    get_device_id,
    get_entity_child_device_owner,
    get_node_device_identifier,
    get_node_from_device_entry,
    write_error_status,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import (
    MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS,
    MOCK_COMPOSED_BRIDGE_NESTED_OUTLET_PART,
    MOCK_COMPOSED_BRIDGE_OUTLETS,
    MOCK_COMPOSED_BRIDGE_PHASE_SENSORS,
    MOCK_COMPOSED_BRIDGE_TAGGED_MEASURED_OUTLETS,
    MOCK_COMPOSED_BRIDGE_UNNAMED_PHASE_SENSORS,
    TAPO_STRIP_NUMBER_TAG_ATTRIBUTES,
    create_node_from_fixture,
    setup_integration_with_node_fixture,
)


@pytest.mark.parametrize(
    ("node_fixture", "attributes", "endpoint_id", "expected"),
    [
        # Root endpoint always maps to the node (parent) device.
        ("eve_energy_20ecn4101", None, 0, False),
        # Each socket of the dual-socket plug (same device type) splits off,
        # named from its vendor label.
        ("eve_energy_20ecn4101", None, 1, True),
        ("eve_energy_20ecn4101", None, 2, True),
        ("tp_link_smart_outdoor_plug", None, 1, True),
        # Each relay named from its Common Number semantic tag splits off.
        ("lifx_switch_115", None, 41, True),
        # Sockets without semantic tags or vendor labels naming them don't split.
        ("tapo_smart_wi_fi_power_strip", None, 1, False),
        ("dewenwils_3_zone_transformer", None, 1, False),
        # Endpoints sharing a primary attribute but of different device types are
        # the same physical unit, so they are not split.
        ("inovelli_vtm31", None, 1, False),
        # Generic Switch (button) endpoints are not split.
        ("haojai_switch", None, 1, False),
        # A nested composed endpoint collapses onto its compose parent device.
        ("silabs_refrigerator", None, 2, False),
        # A bridge's endpoints are never split into child devices; their bridged
        # devices are already separate HA devices.
        ("mock_composed_bridge", None, 3, False),
        # Each phase sensor composed under the same bridged device (same device
        # type), named from its Electrical Measurement AC phase tag, splits off.
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_PHASE_SENSORS, 4, True),
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_PHASE_SENSORS, 5, True),
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_PHASE_SENSORS, 6, True),
        # Composed phase sensors without tags naming them don't split.
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_UNNAMED_PHASE_SENSORS, 4, False),
        # Named composed On/Off Plug-in Unit outlets (e.g. a bridged multi-outlet
        # power strip) split off too, just like their node-device counterparts.
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_OUTLETS, 3, True),
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_OUTLETS, 4, True),
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_OUTLETS, 5, True),
        # Composed Electrical Sensors measuring a composed outlet through Power
        # Topology go with that outlet instead of splitting by their own tags,
        # so they don't collide with the outlets tagged the same.
        ("mock_composed_bridge", MOCK_COMPOSED_BRIDGE_TAGGED_MEASURED_OUTLETS, 3, True),
        (
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_TAGGED_MEASURED_OUTLETS,
            6,
            False,
        ),
        # Real Shelly Pro 3EM behind a Matterbridge bridge: its Total Electrical
        # Sensor is a composed part of the bridged device, and Phase A, B and C
        # are composed parts of the Total, all named from their Electrical
        # Measurement semantic tags.
        ("shelly_pro_3em", None, 464, True),
        ("shelly_pro_3em", None, 484, True),
        ("shelly_pro_3em", None, 485, True),
        ("shelly_pro_3em", None, 486, True),
        # Its internal temperature sensor is a composed part of a different
        # device type, so it isn't split off.
        ("shelly_pro_3em", None, 468, False),
    ],
)
def test_endpoint_requires_child_device(
    node_fixture: str,
    attributes: dict[str, Any] | None,
    endpoint_id: int,
    expected: bool,
) -> None:
    """Test which endpoints are represented as their own child device."""
    node = create_node_from_fixture(node_fixture, attributes)

    assert endpoint_requires_child_device(node.endpoints[endpoint_id]) is expected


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
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_PHASE_SENSORS,
            4,
            4,
            id="composed_phase_sensor_owns_itself",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_PHASE_SENSORS,
            5,
            5,
            id="composed_phase_sensor_sibling_owns_itself",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_PHASE_SENSORS,
            6,
            6,
            id="composed_phase_sensor_third_sibling_owns_itself",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_UNNAMED_PHASE_SENSORS,
            4,
            None,
            id="composed_phase_sensors_without_tags_stay_on_bridged_device",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_NESTED_OUTLET_PART,
            6,
            3,
            id="part_nested_below_split_composed_outlet",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS,
            6,
            3,
            id="composed_set_topology_first",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS,
            8,
            5,
            id="composed_set_topology_last",
        ),
        pytest.param(
            "mock_composed_bridge",
            MOCK_COMPOSED_BRIDGE_TAGGED_MEASURED_OUTLETS,
            7,
            4,
            id="composed_tagged_set_topology",
        ),
        pytest.param(
            "shelly_pro_3em", None, 464, 464, id="shelly_pro_3em_total_owns_itself"
        ),
        pytest.param(
            "shelly_pro_3em", None, 486, 486, id="shelly_pro_3em_phase_owns_itself"
        ),
        pytest.param(
            "shelly_pro_3em",
            None,
            468,
            None,
            id="shelly_pro_3em_temperature_stays_on_bridged_device",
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


async def test_get_device_endpoints(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
) -> None:
    """A child device stands for its own endpoint, the node device not for it."""
    node = await setup_integration_with_node_fixture(
        hass, "eve_energy_20ecn4101", matter_client
    )
    top = entity_registry.async_get("switch.eve_energy_20ecn4101_top")
    assert top is not None
    assert top.device_id is not None
    node_device = device_registry.async_get_device_by_identifier(
        get_node_device_identifier(matter_client.server_info, node.node_id),
        top.config_entry_id,
    )
    assert node_device is not None

    assert get_device_endpoints(hass, top.device_id) == (node, [node.endpoints[1]])
    assert get_device_endpoints(hass, node_device.id) == (node, [node.endpoints[0]])
    with pytest.raises(MissingNode):
        get_device_endpoints(hass, "no-such-device")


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
