"""KNX base entity tests."""

from typing import Any

import pytest
from pytest_homeassistant.typing import WebSocketGenerator
from xknx.core import XknxConnectionState, XknxConnectionType

from homeassistant.components.knx.const import DOMAIN, KNX_ADDRESS, KNX_MODULE_KEY
from homeassistant.const import STATE_UNKNOWN, EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import KNXTestKit


@pytest.mark.parametrize(
    ("config", "expected_entity_id", "expected_friendly_name"),
    [
        (
            {
                "name": "test",
                KNX_ADDRESS: "1/2/3",
            },
            "switch.test",
            "test",
        ),
        (
            {
                KNX_ADDRESS: "1/2/3",
            },
            "switch.knx_1_2_3",  # generated from unique_id
            None,
        ),
        (
            {
                "name": "",
                KNX_ADDRESS: "1/2/3",
            },
            "switch.knx_1_2_3",  # generated from unique_id
            None,
        ),
        (
            {
                "default_entity_id": "switch.test_default_entity_id",
                KNX_ADDRESS: "1/2/3",
            },
            "switch.test_default_entity_id",
            None,
        ),
        (
            {
                "name": "my_test_name",
                "default_entity_id": "switch.test_default_entity_id",
                KNX_ADDRESS: "1/2/3",
            },
            "switch.test_default_entity_id",
            "my_test_name",
        ),
    ],
)
async def test_yaml_entity_naming(
    hass: HomeAssistant,
    knx: KNXTestKit,
    config: dict[str, Any],
    expected_entity_id: str,
    expected_friendly_name: str | None,
) -> None:
    """Test KNX entity id and name setting from YAML configuration."""
    await knx.setup_integration({Platform.SWITCH: config})
    knx.assert_state(
        expected_entity_id,
        STATE_UNKNOWN,
        friendly_name=expected_friendly_name,
    )


@pytest.mark.parametrize(
    ("config", "expected_entity_category"),
    [
        (
            {},
            None,
        ),
        (
            {
                "entity_category": "diagnostic",
            },
            EntityCategory.DIAGNOSTIC,
        ),
        (
            {
                "entity_category": "config",
            },
            EntityCategory.CONFIG,
        ),
    ],
)
async def test_yaml_entity_category(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    config: dict[str, Any],
    expected_entity_category: EntityCategory | None,
) -> None:
    """Test KNX entity category setting from YAML configuration."""
    await knx.setup_integration(
        {
            Platform.SWITCH: [
                {
                    "default_entity_id": "switch.test",
                    KNX_ADDRESS: "1/1/1",
                    **config,
                },
            ]
        }
    )

    entity = entity_registry.async_get("switch.test")
    assert entity.entity_category is expected_entity_category


async def test_yaml_entity_device_grouping(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Entities sharing a `device` name are grouped into a single device."""
    await knx.setup_integration(
        {
            Platform.SWITCH: [
                {
                    "default_entity_id": "switch.a",
                    KNX_ADDRESS: "1/1/1",
                    "device": {"id": "living_room", "name": "Living room"},
                },
                {
                    "default_entity_id": "switch.b",
                    KNX_ADDRESS: "1/1/2",
                    "device": {"id": "living_room", "name": "Living room"},
                },
                {
                    "default_entity_id": "switch.c",
                    KNX_ADDRESS: "1/1/3",
                    "device": {"id": "bedroom"},  # name is optional
                },
                {"default_entity_id": "switch.d", KNX_ADDRESS: "1/1/4"},
            ]
        }
    )

    entity_a = entity_registry.async_get("switch.a")
    entity_b = entity_registry.async_get("switch.b")
    entity_c = entity_registry.async_get("switch.c")
    entity_d = entity_registry.async_get("switch.d")

    assert entity_a.device_id is not None
    assert entity_a.device_id == entity_b.device_id
    assert entity_c.device_id not in (None, entity_a.device_id)
    assert entity_d.device_id is None

    device = device_registry.async_get(entity_a.device_id)
    assert device.name == "Living room"
    assert device.manufacturer == "KNX"
    assert (DOMAIN, "living_room") in device.identifiers

    # `name` is optional; the device is still created keyed by its `id`.
    bedroom = device_registry.async_get(entity_c.device_id)
    assert (DOMAIN, "bedroom") in bedroom.identifiers


@pytest.mark.parametrize(
    ("config", "expected_friendly_name"),
    [
        (
            {
                "name": "Ceiling light",
                KNX_ADDRESS: "1/1/1",
                "device": {"id": "kitchen", "name": "Kitchen"},
            },
            "Kitchen Ceiling light",
        ),
        (
            {
                KNX_ADDRESS: "1/1/1",
                "device": {"id": "kitchen", "name": "Kitchen"},
            },
            "Kitchen",  # no entity name: entity is the device's main feature
        ),
        (
            {"name": "Ceiling light", KNX_ADDRESS: "1/1/1"},
            "Ceiling light",  # no device: name is shown verbatim, as before
        ),
    ],
)
async def test_yaml_entity_device_naming(
    hass: HomeAssistant,
    knx: KNXTestKit,
    config: dict[str, Any],
    expected_friendly_name: str,
) -> None:
    """An entity on a device uses has_entity_name naming, like a UI entity."""
    await knx.setup_integration({Platform.SWITCH: config})
    states = hass.states.async_all("switch")
    assert len(states) == 1
    assert states[0].attributes["friendly_name"] == expected_friendly_name


async def test_xknx_device_named_after_entity_id(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
) -> None:
    """The xknx device carries the entity_id as name and follows a rename."""
    await knx.setup_integration(
        {Platform.SWITCH: {"name": "test", KNX_ADDRESS: "1/1/1"}}
    )
    (device,) = knx.xknx.devices
    assert device.name == "switch.test"
    assert device.switch.device_name == "switch.test"

    entity_registry.async_update_entity("switch.test", new_entity_id="switch.renamed")
    await hass.async_block_till_done()

    assert hass.states.get("switch.renamed") is not None
    (device,) = knx.xknx.devices
    assert device.name == "switch.renamed"
    assert device.switch.device_name == "switch.renamed"


@pytest.mark.parametrize(
    ("device_id", "expected_identifier"),
    [
        ("Living Room", "living_room"),
        ("living room", "living_room"),
        (" living_room ", "living_room"),
        # A UI device identifier is preserved verbatim, not lower-cased.
        ("knx_vdev_ABC123", "knx_vdev_ABC123"),
        # Surrounding whitespace is stripped before the UI-prefix check.
        (" knx_vdev_ABC123 ", "knx_vdev_ABC123"),
    ],
)
async def test_yaml_device_id_normalization(
    hass: HomeAssistant,
    knx: KNXTestKit,
    device_registry: dr.DeviceRegistry,
    device_id: str,
    expected_identifier: str,
) -> None:
    """A YAML device `id` is slugified unless it is a UI device identifier."""
    await knx.setup_integration(
        {
            Platform.SWITCH: {
                "name": "test",
                KNX_ADDRESS: "1/1/1",
                "device": {"id": device_id},
            }
        }
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, expected_identifier), knx.mock_config_entry.entry_id
    )


async def test_disabled_yaml_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a YAML entity disabled before setup is tracked for its group address."""
    entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        "1/2/3",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await knx.setup_integration(
        {Platform.SWITCH: {"name": "test", KNX_ADDRESS: "1/2/3"}}
    )
    assert hass.states.get("switch.test") is None

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {
        "1/2/3": [
            {
                "platform": "switch",
                "unique_id": "1/2/3",
                "entity_id": "switch.knx_1_2_3",
                "ui": False,
                "disabled": True,
            }
        ]
    }
    # only entities added to Home Assistant are in the live map
    assert not hass.data[KNX_MODULE_KEY].group_address_entities


async def test_disable_entity_at_runtime(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test an entity disabled at runtime stays tracked for its group address."""
    await knx.setup_integration(
        {Platform.SWITCH: {"name": "test", KNX_ADDRESS: "1/2/3"}}
    )
    client = await hass_ws_client(hass)
    identifier = {
        "platform": "switch",
        "unique_id": "1/2/3",
        "entity_id": "switch.test",
        "ui": False,
    }

    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {"1/2/3": [identifier | {"disabled": False}]}

    entity_registry.async_update_entity(
        "switch.test", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.test") is None

    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {"1/2/3": [identifier | {"disabled": True}]}
    assert not hass.data[KNX_MODULE_KEY].group_address_entities


async def test_connection_state_updates_actors_and_sensors(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Availability changes update all entities without simulating device updates."""
    await knx.setup_integration(
        {
            "switch": {"name": "test", "address": "1/1/1"},
            "binary_sensor": {"name": "test", "state_address": "1/1/2"},
            "sensor": {"name": "test", "state_address": "1/1/3", "type": "current"},
        },
        state_updater=False,
    )
    await knx.receive_response("1/1/1", True)
    await knx.receive_response("1/1/2", True)
    await knx.receive_response("1/1/3", (0, 40))
    knx.xknx.connection_manager.connection_state_changed(
        XknxConnectionState.DISCONNECTED
    )
    await hass.async_block_till_done()
    for entity_id in ("switch.test", "binary_sensor.test", "sensor.test"):
        assert hass.states.get(entity_id).state == "unavailable"
    knx.xknx.connection_manager.connection_state_changed(
        XknxConnectionState.CONNECTED, XknxConnectionType.TUNNEL_TCP
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.test").state == "on"
    assert hass.states.get("binary_sensor.test").state == "on"
    assert hass.states.get("sensor.test").state == "40"
