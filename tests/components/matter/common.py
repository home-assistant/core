"""Provide common test tools."""

from functools import cache
import json
from typing import Any
from unittest.mock import MagicMock

from matter_server.client.models.node import MatterNode
from matter_server.common.helpers.util import dataclass_from_dict
from matter_server.common.models import EventType, MatterNodeData
from pytest_homeassistant.common import MockConfigEntry, load_fixture
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.matter import DOMAIN
from homeassistant.components.matter.const import ID_TYPE_DEVICE_ID
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

FIXTURES = [
    "air_quality_sensor",
    "aqara_camera_hub_g350",
    "aqara_door_window_p2",
    "aqara_led_strip_t2",
    "aqara_light_switch_h2_eu_4105",
    "aqara_light_switch_h2_us_4099",
    "aqara_light_switch_h2_us_4100",
    "aqara_light_switch_h2_us_4101",
    "aqara_motion_p2",
    "aqara_multi_state_p100",
    "aqara_presence_fp300",
    "aqara_presence_fp400",
    "aqara_sensor_w100",
    "aqara_shutter_switch_h2",
    "aqara_thermostat_hub_w200",
    "aqara_thermostat_w500",
    "aqara_thermostat_w500_presets",
    "aqara_u200",
    "atios_knx_bridge",
    "color_temperature_light",
    "cync_keypad_dimmer",
    "dewenwils_3_zone_transformer",
    "ductech_smartwings_levitate",
    "eberle_ute3000",
    "ecovacs_deebot",
    "eufy_vacuum_omni_e28",
    "eve_contact_sensor",
    "eve_energy_20ecn4101",
    "eve_energy_plug",
    "eve_energy_plug_patched",
    "eve_shutter",
    "eve_thermo_v4",
    "eve_thermo_v5",
    "eve_weather_sensor",
    "extended_color_light",
    "haojai_switch",
    "heiman_co_sensor",
    "heiman_motion_sensor_m1",
    "heiman_motion_sensor_m1_m",
    "heiman_smoke_detector",
    "ikea_air_quality_monitor",
    "ikea_bilresa_dual_button",
    "ikea_liljebagge_radiator_thermostat",
    "ikea_scroll_wheel",
    "inovelli_vtm30",
    "inovelli_vtm31",
    "inovelli_vtm35",
    "inovelli_vtm36",
    "lifx_switch_115",
    "lifx_switch_89",
    "lixee_zlinky_tic",
    "longan_link_thermostat",
    "mock_action_switch",
    "mock_air_purifier",
    "mock_battery_solar_bridge",
    "mock_battery_storage",
    "mock_camera",
    "mock_chime",
    "mock_closure_covering_lift",
    "mock_closure_garage_door",
    "mock_closure_gate",
    "mock_closure_roof_window",
    "mock_closure_roof_window_matterbridge",
    "mock_closure_shutter",
    "mock_closure_tilt_only",
    "mock_closure_venetian_blinds",
    "mock_cooktop",
    "mock_dimmable_light",
    "mock_dimmable_plugin_unit",
    "mock_door_lock",
    "mock_door_lock_with_schedules",
    "mock_door_lock_with_unbolt",
    "mock_doorbell",
    "mock_doorbell_multi_press",
    "mock_electrical_energy_tariff",
    "mock_electrical_grid_conditions",
    "mock_electrical_utility_meter",
    "mock_extractor_hood",
    "mock_fan",
    "mock_flow_sensor",
    "mock_generic_switch",
    "mock_generic_switch_multi",
    "mock_humidity_sensor",
    "mock_latching_switch",
    "mock_laundry_dryer",
    "mock_leak_sensor",
    "mock_light_sensor",
    "mock_lock",
    "mock_meter_identification",
    "mock_microwave_oven",
    "mock_mounted_dimmable_load_control_fixture",
    "mock_occupancy_sensor",
    "mock_occupancy_sensor_pir",
    "mock_on_off_plugin_unit",
    "mock_onoff_light",
    "mock_onoff_light_alt_name",
    "mock_onoff_light_no_name",
    "mock_oven",
    "mock_periodic_energy_meter",
    "mock_pressure_sensor",
    "mock_pump",
    "mock_room_airconditioner",
    "mock_soil_sensor",
    "mock_solar_battery_storage",
    "mock_solar_inverter",
    "mock_speaker",
    "mock_switch_unit",
    "mock_temperature_sensor",
    "mock_thermostat",
    "mock_thermostat_with_suggestions",
    "mock_tv",
    "mock_vacuum_cleaner",
    "mock_valve",
    "mock_window_covering_full",
    "mock_window_covering_lift",
    "mock_window_covering_pa_lift",
    "mock_window_covering_pa_lift_null_tilt",
    "mock_window_covering_pa_tilt",
    "mock_window_covering_tilt",
    "nanoleaf_nl77k1",
    "onoff_light_with_levelcontrol_present",
    "resideo_x2s_thermostat",
    "roborock_saros_10",
    "secuyou_smart_lock",
    "shelly_pro_3em",
    "silabs_closure",
    "silabs_dishwasher",
    "silabs_evse_charging",
    "silabs_fan",
    "silabs_laundrywasher",
    "silabs_light_switch",
    "silabs_range_hood",
    "silabs_refrigerator",
    "silabs_water_heater",
    "switchbot_k11_plus",
    "tado_smart_radiator_thermostat_x",
    "tapo_smart_outdoor_plug_in_dimmer",
    "tapo_smart_wi_fi_outlet",
    "tapo_smart_wi_fi_plug_265",
    "tapo_smart_wi_fi_power_strip",
    "tp_link_smart_outdoor_plug",
    "uascent_smart_switch",
    "wago_home_blind_control",
    "wago_home_relay_16a",
    "wago_home_relay_6a",
    "yandex_smart_socket",
    "zemismart_mt25b",
    "zemismart_wifi_smart_switch",
    "zimi_smarter_power_point",
    "zimi_smarter_switch_6_gang",
]


# An On/Off Light endpoint 3 as a part of the top outlet (endpoint 1).
EVE_ENERGY_LIGHT_PART_ATTRIBUTES = {
    "0/29/3": [1, 2, 3],
    "1/29/3": [3],
    "3/29/0": [{"0": 256, "1": 1}],
    "3/29/1": [6, 29],
    "3/29/2": [],
    "3/29/3": [],
    "3/6/0": False,
    "3/6/65532": 0,
    "3/6/65531": [0, 65528, 65529, 65531, 65532, 65533],
}


# Common Number tags 1 to 6 on the outlets (endpoints 1 to 6), so they split.
TAPO_STRIP_NUMBER_TAG_ATTRIBUTES = {
    **{
        f"{endpoint_id}/29/4": [{"0": None, "1": 7, "2": endpoint_id}]
        for endpoint_id in range(1, 7)
    },
    **{f"{endpoint_id}/29/65532": 1 for endpoint_id in range(1, 7)},
}


# Three phase sensors composed under the bridged device of "mock_composed_bridge"
# (endpoint 2): its two plain TemperatureSensor composed parts (endpoints 4 and
# 5) become ElectricalSensor endpoints tagged ACPhase1/ACPhase2, and a new
# endpoint 6 is added to the composition, tagged ACPhase3.
MOCK_COMPOSED_BRIDGE_PHASE_SENSORS = {
    "2/29/3": [3, 4, 5, 6],
    "4/29/0": [{"0": 1296, "1": 1}],
    "4/29/4": [{"0": None, "1": 10, "2": 2}],
    "5/29/0": [{"0": 1296, "1": 1}],
    "5/29/4": [{"0": None, "1": 10, "2": 3}],
    "6/29/0": [{"0": 1296, "1": 1}],
    "6/29/1": [1026, 29],
    "6/29/2": [],
    "6/29/3": [],
    "6/29/4": [{"0": None, "1": 10, "2": 4}],
    "6/29/65528": [],
    "6/29/65529": [],
    "6/29/65531": [0, 1, 2, 3, 4, 65528, 65529, 65531, 65532, 65533],
    "6/29/65532": 0,
    "6/29/65533": 3,
    "6/1026/0": 3000,
}

# Same three composed ElectricalSensor endpoints, without the tags that name them.
MOCK_COMPOSED_BRIDGE_UNNAMED_PHASE_SENSORS = {
    "2/29/3": MOCK_COMPOSED_BRIDGE_PHASE_SENSORS["2/29/3"],
    "4/29/0": [{"0": 1296, "1": 1}],
    "5/29/0": [{"0": 1296, "1": 1}],
    "6/29/0": [{"0": 1296, "1": 1}],
    "6/29/1": [29],
    "6/29/2": [],
    "6/29/3": [],
    "6/29/65528": [],
    "6/29/65529": [],
    "6/29/65531": [0, 1, 2, 3, 65528, 65529, 65531, 65532, 65533],
    "6/29/65532": 0,
    "6/29/65533": 3,
}

# Three On/Off Plug-in Unit outlets composed under the bridged device of
# "mock_composed_bridge" (endpoint 2): its existing composed part (endpoint 3)
# and its two plain TemperatureSensor composed parts (endpoints 4 and 5) all
# become outlets, named by Common Number tags, like a bridged multi-outlet
# power strip.
MOCK_COMPOSED_BRIDGE_OUTLETS = {
    "3/29/4": [{"0": None, "1": 7, "2": 1}],
    "4/29/0": [{"0": 266, "1": 1}],
    "4/29/4": [{"0": None, "1": 7, "2": 2}],
    "5/29/0": [{"0": 266, "1": 1}],
    "5/29/4": [{"0": None, "1": 7, "2": 3}],
}


def _new_composed_part(
    endpoint_id: int, device_type: int, server_list: list[int]
) -> dict[str, Any]:
    """Return the Descriptor attributes of a new part without parts of its own."""
    return {
        f"{endpoint_id}/29/0": [{"0": device_type, "1": 1}],
        f"{endpoint_id}/29/1": server_list,
        f"{endpoint_id}/29/2": [],
        f"{endpoint_id}/29/3": [],
        f"{endpoint_id}/29/65528": [],
        f"{endpoint_id}/29/65529": [],
        f"{endpoint_id}/29/65531": [0, 1, 2, 3, 4, 65528, 65529, 65531, 65532, 65533],
        f"{endpoint_id}/29/65532": 0,
        f"{endpoint_id}/29/65533": 3,
    }


# A Temperature Sensor endpoint 6 nested below outlet 3 of
# MOCK_COMPOSED_BRIDGE_OUTLETS.
MOCK_COMPOSED_BRIDGE_NESTED_OUTLET_PART = {
    **MOCK_COMPOSED_BRIDGE_OUTLETS,
    "2/29/3": [3, 4, 5, 6],
    "3/29/3": [6],
    **_new_composed_part(6, 770, [29]),
}

# An Electrical Sensor endpoint 6 to 8 per outlet 3 to 5 of
# MOCK_COMPOSED_BRIDGE_OUTLETS, composed under the bridged device, whose Power
# Topology (Set Topology) names its outlet.
MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS = {
    **MOCK_COMPOSED_BRIDGE_OUTLETS,
    "2/29/3": [3, 4, 5, 6, 7, 8],
    **{
        attribute_path: value
        for endpoint_id, outlet_id in ((6, 3), (7, 4), (8, 5))
        for attribute_path, value in {
            **_new_composed_part(endpoint_id, 1296, [29, 156]),
            f"{endpoint_id}/156/0": [outlet_id],
            f"{endpoint_id}/156/65532": 4,
            f"{endpoint_id}/156/65533": 1,
            f"{endpoint_id}/156/65531": [0, 65528, 65529, 65531, 65532, 65533],
            f"{endpoint_id}/156/65529": [],
            f"{endpoint_id}/156/65528": [],
        }.items()
    },
}

# The Electrical Sensors of MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS, tagged with
# the same Common Number as their outlet.
MOCK_COMPOSED_BRIDGE_TAGGED_MEASURED_OUTLETS = {
    **MOCK_COMPOSED_BRIDGE_MEASURED_OUTLETS,
    "6/29/4": [{"0": None, "1": 7, "2": 1}],
    "7/29/4": [{"0": None, "1": 7, "2": 2}],
    "8/29/4": [{"0": None, "1": 7, "2": 3}],
}

# The V2X feature on the EVSE, while discharging, as a real EVSE reports it.
EVSE_V2X_ATTRIBUTES = {
    "1/153/0": 4,
    "1/153/1": 2,
    "1/153/4": None,
    "1/153/8": 0,
    "1/153/67": 1500000,
    "1/153/65532": 25,
    "1/153/65529": [1, 2, 3, 5, 6, 7, 4],
    "1/153/65531": [
        0,
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        35,
        36,
        37,
        38,
        39,
        64,
        65,
        66,
        67,
        65528,
        65529,
        65531,
        65532,
        65533,
    ],
}


@cache
def load_node_fixture(fixture: str) -> str:
    """Load a fixture."""
    return load_fixture(f"matter/nodes/{fixture}.json")


def load_and_parse_node_fixture(fixture: str) -> dict[str, Any]:
    """Load and parse a node fixture."""
    return json.loads(load_node_fixture(fixture))


async def _setup_integration_with_nodes(
    hass: HomeAssistant,
    client: MagicMock,
    nodes: list[MatterNode],
) -> None:
    """Set up Matter integration with nodes."""
    client.get_nodes.return_value = nodes

    def _get_node(node_id: int) -> MatterNode:
        try:
            return next(node for node in nodes if node.node_id == node_id)
        except StopIteration as err:
            raise KeyError(f"Node with id {node_id} not found") from err

    client.get_node.side_effect = _get_node
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={"url": "http://mock-matter-server-url"}
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def setup_integration_with_node_fixture(
    hass: HomeAssistant,
    node_fixture: str,
    client: MagicMock,
    override_attributes: dict[str, Any] | None = None,
) -> MatterNode:
    """Set up Matter integration with single fixture as node."""
    node = create_node_from_fixture(node_fixture, override_attributes)

    await _setup_integration_with_nodes(hass, client, [node])

    return node


async def setup_integration_with_node_fixtures(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Set up Matter integration with all fixtures as nodes."""
    nodes = [
        create_node_from_fixture(node_fixture, override_serial=True)
        for node_fixture in FIXTURES
    ]

    await _setup_integration_with_nodes(hass, client, nodes)


def create_node_from_fixture(
    node_fixture: str,
    override_attributes: dict[str, Any] | None = None,
    *,
    override_serial: bool = False,
) -> MatterNode:
    """Create a node from a fixture."""
    node_data = load_and_parse_node_fixture(node_fixture)
    # Override serial number to ensure uniqueness across fixtures
    if override_serial and "0/40/15" in node_data["attributes"]:
        node_data["attributes"]["0/40/15"] = f"serial_{node_data['node_id']}"
    if override_attributes:
        node_data["attributes"].update(override_attributes)
    return MatterNode(
        dataclass_from_dict(
            MatterNodeData,
            node_data,
        )
    )


def set_node_attribute(
    node: MatterNode,
    endpoint: int,
    cluster_id: int,
    attribute_id: int,
    value: Any,
) -> None:
    """Set a node attribute."""
    attribute_path = f"{endpoint}/{cluster_id}/{attribute_id}"
    node.endpoints[endpoint].set_attribute_value(attribute_path, value)


async def trigger_subscription_callback(
    hass: HomeAssistant,
    client: MagicMock,
    event: EventType = EventType.ATTRIBUTE_UPDATED,
    data: Any = None,
    node_id: int | None = None,
    attribute_path: str | None = None,
) -> None:
    """Trigger matching subscription callbacks or broadcast when filters are omitted."""
    for sub in client.subscribe_events.call_args_list:
        kwargs = sub.kwargs
        if kwargs.get("event_filter") not in (None, event):
            continue
        if node_id is not None and kwargs.get("node_filter") not in (None, node_id):
            continue
        if attribute_path is not None and kwargs.get("attr_path_filter") not in (
            None,
            attribute_path,
        ):
            continue
        kwargs["callback"](event, data)
    await hass.async_block_till_done()


async def set_node_attribute_and_notify(
    hass: HomeAssistant,
    client: MagicMock,
    node: MatterNode,
    *,
    endpoint: int,
    cluster_id: int,
    attribute_id: int,
    value: Any,
) -> None:
    """Set a node attribute and fire the matching ATTRIBUTE_UPDATED subscription."""
    set_node_attribute(node, endpoint, cluster_id, attribute_id, value)
    await trigger_subscription_callback(
        hass,
        client,
        data=value,
        node_id=node.node_id,
        attribute_path=f"{endpoint}/{cluster_id}/{attribute_id}",
    )


@cache
def _get_fixture_names() -> dict[int, str]:
    """Get the fixture name for each node ID."""
    return {
        load_and_parse_node_fixture(fixture_name)["node_id"]: fixture_name
        for fixture_name in FIXTURES
    }


def snapshot_matter_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    platform: Platform,
) -> None:
    """Snapshot Matter entities."""
    entities = hass.states.async_all(platform)
    for entity_state in entities:
        entity_entry = entity_registry.async_get(entity_state.entity_id)
        node_id = int(entity_entry.unique_id.split("-")[1], 16)
        fixture_name = _get_fixture_names()[node_id]
        assert entity_entry == snapshot(
            name=f"{fixture_name}][{entity_entry.entity_id}-entry"
        )
        assert entity_state == snapshot(
            name=f"{fixture_name}][{entity_entry.entity_id}-state"
        )


def _matter_device_id(device: dr.AnyDeviceEntry) -> str:
    """Return the stable Matter device-id portion of a device's identifiers."""
    prefix = f"{ID_TYPE_DEVICE_ID}_"
    return next(
        identifier[1].removeprefix(prefix)
        for identifier in device.identifiers
        if identifier[0] == DOMAIN and identifier[1].startswith(prefix)
    )


def _device_entity_names(
    entity_registry: er.EntityRegistry, device_id: str
) -> dict[str, str | None]:
    """Return a device's entities as a sorted entity_id -> name mapping."""
    return {
        entry.entity_id: entry.original_name
        for entry in sorted(
            er.async_entries_for_device(
                entity_registry, device_id, include_disabled_entities=True
            ),
            key=lambda entry: entry.entity_id,
        )
    }


def snapshot_matter_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot the Matter device topology and entity names.

    Produces a stable tree keyed by the Matter device id, showing each node
    device, its child devices, its bridge (``via_device``) link and the entity
    names on each device, so the effect of multi-endpoint changes (child devices,
    entity naming) are asserted.
    """
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    devices = dr.async_entries_for_config_entry(device_registry, entry_id)
    matter_id_by_device_id = {
        device.id: _matter_device_id(device) for device in devices
    }

    tree = {
        _matter_device_id(device): {
            "name": device.name,
            "via_device": matter_id_by_device_id.get(device.via_device_id),
            "entities": _device_entity_names(entity_registry, device.id),
            "children": {
                _matter_device_id(child): {
                    "name": child.name,
                    "entities": _device_entity_names(entity_registry, child.id),
                }
                for child in dr.async_entries_for_parent_device(
                    device_registry, device.id
                )
            },
        }
        for device in devices
    }
    assert tree == snapshot
