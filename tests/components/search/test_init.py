"""Tests for Search integration."""

import attr
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator
from pytest_unordered import unordered

from homeassistant.components import automation, script
from homeassistant.components.search import DOMAIN, ItemType, Searcher
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
from homeassistant.helpers.entity import EntityInfo
from homeassistant.setup import async_setup_component


async def test_search(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test search."""
    assert await async_setup_component(hass, DOMAIN, {})

    # Labels
    label_energy = label_registry.async_create("Energy")
    label_christmas = label_registry.async_create("Christmas")
    label_other = label_registry.async_create("Other")

    # Floors
    first_floor = floor_registry.async_create("First Floor")
    second_floor = floor_registry.async_create("Second Floor")

    # Areas
    bedroom_area = area_registry.async_create(
        "Bedroom", floor_id=second_floor.floor_id, labels={label_other.label_id}
    )
    kitchen_area = area_registry.async_create("Kitchen", floor_id=first_floor.floor_id)
    living_room_area = area_registry.async_create(
        "Living Room", floor_id=first_floor.floor_id
    )

    # Config entries
    hue_config_entry = MockConfigEntry(domain="hue")
    hue_config_entry.add_to_hass(hass)
    wled_config_entry = MockConfigEntry(domain="wled")
    wled_config_entry.add_to_hass(hass)

    # Devices
    hue_device = device_registry.async_get_or_create(
        config_entry_id=hue_config_entry.entry_id,
        name="Light Strip",
        identifiers={("hue", "hue-1")},
    )
    device_registry.async_update_device(hue_device.id, area_id=kitchen_area.id)

    wled_device = device_registry.async_get_or_create(
        config_entry_id=wled_config_entry.entry_id,
        name="Light Strip",
        identifiers=({"wled", "wled-1"}),
    )
    device_registry.async_update_device(
        wled_device.id, area_id=living_room_area.id, labels={label_christmas.label_id}
    )

    # Entities
    hue_segment_1_entity = entity_registry.async_get_or_create(
        "light",
        "hue",
        "hue-1-seg-1",
        suggested_object_id="hue segment 1",
        config_entry=hue_config_entry,
        device_id=hue_device.id,
    )
    entity_registry.async_update_entity(
        hue_segment_1_entity.entity_id, labels={label_energy.label_id}
    )
    hue_segment_2_entity = entity_registry.async_get_or_create(
        "light",
        "hue",
        "hue-1-seg-2",
        suggested_object_id="hue segment 2",
        config_entry=hue_config_entry,
        device_id=hue_device.id,
    )
    wled_segment_1_entity = entity_registry.async_get_or_create(
        "light",
        "wled",
        "wled-1-seg-1",
        suggested_object_id="wled segment 1",
        config_entry=wled_config_entry,
        device_id=wled_device.id,
    )
    wled_segment_2_entity = entity_registry.async_get_or_create(
        "light",
        "wled",
        "wled-1-seg-2",
        suggested_object_id="wled segment 2",
        config_entry=wled_config_entry,
        device_id=wled_device.id,
        original_name="Segment 2",
    )
    entity_registry.async_update_entity(
        wled_segment_2_entity.entity_id, area_id=bedroom_area.id
    )

    # Config entry with a device providing a scene entity
    esphome_config_entry = MockConfigEntry(domain="esphome")
    esphome_config_entry.add_to_hass(hass)
    esphome_device = device_registry.async_get_or_create(
        config_entry_id=esphome_config_entry.entry_id,
        name="Node",
        identifiers={("esphome", "esphome-1")},
    )
    esphome_scene_entity = entity_registry.async_get_or_create(
        "scene",
        "esphome",
        "esphome-1-scene",
        suggested_object_id="esphome scene",
        config_entry=esphome_config_entry,
        device_id=esphome_device.id,
    )

    scene_wled_hue_entity = entity_registry.async_get_or_create(
        "scene",
        "homeassistant",
        "wled_hue",
        suggested_object_id="scene_wled_hue",
    )
    entity_registry.async_update_entity(
        scene_wled_hue_entity.entity_id,
        area_id=bedroom_area.id,
        labels={label_other.label_id},
    )

    # Persons can technically be assigned to areas
    person_paulus_entity = entity_registry.async_get_or_create(
        "person",
        "person",
        "abcd",
        suggested_object_id="paulus",
    )
    entity_registry.async_update_entity(
        person_paulus_entity.entity_id,
        area_id=bedroom_area.id,
        labels={label_other.label_id},
    )

    # Device tracker of the person, provided by a config entry with a device
    mobile_app_config_entry = MockConfigEntry(domain="mobile_app")
    mobile_app_config_entry.add_to_hass(hass)
    mobile_app_device = device_registry.async_get_or_create(
        config_entry_id=mobile_app_config_entry.entry_id,
        name="Paulus iPhone",
        identifiers={("mobile_app", "phone-1")},
    )
    entity_registry.async_get_or_create(
        "device_tracker",
        "mobile_app",
        "phone-1-tracker",
        suggested_object_id="paulus_iphone",
        config_entry=mobile_app_config_entry,
        device_id=mobile_app_device.id,
    )

    script_scene_entity = entity_registry.async_get_or_create(
        "script",
        "script",
        "scene",
        suggested_object_id="scene",
    )
    entity_registry.async_update_entity(
        script_scene_entity.entity_id,
        area_id=bedroom_area.id,
        labels={label_other.label_id},
    )

    # Entity sources
    entity_sources = {
        "light.wled_platform_config_source": EntityInfo(
            domain="wled",
        ),
        "light.wled_config_entry_source": EntityInfo(
            config_entry=wled_config_entry.entry_id,
            domain="wled",
        ),
    }

    # Groups
    await async_setup_component(
        hass,
        "group",
        {
            "group": {
                "wled": {
                    "name": "wled",
                    "entities": [
                        wled_segment_1_entity.entity_id,
                        wled_segment_2_entity.entity_id,
                    ],
                },
                "hue": {
                    "name": "hue",
                    "entities": [
                        hue_segment_1_entity.entity_id,
                        hue_segment_2_entity.entity_id,
                    ],
                },
                "wled_hue": {
                    "name": "wled and hue",
                    "entities": [
                        wled_segment_1_entity.entity_id,
                        wled_segment_2_entity.entity_id,
                        hue_segment_1_entity.entity_id,
                        hue_segment_2_entity.entity_id,
                    ],
                },
            }
        },
    )

    # Persons
    assert await async_setup_component(
        hass,
        "person",
        {
            "person": [
                {
                    "id": "abcd",
                    "name": "Paulus",
                    "device_trackers": ["device_tracker.paulus_iphone"],
                }
            ]
        },
    )

    # Scenes
    await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {
                    "name": "scene_wled_seg_1",
                    "entities": {wled_segment_1_entity.entity_id: "on"},
                },
                {
                    "name": "scene_hue_seg_1",
                    "entities": {hue_segment_1_entity.entity_id: "on"},
                },
                {
                    "id": "wled_hue",
                    "name": "scene_wled_hue",
                    "entities": {
                        wled_segment_1_entity.entity_id: "on",
                        wled_segment_2_entity.entity_id: "on",
                        hue_segment_1_entity.entity_id: "on",
                        hue_segment_2_entity.entity_id: "on",
                    },
                },
            ]
        },
    )
    # Scene entities are added by a task, wait for it to finish
    await hass.async_block_till_done()

    # Automations
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "id": "unique_id",
                    "alias": "blueprint_automation_1",
                    "triggers": {"platform": "template", "value_template": "true"},
                    "use_blueprint": {
                        "path": "test_event_service.yaml",
                        "input": {
                            "trigger_event": "blueprint_event_1",
                            "service_to_call": "test.automation_1",
                            "a_number": 5,
                        },
                    },
                },
                {
                    "alias": "blueprint_automation_2",
                    "triggers": {"platform": "template", "value_template": "true"},
                    "use_blueprint": {
                        "path": "test_event_service.yaml",
                        "input": {
                            "trigger_event": "blueprint_event_2",
                            "service_to_call": "test.automation_2",
                            "a_number": 5,
                        },
                    },
                },
                {
                    "alias": "wled_entity",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "service": "test.script",
                            "data": {"entity_id": wled_segment_1_entity.entity_id},
                        },
                    ],
                },
                {
                    "alias": "wled_device",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "domain": "light",
                            "device_id": wled_device.id,
                            "entity_id": wled_segment_1_entity.entity_id,
                            "type": "turn_on",
                        },
                    ],
                },
                {
                    "alias": "floor",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "service": "test.script",
                            "target": {"floor_id": first_floor.floor_id},
                        },
                    ],
                },
                {
                    "alias": "area",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "service": "test.script",
                            "target": {"area_id": kitchen_area.id},
                        },
                    ],
                },
                {
                    "alias": "group",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "service": "homeassistant.turn_on",
                            "target": {"entity_id": "group.wled_hue"},
                        },
                    ],
                },
                {
                    "alias": "scene",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "scene": scene_wled_hue_entity.entity_id,
                        },
                    ],
                },
                {
                    "alias": "script",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "service": "script.turn_on",
                            "data": {"entity_id": script_scene_entity.entity_id},
                        },
                    ],
                },
                {
                    "alias": "label",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [
                        {
                            "service": "script.turn_on",
                            "target": {"label_id": label_christmas.label_id},
                        },
                    ],
                },
            ]
        },
    )

    # Scripts
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "blueprint_script_1": {
                    "use_blueprint": {
                        "path": "test_service.yaml",
                        "input": {
                            "service_to_call": "test.automation",
                        },
                    }
                },
                "blueprint_script_2": {
                    "use_blueprint": {
                        "path": "test_service.yaml",
                        "input": {
                            "service_to_call": "test.automation",
                        },
                    }
                },
                "wled": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "data": {"entity_id": wled_segment_1_entity.entity_id},
                        },
                    ]
                },
                "hue": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "data": {"entity_id": hue_segment_1_entity.entity_id},
                        },
                    ]
                },
                "script_with_templated_services": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "target": "{{ {'entity_id':'test.test1'} }}",
                        },
                        {
                            "service": "test.script",
                            "data": "{{ {'entity_id':'test.test2'} }}",
                        },
                        {
                            "service": "test.script",
                            "data_template": "{{ {'entity_id':'test.test3'} }}",
                        },
                    ]
                },
                "device": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "target": {"device_id": hue_device.id},
                        },
                    ],
                },
                "floor": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "target": {"floor_id": first_floor.floor_id},
                        },
                    ],
                },
                "area": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "target": {"area_id": kitchen_area.id},
                        },
                    ],
                },
                "group": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "target": {"entity_id": "group.wled_hue"},
                        },
                    ],
                },
                "scene": {
                    "sequence": [
                        {
                            "scene": scene_wled_hue_entity.entity_id,
                        },
                    ],
                },
                "label": {
                    "sequence": [
                        {
                            "service": "test.script",
                            "target": {"label_id": label_other.label_id},
                        },
                    ],
                },
                "nested": {
                    "sequence": [
                        {
                            "service": "script.turn_on",
                            "data": {"entity_id": script_scene_entity.entity_id},
                        },
                    ],
                },
            }
        },
    )

    def search(item_type: ItemType, item_id: str) -> dict[str, set[str]]:
        """Search."""
        searcher = Searcher(hass, entity_sources)
        return searcher.async_search(item_type, item_id)

    #
    # Tests
    #
    assert not search(ItemType.AREA, "unknown")
    assert search(ItemType.AREA, bedroom_area.id) == {
        ItemType.AUTOMATION: {"automation.scene", "automation.script"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.ENTITY: {
            wled_segment_2_entity.entity_id,
            scene_wled_hue_entity.entity_id,
            script_scene_entity.entity_id,
            person_paulus_entity.entity_id,
        },
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.LABEL: {label_other.label_id},
        ItemType.PERSON: {person_paulus_entity.entity_id},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {script_scene_entity.entity_id, "script.nested"},
    }
    assert search(ItemType.AREA, living_room_area.id) == {
        ItemType.AUTOMATION: {"automation.wled_device", "automation.wled_entity"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {wled_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.SCENE: {"scene.scene_wled_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.wled"},
    }
    assert search(ItemType.AREA, kitchen_area.id) == {
        ItemType.AUTOMATION: {"automation.area"},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.hue", "group.wled_hue"},
        ItemType.SCENE: {"scene.scene_hue_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.area", "script.device", "script.hue"},
    }

    assert not search(ItemType.AUTOMATION, "automation.unknown")
    assert search(ItemType.AUTOMATION, "automation.blueprint_automation_1") == {
        ItemType.AUTOMATION_BLUEPRINT: {"test_event_service.yaml"},
        ItemType.ENTITY: {"light.kitchen"},
    }
    assert search(ItemType.AUTOMATION, "automation.blueprint_automation_2") == {
        ItemType.AUTOMATION_BLUEPRINT: {"test_event_service.yaml"},
        ItemType.ENTITY: {"light.kitchen"},
    }
    assert search(ItemType.AUTOMATION, "automation.wled_entity") == {
        ItemType.AREA: {living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {wled_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"wled"},
    }
    assert search(ItemType.AUTOMATION, "automation.wled_device") == {
        ItemType.AREA: {living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {wled_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"wled"},
    }
    assert search(ItemType.AUTOMATION, "automation.floor") == {
        ItemType.FLOOR: {first_floor.floor_id},
    }
    assert search(ItemType.AUTOMATION, "automation.area") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.FLOOR: {first_floor.floor_id},
    }
    assert search(ItemType.AUTOMATION, "automation.label") == {
        ItemType.LABEL: {label_christmas.label_id},
    }
    assert search(ItemType.AUTOMATION, "automation.group") == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id, kitchen_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            "group.wled_hue",
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.GROUP: {"group.wled_hue"},
        ItemType.INTEGRATION: {"hue", "wled"},
    }
    assert search(ItemType.AUTOMATION, "automation.scene") == {
        ItemType.AREA: {bedroom_area.id, kitchen_area.id, living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
            scene_wled_hue_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"hue", "wled"},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
    }
    assert search(ItemType.AUTOMATION, "automation.script") == {
        ItemType.AREA: {bedroom_area.id, kitchen_area.id, living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
            scene_wled_hue_entity.entity_id,
            script_scene_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"hue", "wled"},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {script_scene_entity.entity_id},
    }

    assert not search(ItemType.AUTOMATION_BLUEPRINT, "unknown.yaml")
    assert search(ItemType.AUTOMATION_BLUEPRINT, "test_event_service.yaml") == {
        ItemType.AUTOMATION: {
            "automation.blueprint_automation_1",
            "automation.blueprint_automation_2",
        }
    }

    assert not search(ItemType.CONFIG_ENTRY, "unknown")
    assert search(ItemType.CONFIG_ENTRY, hue_config_entry.entry_id) == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.hue", "group.wled_hue"},
        ItemType.INTEGRATION: {"hue"},
        ItemType.SCENE: {"scene.scene_hue_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.device", "script.hue"},
    }
    assert search(ItemType.CONFIG_ENTRY, wled_config_entry.entry_id) == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id},
        ItemType.AUTOMATION: {"automation.wled_entity", "automation.wled_device"},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.INTEGRATION: {"wled"},
        ItemType.SCENE: {"scene.scene_wled_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.wled"},
    }

    assert not search(ItemType.DEVICE, "unknown")
    assert search(ItemType.DEVICE, wled_device.id) == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id},
        ItemType.AUTOMATION: {"automation.wled_entity", "automation.wled_device"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.INTEGRATION: {"wled"},
        ItemType.LABEL: {label_christmas.label_id},
        ItemType.SCENE: {"scene.scene_wled_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.wled"},
    }
    assert search(ItemType.DEVICE, hue_device.id) == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.ENTITY: {
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.hue", "group.wled_hue"},
        ItemType.INTEGRATION: {"hue"},
        ItemType.SCENE: {"scene.scene_hue_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.device", "script.hue"},
    }
    assert search(ItemType.DEVICE, esphome_device.id) == {
        ItemType.CONFIG_ENTRY: {esphome_config_entry.entry_id},
        ItemType.ENTITY: {esphome_scene_entity.entity_id},
        ItemType.INTEGRATION: {"esphome"},
        ItemType.SCENE: {esphome_scene_entity.entity_id},
    }
    assert search(ItemType.CONFIG_ENTRY, esphome_config_entry.entry_id) == {
        ItemType.DEVICE: {esphome_device.id},
        ItemType.ENTITY: {esphome_scene_entity.entity_id},
        ItemType.INTEGRATION: {"esphome"},
        ItemType.SCENE: {esphome_scene_entity.entity_id},
    }

    assert not search(ItemType.ENTITY, "sensor.unknown")
    assert search(ItemType.ENTITY, wled_segment_1_entity.entity_id) == {
        ItemType.AREA: {living_room_area.id},
        ItemType.AUTOMATION: {"automation.wled_entity", "automation.wled_device"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.INTEGRATION: {"wled"},
        ItemType.SCENE: {"scene.scene_wled_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.wled"},
    }
    assert search(ItemType.ENTITY, wled_segment_2_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.INTEGRATION: {"wled"},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
    }
    assert search(ItemType.ENTITY, hue_segment_1_entity.entity_id) == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.hue", "group.wled_hue"},
        ItemType.INTEGRATION: {"hue"},
        ItemType.LABEL: {label_energy.label_id},
        ItemType.SCENE: {"scene.scene_hue_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.hue"},
    }
    assert search(ItemType.ENTITY, hue_segment_2_entity.entity_id) == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.hue", "group.wled_hue"},
        ItemType.INTEGRATION: {"hue"},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
    }
    assert not search(ItemType.ENTITY, "automation.wled")
    assert search(ItemType.ENTITY, script_scene_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.AUTOMATION: {"automation.script"},
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.LABEL: {label_other.label_id},
        ItemType.SCRIPT: {"script.nested"},
    }
    assert search(ItemType.ENTITY, "group.wled_hue") == {
        ItemType.AUTOMATION: {"automation.group"},
        ItemType.SCRIPT: {"script.group"},
    }
    assert search(ItemType.ENTITY, person_paulus_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.LABEL: {label_other.label_id},
    }
    assert search(ItemType.ENTITY, scene_wled_hue_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.AUTOMATION: {"automation.scene"},
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.LABEL: {label_other.label_id},
        ItemType.SCRIPT: {script_scene_entity.entity_id},
    }
    assert search(ItemType.ENTITY, "device_tracker.paulus_iphone") == {
        ItemType.CONFIG_ENTRY: {mobile_app_config_entry.entry_id},
        ItemType.DEVICE: {mobile_app_device.id},
        ItemType.INTEGRATION: {"mobile_app"},
        ItemType.PERSON: {person_paulus_entity.entity_id},
    }
    assert search(ItemType.ENTITY, "light.wled_config_entry_source") == {
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.INTEGRATION: {"wled"},
    }

    assert not search(ItemType.FLOOR, "unknown")
    assert search(ItemType.FLOOR, first_floor.floor_id) == {
        ItemType.AREA: {kitchen_area.id, living_room_area.id},
        ItemType.AUTOMATION: {
            "automation.area",
            "automation.floor",
            "automation.wled_device",
            "automation.wled_entity",
        },
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id, wled_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id, wled_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.GROUP: {"group.hue", "group.wled", "group.wled_hue"},
        ItemType.SCENE: {
            "scene.scene_hue_seg_1",
            "scene.scene_wled_seg_1",
            scene_wled_hue_entity.entity_id,
        },
        ItemType.SCRIPT: {
            "script.device",
            "script.area",
            "script.floor",
            "script.hue",
            "script.wled",
        },
    }
    assert search(ItemType.FLOOR, second_floor.floor_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.AUTOMATION: {"automation.scene", "automation.script"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.ENTITY: {
            wled_segment_2_entity.entity_id,
            person_paulus_entity.entity_id,
            scene_wled_hue_entity.entity_id,
            script_scene_entity.entity_id,
        },
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.PERSON: {person_paulus_entity.entity_id},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {script_scene_entity.entity_id, "script.nested"},
    }

    assert not search(ItemType.GROUP, "group.unknown")
    assert search(ItemType.GROUP, "group.wled") == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"wled"},
    }
    assert search(ItemType.GROUP, "group.hue") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"hue"},
    }
    assert search(ItemType.GROUP, "group.wled_hue") == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id, kitchen_area.id},
        ItemType.AUTOMATION: {"automation.group"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"hue", "wled"},
        ItemType.SCRIPT: {"script.group"},
    }

    assert not search(ItemType.INTEGRATION, "unknown")
    assert search(ItemType.INTEGRATION, "wled") == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id},
        ItemType.AUTOMATION: {"automation.wled_entity", "automation.wled_device"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            "light.wled_platform_config_source",
            "light.wled_config_entry_source",
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.GROUP: {"group.wled", "group.wled_hue"},
        ItemType.SCENE: {"scene.scene_wled_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.wled"},
    }
    assert search(ItemType.INTEGRATION, "hue") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.GROUP: {"group.hue", "group.wled_hue"},
        ItemType.SCENE: {"scene.scene_hue_seg_1", scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.device", "script.hue"},
    }

    assert not search(ItemType.LABEL, "unknown")
    assert search(ItemType.LABEL, label_christmas.label_id) == {
        ItemType.AREA: {living_room_area.id},
        ItemType.AUTOMATION: {"automation.label"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"wled"},
    }
    assert search(ItemType.LABEL, label_energy.label_id) == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {hue_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"hue"},
    }
    assert search(ItemType.LABEL, label_other.label_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.ENTITY: {
            scene_wled_hue_entity.entity_id,
            person_paulus_entity.entity_id,
            script_scene_entity.entity_id,
        },
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.PERSON: {person_paulus_entity.entity_id},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {"script.label", script_scene_entity.entity_id},
    }

    assert not search(ItemType.PERSON, "person.unknown")
    assert search(ItemType.PERSON, person_paulus_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id},
        ItemType.CONFIG_ENTRY: {mobile_app_config_entry.entry_id},
        ItemType.DEVICE: {mobile_app_device.id},
        ItemType.ENTITY: {"device_tracker.paulus_iphone"},
        ItemType.FLOOR: {second_floor.floor_id},
        ItemType.INTEGRATION: {"mobile_app"},
        ItemType.LABEL: {label_other.label_id},
    }

    assert not search(ItemType.SCENE, "scene.unknown")
    assert search(ItemType.SCENE, "scene.scene_wled_seg_1") == {
        ItemType.AREA: {living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {wled_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"wled"},
    }
    assert search(ItemType.SCENE, "scene.scene_hue_seg_1") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {hue_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"hue"},
    }
    assert search(ItemType.SCENE, scene_wled_hue_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id, kitchen_area.id},
        ItemType.AUTOMATION: {"automation.scene"},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"hue", "wled"},
        ItemType.LABEL: {label_other.label_id},
        ItemType.SCRIPT: {script_scene_entity.entity_id},
    }

    assert not search(ItemType.SCRIPT, "script.unknown")
    assert search(ItemType.SCRIPT, "script.blueprint_script_1") == {
        ItemType.ENTITY: {"light.kitchen"},
        ItemType.SCRIPT_BLUEPRINT: {"test_service.yaml"},
    }
    assert search(ItemType.SCRIPT, "script.blueprint_script_2") == {
        ItemType.ENTITY: {"light.kitchen"},
        ItemType.SCRIPT_BLUEPRINT: {"test_service.yaml"},
    }
    assert search(ItemType.SCRIPT, "script.wled") == {
        ItemType.AREA: {living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id},
        ItemType.ENTITY: {wled_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"wled"},
    }
    assert search(ItemType.SCRIPT, "script.hue") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.ENTITY: {hue_segment_1_entity.entity_id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"hue"},
    }
    assert search(ItemType.SCRIPT, "script.script_with_templated_services") == {}
    assert search(ItemType.SCRIPT, "script.device") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.CONFIG_ENTRY: {hue_config_entry.entry_id},
        ItemType.DEVICE: {hue_device.id},
        ItemType.FLOOR: {first_floor.floor_id},
        ItemType.INTEGRATION: {"hue"},
    }
    assert search(ItemType.SCRIPT, "script.floor") == {
        ItemType.FLOOR: {first_floor.floor_id},
    }
    assert search(ItemType.SCRIPT, "script.area") == {
        ItemType.AREA: {kitchen_area.id},
        ItemType.FLOOR: {first_floor.floor_id},
    }
    assert search(ItemType.SCRIPT, "script.label") == {
        ItemType.LABEL: {label_other.label_id},
    }
    assert search(ItemType.SCRIPT, "script.group") == {
        ItemType.AREA: {bedroom_area.id, living_room_area.id, kitchen_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            "group.wled_hue",
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.GROUP: {"group.wled_hue"},
        ItemType.INTEGRATION: {"hue", "wled"},
    }
    assert search(ItemType.SCRIPT, script_scene_entity.entity_id) == {
        ItemType.AREA: {bedroom_area.id, kitchen_area.id, living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
            scene_wled_hue_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"hue", "wled"},
        ItemType.LABEL: {label_other.label_id},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
    }
    assert search(ItemType.SCRIPT, "script.nested") == {
        ItemType.AREA: {bedroom_area.id, kitchen_area.id, living_room_area.id},
        ItemType.CONFIG_ENTRY: {wled_config_entry.entry_id, hue_config_entry.entry_id},
        ItemType.DEVICE: {wled_device.id, hue_device.id},
        ItemType.ENTITY: {
            wled_segment_1_entity.entity_id,
            wled_segment_2_entity.entity_id,
            hue_segment_1_entity.entity_id,
            hue_segment_2_entity.entity_id,
            scene_wled_hue_entity.entity_id,
            script_scene_entity.entity_id,
        },
        ItemType.FLOOR: {first_floor.floor_id, second_floor.floor_id},
        ItemType.INTEGRATION: {"hue", "wled"},
        ItemType.SCENE: {scene_wled_hue_entity.entity_id},
        ItemType.SCRIPT: {script_scene_entity.entity_id},
    }

    assert not search(ItemType.SCRIPT_BLUEPRINT, "unknown.yaml")
    assert search(ItemType.SCRIPT_BLUEPRINT, "test_service.yaml") == {
        ItemType.SCRIPT: {"script.blueprint_script_1", "script.blueprint_script_2"},
    }

    # WebSocket
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "search/related",
            "item_type": "device",
            "item_id": hue_device.id,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        ItemType.AREA: [kitchen_area.id],
        ItemType.ENTITY: unordered(
            [
                hue_segment_1_entity.entity_id,
                hue_segment_2_entity.entity_id,
            ]
        ),
        ItemType.GROUP: unordered(
            [
                "group.hue",
                "group.wled_hue",
            ]
        ),
        ItemType.CONFIG_ENTRY: [hue_config_entry.entry_id],
        ItemType.FLOOR: [first_floor.floor_id],
        ItemType.INTEGRATION: ["hue"],
        ItemType.SCENE: unordered(
            ["scene.scene_hue_seg_1", scene_wled_hue_entity.entity_id]
        ),
        ItemType.SCRIPT: unordered(["script.device", "script.hue"]),
    }


async def test_search_script_reference_cycle(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test search follows scripts that reference each other only once."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "script_a": {
                    "sequence": [
                        {
                            "condition": "state",
                            "entity_id": "script.script_b",
                            "state": "on",
                        },
                        {"action": "light.turn_on", "entity_id": "light.kitchen"},
                    ]
                },
                "script_b": {
                    "sequence": [
                        {
                            "condition": "state",
                            "entity_id": "script.script_a",
                            "state": "on",
                        },
                        {"action": "light.turn_on", "entity_id": "light.hallway"},
                    ]
                },
            }
        },
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "calls_script_a",
                "alias": "Calls script A",
                "triggers": {"trigger": "event", "event_type": "test_event"},
                "actions": {
                    "action": "script.turn_on",
                    "target": {"entity_id": "script.script_a"},
                },
            }
        },
    )

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "search/related",
            "item_type": "script",
            "item_id": "script.script_a",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        ItemType.ENTITY: unordered(
            [
                "light.hallway",
                "light.kitchen",
                "script.script_a",
                "script.script_b",
            ]
        ),
        ItemType.SCRIPT: ["script.script_b"],
    }

    await client.send_json(
        {
            "id": 2,
            "type": "search/related",
            "item_type": "automation",
            "item_id": "automation.calls_script_a",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        ItemType.ENTITY: unordered(
            [
                "light.hallway",
                "light.kitchen",
                "script.script_a",
                "script.script_b",
            ]
        ),
        ItemType.SCRIPT: unordered(["script.script_a", "script.script_b"]),
    }


async def test_search_pre_migration_composite_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test search maps between a pre-migration composite device and its splits.

    When a composite device is split into one device per config entry, each split
    device records the id of the pre-migration composite. Automations and scripts
    created before the split still reference the composite id, so:
    - searching a split device must return them, but not automations or scripts
      referencing only a sibling split,
    - searching such an automation or script must return the live split devices, not
      the virtual composite id, and
    - searching the composite id itself must return the union of the splits' config
      entries and integrations, since the restored composite spans them all.
    """
    assert await async_setup_component(hass, DOMAIN, {})

    entry_1 = MockConfigEntry(domain="test1")
    entry_1.add_to_hass(hass)
    entry_2 = MockConfigEntry(domain="test2")
    entry_2.add_to_hass(hass)

    device_1 = device_registry.async_get_or_create(
        config_entry_id=entry_1.entry_id, identifiers={("test1", "1")}
    )
    device_2 = device_registry.async_get_or_create(
        config_entry_id=entry_2.entry_id, identifiers={("test2", "2")}
    )

    # Simulate a migration split: both devices carry the pre-migration composite id
    composite_device_id = "composite00000000000000000000ab"
    device_registry._devices[device_1.id] = attr.evolve(
        device_1, composite_device_id=composite_device_id
    )
    device_registry._devices[device_2.id] = attr.evolve(
        device_2, composite_device_id=composite_device_id
    )

    def device_action(device_id: str) -> dict[str, dict[str, str]]:
        """Return a service call action targeting a device."""
        return {"service": "test.script", "target": {"device_id": device_id}}

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "composite",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [device_action(composite_device_id)],
                },
                {
                    "alias": "split_1",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [device_action(device_1.id)],
                },
                {
                    "alias": "split_2",
                    "trigger": {"platform": "template", "value_template": "true"},
                    "action": [device_action(device_2.id)],
                },
            ]
        },
    )

    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "composite": {"sequence": [device_action(composite_device_id)]},
                "split_2": {"sequence": [device_action(device_2.id)]},
            }
        },
    )

    def search(item_type: ItemType, item_id: str) -> dict[str, set[str]]:
        """Search."""
        searcher = Searcher(hass, {})
        return searcher.async_search(item_type, item_id)

    # Forward: searching a split device returns automations and scripts referencing
    # the pre-migration composite and the split itself, but not references to a
    # sibling split.
    assert search(ItemType.DEVICE, device_1.id) == {
        ItemType.AUTOMATION: {"automation.composite", "automation.split_1"},
        ItemType.SCRIPT: {"script.composite"},
        ItemType.CONFIG_ENTRY: {entry_1.entry_id},
        ItemType.INTEGRATION: {"test1"},
    }
    assert search(ItemType.DEVICE, device_2.id) == {
        ItemType.AUTOMATION: {"automation.composite", "automation.split_2"},
        ItemType.SCRIPT: {"script.composite", "script.split_2"},
        ItemType.CONFIG_ENTRY: {entry_2.entry_id},
        ItemType.INTEGRATION: {"test2"},
    }

    # Reverse: searching an automation or script that references the composite returns
    # the live split devices, not the virtual composite id.
    expected_reverse = {
        ItemType.DEVICE: {device_1.id, device_2.id},
        ItemType.CONFIG_ENTRY: {entry_1.entry_id, entry_2.entry_id},
        ItemType.INTEGRATION: {"test1", "test2"},
    }
    assert search(ItemType.AUTOMATION, "automation.composite") == expected_reverse
    assert search(ItemType.SCRIPT, "script.composite") == expected_reverse

    # Searching the composite id itself resolves it to the read-only composite device,
    # which belongs to every split's config entry, not just the base split's. Only
    # references to the composite id match; the splits' own references do not.
    assert search(ItemType.DEVICE, composite_device_id) == {
        ItemType.AUTOMATION: {"automation.composite"},
        ItemType.SCRIPT: {"script.composite"},
        ItemType.CONFIG_ENTRY: {entry_1.entry_id, entry_2.entry_id},
        ItemType.INTEGRATION: {"test1", "test2"},
    }


async def test_search_label_on_child_device(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test searching a label that is carried by a child device.

    A child device carrying a label is surfaced by a label search just like a
    mains device (dr.async_entries_for_label includes child devices). Resolving
    up the child yields the area it inherits from its parent (and that area's
    floor), plus the child's config entry and integration. The parent device is
    also returned: resolve-up follows the first-class child -> parent edge, which
    here contributes the same area / config entry / integration.
    """
    assert await async_setup_component(hass, DOMAIN, {})

    label = label_registry.async_create("Outlet")

    ground_floor = floor_registry.async_create("Ground Floor")
    utility_area = area_registry.async_create("Utility", floor_id=ground_floor.floor_id)

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    parent_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip")},
        name="Power strip",
    )
    device_registry.async_update_device(parent_device.id, area_id=utility_area.id)

    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip-outlet-1")},
        parent_device_id=parent_device.id,
        name="Outlet 1",
    )
    device_registry.async_update_child_device(child_device.id, labels={label.label_id})

    searcher = Searcher(hass, {})
    assert searcher.async_search(ItemType.LABEL, label.label_id) == {
        ItemType.DEVICE: {child_device.id, parent_device.id},
        ItemType.AREA: {utility_area.id},
        ItemType.FLOOR: {ground_floor.floor_id},
        ItemType.CONFIG_ENTRY: {config_entry.entry_id},
        ItemType.INTEGRATION: {"test"},
    }


async def test_search_child_devices(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test search surfaces the parent <-> child device relations.

    A config entry search surfaces the entry's child devices, which
    dr.async_entries_for_config_entry omits. Searching a parent device surfaces its
    child devices and their entities. Searching a child device surfaces its parent
    device (resolve-up), but not the parent's own entities: the parent is resolved
    up, not fully searched, so unrelated sibling children are not pulled in.
    """
    assert await async_setup_component(hass, DOMAIN, {})

    ground_floor = floor_registry.async_create("Ground Floor")
    utility_area = area_registry.async_create("Utility", floor_id=ground_floor.floor_id)

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    parent_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip")},
        name="Power strip",
    )
    device_registry.async_update_device(parent_device.id, area_id=utility_area.id)

    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "strip-outlet-1")},
        parent_device_id=parent_device.id,
        name="Outlet 1",
    )

    parent_entity = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "strip-power",
        config_entry=config_entry,
        device_id=parent_device.id,
    )
    child_entity = entity_registry.async_get_or_create(
        "switch",
        "test",
        "outlet-1-switch",
        config_entry=config_entry,
        device_id=child_device.id,
    )

    def search(item_type: ItemType, item_id: str) -> dict[str, set[str]]:
        """Search."""
        searcher = Searcher(hass, {})
        return searcher.async_search(item_type, item_id)

    # A config entry search surfaces both the mains device and its child device,
    # together with the entities of each.
    assert search(ItemType.CONFIG_ENTRY, config_entry.entry_id) == {
        ItemType.DEVICE: {parent_device.id, child_device.id},
        ItemType.ENTITY: {parent_entity.entity_id, child_entity.entity_id},
        ItemType.AREA: {utility_area.id},
        ItemType.FLOOR: {ground_floor.floor_id},
        ItemType.INTEGRATION: {"test"},
    }

    # Searching the parent device surfaces its child device and the child's entity.
    assert search(ItemType.DEVICE, parent_device.id) == {
        ItemType.DEVICE: {child_device.id},
        ItemType.ENTITY: {parent_entity.entity_id, child_entity.entity_id},
        ItemType.AREA: {utility_area.id},
        ItemType.FLOOR: {ground_floor.floor_id},
        ItemType.CONFIG_ENTRY: {config_entry.entry_id},
        ItemType.INTEGRATION: {"test"},
    }

    # Searching the child device surfaces its parent device, but not the parent's
    # own entity: the parent is resolved up, not fully searched.
    assert search(ItemType.DEVICE, child_device.id) == {
        ItemType.DEVICE: {parent_device.id},
        ItemType.ENTITY: {child_entity.entity_id},
        ItemType.AREA: {utility_area.id},
        ItemType.FLOOR: {ground_floor.floor_id},
        ItemType.CONFIG_ENTRY: {config_entry.entry_id},
        ItemType.INTEGRATION: {"test"},
    }


ALL_ENTITIES = {
    "light.enabled",
    "light.disabled",
    "light.disabled_area_override",
    "light.child_enabled",
    "light.child_disabled",
}
PARENT_DEVICE_DEFAULT = {"light.enabled", "light.child_enabled"}
AREA_DEFAULT = {"light.enabled", "light.disabled_area_override", "light.child_enabled"}


@pytest.mark.parametrize(
    ("item_type", "item_key", "expected_default", "expected_included"),
    [
        pytest.param(
            ItemType.DEVICE, "device", PARENT_DEVICE_DEFAULT, ALL_ENTITIES, id="device"
        ),
        pytest.param(
            ItemType.DEVICE,
            "child_device",
            {"light.child_enabled"},
            {"light.child_enabled", "light.child_disabled"},
            id="child_device",
        ),
        pytest.param(ItemType.AREA, "area", AREA_DEFAULT, ALL_ENTITIES, id="area"),
        pytest.param(ItemType.FLOOR, "floor", AREA_DEFAULT, ALL_ENTITIES, id="floor"),
    ],
)
async def test_search_include_disabled_entities(
    hass: HomeAssistant,
    search_item_ids: dict[str, str],
    item_type: ItemType,
    item_key: str,
    expected_default: set[str],
    expected_included: set[str],
) -> None:
    """Test device-inherited disabled entities are only returned when requested.

    A child device is searched both directly and through the area and floor it
    inherits from its parent. Searching the child does not return the parent's
    entities, because the parent is only resolved up.
    """
    item_id = search_item_ids[item_key]

    searcher = Searcher(hass, {})
    assert (
        searcher.async_search(item_type, item_id)[ItemType.ENTITY] == expected_default
    )

    searcher = Searcher(hass, {}, include_disabled_entities=True)
    assert (
        searcher.async_search(item_type, item_id)[ItemType.ENTITY] == expected_included
    )


@pytest.mark.parametrize(
    ("extra_msg", "expected"),
    [
        pytest.param({}, PARENT_DEVICE_DEFAULT, id="key_omitted"),
        pytest.param(
            {"include_disabled_entities": False},
            PARENT_DEVICE_DEFAULT,
            id="explicit_false",
        ),
        pytest.param(
            {"include_disabled_entities": True}, ALL_ENTITIES, id="explicit_true"
        ),
    ],
)
async def test_search_related_include_disabled_entities_websocket(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    search_item_ids: dict[str, str],
    extra_msg: dict[str, bool],
    expected: set[str],
) -> None:
    """Test the websocket command accepts the new option, and defaults it to False."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "search/related",
            "item_type": "device",
            "item_id": search_item_ids["device"],
        }
        | extra_msg
    )
    response = await client.receive_json()

    assert response["success"]
    assert response["result"][ItemType.ENTITY] == unordered(list(expected))


@pytest.mark.parametrize(
    ("item_type", "extractor_name"),
    [
        (ItemType.AUTOMATION, "entities_in_automation"),
        (ItemType.SCRIPT, "entities_in_script"),
    ],
)
async def test_search_related_resolves_entity_registry_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    item_type: ItemType,
    extractor_name: str,
) -> None:
    """Related search resolves registry IDs from automations and scripts."""
    entity = entity_registry.async_get_or_create(
        "light", "test", "search-reference", suggested_object_id="reference"
    )
    module = automation if item_type == ItemType.AUTOMATION else script
    monkeypatch.setattr(
        module,
        extractor_name,
        lambda *_: [entity.id, "light.missing", "0" * 32],
    )

    assert await async_setup_component(hass, DOMAIN, {})

    result = Searcher(hass, {}).async_search(item_type, f"{item_type}.test")
    assert result[ItemType.ENTITY] == {entity.entity_id, "light.missing"}

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "search/related",
            "item_type": item_type,
            "item_id": f"{item_type}.test",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"][ItemType.ENTITY] == unordered(
        [entity.entity_id, "light.missing"]
    )


@pytest.mark.parametrize("item_type", [ItemType.AUTOMATION, ItemType.SCRIPT])
async def test_search_related_real_device_action_registry_ids(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    item_type: ItemType,
) -> None:
    """Find entities from real automation and script device-action configs."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "search-registry-device-action")},
    )
    entity = entity_registry.async_get_or_create(
        "light",
        "test",
        "search-registry-device-action",
        suggested_object_id="registry_device_action",
        config_entry=config_entry,
        device_id=device.id,
    )

    # UI-created device actions store registry UUIDs rather than entity IDs.
    device_action = {
        "domain": "light",
        "device_id": device.id,
        "entity_id": entity.id,
        "type": "turn_on",
    }
    assert entity.id != entity.entity_id

    if item_type == ItemType.AUTOMATION:
        component = "automation"
        config = {
            component: [
                {
                    "alias": "registry_device_action",
                    "trigger": {
                        "platform": "template",
                        "value_template": "true",
                    },
                    "action": [device_action],
                }
            ]
        }
    else:
        component = "script"
        config = {
            component: {
                "registry_device_action": {"sequence": [device_action]},
            }
        }

    assert await async_setup_component(hass, component, config)
    await hass.async_block_till_done()
    item_id = f"{component}.registry_device_action"
    assert hass.states.get(item_id) is not None

    # Read references from actual loaded configurations, not mocked extractors.
    references = (
        automation.entities_in_automation(hass, item_id)
        if item_type == ItemType.AUTOMATION
        else script.entities_in_script(hass, item_id)
    )
    assert entity.id in references or entity.entity_id in references

    assert await async_setup_component(hass, DOMAIN, {})
    assert Searcher(hass, {}).async_search(item_type, item_id)[ItemType.ENTITY] == {
        entity.entity_id
    }

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "search/related",
            "item_type": item_type,
            "item_id": item_id,
        }
    )
    response = await client.receive_json()
    assert response["success"], response
    assert response["result"][ItemType.ENTITY] == unordered([entity.entity_id])


@pytest.mark.parametrize("include_disabled_entities", [False, True])
async def test_search_related_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    include_disabled_entities: bool,
) -> None:
    """Test the related devices of every automation, scene and script."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "device")}
    )
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "child")},
        parent_device_id=device.id,
        name="Child",
    )
    device_entity = entity_registry.async_get_or_create(
        "light",
        "test",
        "device",
        suggested_object_id="device",
        config_entry=config_entry,
        device_id=device.id,
    )
    child_entity = entity_registry.async_get_or_create(
        "light",
        "test",
        "child",
        suggested_object_id="child",
        config_entry=config_entry,
        device_id=child_device.id,
    )
    disabled_entity = entity_registry.async_get_or_create(
        "light",
        "test",
        "disabled",
        suggested_object_id="disabled",
        config_entry=config_entry,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    deviceless_entity = entity_registry.async_get_or_create(
        "light", "test", "deviceless", suggested_object_id="deviceless"
    )

    def turn_on(target: dict[str, str]) -> dict[str, object]:
        return {"action": "light.turn_on", "target": target}

    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {
                    "name": "with_device",
                    "entities": {device_entity.entity_id: "on"},
                },
                {
                    "name": "without_device",
                    "entities": {deviceless_entity.entity_id: "on"},
                },
            ]
        },
    )
    # Scene entities are added by a task, wait for it to finish
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "with_device": {"sequence": [turn_on({"device_id": device.id})]},
                "nested_device": {
                    "sequence": [
                        {
                            "action": "script.turn_on",
                            "target": {"entity_id": "script.with_device"},
                        }
                    ]
                },
                "without_device": {
                    "sequence": [turn_on({"entity_id": deviceless_entity.entity_id})]
                },
                # A target of all entities references no device
                "all_entities": {"sequence": [turn_on({"entity_id": "all"})]},
            }
        },
    )

    automations: dict[str, dict[str, object]] = {
        "device": turn_on({"device_id": device.id}),
        "device_entity": turn_on({"entity_id": device_entity.entity_id}),
        "child_entity": turn_on({"entity_id": child_entity.entity_id}),
        "disabled_entity": turn_on({"entity_id": disabled_entity.entity_id}),
        "scene_with_device": {
            "action": "scene.turn_on",
            "target": {"entity_id": "scene.with_device"},
        },
        "script_with_device": {
            "action": "script.turn_on",
            "target": {"entity_id": "script.with_device"},
        },
        "deviceless_entity": turn_on({"entity_id": deviceless_entity.entity_id}),
        "all_entities": turn_on({"entity_id": "all"}),
        "no_target": {"action": "persistent_notification.create"},
    }
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": alias,
                    "triggers": {"trigger": "event", "event_type": "test"},
                    "actions": [action],
                }
                for alias, action in automations.items()
            ]
        },
    )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)

    expected = {
        ItemType.AUTOMATION: {
            "automation.device": [device.id],
            "automation.device_entity": [device.id],
            "automation.child_entity": [child_device.id],
            "automation.disabled_entity": [device.id],
            "automation.scene_with_device": [device.id],
            "automation.script_with_device": [device.id],
            "automation.deviceless_entity": [],
            "automation.all_entities": [],
            "automation.no_target": [],
        },
        ItemType.SCENE: {
            "scene.with_device": [device.id],
            "scene.without_device": [],
        },
        ItemType.SCRIPT: {
            "script.with_device": [device.id],
            "script.nested_device": [device.id],
            "script.without_device": [],
            "script.all_entities": [],
        },
    }

    for item_type, expected_devices in expected.items():
        await client.send_json_auto_id(
            {
                "type": "search/related_devices",
                "item_type": item_type,
                "include_disabled_entities": include_disabled_entities,
            }
        )
        response = await client.receive_json()
        assert response["success"]
        assert response["result"] == {
            item_id: unordered(device_ids)
            for item_id, device_ids in expected_devices.items()
        }

        # The devices are the ones search/related finds for each item
        for item_id, device_ids in expected_devices.items():
            await client.send_json_auto_id(
                {
                    "type": "search/related",
                    "item_type": item_type,
                    "item_id": item_id,
                    "include_disabled_entities": include_disabled_entities,
                }
            )
            response = await client.receive_json()
            assert response["success"]
            assert response["result"].get(ItemType.DEVICE, []) == unordered(device_ids)


async def test_search_related_devices_no_items(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the related devices when there are no items of the type."""
    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "search/related_devices", "item_type": "automation"}
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}


@pytest.mark.parametrize("item_type", ["device", "entity", "unknown"])
async def test_search_related_devices_invalid_item_type(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    item_type: str,
) -> None:
    """Test the related devices are only found for automations, scenes and scripts."""
    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "search/related_devices", "item_type": item_type}
    )
    response = await client.receive_json()
    assert not response["success"]
    assert response["error"]["code"] == "invalid_format"
