"""The tests for MQTT child devices."""

import json
from typing import Any
from unittest.mock import AsyncMock, call, patch

import probatio
import pytest
from pytest_homeassistant.common import async_fire_mqtt_message
from pytest_homeassistant.typing import MqttMockHAClientGenerator, WebSocketGenerator

from homeassistant.components.mqtt import MqttService
from homeassistant.components.mqtt.const import DOMAIN
from homeassistant.components.mqtt.models import DATA_MQTT
from homeassistant.components.mqtt.schemas import (
    MQTT_DEVICE_INFO_SCHEMA,
    MQTT_ENTITY_DEVICE_INFO_SCHEMA,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.setup import async_setup_component

PARENT_DEVICE = {"identifiers": ["parent"], "name": "Parent", "manufacturer": "Acme"}
CHILD_DEVICE = {"identifiers": ["sub"], "name": "Sub"}
SWITCH_ENTITY_ID = "switch.parent_sub_switch"
SWITCH_TOPIC = "homeassistant/switch/sw1/config"
DEVICE_TOPIC = "homeassistant/device/parent/config"
OTHER_DEVICE_TOPIC = "homeassistant/device/other/config"
REGISTRATION_WARNING = "Unable to register MQTT device"
ADD_ERROR = "Error adding entity"
UNIQUE_ID_REQUIRED = "'unique_id' is required when a 'child_device' is configured"
TRIGGER_TOPIC = "homeassistant/device_automation/trigger1/config"
TRIGGER_CONFIG = {
    "automation_type": "trigger",
    "topic": "button1",
    "type": "button_short_press",
    "subtype": "button_1",
}
TAG_TOPIC = "homeassistant/tag/tag1/config"
DISCOVERY_SWITCH = {
    "p": "switch",
    "name": "Switch",
    "cmd_t": "sw/set",
    "uniq_id": "sw1",
}
YAML_SWITCH = {
    "name": "YAML switch",
    "command_topic": "yaml/set",
    "unique_id": "yaml_sw",
}
YAML_CHILD_DEVICE = {
    "identifiers": ["parent"],
    "child_device": {"identifiers": ["sub1"], "name": "Sub 1"},
}
OTHER_TOPIC_CHILD_DEVICE = {
    "ids": ["sub1"],
    "name": "Sub 1",
    "cmps": {"sw1": {**DISCOVERY_SWITCH, "uniq_id": "sw1"}},
}


def _entry_id(hass: HomeAssistant) -> str:
    """Return the MQTT config entry id."""
    return hass.config_entries.async_entries(DOMAIN)[0].entry_id


def _get_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, identifier: str
) -> dr.DeviceEntry | None:
    """Return the main device with the identifier."""
    return device_registry.async_get_device_by_identifier(
        (DOMAIN, identifier), _entry_id(hass)
    )


def _get_child_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, identifier: str
) -> dr.ChildDeviceEntry | None:
    """Return the child device with the identifier."""
    return device_registry.async_get_child_device_by_identifier(
        (DOMAIN, identifier), _entry_id(hass)
    )


def _device_id(device: dr.DeviceEntry | dr.ChildDeviceEntry | None) -> str | None:
    """Return the ID of a device."""
    return None if device is None else device.id


def _switch_config(unique_id: str, device: dict[str, Any], name: str = "Switch") -> str:
    """Return a single component switch discovery payload."""
    return json.dumps(
        {
            "name": name,
            "command_topic": f"{unique_id}/set",
            "unique_id": unique_id,
            "device": device,
        }
    )


async def _discover_switch(
    hass: HomeAssistant, unique_id: str, device: dict[str, Any], name: str = "Switch"
) -> None:
    """Send a single component switch discovery message."""
    async_fire_mqtt_message(
        hass,
        f"homeassistant/switch/{unique_id}/config",
        _switch_config(unique_id, device, name),
    )
    await hass.async_block_till_done()


def _device_payload(
    components: dict[str, Any] | None = None,
    child_devices: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a device discovery payload of the parent device."""
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
    }
    if components is not None:
        payload["cmps"] = components
    if child_devices is not None:
        payload["cdevs"] = child_devices
    return payload


def _child_device_payload(
    identifier: str, name: str, components: dict[str, Any]
) -> dict[str, Any]:
    """Return the payload of a child device in a device discovery payload."""
    return {"ids": [identifier], "name": name, "cmps": components}


def _discovery_switch(unique_id: str) -> dict[str, Any]:
    """Return the config of a switch component in a device discovery payload."""
    return {**DISCOVERY_SWITCH, "uniq_id": unique_id}


async def _discover_device(hass: HomeAssistant, payload: dict[str, Any]) -> None:
    """Send a device discovery message of the parent device."""
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()


def _other_topic_payload(**options: Any) -> str:
    """Return a payload of another topic with child device sub1 of the parent."""
    return json.dumps(
        {
            "dev": {"ids": ["parent"], "name": "Parent"},
            "o": {"name": "Bar2Mqtt"},
            "cdevs": [OTHER_TOPIC_CHILD_DEVICE],
            **options,
        }
    )


async def _remove_device(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, device_id: str
) -> dict[str, Any]:
    """Remove a device from the UI and return the response."""
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device_id)
    await hass.async_block_till_done()
    return response


def _child_device_removal_error(application: str, topic: str) -> dict[str, Any]:
    """Return the error of removing child device Sub 1 that shares its topic."""
    return {
        "code": "home_assistant_error",
        "message": (
            "Child device Sub 1 could not be removed, because the MQTT device discovery "
            f"config that {application} publishes on topic {topic} also has other "
            f"components. Configure {application} to no longer send this child device"
        ),
        "translation_domain": DOMAIN,
        "translation_key": "child_device_removal_not_possible",
        "translation_placeholders": {
            "device": "Sub 1",
            "application": application,
            "topic": topic,
        },
    }


def test_child_device_schema() -> None:
    """Test a valid child device config."""
    assert MQTT_ENTITY_DEVICE_INFO_SCHEMA(
        {"identifiers": ["parent"], "child_device": {"identifiers": "sub"}}
    )["child_device"] == {"identifiers": ["sub"]}


@pytest.mark.parametrize(
    ("schema", "child_device"),
    [
        pytest.param(MQTT_ENTITY_DEVICE_INFO_SCHEMA, {}, id="no_identifiers"),
        pytest.param(
            MQTT_ENTITY_DEVICE_INFO_SCHEMA, {"identifiers": []}, id="empty_identifiers"
        ),
        pytest.param(
            MQTT_ENTITY_DEVICE_INFO_SCHEMA,
            {"identifiers": ["sub"], "via_device": "hub"},
            id="device_option",
        ),
        pytest.param(
            MQTT_DEVICE_INFO_SCHEMA, {"identifiers": ["sub"]}, id="not_supported"
        ),
    ],
)
def test_invalid_child_device_schema(
    schema: probatio.All, child_device: dict[str, Any]
) -> None:
    """Test an invalid child device config."""
    with pytest.raises(probatio.Invalid):
        schema({"identifiers": ["parent"], "child_device": child_device})


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            _switch_config("sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}),
            id="full",
        ),
        pytest.param(
            json.dumps(
                {
                    "name": "Switch",
                    "cmd_t": "sw1/set",
                    "uniq_id": "sw1",
                    "dev": {
                        "ids": ["parent"],
                        "name": "Parent",
                        "mf": "Acme",
                        "cdev": {"ids": ["sub"], "name": "Sub"},
                    },
                }
            ),
            id="abbreviated",
        ),
    ],
)
async def test_single_component_discovery_with_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    payload: str,
) -> None:
    """Test the entity is linked to the child device of the parent device."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, SWITCH_TOPIC, payload)
    await hass.async_block_till_done()

    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    assert parent.name == "Parent"
    assert parent.manufacturer == "Acme"
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    assert child_device.name == "Sub"
    assert child_device.parent_device_id == parent.id

    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            {
                "device": {"identifiers": ["parent"], "name": "Parent"},
                "origin": {"name": "Foo2Mqtt"},
                "child_devices": [
                    {
                        "identifiers": ["sub1"],
                        "name": "Sub 1",
                        "components": {
                            "switch1": {
                                "platform": "switch",
                                "name": "Switch",
                                "command_topic": "switch1/set",
                                "unique_id": "switch1",
                            }
                        },
                    },
                    {
                        "identifiers": ["sub2"],
                        "name": "Sub 2",
                        "components": {
                            "switch2": {
                                "platform": "switch",
                                "name": "Switch",
                                "command_topic": "switch2/set",
                                "unique_id": "switch2",
                            }
                        },
                    },
                ],
                "components": {
                    "rssi": {
                        "platform": "sensor",
                        "name": "RSSI",
                        "state_topic": "rssi",
                        "unique_id": "rssi",
                    },
                },
            },
            id="full",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"], "name": "Parent"},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [
                    {
                        "ids": ["sub1"],
                        "name": "Sub 1",
                        "cmps": {
                            "switch1": {
                                "p": "switch",
                                "name": "Switch",
                                "cmd_t": "switch1/set",
                                "uniq_id": "switch1",
                            }
                        },
                    },
                    {
                        "ids": ["sub2"],
                        "name": "Sub 2",
                        "cmps": {
                            "switch2": {
                                "p": "switch",
                                "name": "Switch",
                                "cmd_t": "switch2/set",
                                "uniq_id": "switch2",
                            }
                        },
                    },
                ],
                "cmps": {
                    "rssi": {
                        "p": "sensor",
                        "name": "RSSI",
                        "stat_t": "rssi",
                        "uniq_id": "rssi",
                    },
                },
            },
            id="abbreviated",
        ),
    ],
)
async def test_device_discovery_with_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    payload: dict[str, Any],
) -> None:
    """Test the child devices and their components in device based discovery."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    parent = _get_device(hass, device_registry, "parent")
    child_device_1 = _get_child_device(hass, device_registry, "sub1")
    child_device_2 = _get_child_device(hass, device_registry, "sub2")
    assert parent is not None
    assert child_device_1 is not None
    assert child_device_2 is not None
    assert child_device_1.parent_device_id == parent.id
    assert child_device_2.parent_device_id == parent.id

    switch_1 = entity_registry.async_get("switch.parent_sub_1_switch")
    switch_2 = entity_registry.async_get("switch.parent_sub_2_switch")
    rssi = entity_registry.async_get("sensor.parent_rssi")
    assert switch_1 is not None
    assert switch_2 is not None
    assert rssi is not None
    assert switch_1.device_id == child_device_1.id
    assert switch_2.device_id == child_device_2.id
    # The shared device config is not altered by the child devices
    assert rssi.device_id == parent.id


async def test_device_discovery_with_child_devices_only(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test device based discovery without components of the device itself."""
    await mqtt_mock_entry()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw": DISCOVERY_SWITCH}}],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    assert _get_device(hass, device_registry, "parent") is not None
    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        pytest.param(
            {"dev": {"ids": ["parent"]}, "o": {"name": "Foo2Mqtt"}},
            "At least one of 'components' or 'child_devices' is required",
            id="no_components",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [{"ids": ["sub"], "cmps": {"sw": DISCOVERY_SWITCH}}],
                "cmps": {"sw": DISCOVERY_SWITCH},
            },
            "Duplicate component IDs: sw",
            id="duplicate_component_id_device_and_child",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [
                    {"ids": ["sub1"], "cmps": {"sw": DISCOVERY_SWITCH}},
                    {"ids": ["sub2"], "cmps": {"sw": DISCOVERY_SWITCH}},
                ],
            },
            "Duplicate component IDs: sw",
            id="duplicate_component_id_children",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [
                    {"ids": ["sub"], "cmps": {"sw1": DISCOVERY_SWITCH}},
                    {"ids": ["sub"], "cmps": {"sw2": DISCOVERY_SWITCH}},
                ],
            },
            "Duplicate child device identifiers: sub",
            id="duplicate_child_identifiers",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [{"ids": ["parent"], "cmps": {"sw": DISCOVERY_SWITCH}}],
            },
            "Child device identifiers must differ from the device identifiers: parent",
            id="child_identifiers_of_device",
        ),
        pytest.param(
            {"dev": {"ids": ["parent"]}, "o": {"name": "Foo2Mqtt"}, "cdevs": ["sub"]},
            "at 'child_devices[0]'",
            id="child_not_a_mapping",
        ),
        pytest.param(
            {"dev": {"ids": ["parent"]}, "o": {"name": "Foo2Mqtt"}, "cdevs": 1},
            "at 'child_devices'",
            id="child_devices_not_a_list",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [{"cmps": {"sw": DISCOVERY_SWITCH}}],
            },
            "required key not provided",
            id="child_without_identifiers",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [{"ids": ["sub"]}],
            },
            "required key not provided",
            id="child_without_components",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [
                    {
                        "ids": ["sub"],
                        "mf": "Acme",
                        "cmps": {"sw": DISCOVERY_SWITCH},
                    }
                ],
            },
            "not a valid option",
            id="child_with_device_option",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [
                    {
                        "ids": ["sub"],
                        "cmps": {
                            "trigger1": {"p": "device_automation", **TRIGGER_CONFIG}
                        },
                    }
                ],
            },
            "value must be one of",
            id="child_device_trigger",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [
                    {"ids": ["sub"], "cmps": {"tag1": {"p": "tag", "topic": "tag1"}}}
                ],
            },
            "value must be one of",
            id="child_tag",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cmps": {"sw": None},
            },
            "expected a mapping",
            id="component_not_a_mapping",
        ),
        pytest.param(
            {
                "dev": {"ids": ["parent"]},
                "o": {"name": "Foo2Mqtt"},
                "cdevs": [{"ids": ["sub"], "cmps": {"sw": 1}}],
            },
            "expected a mapping",
            id="child_component_not_a_mapping",
        ),
    ],
)
async def test_invalid_device_discovery_child_devices(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    payload: dict[str, Any],
    error: str,
) -> None:
    """Test invalid child devices in device based discovery are rejected."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    assert "Invalid MQTT device discovery payload for parent" in caplog.text
    assert error in caplog.text
    assert not device_registry.devices


async def test_device_discovery_update_child_devices(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test moving and removing components of child devices with device discovery."""
    await mqtt_mock_entry()
    device = {"ids": ["parent"], "name": "Parent"}
    origin = {"name": "Foo2Mqtt"}
    payload: dict[str, Any] = {
        "dev": device,
        "o": origin,
        "cmps": {"sw": DISCOVERY_SWITCH},
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    entity_id = "switch.parent_switch"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == parent.id

    # Move the component from the device to a child device
    payload = {
        "dev": device,
        "o": origin,
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw": DISCOVERY_SWITCH}}],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id

    # Remove the component, the child device and its parent are cleaned up
    payload = {"dev": device, "o": origin, "cdevs": [{"ids": ["sub"], "cmps": {}}]}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert entity_registry.async_get(entity_id) is None
    assert _get_child_device(hass, device_registry, "sub") is None
    assert _get_device(hass, device_registry, "parent") is None


@pytest.mark.parametrize(
    ("component_id", "removed_components", "entity_id", "removed_entity_ids"),
    [
        pytest.param(
            "sw2",
            {("switch", "parent sw1")},
            "switch.parent_sub_2_switch",
            ["switch.parent_sub_1_switch"],
            id="replace_component",
        ),
        pytest.param(
            "sw1", set(), "switch.parent_sub_1_switch", [], id="move_component"
        ),
    ],
)
async def test_device_discovery_replace_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    component_id: str,
    removed_components: set[tuple[str, str]],
    entity_id: str,
    removed_entity_ids: list[str],
) -> None:
    """Test replacing the child device of a parent without components keeps it."""
    mqtt_mock = await mqtt_mock_entry()
    await _discover_device(
        hass,
        _device_payload(
            child_devices=[
                _child_device_payload(
                    "sub1", "Sub 1", {"sw1": _discovery_switch("sw1")}
                )
            ]
        ),
    )
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    assert _get_child_device(hass, device_registry, "sub1") is not None
    mqtt_mock.async_publish.reset_mock()

    payload = _device_payload(
        child_devices=[
            _child_device_payload(
                "sub2", "Sub 2", {component_id: _discovery_switch(component_id)}
            )
        ]
    )

    await _discover_device(hass, payload)
    assert _device_id(_get_device(hass, device_registry, "parent")) == parent.id
    assert _get_child_device(hass, device_registry, "sub1") is None
    child_2 = _get_child_device(hass, device_registry, "sub2")
    assert child_2 is not None
    assert child_2.parent_device_id == parent.id
    for removed_entity_id in removed_entity_ids:
        assert not entity_registry.async_is_registered(removed_entity_id)
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_2.id
    # Clearing the device discovery topic would remove all device components
    mqtt_mock.async_publish.assert_not_called()


async def test_device_discovery_platform_only_component_is_omitted(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a component with only a platform is removed like an omitted one."""
    mqtt_mock = await mqtt_mock_entry()
    components = {"sw": _discovery_switch("sw")}
    child_device_1 = _child_device_payload(
        "sub1", "Sub 1", {"sw1": _discovery_switch("sw1")}
    )
    await _discover_device(
        hass,
        _device_payload(
            components,
            [
                child_device_1,
                _child_device_payload(
                    "sub2", "Sub 2", {"sw2": _discovery_switch("sw2")}
                ),
            ],
        ),
    )
    parent = _get_device(hass, device_registry, "parent")
    child_2 = _get_child_device(hass, device_registry, "sub2")
    assert parent is not None
    assert child_2 is not None
    mqtt_mock.async_publish.reset_mock()

    payload = _device_payload(
        components,
        [
            child_device_1,
            _child_device_payload("sub2", "Sub 2", {"sw2": {"p": "switch"}}),
        ],
    )

    await _discover_device(hass, payload)
    assert not entity_registry.async_is_registered("switch.parent_sub_2_switch")
    assert _get_child_device(hass, device_registry, "sub2") is None
    assert _device_id(_get_device(hass, device_registry, "parent")) == parent.id
    assert entity_registry.async_is_registered("switch.parent_sub_1_switch")
    assert entity_registry.async_is_registered("switch.parent_switch")
    mqtt_mock.async_publish.assert_not_called()


async def test_device_discovery_replace_last_component_with_platform_only(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a payload with only a new component with only a platform has none left.

    The device is removed with its last component.
    """
    await mqtt_mock_entry()
    await _discover_device(hass, _device_payload({"sw1": _discovery_switch("sw1")}))
    assert _get_device(hass, device_registry, "parent") is not None

    payload = _device_payload({"sw2": {"p": "switch"}})

    await _discover_device(hass, payload)
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is None
    assert _get_device(hass, device_registry, "parent") is None


async def test_device_discovery_omitted_child_device_with_numeric_identifier(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test omitting a child device with a numeric identifier removes it."""
    await mqtt_mock_entry()
    components = {"sw": _discovery_switch("sw")}
    await _discover_device(
        hass,
        _device_payload(
            components,
            [{"ids": [1], "name": "One", "cmps": {"sw1": _discovery_switch("sw1")}}],
        ),
    )
    assert _get_child_device(hass, device_registry, "1") is not None

    await _discover_device(hass, _device_payload(components))
    assert _get_child_device(hass, device_registry, "1") is None
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is None


async def test_device_discovery_parent_change_removes_old_parent_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a payload with another parent device removes the old empty devices."""
    await mqtt_mock_entry()
    await _discover_device(
        hass,
        _device_payload(
            child_devices=[
                _child_device_payload(
                    "sub1", "Sub 1", {"sw1": _discovery_switch("sw1")}
                )
            ]
        ),
    )
    assert _get_device(hass, device_registry, "parent") is not None
    assert _get_child_device(hass, device_registry, "sub1") is not None

    payload = {
        **_device_payload(
            child_devices=[
                _child_device_payload(
                    "sub2", "Sub 2", {"sw2": _discovery_switch("sw2")}
                )
            ]
        ),
        "dev": {"ids": ["new_parent"], "name": "New parent"},
    }
    await _discover_device(hass, payload)
    assert _get_child_device(hass, device_registry, "sub1") is None
    assert _get_device(hass, device_registry, "parent") is None
    new_parent = _get_device(hass, device_registry, "new_parent")
    child_device_2 = _get_child_device(hass, device_registry, "sub2")
    assert new_parent is not None
    assert child_device_2 is not None
    assert child_device_2.parent_device_id == new_parent.id


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                "switch": [
                    {
                        "name": "Switch",
                        "command_topic": "sw1/set",
                        "unique_id": "sw1",
                        "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
                    }
                ]
            }
        }
    ],
)
async def test_yaml_with_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a manually configured entity on a child device."""
    await mqtt_mock_entry()

    parent = _get_device(hass, device_registry, "parent")
    child_device = _get_child_device(hass, device_registry, "sub")
    assert parent is not None
    assert child_device is not None
    assert child_device.parent_device_id == parent.id
    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id


async def test_discovery_without_unique_id_ignores_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the device config is ignored for an entity without unique ID."""
    await mqtt_mock_entry()
    payload = {
        "name": "Switch",
        "command_topic": "sw1/set",
        "device": {**PARENT_DEVICE, "via_device": "hub"},
    }
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    # Discovery update
    payload["name"] = "Updated"
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    state = hass.states.get("switch.switch")
    assert state is not None
    assert state.name == "Updated"
    assert not device_registry.devices


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                "switch": [
                    {
                        "name": "Switch",
                        "command_topic": "sw1/set",
                        "device": {**PARENT_DEVICE, "via_device": "hub"},
                    }
                ]
            }
        }
    ],
)
async def test_yaml_without_unique_id_ignores_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the device config is ignored for a YAML entity without unique ID."""
    await mqtt_mock_entry()

    assert hass.states.get("switch.switch") is not None
    assert not device_registry.devices


async def test_discovery_child_device_requires_unique_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a discovered child device requires a unique ID."""
    await mqtt_mock_entry()
    payload = {
        "name": "Switch",
        "command_topic": "sw1/set",
        "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
    }
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    assert UNIQUE_ID_REQUIRED in caplog.text
    assert hass.states.get("switch.switch") is None
    assert not device_registry.devices


async def test_discovery_update_child_device_requires_unique_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a discovery update adding a child device requires a unique ID."""
    await mqtt_mock_entry()
    payload: dict[str, Any] = {"name": "Switch", "command_topic": "sw1/set"}
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert hass.states.get("switch.switch") is not None

    payload["name"] = "Updated"
    payload["device"] = {**PARENT_DEVICE, "child_device": CHILD_DEVICE}
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    assert UNIQUE_ID_REQUIRED in caplog.text
    state = hass.states.get("switch.switch")
    assert state is not None
    assert state.name == "Switch"
    assert not device_registry.devices


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                "switch": [
                    {
                        "name": "Switch",
                        "command_topic": "sw1/set",
                        "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
                    },
                    {
                        "name": "Other",
                        "command_topic": "other/set",
                        "unique_id": "other",
                    },
                ]
            }
        }
    ],
)
async def test_yaml_child_device_requires_unique_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a manually configured child device requires a unique ID."""
    await mqtt_mock_entry()

    assert UNIQUE_ID_REQUIRED in caplog.text
    assert hass.states.get("switch.switch") is None
    assert hass.states.get("switch.other") is not None
    assert not device_registry.devices


async def test_child_device_not_allowed_in_device_discovery_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a child device is rejected in the shared device of device discovery."""
    await mqtt_mock_entry()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent", "cdev": {"ids": ["sub"]}},
        "o": {"name": "Foo2Mqtt"},
        "cmps": {
            "switch1": {
                "p": "switch",
                "cmd_t": "switch1/set",
                "uniq_id": "switch1",
            },
        },
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    assert "Invalid MQTT device discovery payload for parent" in caplog.text
    assert _get_device(hass, device_registry, "parent") is None
    assert _get_child_device(hass, device_registry, "sub") is None


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        pytest.param(
            "homeassistant/device_automation/trigger1/config",
            {
                "automation_type": "trigger",
                "topic": "button1",
                "type": "button_short_press",
                "subtype": "button_1",
                "dev": {"ids": ["parent"], "cdev": {"ids": ["sub"]}},
            },
            id="device_trigger",
        ),
        pytest.param(
            "homeassistant/tag/tag1/config",
            {
                "topic": "tag1",
                "dev": {"ids": ["parent"], "cdev": {"ids": ["sub"]}},
            },
            id="tag",
        ),
    ],
)
@pytest.mark.usefixtures("tag_mock")
async def test_child_device_not_supported_for_device_triggers_and_tags(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    topic: str,
    payload: dict[str, Any],
) -> None:
    """Test device triggers and tags reject a child device."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, topic, json.dumps(payload))
    await hass.async_block_till_done()

    assert "not a valid option" in caplog.text
    assert "at 'device.child_device'" in caplog.text
    assert _get_device(hass, device_registry, "parent") is None
    assert _get_child_device(hass, device_registry, "sub") is None


async def test_discovery_update_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a discovery update adds, changes, removes and replaces the devices."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", PARENT_DEVICE)
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    entity_id = "switch.parent_switch"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == parent.id

    # Add a child device
    await _discover_switch(
        hass, "sw1", {**PARENT_DEVICE, "child_device": {"identifiers": ["sub1"]}}
    )
    child_device_1 = _get_child_device(hass, device_registry, "sub1")
    assert child_device_1 is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device_1.id

    # Change the child device, the old child device is cleaned up
    await _discover_switch(
        hass, "sw1", {**PARENT_DEVICE, "child_device": {"identifiers": ["sub2"]}}
    )
    child_device_2 = _get_child_device(hass, device_registry, "sub2")
    assert child_device_2 is not None
    assert _get_child_device(hass, device_registry, "sub1") is None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device_2.id

    # Remove the child device, the entity moves back to the parent device
    await _discover_switch(hass, "sw1", PARENT_DEVICE)
    assert _get_child_device(hass, device_registry, "sub2") is None
    assert _get_device(hass, device_registry, "parent") == parent
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == parent.id

    # Replace the device with another parent and child device
    await _discover_switch(
        hass,
        "sw1",
        {
            "identifiers": ["parent2"],
            "name": "Parent 2",
            "child_device": {"identifiers": ["sub3"]},
        },
    )
    assert _get_device(hass, device_registry, "parent") is None
    parent_2 = _get_device(hass, device_registry, "parent2")
    child_device_3 = _get_child_device(hass, device_registry, "sub3")
    assert parent_2 is not None
    assert child_device_3 is not None
    assert child_device_3.parent_device_id == parent_2.id
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device_3.id

    # Replace the parent and child device with a device without child device
    await _discover_switch(hass, "sw1", {"identifiers": ["plain"], "name": "Plain"})
    assert _get_child_device(hass, device_registry, "sub3") is None
    assert _get_device(hass, device_registry, "parent2") is None
    plain = _get_device(hass, device_registry, "plain")
    assert plain is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == plain.id


@pytest.mark.parametrize(
    "enabled_by_default",
    [pytest.param(True, id="enabled"), pytest.param(False, id="disabled")],
)
async def test_device_discovery_keeps_single_component_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    enabled_by_default: bool,
) -> None:
    """Test device discovery keeps a child device of single component discovery.

    The child device shares the parent device with the device discovery payload.
    """
    await mqtt_mock_entry()
    single_component_config = {
        **json.loads(
            _switch_config(
                "single",
                {
                    **PARENT_DEVICE,
                    "child_device": {"identifiers": ["single_sub"], "name": "Single"},
                },
            )
        ),
        "enabled_by_default": enabled_by_default,
    }
    async_fire_mqtt_message(
        hass, "homeassistant/switch/single/config", json.dumps(single_component_config)
    )
    await hass.async_block_till_done()
    components = {"sw": _discovery_switch("sw")}
    await _discover_device(
        hass,
        _device_payload(
            components,
            [_child_device_payload("sub1", "Sub 1", {"sw1": _discovery_switch("sw1")})],
        ),
    )
    parent = _get_device(hass, device_registry, "parent")
    single_child_device = _get_child_device(hass, device_registry, "single_sub")
    assert parent is not None
    assert single_child_device is not None
    assert single_child_device.parent_device_id == parent.id

    payload = _device_payload(components)

    await _discover_device(hass, payload)
    assert _get_child_device(hass, device_registry, "sub1") is None
    assert _device_id(_get_device(hass, device_registry, "parent")) == parent.id
    assert (
        _device_id(_get_child_device(hass, device_registry, "single_sub"))
        == single_child_device.id
    )
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "single") is not None


@pytest.mark.parametrize(
    "remaining_components",
    [
        pytest.param({"sw": _discovery_switch("sw")}, id="components_left"),
        pytest.param({}, id="all_components_omitted"),
    ],
)
async def test_device_discovery_omitted_child_device_with_disabled_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    remaining_components: dict[str, Any],
) -> None:
    """Test an omitted disabled component is removed from the entity registry.

    Its omitted child device is removed with it.
    """
    await mqtt_mock_entry()
    await _discover_device(
        hass,
        _device_payload(
            {"sw": _discovery_switch("sw")},
            [
                _child_device_payload(
                    "sub1",
                    "Sub 1",
                    {"sw1": {**_discovery_switch("sw1"), "en": False}},
                )
            ],
        ),
    )
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is not None
    assert _get_child_device(hass, device_registry, "sub1") is not None

    await _discover_device(hass, _device_payload(remaining_components))
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is None
    assert _get_child_device(hass, device_registry, "sub1") is None


@pytest.mark.parametrize(
    "remaining_components",
    [
        pytest.param({"sw": _discovery_switch("sw")}, id="components_left"),
        pytest.param({}, id="all_components_omitted"),
    ],
)
async def test_device_discovery_keeps_child_device_shared_with_disabled_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    remaining_components: dict[str, Any],
) -> None:
    """Test an omitted child device is kept while a disabled entity still uses it."""
    await mqtt_mock_entry()
    single_component_config = {
        **json.loads(
            _switch_config(
                "single",
                {**PARENT_DEVICE, "child_device": {"identifiers": ["sub1"]}},
            )
        ),
        "enabled_by_default": False,
    }
    async_fire_mqtt_message(
        hass, "homeassistant/switch/single/config", json.dumps(single_component_config)
    )
    await hass.async_block_till_done()
    components = {"sw": _discovery_switch("sw")}
    await _discover_device(
        hass,
        _device_payload(
            components,
            [_child_device_payload("sub1", "Sub 1", {"sw1": _discovery_switch("sw1")})],
        ),
    )
    parent = _get_device(hass, device_registry, "parent")
    child_device = _get_child_device(hass, device_registry, "sub1")
    assert parent is not None
    assert child_device is not None

    await _discover_device(hass, _device_payload(remaining_components))
    assert not entity_registry.async_is_registered("switch.parent_sub_1_switch")
    assert (
        _device_id(_get_child_device(hass, device_registry, "sub1")) == child_device.id
    )
    assert _device_id(_get_device(hass, device_registry, "parent")) == parent.id
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "single") is not None


async def test_device_discovery_known_state_ignores_rejected_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a rejected update does not change the known child device of a component.

    The entity keeps its current child device, which is removed when it is omitted.
    """
    await mqtt_mock_entry()
    await _discover_device(
        hass,
        _device_payload(
            child_devices=[
                _child_device_payload(
                    "sub1", "Sub 1", {"sw1": _discovery_switch("sw1")}
                )
            ]
        ),
    )
    child_device = _get_child_device(hass, device_registry, "sub1")
    assert child_device is not None

    # Moving the switch to another child device is rejected without command topic
    invalid_switch = {"p": "switch", "name": "Switch", "uniq_id": "sw1"}
    await _discover_device(
        hass,
        _device_payload(
            child_devices=[
                _child_device_payload("sub2", "Sub 2", {"sw1": invalid_switch})
            ]
        ),
    )
    entity_entry = entity_registry.async_get("switch.parent_sub_1_switch")
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id

    payload = _device_payload(
        child_devices=[
            _child_device_payload("sub2", "Sub 2", {"sw3": _discovery_switch("sw3")})
        ]
    )

    await _discover_device(hass, payload)
    assert not entity_registry.async_is_registered("switch.parent_sub_1_switch")
    assert _get_child_device(hass, device_registry, "sub1") is None
    assert _get_child_device(hass, device_registry, "sub2") is not None


async def test_cleanup_parent_device_with_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a parent device is kept while it has child devices."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "on_parent", PARENT_DEVICE)
    await _discover_switch(
        hass, "on_sub", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}
    )
    assert _get_device(hass, device_registry, "parent") is not None
    assert _get_child_device(hass, device_registry, "sub") is not None

    # Removing the last entity of the parent device keeps the parent device,
    # as removing it would also remove its child device
    async_fire_mqtt_message(hass, "homeassistant/switch/on_parent/config", "")
    await hass.async_block_till_done()
    assert _get_device(hass, device_registry, "parent") is not None
    assert _get_child_device(hass, device_registry, "sub") is not None

    # Removing the last entity of the child device also cleans up the parent device
    async_fire_mqtt_message(hass, "homeassistant/switch/on_sub/config", "")
    await hass.async_block_till_done()
    assert _get_child_device(hass, device_registry, "sub") is None
    assert _get_device(hass, device_registry, "parent") is None


async def test_remove_child_device_sharing_device_discovery_topic_fails(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a child device can not be removed while it shares its topic.

    Clearing the device discovery topic would remove the components of the other
    devices, and keeping it would add the child device again.
    """
    mqtt_mock = await mqtt_mock_entry()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [
            {
                "ids": ["sub1"],
                "name": "Sub 1",
                "cmps": {"sw1": {**DISCOVERY_SWITCH, "uniq_id": "sw1"}},
            },
            {
                "ids": ["sub2"],
                "name": "Sub 2",
                "cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}},
            },
        ],
        "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device_1 = _get_child_device(hass, device_registry, "sub1")
    assert child_device_1 is not None
    mqtt_mock.async_publish.reset_mock()

    response = await _remove_device(hass, hass_ws_client, child_device_1.id)
    assert not response["success"]
    assert response["error"] == _child_device_removal_error("Foo2Mqtt", DEVICE_TOPIC)
    assert _get_child_device(hass, device_registry, "sub1") == child_device_1
    assert entity_registry.async_is_registered("switch.parent_sub_1_switch")
    assert entity_registry.async_is_registered("switch.parent_sub_2_switch")
    assert entity_registry.async_is_registered("switch.parent_switch")
    mqtt_mock.async_publish.assert_not_called()

    # Removing the parent device also removes its child devices and clears the topic
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    assert (await _remove_device(hass, hass_ws_client, parent.id))["success"]
    assert _get_child_device(hass, device_registry, "sub1") is None
    assert _get_child_device(hass, device_registry, "sub2") is None
    assert not entity_registry.async_is_registered("switch.parent_sub_2_switch")
    mqtt_mock.async_publish.assert_any_call(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


@pytest.mark.parametrize(
    ("other_elements", "application"),
    [
        pytest.param(
            {"cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}}},
            "Bar2Mqtt",
            id="parent_device_component",
        ),
        pytest.param(
            {"cmps": {"trigger": {"p": "device_automation", **TRIGGER_CONFIG}}},
            "Bar2Mqtt",
            id="parent_device_trigger",
        ),
        pytest.param(
            {
                "cdevs": [
                    OTHER_TOPIC_CHILD_DEVICE,
                    {
                        "ids": ["sub2"],
                        "name": "Sub 2",
                        "cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}},
                    },
                ]
            },
            "Bar2Mqtt",
            id="other_child_device_component",
        ),
        pytest.param(
            {
                "o": {"name": 123},
                "cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}},
            },
            "123",
            id="numeric_origin_name",
        ),
    ],
)
async def test_remove_child_device_names_its_device_discovery_topic(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    other_elements: dict[str, Any],
    application: str,
) -> None:
    """Test the removal error names the topic that describes the child device.

    Another device discovery topic describes the same parent device. The child
    device can not be removed, as its topic has other elements of the device.
    """
    mqtt_mock = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DEVICE_TOPIC,
        json.dumps(
            {
                "dev": {"ids": ["parent"], "name": "Parent"},
                "o": {"name": "Foo2Mqtt"},
                "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
            }
        ),
    )
    async_fire_mqtt_message(
        hass, OTHER_DEVICE_TOPIC, _other_topic_payload(**other_elements)
    )
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub1")
    assert child_device is not None
    mqtt_mock.async_publish.reset_mock()

    response = await _remove_device(hass, hass_ws_client, child_device.id)
    assert not response["success"]
    assert response["error"] == _child_device_removal_error(
        application, OTHER_DEVICE_TOPIC
    )
    assert _get_child_device(hass, device_registry, "sub1") == child_device
    mqtt_mock.async_publish.assert_not_called()


@pytest.mark.parametrize(
    (
        "hass_config",
        "parent_name_by_user",
        "removed_identifier",
        "removed_name",
        "cleared_topics",
    ),
    [
        pytest.param(
            {
                DOMAIN: {
                    "switch": [{**YAML_SWITCH, "device": {"identifiers": ["parent"]}}]
                }
            },
            None,
            "parent",
            "Parent",
            [OTHER_DEVICE_TOPIC, DEVICE_TOPIC],
            id="yaml_on_parent_remove_parent",
        ),
        pytest.param(
            {
                DOMAIN: {
                    "switch": [{**YAML_SWITCH, "device": {"identifiers": ["parent"]}}]
                }
            },
            "My parent",
            "parent",
            "My parent",
            [OTHER_DEVICE_TOPIC, DEVICE_TOPIC],
            id="yaml_on_parent_remove_renamed_parent",
        ),
        pytest.param(
            {DOMAIN: {"switch": [{**YAML_SWITCH, "device": YAML_CHILD_DEVICE}]}},
            None,
            "parent",
            "Parent",
            [OTHER_DEVICE_TOPIC, DEVICE_TOPIC],
            id="yaml_on_child_remove_parent",
        ),
        pytest.param(
            {DOMAIN: {"switch": [{**YAML_SWITCH, "device": YAML_CHILD_DEVICE}]}},
            None,
            "sub1",
            "Sub 1",
            [OTHER_DEVICE_TOPIC],
            id="yaml_on_child_remove_child",
        ),
    ],
)
async def test_remove_device_with_yaml_entities_removes_discovery_only(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    parent_name_by_user: str | None,
    removed_identifier: str,
    removed_name: str,
    cleared_topics: list[str],
) -> None:
    """Test removing a device discovery device with YAML entities.

    The device discovery topics are cleared, and the device is kept, as the YAML
    entities would add it again.
    """
    mqtt_mock = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DEVICE_TOPIC,
        json.dumps(
            {
                "dev": {"ids": ["parent"], "name": "Parent"},
                "o": {"name": "Foo2Mqtt"},
                "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
            }
        ),
    )
    async_fire_mqtt_message(hass, OTHER_DEVICE_TOPIC, _other_topic_payload())
    await hass.async_block_till_done()
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    # The error names the device as the user renamed it
    device_registry.async_update_device(parent.id, name_by_user=parent_name_by_user)
    device = _get_device(hass, device_registry, removed_identifier) or (
        _get_child_device(hass, device_registry, removed_identifier)
    )
    assert device is not None
    yaml_entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "yaml_sw")
    assert yaml_entity_id is not None
    mqtt_mock.async_publish.reset_mock()

    response = await _remove_device(hass, hass_ws_client, device.id)
    assert not response["success"]
    assert response["error"]["translation_key"] == "device_removal_not_possible"
    assert response["error"]["translation_placeholders"] == {
        "device": removed_name,
        "entities": yaml_entity_id,
    }
    assert response["error"]["message"] == (
        f"Device {removed_name} was only partly removed. Its components from MQTT "
        "device discovery were removed, but the device was kept because it also has "
        f"MQTT entities {yaml_entity_id} from configuration.yaml or from an MQTT "
        "device configured in the UI. To remove the device, remove those entities "
        "too"
    )
    assert mqtt_mock.async_publish.mock_calls == [
        call(topic, None, 0, True, message_expiry_interval=None)
        for topic in cleared_topics
    ]

    # The cleared topics remove the discovered components, the YAML entity is kept
    for topic in cleared_topics:
        async_fire_mqtt_message(hass, topic, "")
    await hass.async_block_till_done()
    assert device_registry.async_get(device.id) is not None
    assert entity_registry.async_is_registered(yaml_entity_id)
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is None


@pytest.mark.parametrize(
    "hass_config",
    [{DOMAIN: {"switch": [{**YAML_SWITCH, "device": {"identifiers": ["parent"]}}]}}],
)
async def test_remove_yaml_device_without_device_discovery(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device with only YAML entities can still be removed."""
    await mqtt_mock_entry()
    device = _get_device(hass, device_registry, "parent")
    assert device is not None

    assert (await _remove_device(hass, hass_ws_client, device.id))["success"]
    assert _get_device(hass, device_registry, "parent") is None


@pytest.mark.parametrize(
    "hass_config",
    [{DOMAIN: {"switch": [{**YAML_SWITCH, "device": YAML_CHILD_DEVICE}]}}],
)
async def test_remove_yaml_child_device_of_discovered_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a YAML child device of a device discovery device can be removed."""
    mqtt_mock = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DEVICE_TOPIC,
        json.dumps(
            {
                "dev": {"ids": ["parent"], "name": "Parent"},
                "o": {"name": "Foo2Mqtt"},
                "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
            }
        ),
    )
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub1")
    assert child_device is not None
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, child_device.id))["success"]
    assert _get_child_device(hass, device_registry, "sub1") is None
    mqtt_mock.async_publish.assert_not_called()


async def test_remove_device_with_orphaned_entity(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device with an entity that is no longer discovered can be removed."""
    mqtt_mock = await mqtt_mock_entry()
    await _discover_device(
        hass,
        {
            "dev": {"ids": ["parent"], "name": "Parent"},
            "o": {"name": "Foo2Mqtt"},
            "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
        },
    )
    device = _get_device(hass, device_registry, "parent")
    assert device is not None
    # A component omitted while Home Assistant was stopped
    entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        "orphaned",
        config_entry=hass.config_entries.async_entries(DOMAIN)[0],
        device_id=device.id,
    )
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, device.id))["success"]
    assert _get_device(hass, device_registry, "parent") is None
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "orphaned") is None
    mqtt_mock.async_publish.assert_called_once_with(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


async def test_remove_last_child_device_of_topic_clears_topic(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing the last element of a device discovery topic clears the topic.

    Another device discovery topic with a component of the parent device is kept.
    """
    mqtt_mock = await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass,
        DEVICE_TOPIC,
        json.dumps(
            {
                "dev": {"ids": ["parent"], "name": "Parent"},
                "o": {"name": "Foo2Mqtt"},
                "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
            }
        ),
    )
    async_fire_mqtt_message(hass, OTHER_DEVICE_TOPIC, _other_topic_payload())
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub1")
    assert child_device is not None
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, child_device.id))["success"]
    mqtt_mock.async_publish.assert_called_once_with(
        OTHER_DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )
    assert _get_child_device(hass, device_registry, "sub1") is None

    # The cleared topic keeps the parent device and its component
    async_fire_mqtt_message(hass, OTHER_DEVICE_TOPIC, "")
    await hass.async_block_till_done()
    assert _get_device(hass, device_registry, "parent") is not None
    assert entity_registry.async_is_registered("switch.parent_switch")
    assert _get_child_device(hass, device_registry, "sub1") is None


async def test_remove_last_child_device_removes_empty_parent_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing the last child device removes a parent without components.

    The topic is cleared, as the device has no components left.
    """
    mqtt_mock = await mqtt_mock_entry()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [
            {
                "ids": ["sub"],
                "name": "Sub",
                "cmps": {
                    "sw1": {**DISCOVERY_SWITCH, "name": "Switch 1", "uniq_id": "sw1"},
                    "sw2": {**DISCOVERY_SWITCH, "name": "Switch 2", "uniq_id": "sw2"},
                },
            }
        ],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    assert len(er.async_entries_for_device(entity_registry, child_device.id)) == 2
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, child_device.id))["success"]
    assert _get_device(hass, device_registry, "parent") is None
    mqtt_mock.async_publish.assert_called_once_with(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


async def test_remove_last_child_device_entities_removes_empty_devices(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing the last entities of a child device together.

    The empty child device and its empty parent device are removed, and the topic
    is cleared, as the device has no components left.
    """
    mqtt_mock = await mqtt_mock_entry()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [
            {
                "ids": ["sub"],
                "name": "Sub",
                "cmps": {
                    "sw1": {**DISCOVERY_SWITCH, "name": "Switch 1", "uniq_id": "sw1"},
                    "sw2": {**DISCOVERY_SWITCH, "name": "Switch 2", "uniq_id": "sw2"},
                },
            }
        ],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    entries = er.async_entries_for_device(entity_registry, child_device.id)
    assert len(entries) == 2
    mqtt_mock.async_publish.reset_mock()

    entity_registry.async_remove(entries[0].entity_id)
    await hass.async_block_till_done()
    assert _get_child_device(hass, device_registry, "sub") is not None
    mqtt_mock.async_publish.assert_not_called()

    entity_registry.async_remove(entries[1].entity_id)
    await hass.async_block_till_done()
    assert _get_child_device(hass, device_registry, "sub") is None
    assert _get_device(hass, device_registry, "parent") is None
    mqtt_mock.async_publish.assert_called_once_with(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


async def test_remove_last_single_component_child_device_removes_parent(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing the child devices of single component discovery.

    The discovery topic of the entity is cleared, and the parent device is removed
    after its last child device.
    """
    mqtt_mock = await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    await _discover_switch(
        hass,
        "sw2",
        {**PARENT_DEVICE, "child_device": {"identifiers": ["sub2"], "name": "Sub 2"}},
    )
    child_device = _get_child_device(hass, device_registry, "sub")
    child_device_2 = _get_child_device(hass, device_registry, "sub2")
    assert child_device is not None
    assert child_device_2 is not None
    mqtt_mock.async_publish.reset_mock()

    device_registry.async_remove_device(child_device.id)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_any_call(
        "homeassistant/switch/sw1/config", None, 0, True, message_expiry_interval=None
    )
    assert _get_device(hass, device_registry, "parent") is not None

    device_registry.async_remove_device(child_device_2.id)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_any_call(
        "homeassistant/switch/sw2/config", None, 0, True, message_expiry_interval=None
    )
    assert _get_device(hass, device_registry, "parent") is None


async def test_remove_parent_device_with_child_device_components_clears_topic(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removing a parent device without components of its own clears the topic.

    The child devices and their entities are removed before the parent device.
    """
    mqtt_mock = await mqtt_mock_entry()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw": DISCOVERY_SWITCH}}],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, parent.id))["success"]
    assert not entity_registry.async_is_registered(SWITCH_ENTITY_ID)
    mqtt_mock.async_publish.assert_called_once_with(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


async def test_device_discovery_child_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a component of a child device that can not be registered.

    The component is not added, while the other components of the device are.
    """
    mqtt_mock = await mqtt_mock_entry()
    # A device registered in this session can not be used as a child device
    await _discover_switch(hass, "old", {"identifiers": ["sub"], "name": "Old"})
    mqtt_mock.async_publish.reset_mock()
    payload = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw1": DISCOVERY_SWITCH}}],
        "cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}},
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert ADD_ERROR in caplog.text
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is None
    assert entity_registry.async_is_registered("switch.parent_switch")
    mqtt_mock.async_publish.assert_not_called()


async def test_reload_after_failed_parent_update_keeps_devices(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a reload after the parent device of a child device could not change.

    The entity is not added, and keeps its child device and parent device. After
    removing the child device, it is registered again with its new parent device.
    """
    await mqtt_mock_entry()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    async_fire_mqtt_message(
        hass,
        SWITCH_TOPIC,
        _switch_config("sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}),
        retain=True,
    )
    await hass.async_block_till_done()
    parent = _get_device(hass, device_registry, "parent")
    child_device = _get_child_device(hass, device_registry, "sub")
    assert parent is not None
    assert child_device is not None

    # Reparenting is not supported, so the update keeps the current device
    update = _switch_config(
        "sw1",
        {"identifiers": ["new_parent"], "child_device": CHILD_DEVICE},
    )
    async_fire_mqtt_message(hass, SWITCH_TOPIC, update)
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id

    with patch("homeassistant.components.mqtt.client.AsyncMQTTClient"):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    # The broker replays the retained discovery payload
    async_fire_mqtt_message(hass, SWITCH_TOPIC, update, retain=True)
    await hass.async_block_till_done()
    assert ADD_ERROR in caplog.text
    state = hass.states.get(SWITCH_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id
    assert _get_child_device(hass, device_registry, "sub") is not None
    assert _get_device(hass, device_registry, "parent") is not None
    assert _get_device(hass, device_registry, "new_parent") is None

    device_registry.async_remove_device(child_device.id)
    await hass.async_block_till_done()
    with patch("homeassistant.components.mqtt.client.AsyncMQTTClient"):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    async_fire_mqtt_message(hass, SWITCH_TOPIC, update, retain=True)
    await hass.async_block_till_done()
    new_parent = _get_device(hass, device_registry, "new_parent")
    moved_child_device = _get_child_device(hass, device_registry, "sub")
    assert new_parent is not None
    assert moved_child_device is not None
    # The child device keeps its device ID
    assert moved_child_device.id == child_device.id
    assert moved_child_device.parent_device_id == new_parent.id
    entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "sw1")
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id


async def test_remove_child_device_after_failed_parent_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removing a child device after its parent device could not be changed."""
    mqtt_mock = await mqtt_mock_entry()
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [
            {
                "ids": ["sub1"],
                "name": "Sub 1",
                "cmps": {"sw1": {**DISCOVERY_SWITCH, "uniq_id": "sw1"}},
            },
            {
                "ids": ["sub2"],
                "name": "Sub 2",
                "cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}},
            },
        ],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device_1 = _get_child_device(hass, device_registry, "sub1")
    assert child_device_1 is not None

    # The child devices can not be moved to another parent device
    payload["dev"] = {"ids": ["new_parent"], "name": "New parent"}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    assert _get_device(hass, device_registry, "new_parent") is None
    switch_1 = entity_registry.async_get("switch.parent_sub_1_switch")
    assert switch_1 is not None
    assert switch_1.device_id == child_device_1.id
    mqtt_mock.async_publish.reset_mock()

    device_registry.async_remove_device(child_device_1.id)
    await hass.async_block_till_done()
    assert entity_registry.async_is_registered("switch.parent_sub_2_switch")
    # Clearing the device discovery topic would remove all device components
    mqtt_mock.async_publish.assert_not_called()


@pytest.mark.parametrize(
    ("other_components", "disabled_by"),
    [
        pytest.param(
            {"cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}}},
            None,
            id="topic_with_parent_component",
        ),
        pytest.param(
            {
                "cdevs": [
                    {"ids": ["sub"], "name": "Sub", "cmps": {"sw1": DISCOVERY_SWITCH}},
                    {
                        "ids": ["sub2"],
                        "name": "Sub 2",
                        "cmps": {"sw2": {**DISCOVERY_SWITCH, "uniq_id": "sw2"}},
                    },
                ]
            },
            None,
            id="topic_with_other_child_device",
        ),
        pytest.param({}, None, id="topic_with_child_device_only"),
        pytest.param(
            {},
            er.RegistryEntryDisabler.USER,
            id="topic_with_disabled_child_device_entity",
        ),
    ],
)
async def test_remove_child_device_to_move_it_to_new_parent(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    other_components: dict[str, Any],
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test removing a child device to move it to a new parent device.

    The device discovery topic describes the new parent device, so it is kept.
    """
    mqtt_mock = await mqtt_mock_entry()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw1": DISCOVERY_SWITCH}}],
        **other_components,
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None

    # The child device can not be moved, so its update is rejected
    payload["dev"] = {"ids": ["new_parent"], "name": "New parent"}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "sw1")
    assert entity_id is not None
    entity_registry.async_update_entity(entity_id, disabled_by=disabled_by)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, child_device.id))["success"]
    # Clearing the topic would remove the config with the new parent device
    mqtt_mock.async_publish.assert_not_called()

    with patch("homeassistant.components.mqtt.client.AsyncMQTTClient"):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload), retain=True)
    await hass.async_block_till_done()
    new_parent = _get_device(hass, device_registry, "new_parent")
    moved_child_device = _get_child_device(hass, device_registry, "sub")
    assert new_parent is not None
    assert moved_child_device is not None
    assert moved_child_device.id == child_device.id
    assert moved_child_device.parent_device_id == new_parent.id


async def test_remove_child_device_after_reverted_parent_change(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removing a child device after its parent device change was reverted."""
    mqtt_mock = await mqtt_mock_entry()
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw1": DISCOVERY_SWITCH}}],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    moved_payload = {**payload, "dev": {"ids": ["new_parent"], "name": "New parent"}}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(moved_payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    # The publisher sends the current config again
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, child_device.id))["success"]
    mqtt_mock.async_publish.assert_called_once_with(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param(None, id="enabled"),
        pytest.param(er.RegistryEntryDisabler.USER, id="disabled_before_move"),
    ],
)
async def test_remove_parent_device_child_device_failed_to_move_to(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test removing the parent device a child device could not be moved to."""
    mqtt_mock = await mqtt_mock_entry()
    await _discover_switch(hass, "other", {"identifiers": ["other"], "name": "Other"})
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw": DISCOVERY_SWITCH}}],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "sw1")
    assert entity_id is not None
    entity_registry.async_update_entity(entity_id, disabled_by=disabled_by)
    await hass.async_block_till_done()
    payload["dev"] = {"ids": ["other"], "name": "Other"}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    other = _get_device(hass, device_registry, "other")
    assert other is not None
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, other.id))["success"]
    # The topic describes the child device of the parent device that is kept
    assert (
        call(DEVICE_TOPIC, None, 0, True, message_expiry_interval=None)
        not in mqtt_mock.async_publish.mock_calls
    )
    assert _get_child_device(hass, device_registry, "sub") is not None
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "sw1") is not None


async def test_remove_parent_device_after_failed_move_to_existing_parent(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removing the parent device after its child devices could not be moved.

    The device the child devices were moved to exists, but is not their parent.
    """
    mqtt_mock = await mqtt_mock_entry()
    await _discover_switch(hass, "other", {"identifiers": ["other"], "name": "Other"})
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [{"ids": ["sub"], "name": "Sub", "cmps": {"sw": DISCOVERY_SWITCH}}],
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    payload["dev"] = {"ids": ["other"], "name": "Other"}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    assert _get_device(hass, device_registry, "other") is not None
    parent = _get_device(hass, device_registry, "parent")
    assert parent is not None
    mqtt_mock.async_publish.reset_mock()

    assert (await _remove_device(hass, hass_ws_client, parent.id))["success"]
    assert not entity_registry.async_is_registered(SWITCH_ENTITY_ID)
    mqtt_mock.async_publish.assert_any_call(
        DEVICE_TOPIC, None, 0, True, message_expiry_interval=None
    )


async def test_rejected_entity_cleans_up_devices(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the devices of a rejected entity with a duplicate unique ID are removed."""
    await mqtt_mock_entry()
    await _discover_switch(
        hass, "first", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}
    )
    payload = _switch_config(
        "first",
        {
            "identifiers": ["other_parent"],
            "child_device": {"identifiers": ["other_child"]},
        },
    )
    async_fire_mqtt_message(hass, "homeassistant/switch/second/config", payload)
    await hass.async_block_till_done()

    assert "ID first already exists" in caplog.text
    assert _get_device(hass, device_registry, "other_parent") is None
    assert _get_child_device(hass, device_registry, "other_child") is None
    # The devices of the entity that was added first are kept
    assert _get_device(hass, device_registry, "parent") is not None
    assert _get_child_device(hass, device_registry, "sub") is not None


async def test_disabled_entity_keeps_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the device of an entity that is disabled by default is kept."""
    await mqtt_mock_entry()
    payload = json.loads(
        _switch_config("sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    )
    payload["enabled_by_default"] = False
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    assert _get_device(hass, device_registry, "parent") is not None
    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.disabled
    assert entity_entry.device_id == child_device.id


async def test_disabled_entity_rediscovery_cleans_up_old_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the old child device of a rediscovered disabled entity is cleaned up."""
    await mqtt_mock_entry()
    payload = json.loads(
        _switch_config("sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    )
    payload["enabled_by_default"] = False
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert _get_child_device(hass, device_registry, "sub") is not None

    payload["device"]["child_device"] = {"identifiers": ["sub2"], "name": "Sub 2"}
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    new_child_device = _get_child_device(hass, device_registry, "sub2")
    assert new_child_device is not None
    entity_entry = entity_registry.async_get(SWITCH_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.device_id == new_child_device.id
    assert _get_child_device(hass, device_registry, "sub") is None


async def test_discovery_update_child_device_keeps_disabled_entity(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test moving an entity to another child device keeps a disabled entity."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    await _discover_switch(
        hass, "sw2", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}, name="Other"
    )
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    disabled_entity_id = "switch.parent_sub_other"
    entity_registry.async_update_entity(
        disabled_entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await _discover_switch(
        hass,
        "sw1",
        {**PARENT_DEVICE, "child_device": {"identifiers": ["sub2"], "name": "Sub 2"}},
    )
    assert _get_child_device(hass, device_registry, "sub2") is not None
    # The old child device is kept, as removing it would remove the disabled entity
    assert _get_child_device(hass, device_registry, "sub") is not None
    entity_entry = entity_registry.async_get(disabled_entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id


async def test_child_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a child device that can not be registered.

    The identifiers of a device registered in this session can not be
    used for a child device.
    """
    await mqtt_mock_entry()
    await _discover_switch(hass, "old", {"identifiers": ["sub"], "name": "Old"})
    old_device = _get_device(hass, device_registry, "sub")
    assert old_device is not None

    await _discover_switch(
        hass, "new", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}, name="New"
    )
    # The entity is not added and the parent device is cleaned up
    assert ADD_ERROR in caplog.text
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "new") is None
    assert _get_device(hass, device_registry, "parent") is None

    # A discovery update with the same error keeps the current device
    caplog.clear()
    await _discover_switch(hass, "old", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    assert REGISTRATION_WARNING in caplog.text
    old_entry = entity_registry.async_get("switch.old_switch")
    assert old_entry is not None
    assert old_entry.device_id == old_device.id
    assert _get_device(hass, device_registry, "parent") is None


async def test_rediscovery_after_child_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a corrected config is discovered after the child device failed."""
    await mqtt_mock_entry()
    # A device registered in this session can not be used as a child device
    await _discover_switch(hass, "old", {"identifiers": ["sub"], "name": "Old"})
    await _discover_switch(
        hass, "new", {**PARENT_DEVICE, "child_device": CHILD_DEVICE}, name="New"
    )
    assert ADD_ERROR in caplog.text
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "new") is None

    await _discover_switch(
        hass,
        "new",
        {**PARENT_DEVICE, "child_device": {"identifiers": ["sub2"]}},
        name="New",
    )
    child_device = _get_child_device(hass, device_registry, "sub2")
    assert child_device is not None
    entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "new")
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == child_device.id


async def test_discovery_update_registration_error_keeps_device_info(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed discovery update keeps the device info of the entity."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    await _discover_switch(
        hass,
        "sw2",
        {**PARENT_DEVICE, "child_device": {"identifiers": ["sub2"]}},
        name="Other",
    )

    # A device can not use the identifiers of a child device
    await _discover_switch(hass, "sw1", {"identifiers": ["sub2"]})
    assert REGISTRATION_WARNING in caplog.text
    entity = hass.data[DATA_INSTANCES]["switch"].get_entity(SWITCH_ENTITY_ID)
    assert entity is not None
    device_info = entity.device_info
    assert isinstance(device_info, dr.ChildDeviceInfo)
    assert device_info.identifiers == {(DOMAIN, "sub")}


async def test_discovery_update_registration_error_keeps_config(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed discovery update keeps the current config of the entity."""
    mqtt_mock = await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})

    # Reparenting is not supported, so the update with a new topic is cancelled
    update = json.loads(
        _switch_config(
            "sw1", {"identifiers": ["new_parent"], "child_device": CHILD_DEVICE}
        )
    )
    update["command_topic"] = "new/set"
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(update))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    mqtt_mock.async_publish.reset_mock()

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH_ENTITY_ID}, blocking=True
    )
    mqtt_mock.async_publish.assert_called_once_with(
        "sw1/set", "ON", 0, False, message_expiry_interval=None
    )


@pytest.mark.parametrize(
    ("device", "identifier"),
    [
        pytest.param({"identifiers": ["plain"]}, "plain", id="device"),
        pytest.param(
            {**PARENT_DEVICE, "child_device": CHILD_DEVICE}, "sub", id="child_device"
        ),
    ],
)
async def test_discovery_update_drops_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    device: dict[str, Any],
    identifier: str,
) -> None:
    """Test a discovery update without device unlinks the entity right away."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", device)
    entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "sw1")
    assert entity_id is not None
    assert entity_registry.async_get(entity_id).device_id is not None

    update = json.loads(_switch_config("sw1", device))
    del update["device"]
    async_fire_mqtt_message(hass, SWITCH_TOPIC, json.dumps(update))
    await hass.async_block_till_done()
    assert entity_registry.async_get(entity_id).device_id is None
    entry_id = _entry_id(hass)
    assert (
        device_registry.async_get_device_by_identifier((DOMAIN, identifier), entry_id)
        is None
    )
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, identifier), entry_id
        )
        is None
    )
    assert _get_device(hass, device_registry, "parent") is None


async def test_device_discovery_parent_change_with_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device discovery update that changes the parent device.

    The components of the device move to the new device. The components of the
    child device keep their current device, as a child device can not be moved to
    another parent device.
    """
    await mqtt_mock_entry()
    payload: dict[str, Any] = {
        "dev": {"ids": ["parent"], "name": "Parent"},
        "o": {"name": "Foo2Mqtt"},
        "cdevs": [
            {
                "ids": ["sub"],
                "name": "Sub",
                "cmps": {"sw1": {**DISCOVERY_SWITCH, "uniq_id": "sw1"}},
            }
        ],
        "cmps": {"sw": {**DISCOVERY_SWITCH, "uniq_id": "sw"}},
    }
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    parent = _get_device(hass, device_registry, "parent")
    child_device = _get_child_device(hass, device_registry, "sub")
    assert parent is not None
    assert child_device is not None

    payload["dev"] = {"ids": ["new_parent"], "name": "New parent"}
    async_fire_mqtt_message(hass, DEVICE_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    new_parent = _get_device(hass, device_registry, "new_parent")
    assert new_parent is not None
    device_entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "sw")
    child_entity_id = entity_registry.async_get_entity_id("switch", DOMAIN, "sw1")
    assert device_entity_id is not None
    assert child_entity_id is not None
    assert entity_registry.async_get(device_entity_id).device_id == new_parent.id
    assert entity_registry.async_get(child_entity_id).device_id == child_device.id
    # The previous parent device is kept for its child device
    assert device_registry.async_get(parent.id) is not None


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                "switch": {
                    "name": "Switch",
                    "command_topic": "sw1/set",
                    "unique_id": "sw1",
                    "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
                }
            }
        }
    ],
)
async def test_yaml_reload_moves_entity_to_other_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a YAML reload moves an entity to another child device."""
    await mqtt_mock_entry()
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    assert entity_registry.async_get(SWITCH_ENTITY_ID).device_id == child_device.id

    new_config = {
        DOMAIN: {
            "switch": {
                "name": "Switch",
                "command_topic": "sw1/set",
                "unique_id": "sw1",
                "device": {
                    **PARENT_DEVICE,
                    "child_device": {"identifiers": ["sub2"], "name": "Sub 2"},
                },
            }
        }
    }
    with patch("homeassistant.config.load_yaml_config_file", return_value=new_config):
        await hass.services.async_call(DOMAIN, MqttService.RELOAD, {}, blocking=True)
        await hass.async_block_till_done()

    new_child_device = _get_child_device(hass, device_registry, "sub2")
    assert new_child_device is not None
    assert entity_registry.async_get(SWITCH_ENTITY_ID).device_id == new_child_device.id
    assert _get_child_device(hass, device_registry, "sub") is None
    assert _get_device(hass, device_registry, "parent") is not None


async def test_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device using the identifiers of a child device."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})

    await _discover_switch(hass, "clash", CHILD_DEVICE, name="Clash")
    assert ADD_ERROR in caplog.text
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "clash") is None
    assert isinstance(
        _get_child_device(hass, device_registry, "sub"), dr.ChildDeviceEntry
    )


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                "switch": [
                    {
                        "name": "Switch",
                        "command_topic": "sw1/set",
                        "unique_id": "sw1",
                        "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
                    },
                    {
                        "name": "Clash",
                        "command_topic": "clash/set",
                        "unique_id": "clash",
                        "device": CHILD_DEVICE,
                    },
                    {
                        "name": "After",
                        "command_topic": "after/set",
                        "unique_id": "after",
                        "device": {"identifiers": ["other"], "name": "Other"},
                    },
                ]
            }
        }
    ],
)
async def test_yaml_device_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device registration error does not block other YAML entities."""
    await mqtt_mock_entry()

    assert ADD_ERROR in caplog.text
    assert entity_registry.async_get_entity_id("switch", DOMAIN, "clash") is None
    other = _get_device(hass, device_registry, "other")
    assert other is not None
    after_entry = entity_registry.async_get("switch.other_after")
    assert after_entry is not None
    assert after_entry.device_id == other.id


@pytest.mark.parametrize(
    "hass_config",
    [
        {
            DOMAIN: {
                "switch": [
                    {
                        "name": "First",
                        "command_topic": "first/set",
                        "unique_id": "dup",
                        "device": {"identifiers": ["other"], "name": "Other"},
                    },
                    {
                        "name": "Duplicate",
                        "command_topic": "dup/set",
                        "unique_id": "dup",
                        "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
                    },
                    {
                        "name": "Between",
                        "command_topic": "between/set",
                        "state_topic": "between/state",
                        "unique_id": "between",
                    },
                    {
                        "name": "Later",
                        "command_topic": "later/set",
                        "unique_id": "later",
                        "device": {**PARENT_DEVICE, "child_device": CHILD_DEVICE},
                    },
                ]
            }
        }
    ],
)
async def test_yaml_rejected_duplicate_keeps_shared_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a rejected duplicate keeps a child device of a later YAML entity."""
    await mqtt_mock_entry()

    assert "ID dup already exists" in caplog.text
    child_device = _get_child_device(hass, device_registry, "sub")
    assert child_device is not None
    later_entry = entity_registry.async_get("switch.parent_sub_later")
    assert later_entry is not None
    assert later_entry.device_id == child_device.id


async def test_via_device_referencing_child_device(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a via device can not reference a child device."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})

    await _discover_switch(
        hass, "other", {"identifiers": ["other"], "name": "Other", "via_device": "sub"}
    )
    assert REGISTRATION_WARNING in caplog.text
    assert not [record for record in caplog.records if record.exc_info]
    other = _get_device(hass, device_registry, "other")
    assert other is not None
    assert other.via_device_id is None


@pytest.mark.parametrize(
    ("topic", "payload", "discovery_hash"),
    [
        pytest.param(
            TRIGGER_TOPIC,
            {**TRIGGER_CONFIG, "device": {"identifiers": ["sub"]}},
            ("device_automation", "trigger1"),
            id="device_trigger",
        ),
        pytest.param(
            TAG_TOPIC,
            {"topic": "tag1", "device": {"identifiers": ["sub"]}},
            ("tag", "tag1"),
            id="tag",
        ),
    ],
)
async def test_device_trigger_and_tag_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    topic: str,
    payload: dict[str, Any],
    discovery_hash: tuple[str, str],
) -> None:
    """Test the discovery is cancelled when the device can not be registered."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})

    async_fire_mqtt_message(hass, topic, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    assert not [record for record in caplog.records if record.exc_info]
    mqtt_data = hass.data[DATA_MQTT]
    assert discovery_hash not in mqtt_data.discovery_already_discovered
    assert not mqtt_data.device_triggers

    # No tag scanner was set up
    async_fire_mqtt_message(hass, "tag1", "12345")
    await hass.async_block_till_done()
    tag_mock.assert_not_called()


async def test_device_trigger_update_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device trigger update is cancelled when the device can't be registered."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    payload = {**TRIGGER_CONFIG, "device": {"identifiers": ["trigger_device"]}}
    async_fire_mqtt_message(hass, TRIGGER_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    device = _get_device(hass, device_registry, "trigger_device")
    assert device is not None

    payload = {
        **TRIGGER_CONFIG,
        "subtype": "button_2",
        "device": {"identifiers": ["sub"]},
    }
    async_fire_mqtt_message(hass, TRIGGER_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    assert not [record for record in caplog.records if record.exc_info]
    # The trigger keeps its current config
    assert list(hass.data[DATA_MQTT].device_triggers) == [
        f"{device.id}_button_short_press_button_1"
    ]

    # An identical retry is processed again, and not ignored as an unchanged payload
    caplog.clear()
    async_fire_mqtt_message(hass, TRIGGER_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text


async def test_tag_update_registration_error(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    tag_mock: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a tag update is cancelled when the device can't be registered."""
    await mqtt_mock_entry()
    await _discover_switch(hass, "sw1", {**PARENT_DEVICE, "child_device": CHILD_DEVICE})
    payload = {"topic": "tag1", "device": {"identifiers": ["tag_device"]}}
    async_fire_mqtt_message(hass, TAG_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()

    payload = {"topic": "tag2", "device": {"identifiers": ["sub"]}}
    async_fire_mqtt_message(hass, TAG_TOPIC, json.dumps(payload))
    await hass.async_block_till_done()
    assert REGISTRATION_WARNING in caplog.text
    assert not [record for record in caplog.records if record.exc_info]

    # The tag scanner keeps its current config
    async_fire_mqtt_message(hass, "tag2", "12345")
    await hass.async_block_till_done()
    tag_mock.assert_not_called()
    async_fire_mqtt_message(hass, "tag1", "12345")
    await hass.async_block_till_done()
    tag_mock.assert_called_once()
