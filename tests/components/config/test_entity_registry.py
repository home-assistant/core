"""Test entity_registry API."""

from datetime import datetime
import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    ANY,
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
    MockUser,
    RegistryEntryWithDefaults,
    mock_registry,
)
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
from pytest_unordered import unordered

from homeassistant.components.config import entity_registry
from homeassistant.const import EntityCategory, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.device_registry import DeviceEntryDisabler
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.entity_registry import (
    RegistryEntryDisabler,
    RegistryEntryHider,
)
from homeassistant.util.dt import utcnow


@pytest.fixture
def areas_and_labels(area_registry: ar.AreaRegistry) -> None:
    """Create the areas that the tests assign to entries."""
    for name in (
        "12345a",
        "12345b",
        "attic",
        "bedroom",
        "garage",
        "garden",
        "kitchen",
        "mock_area_id",
    ):
        area_registry.async_create(name)


@pytest.fixture
async def client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Fixture that can interact with the config manager API."""
    entity_registry.async_setup(hass)
    return await hass_ws_client(hass)


@pytest.mark.usefixtures("freezer")
async def test_list_entities(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test list entries."""
    mock_registry(
        hass,
        {
            "test_domain.name": RegistryEntryWithDefaults(
                entity_id="test_domain.name",
                unique_id="1234",
                platform="test_platform",
                name="Hello World",
            ),
            "test_domain.no_name": RegistryEntryWithDefaults(
                entity_id="test_domain.no_name",
                unique_id="6789",
                platform="test_platform",
            ),
            "test_domain.unprefixed": RegistryEntryWithDefaults(
                device_id="device123",
                entity_id="test_domain.unprefixed",
                has_entity_name=False,
                original_name="Device Bla Sensor",
                original_name_unprefixed="Sensor",
                platform="test_platform",
                unique_id="AAAA",
            ),
        },
    )

    await client.send_json_auto_id({"type": "config/entity_registry/list"})
    msg = await client.receive_json()

    assert msg["result"] == [
        {
            "area_id": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": utcnow().timestamp(),
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.name",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": utcnow().timestamp(),
            "name": "Hello World",
            "next_name_part": None,
            "options": {},
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": ANY,
        },
        {
            "area_id": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": utcnow().timestamp(),
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.no_name",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": utcnow().timestamp(),
            "name": None,
            "next_name_part": None,
            "options": {},
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": ANY,
        },
        {
            "area_id": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": utcnow().timestamp(),
            "device_id": "device123",
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.unprefixed",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": utcnow().timestamp(),
            "name": None,
            "next_name_part": "device",
            "options": {},
            "original_name": "Sensor",
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": ANY,
        },
    ]

    class Unserializable:
        """Good luck serializing me."""

    mock_registry(
        hass,
        {
            "test_domain.name": RegistryEntryWithDefaults(
                entity_id="test_domain.name",
                unique_id="1234",
                platform="test_platform",
                name="Hello World",
            ),
            "test_domain.name_2": RegistryEntryWithDefaults(
                entity_id="test_domain.name_2",
                unique_id="6789",
                platform="test_platform",
                name=Unserializable(),
            ),
        },
    )

    await client.send_json_auto_id({"type": "config/entity_registry/list"})
    msg = await client.receive_json()

    assert msg["result"] == [
        {
            "area_id": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": utcnow().timestamp(),
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.name",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": utcnow().timestamp(),
            "name": "Hello World",
            "next_name_part": None,
            "options": {},
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": ANY,
        },
    ]


@pytest.mark.parametrize(
    ("filter_data", "expected_entity_ids"),
    [
        pytest.param(
            {},
            [
                "light.kitchen",
                "light.bedroom",
                "light.disabled",
                "switch.fan",
                "sensor.power",
            ],
            id="no_filter",
        ),
        pytest.param(
            {
                "entity_ids": [],
                "device_ids": [],
                "config_entry_ids": [],
                "include": {},
                "exclude": {},
            },
            [
                "light.kitchen",
                "light.bedroom",
                "light.disabled",
                "switch.fan",
                "sensor.power",
            ],
            id="empty_filters",
        ),
        pytest.param(
            {"entity_ids": ["light.kitchen", "sensor.power", "light.unknown"]},
            ["light.kitchen", "sensor.power"],
            id="entity_ids",
        ),
        pytest.param(
            {"include": {"domains": ["light"]}},
            ["light.kitchen", "light.bedroom", "light.disabled"],
            id="include",
        ),
        pytest.param(
            {"exclude": {"domains": ["light"]}},
            ["switch.fan", "sensor.power"],
            id="exclude",
        ),
        pytest.param(
            {"device_ids": ["kitchen_device", "unknown_device"]},
            ["light.kitchen", "light.disabled"],
            id="device_ids",
        ),
        pytest.param(
            {"config_entry_ids": ["fan_entry"]},
            ["switch.fan"],
            id="config_entry_ids_entity_without_device",
        ),
        pytest.param(
            {"config_entry_ids": ["light_entry", "unknown_entry"]},
            ["light.kitchen", "light.bedroom", "light.disabled"],
            id="config_entry_ids",
        ),
        pytest.param(
            {
                "device_ids": ["kitchen_device", "bedroom_device"],
                "entity_ids": ["light.bedroom", "switch.fan"],
            },
            ["light.bedroom"],
            id="device_ids_and_entity_ids",
        ),
        pytest.param(
            {
                "config_entry_ids": ["light_entry"],
                "exclude": {"entities": ["light.disabled"]},
            },
            ["light.kitchen", "light.bedroom"],
            id="config_entry_ids_and_exclude",
        ),
        pytest.param(
            {"device_ids": ["kitchen_device"], "config_entry_ids": ["fan_entry"]},
            [],
            id="device_ids_and_config_entry_ids_no_match",
        ),
    ],
)
async def test_list_entities_with_filter(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    filter_data: dict[str, Any],
    expected_entity_ids: list[str],
) -> None:
    """Test list entries limited by entity, device, config entry or entity filter."""

    class Unserializable:
        """Good luck serializing me."""

    mock_registry(
        hass,
        {
            # Matches the light filters, but is never sent
            "light.unserializable": RegistryEntryWithDefaults(
                config_entry_id="light_entry",
                device_id="kitchen_device",
                entity_id="light.unserializable",
                name=Unserializable(),
                platform="test_platform",
                unique_id="6789",
            ),
            "light.kitchen": RegistryEntryWithDefaults(
                config_entry_id="light_entry",
                device_id="kitchen_device",
                entity_id="light.kitchen",
                platform="test_platform",
                unique_id="1234",
            ),
            "light.bedroom": RegistryEntryWithDefaults(
                config_entry_id="light_entry",
                device_id="bedroom_device",
                entity_id="light.bedroom",
                platform="test_platform",
                unique_id="2345",
            ),
            "light.disabled": RegistryEntryWithDefaults(
                config_entry_id="light_entry",
                device_id="kitchen_device",
                disabled_by=RegistryEntryDisabler.USER,
                entity_id="light.disabled",
                platform="test_platform",
                unique_id="3456",
            ),
            "switch.fan": RegistryEntryWithDefaults(
                config_entry_id="fan_entry",
                entity_id="switch.fan",
                platform="test_platform",
                unique_id="4567",
            ),
            "sensor.power": RegistryEntryWithDefaults(
                entity_id="sensor.power",
                platform="test_platform",
                unique_id="5678",
            ),
        },
    )

    await client.send_json_auto_id(
        {"type": "config/entity_registry/list", **filter_data}
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert [entry["entity_id"] for entry in msg["result"]] == expected_entity_ids


async def test_list_entities_for_display(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test list entries."""
    mock_registry(
        hass,
        {
            "test_domain.test": RegistryEntryWithDefaults(
                area_id="area52",
                device_id="device123",
                entity_category=EntityCategory.DIAGNOSTIC,
                entity_id="test_domain.test",
                has_entity_name=True,
                icon="mdi:icon",
                original_name="Hello World",
                platform="test_platform",
                translation_key="translations_galore",
                unique_id="1234",
            ),
            "test_domain.nameless": RegistryEntryWithDefaults(
                area_id="area52",
                device_id="device123",
                entity_id="test_domain.nameless",
                has_entity_name=True,
                icon=None,
                original_name=None,
                platform="test_platform",
                unique_id="2345",
            ),
            "test_domain.empty_name": RegistryEntryWithDefaults(
                area_id="area52",
                device_id="device123",
                entity_id="test_domain.empty_name",
                has_entity_name=True,
                name="",
                original_name="Original Name",
                platform="test_platform",
                unique_id="BCDE",
            ),
            "test_domain.renamed": RegistryEntryWithDefaults(
                area_id="area52",
                device_id="device123",
                entity_id="test_domain.renamed",
                has_entity_name=True,
                name="User name",
                original_name="Hello World",
                platform="test_platform",
                unique_id="3456",
            ),
            "test_domain.unprefixed": RegistryEntryWithDefaults(
                area_id="area52",
                device_id="device123",
                entity_id="test_domain.unprefixed",
                original_name="Device Name Sensor",
                original_name_unprefixed="Sensor",
                platform="test_platform",
                unique_id="4567",
            ),
            "test_domain.boring": RegistryEntryWithDefaults(
                entity_id="test_domain.boring",
                platform="test_platform",
                unique_id="5678",
            ),
            "test_domain.disabled": RegistryEntryWithDefaults(
                disabled_by=RegistryEntryDisabler.USER,
                entity_id="test_domain.disabled",
                hidden_by=RegistryEntryHider.USER,
                platform="test_platform",
                unique_id="789A",
            ),
            "test_domain.hidden": RegistryEntryWithDefaults(
                entity_id="test_domain.hidden",
                hidden_by=RegistryEntryHider.USER,
                platform="test_platform",
                unique_id="89AB",
            ),
            "sensor.default_precision": RegistryEntryWithDefaults(
                entity_id="sensor.default_precision",
                options={"sensor": {"suggested_display_precision": 0}},
                platform="test_platform",
                unique_id="9ABC",
            ),
            "sensor.user_precision": RegistryEntryWithDefaults(
                entity_id="sensor.user_precision",
                options={
                    "sensor": {"display_precision": 0, "suggested_display_precision": 1}
                },
                platform="test_platform",
                unique_id="ABCD",
            ),
        },
    )

    await client.send_json_auto_id({"type": "config/entity_registry/list_for_display"})
    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_categories": {"0": "config", "1": "diagnostic"},
        "entities": [
            {
                "ai": "area52",
                "np": "area",
                "di": "device123",
                "ec": 1,
                "ei": "test_domain.test",
                "en": "Hello World",
                "ic": "mdi:icon",
                "lb": [],
                "pl": "test_platform",
                "tk": "translations_galore",
            },
            {
                "ai": "area52",
                "np": "area",
                "di": "device123",
                "ei": "test_domain.nameless",
                "lb": [],
                "pl": "test_platform",
            },
            {
                "ai": "area52",
                "np": "area",
                "di": "device123",
                "ei": "test_domain.empty_name",
                "lb": [],
                "pl": "test_platform",
            },
            {
                "ai": "area52",
                "np": "area",
                "di": "device123",
                "ei": "test_domain.renamed",
                "en": "User name",
                "lb": [],
                "pl": "test_platform",
            },
            {
                "ai": "area52",
                "np": "area",
                "di": "device123",
                "ei": "test_domain.unprefixed",
                "en": "Sensor",
                "lb": [],
                "pl": "test_platform",
            },
            {
                "ei": "test_domain.boring",
                "lb": [],
                "pl": "test_platform",
            },
            {
                "ei": "test_domain.hidden",
                "lb": [],
                "hb": True,
                "pl": "test_platform",
            },
            {
                "dp": 0,
                "ei": "sensor.default_precision",
                "lb": [],
                "pl": "test_platform",
            },
            {
                "dp": 0,
                "ei": "sensor.user_precision",
                "lb": [],
                "pl": "test_platform",
            },
        ],
    }

    class Unserializable:
        """Good luck serializing me."""

    mock_registry(
        hass,
        {
            "test_domain.test": RegistryEntryWithDefaults(
                area_id="area52",
                device_id="device123",
                entity_id="test_domain.test",
                has_entity_name=True,
                original_name="Hello World",
                platform="test_platform",
                unique_id="1234",
            ),
            "test_domain.name_2": RegistryEntryWithDefaults(
                entity_id="test_domain.name_2",
                has_entity_name=True,
                original_name=Unserializable(),
                platform="test_platform",
                unique_id="6789",
            ),
        },
    )

    await client.send_json_auto_id({"type": "config/entity_registry/list_for_display"})
    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_categories": {"0": "config", "1": "diagnostic"},
        "entities": [
            {
                "ai": "area52",
                "np": "area",
                "di": "device123",
                "ei": "test_domain.test",
                "lb": [],
                "en": "Hello World",
                "pl": "test_platform",
            },
        ],
    }


@pytest.mark.parametrize(
    ("filter_data", "expected_entity_ids"),
    [
        (
            {},
            ["light.kitchen", "light.bedroom", "switch.fan", "sensor.power"],
        ),
        (
            {"entity_ids": []},
            ["light.kitchen", "light.bedroom", "switch.fan", "sensor.power"],
        ),
        (
            {"entity_ids": ["light.kitchen", "sensor.power", "light.unknown"]},
            ["light.kitchen", "sensor.power"],
        ),
        (
            {"include": {"domains": ["light"]}},
            ["light.kitchen", "light.bedroom"],
        ),
        (
            {"include": {"domains": ["light"], "entities": ["switch.fan"]}},
            ["light.kitchen", "light.bedroom", "switch.fan"],
        ),
        (
            {"include": {"entity_globs": ["*.k*"]}},
            ["light.kitchen"],
        ),
        (
            {"exclude": {"domains": ["light"]}},
            ["switch.fan", "sensor.power"],
        ),
        (
            {
                "include": {"domains": ["light"]},
                "exclude": {"entities": ["light.bedroom"]},
            },
            ["light.kitchen"],
        ),
        (
            {
                "entity_ids": ["light.kitchen", "switch.fan"],
                "include": {"domains": ["light"]},
            },
            ["light.kitchen"],
        ),
        (
            {"entity_ids": ["light.disabled"]},
            [],
        ),
    ],
)
async def test_list_entities_for_display_with_filter(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    filter_data: dict[str, Any],
    expected_entity_ids: list[str],
) -> None:
    """Test list entries limited to entity ids or to an entity filter."""
    mock_registry(
        hass,
        {
            "light.kitchen": RegistryEntryWithDefaults(
                entity_id="light.kitchen",
                platform="test_platform",
                unique_id="1234",
            ),
            "light.bedroom": RegistryEntryWithDefaults(
                entity_id="light.bedroom",
                platform="test_platform",
                unique_id="2345",
            ),
            "light.disabled": RegistryEntryWithDefaults(
                disabled_by=RegistryEntryDisabler.USER,
                entity_id="light.disabled",
                platform="test_platform",
                unique_id="3456",
            ),
            "switch.fan": RegistryEntryWithDefaults(
                entity_id="switch.fan",
                platform="test_platform",
                unique_id="4567",
            ),
            "sensor.power": RegistryEntryWithDefaults(
                entity_id="sensor.power",
                platform="test_platform",
                unique_id="5678",
            ),
        },
    )

    await client.send_json_auto_id(
        {"type": "config/entity_registry/list_for_display", **filter_data}
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"]["entity_categories"] == {"0": "config", "1": "diagnostic"}
    assert [entry["ei"] for entry in msg["result"]["entities"]] == expected_entity_ids


async def test_get_entity(hass: HomeAssistant, client: MockHAClientWebSocket) -> None:
    """Test get entry."""
    name_created_at = datetime(1994, 2, 14, 12, 0, 0)
    no_name_created_at = datetime(2024, 2, 14, 12, 0, 1)
    mock_registry(
        hass,
        {
            "test_domain.name": RegistryEntryWithDefaults(
                entity_id="test_domain.name",
                unique_id="1234",
                platform="test_platform",
                name="Hello World",
                created_at=name_created_at,
                modified_at=name_created_at,
            ),
            "test_domain.no_name": RegistryEntryWithDefaults(
                entity_id="test_domain.no_name",
                unique_id="6789",
                platform="test_platform",
                created_at=no_name_created_at,
                modified_at=no_name_created_at,
            ),
        },
    )

    await client.send_json_auto_id(
        {"type": "config/entity_registry/get", "entity_id": "test_domain.name"}
    )
    msg = await client.receive_json()

    assert msg["result"] == {
        "aliases": [],
        "area_id": None,
        "capabilities": None,
        "categories": {},
        "config_entry_id": None,
        "config_subentry_id": None,
        "created_at": name_created_at.timestamp(),
        "device_class": None,
        "device_id": None,
        "disabled_by": None,
        "entity_category": None,
        "entity_id": "test_domain.name",
        "hidden_by": None,
        "icon": None,
        "id": ANY,
        "labels": [],
        "modified_at": name_created_at.timestamp(),
        "name": "Hello World",
        "next_name_part": None,
        "options": {},
        "original_device_class": None,
        "original_icon": None,
        "original_name": None,
        "platform": "test_platform",
        "translation_key": None,
        "unique_id": "1234",
    }

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/get",
            "entity_id": "test_domain.no_name",
        }
    )
    msg = await client.receive_json()

    assert msg["result"] == {
        "aliases": [],
        "area_id": None,
        "capabilities": None,
        "categories": {},
        "config_entry_id": None,
        "config_subentry_id": None,
        "created_at": no_name_created_at.timestamp(),
        "device_class": None,
        "device_id": None,
        "disabled_by": None,
        "entity_category": None,
        "entity_id": "test_domain.no_name",
        "hidden_by": None,
        "icon": None,
        "id": ANY,
        "labels": [],
        "modified_at": no_name_created_at.timestamp(),
        "name": None,
        "next_name_part": None,
        "options": {},
        "original_device_class": None,
        "original_icon": None,
        "original_name": None,
        "platform": "test_platform",
        "translation_key": None,
        "unique_id": "6789",
    }


async def test_get_entities(hass: HomeAssistant, client: MockHAClientWebSocket) -> None:
    """Test get entry."""
    name_created_at = datetime(1994, 2, 14, 12, 0, 0)
    no_name_created_at = datetime(2024, 2, 14, 12, 0, 1)
    mock_registry(
        hass,
        {
            "test_domain.name": RegistryEntryWithDefaults(
                entity_id="test_domain.name",
                unique_id="1234",
                platform="test_platform",
                name="Hello World",
                created_at=name_created_at,
                modified_at=name_created_at,
            ),
            "test_domain.no_name": RegistryEntryWithDefaults(
                entity_id="test_domain.no_name",
                unique_id="6789",
                platform="test_platform",
                created_at=no_name_created_at,
                modified_at=no_name_created_at,
            ),
        },
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/get_entries",
            "entity_ids": [
                "test_domain.name",
                "test_domain.no_name",
                "test_domain.no_such_entity",
            ],
        }
    )
    msg = await client.receive_json()

    assert msg["result"] == {
        "test_domain.name": {
            "aliases": [],
            "area_id": None,
            "capabilities": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": name_created_at.timestamp(),
            "device_class": None,
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.name",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": name_created_at.timestamp(),
            "name": "Hello World",
            "next_name_part": None,
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
        "test_domain.no_name": {
            "aliases": [],
            "area_id": None,
            "capabilities": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": no_name_created_at.timestamp(),
            "device_class": None,
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.no_name",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": no_name_created_at.timestamp(),
            "name": None,
            "next_name_part": None,
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "6789",
        },
        "test_domain.no_such_entity": None,
    }


async def _assert_no_event(client: MockHAClientWebSocket) -> None:
    """Assert that the next message is the answer to a ping, not an event."""
    await client.send_json_auto_id({"type": "ping"})
    msg = await client.receive_json()
    assert msg["type"] == "pong"


async def test_subscribe_entries(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test subscribing to entries sends the entries, then only the changes."""
    entry = entity_registry.async_get_or_create(
        "test_domain", "test_platform", "1234", suggested_object_id="name"
    )
    entity_registry.async_get_or_create(
        "test_domain", "test_platform", "5678", suggested_object_id="unwatched"
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/subscribe_entries",
            "entity_ids": [
                "test_domain.name",
                "test_domain.name",
                "test_domain.later",
                "not an entity id",
            ],
        }
    )
    msg = await client.receive_json()
    subscribe_id = msg["id"]
    assert msg["type"] == "result"
    assert msg["success"]

    # The first event holds every requested ID, once
    msg = await client.receive_json()
    assert msg["id"] == subscribe_id
    assert msg["type"] == "event"
    assert msg["event"] == {
        "test_domain.name": entry.extended_dict,
        "test_domain.later": None,
        "not an entity id": None,
    }

    # An unwatched change sends nothing
    entity_registry.async_update_entity("test_domain.unwatched", name="Other")
    await _assert_no_event(client)

    # Update
    entry = entity_registry.async_update_entity("test_domain.name", name="New name")
    msg = await client.receive_json()
    assert msg["id"] == subscribe_id
    assert msg["event"] == {"test_domain.name": entry.extended_dict}

    # Create
    later = entity_registry.async_get_or_create(
        "test_domain", "test_platform", "9999", suggested_object_id="later"
    )
    msg = await client.receive_json()
    assert msg["event"] == {"test_domain.later": later.extended_dict}

    # Remove
    entity_registry.async_remove("test_domain.name")
    msg = await client.receive_json()
    assert msg["event"] == {"test_domain.name": None}


async def test_subscribe_entries_non_admin(
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
) -> None:
    """Test a non admin user can subscribe."""
    hass_admin_user.groups = []
    entry = entity_registry.async_get_or_create(
        "test_domain", "test_platform", "1234", suggested_object_id="name"
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/subscribe_entries",
            "entity_ids": ["test_domain.name"],
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    msg = await client.receive_json()
    assert msg["event"] == {"test_domain.name": entry.extended_dict}


async def test_subscribe_entries_rename(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a rename reports the old ID as removed and the new ID as created."""
    entity_registry.async_get_or_create(
        "test_domain", "test_platform", "1234", suggested_object_id="old"
    )

    # Both IDs watched
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/subscribe_entries",
            "entity_ids": ["test_domain.old", "test_domain.new"],
        }
    )
    await client.receive_json()
    msg = await client.receive_json()
    assert msg["event"]["test_domain.new"] is None

    entry = entity_registry.async_update_entity(
        "test_domain.old", new_entity_id="test_domain.new"
    )
    msg = await client.receive_json()
    assert msg["event"] == {
        "test_domain.old": None,
        "test_domain.new": entry.extended_dict,
    }

    # Only the old ID watched
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/subscribe_entries",
            "entity_ids": ["test_domain.new"],
        }
    )
    await client.receive_json()
    await client.receive_json()
    entity_registry.async_update_entity(
        "test_domain.new", new_entity_id="test_domain.newer"
    )
    # Both subscriptions get the rename, the second one only the old ID
    msg = await client.receive_json()
    msg2 = await client.receive_json()
    events = {msg["id"]: msg["event"], msg2["id"]: msg2["event"]}
    assert list(events.values()) == [
        {"test_domain.new": None},
        {"test_domain.new": None},
    ]

    # Only the new ID watched
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/subscribe_entries",
            "entity_ids": ["test_domain.final"],
        }
    )
    await client.receive_json()
    await client.receive_json()
    entry = entity_registry.async_update_entity(
        "test_domain.newer", new_entity_id="test_domain.final"
    )
    msg = await client.receive_json()
    assert msg["event"] == {"test_domain.final": entry.extended_dict}


async def test_subscribe_entries_unsubscribe(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test unsubscribing stops the events."""
    entity_registry.async_get_or_create(
        "test_domain", "test_platform", "1234", suggested_object_id="name"
    )
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/subscribe_entries",
            "entity_ids": ["test_domain.name"],
        }
    )
    subscribe_id = (await client.receive_json())["id"]
    await client.receive_json()

    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscribe_id}
    )
    msg = await client.receive_json()
    assert msg["success"]

    entity_registry.async_update_entity("test_domain.name", name="New name")
    await _assert_no_event(client)


@pytest.mark.usefixtures("areas_and_labels")
async def test_update_entity(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    freezer: FrozenDateTimeFactory,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test updating entity."""
    label_registry.async_create("label1")
    label_registry.async_create("label2")
    created = datetime.fromisoformat("2024-02-14T12:00:00.900075+00:00")
    freezer.move_to(created)
    registry = mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                name="before update",
                icon="icon:before update",
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    state = hass.states.get("test_domain.world")
    assert state is not None
    assert state.name == "before update"
    assert state.attributes[EntityStateAttribute.ICON] == "icon:before update"

    modified = datetime.fromisoformat("2024-07-17T13:30:00.900075+00:00")
    freezer.move_to(modified)

    # Update area, categories, device_class, hidden_by, icon, labels & name
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "categories": {"scope1": "id", "scope2": "id"},
            "device_class": "custom_device_class",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "labels": ["label1", "label2"],
            "name": "after update",
        }
    )

    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_entry": {
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope2": "id"},
            "created_at": created.timestamp(),
            "config_entry_id": None,
            "config_subentry_id": None,
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        }
    }

    state = hass.states.get("test_domain.world")
    assert state.name == "after update"
    assert state.attributes[EntityStateAttribute.ICON] == "icon:after update"

    modified = datetime.fromisoformat("2024-07-20T00:00:00.900075+00:00")
    freezer.move_to(modified)

    # Update hidden_by to illegal value
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "hidden_by": "ivy",
        }
    )

    msg = await client.receive_json()
    assert not msg["success"]

    assert registry.entities["test_domain.world"].hidden_by is RegistryEntryHider.USER

    # Update disabled_by to user
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "disabled_by": "user",  # We exchange strings over the WS API, not enums
        }
    )

    msg = await client.receive_json()
    assert msg["success"]

    assert hass.states.get("test_domain.world") is None
    entry = registry.entities["test_domain.world"]
    assert entry.disabled_by is RegistryEntryDisabler.USER
    assert entry.created_at == created
    assert entry.modified_at == modified

    modified = datetime.fromisoformat("2024-07-21T00:00:00.900075+00:00")
    freezer.move_to(modified)

    # Update disabled_by to None
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "disabled_by": None,
        }
    )

    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_entry": {
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope2": "id"},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
        "require_restart": True,
    }

    modified = datetime.fromisoformat("2024-07-22T00:00:00.900075+00:00")
    freezer.move_to(modified)

    # Update entity option
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "options_domain": "sensor",
            "options": {"unit_of_measurement": "beard_second"},
        }
    )

    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_entry": {
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope2": "id"},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {"sensor": {"unit_of_measurement": "beard_second"}},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
    }

    modified = datetime.fromisoformat("2024-07-23T00:00:00.900075+00:00")
    freezer.move_to(modified)

    # Add a category to the entity
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "categories": {"scope3": "id"},
        }
    )

    msg = await client.receive_json()
    assert msg["success"]

    assert msg["result"] == {
        "entity_entry": {
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope2": "id", "scope3": "id"},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {"sensor": {"unit_of_measurement": "beard_second"}},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
    }

    modified = datetime.fromisoformat("2024-07-24T00:00:00.900075+00:00")
    freezer.move_to(modified)

    # Move the entity to a different category
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "categories": {"scope3": "other_id"},
        }
    )

    msg = await client.receive_json()
    assert msg["success"]

    assert msg["result"] == {
        "entity_entry": {
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope2": "id", "scope3": "other_id"},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {"sensor": {"unit_of_measurement": "beard_second"}},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
    }

    modified = datetime.fromisoformat("2024-07-23T10:00:00.900075+00:00")
    freezer.move_to(modified)

    # Move the entity to a different category
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "categories": {"scope2": None},
        }
    )

    msg = await client.receive_json()
    assert msg["success"]

    assert msg["result"] == {
        "entity_entry": {
            "aliases": ["alias_1", "alias_2"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope3": "other_id"},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {"sensor": {"unit_of_measurement": "beard_second"}},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
    }

    # Add illegal terms to aliases
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "aliases": [None, "alias_1", "alias_2", "", " alias_3 ", " "],
        }
    )

    msg = await client.receive_json()
    assert msg["success"]

    assert msg["result"] == {
        "entity_entry": {
            "aliases": [None, "alias_1", "alias_2", "alias_3"],
            "area_id": "mock_area_id",
            "capabilities": None,
            "categories": {"scope1": "id", "scope3": "other_id"},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": "custom_device_class",
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": "user",  # We exchange strings over the WS API, not enums
            "icon": "icon:after update",
            "id": ANY,
            "labels": unordered(["label1", "label2"]),
            "modified_at": modified.timestamp(),
            "name": "after update",
            "next_name_part": "area",
            "options": {"sensor": {"unit_of_measurement": "beard_second"}},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
    }


@pytest.mark.usefixtures("areas_and_labels")
async def test_update_entity_own_area_without_own_name(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setting an area on a device's main entity is rejected."""
    config_entry = MockConfigEntry(domain="test_platform")
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entry = entity_registry.async_get_or_create(
        "test_domain",
        "test_platform",
        "1234",
        config_entry=config_entry,
        device_id=device_entry.id,
        has_entity_name=True,
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": entry.entity_id,
            "area_id": "kitchen",
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_info"
    assert msg["error"]["message"] == (
        "An entity without a name of its own cannot have an area of its own, "
        "set the area on its device instead"
    )
    assert entity_registry.async_get(entry.entity_id).area_id is None


@pytest.mark.parametrize(
    ("labels", "expected_labels"),
    [
        pytest.param(["label1", "missing"], {"label1"}, id="strip_unknown"),
        pytest.param(["label1", "stale_label"], {"label1"}, id="strip_stale_resent"),
        pytest.param(["stale_label", "missing"], set(), id="strip_all_unknown"),
        pytest.param([], set(), id="remove_all"),
    ],
)
async def test_update_entity_strips_unknown_labels(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    label_registry: lr.LabelRegistry,
    labels: list[str],
    expected_labels: set[str],
) -> None:
    """Test labels not in the label registry are stripped on update.

    A stale label already stored on the entity is cleaned up when the entity
    is next saved, even if the client sends it back.
    """
    registry = mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                platform="test_platform",
                labels={"stale_label"},  # not in the label registry
            )
        },
    )
    label_registry.async_create("label1")

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "labels": labels,
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert set(msg["result"]["entity_entry"]["labels"]) == expected_labels
    assert registry.entities["test_domain.world"].labels == expected_labels


async def test_update_entity_require_restart(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test updating entity."""
    created = datetime.fromisoformat("2024-02-14T12:00:00+00:00")
    freezer.move_to(created)
    entity_id = "test_domain.test_platform_1234"
    config_entry = MockConfigEntry(domain="test_platform")
    config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "test_domain",
        "test_platform",
        "1234",
        config_entry=config_entry,
        disabled_by=RegistryEntryDisabler.USER,
    )
    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    state = hass.states.get(entity_id)
    assert state is None

    modified = datetime.fromisoformat("2024-07-20T13:30:00+00:00")
    freezer.move_to(modified)

    # UPDATE DISABLED_BY TO NONE
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": entity_id,
            "disabled_by": None,
        }
    )

    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_entry": {
            "aliases": [None],
            "area_id": None,
            "capabilities": None,
            "categories": {},
            "config_entry_id": config_entry.entry_id,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": None,
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": entity_id,
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": modified.timestamp(),
            "name": None,
            "next_name_part": None,
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        },
        "require_restart": True,
    }


async def test_enable_entity_disabled_device(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test enabling entity of disabled device."""
    entity_id = "test_domain.test_device"
    config_entry = MockConfigEntry(domain="test_platform")
    config_entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={("ethernet", "12:34:56:78:90:AB:CD:EF")},
        identifiers={("bridgeid", "0123")},
        manufacturer="manufacturer",
        model="model",
        name="Test Device",
        disabled_by=DeviceEntryDisabler.USER,
    )
    device_info = {
        "connections": {("ethernet", "12:34:56:78:90:AB:CD:EF")},
    }

    platform = MockEntityPlatform(hass)
    platform.config_entry = config_entry
    entity = MockEntity(unique_id="1234", device_info=device_info)
    await platform.async_add_entities([entity])

    state = hass.states.get(entity_id)
    assert state is None

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry.config_entry_id == config_entry.entry_id
    assert entity_entry.device_id == device.id
    assert entity_entry.disabled_by == RegistryEntryDisabler.DEVICE

    entity_entry = entity_registry.async_update_entity(
        entity_id, disabled_by=RegistryEntryDisabler.USER
    )

    # UPDATE DISABLED_BY TO NONE
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": entity_id,
            "disabled_by": None,
            "name": "Renamed",
        }
    )

    msg = await client.receive_json()

    # The user disable is lifted, but the entity still follows the disabled device
    assert msg["success"]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry.disabled_by == RegistryEntryDisabler.DEVICE
    assert entity_entry.name == "Renamed"
    assert msg["result"] == {"entity_entry": entity_entry.extended_dict}


async def test_update_entity_no_changes(
    hass: HomeAssistant, client: MockHAClientWebSocket, freezer: FrozenDateTimeFactory
) -> None:
    """Test update entity with no changes."""
    created = datetime.fromisoformat("2024-02-14T12:00:00.900075+00:00")
    freezer.move_to(created)
    mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                name="name of entity",
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    state = hass.states.get("test_domain.world")
    assert state is not None
    assert state.name == "name of entity"

    modified = datetime.fromisoformat("2024-07-20T13:30:00.900075+00:00")
    freezer.move_to(modified)

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "name": "name of entity",
        }
    )

    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_entry": {
            "aliases": [],
            "area_id": None,
            "capabilities": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": None,
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.world",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": created.timestamp(),
            "name": "name of entity",
            "next_name_part": None,
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        }
    }

    state = hass.states.get("test_domain.world")
    assert state.name == "name of entity"


async def test_get_nonexisting_entity(client: MockHAClientWebSocket) -> None:
    """Test get entry with nonexisting entity."""
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/get",
            "entity_id": "test_domain.no_name",
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]


async def test_update_nonexisting_entity(client: MockHAClientWebSocket) -> None:
    """Test update a nonexisting entity."""
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.no_name",
            "name": "new-name",
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]


async def test_update_entity_id(
    hass: HomeAssistant, client: MockHAClientWebSocket, freezer: FrozenDateTimeFactory
) -> None:
    """Test update entity id."""
    created = datetime.fromisoformat("2024-02-14T12:00:00.900075+00:00")
    freezer.move_to(created)
    mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entity = MockEntity(unique_id="1234")
    await platform.async_add_entities([entity])

    assert hass.states.get("test_domain.world") is not None

    modified = datetime.fromisoformat("2024-07-20T13:30:00.900075+00:00")
    freezer.move_to(modified)

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "new_entity_id": "test_domain.planet",
        }
    )

    msg = await client.receive_json()

    assert msg["result"] == {
        "entity_entry": {
            "aliases": [],
            "area_id": None,
            "capabilities": None,
            "categories": {},
            "config_entry_id": None,
            "config_subentry_id": None,
            "created_at": created.timestamp(),
            "device_class": None,
            "device_id": None,
            "disabled_by": None,
            "entity_category": None,
            "entity_id": "test_domain.planet",
            "hidden_by": None,
            "icon": None,
            "id": ANY,
            "labels": [],
            "modified_at": modified.timestamp(),
            "name": None,
            "next_name_part": None,
            "options": {},
            "original_device_class": None,
            "original_icon": None,
            "original_name": None,
            "platform": "test_platform",
            "translation_key": None,
            "unique_id": "1234",
        }
    }

    assert hass.states.get("test_domain.world") is None
    assert hass.states.get("test_domain.planet") is not None


async def test_update_existing_entity_id(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test update entity id to an already registered entity id."""
    mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
            ),
            "test_domain.planet": RegistryEntryWithDefaults(
                entity_id="test_domain.planet",
                unique_id="2345",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
            ),
        },
    )
    platform = MockEntityPlatform(hass)
    entities = [MockEntity(unique_id="1234"), MockEntity(unique_id="2345")]
    await platform.async_add_entities(entities)

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "new_entity_id": "test_domain.planet",
        }
    )

    msg = await client.receive_json()

    assert not msg["success"]


async def test_update_invalid_entity_id(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test update entity id to an invalid entity id."""
    mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
            )
        },
    )
    platform = MockEntityPlatform(hass)
    entities = [MockEntity(unique_id="1234"), MockEntity(unique_id="2345")]
    await platform.async_add_entities(entities)

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": "test_domain.world",
            "new_entity_id": "another_domain.planet",
        }
    )

    msg = await client.receive_json()

    assert not msg["success"]


async def test_remove_entity(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test removing entity."""
    registry = mock_registry(
        hass,
        {
            "test_domain.world": RegistryEntryWithDefaults(
                entity_id="test_domain.world",
                unique_id="1234",
                # Using component.async_add_entities is equal to platform "domain"
                platform="test_platform",
                name="before update",
            )
        },
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/remove",
            "entity_id": "test_domain.world",
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert len(registry.entities) == 0


async def test_remove_non_existing_entity(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test removing non existing entity."""
    mock_registry(hass, {})

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/remove",
            "entity_id": "test_domain.world",
        }
    )

    msg = await client.receive_json()

    assert not msg["success"]


_LOGGER = logging.getLogger(__name__)
DOMAIN = "test_domain"


async def test_get_automatic_entity_ids(
    hass: HomeAssistant, client: MockHAClientWebSocket
) -> None:
    """Test get_automatic_entity_ids."""
    mock_registry(
        hass,
        {
            "test_domain.test_1": RegistryEntryWithDefaults(
                entity_id="test_domain.test_1",
                unique_id="uniq1",
                platform="test_domain",
                object_id_base="test_1",
            ),
            "test_domain.test_2": RegistryEntryWithDefaults(
                entity_id="test_domain.test_2",
                unique_id="uniq2",
                platform="test_domain",
            ),
            "test_domain.test_3": RegistryEntryWithDefaults(
                entity_id="test_domain.test_3",
                name="Name by User 3",
                unique_id="uniq3",
                platform="test_domain",
            ),
            "test_domain.test_4": RegistryEntryWithDefaults(
                entity_id="test_domain.test_4",
                name="Name by User 4",
                unique_id="uniq4",
                platform="test_domain",
            ),
            "test_domain.test_5": RegistryEntryWithDefaults(
                entity_id="test_domain.test_5",
                unique_id="uniq5",
                platform="test_domain",
            ),
            "test_domain.test_6": RegistryEntryWithDefaults(
                entity_id="test_domain.test_6",
                name="Test 6",
                unique_id="uniq6",
                platform="test_domain",
            ),
            "test_domain.test_7": RegistryEntryWithDefaults(
                entity_id="test_domain.test_7",
                unique_id="uniq7",
                platform="test_domain",
            ),
            "test_domain.not_unique": RegistryEntryWithDefaults(
                entity_id="test_domain.not_unique",
                unique_id="not_unique_1",
                platform="test_domain",
            ),
            "test_domain.not_unique_2": RegistryEntryWithDefaults(
                entity_id="test_domain.not_unique_2",
                name="Not Unique",
                unique_id="not_unique_2",
                platform="test_domain",
            ),
            "test_domain.not_unique_3": RegistryEntryWithDefaults(
                entity_id="test_domain.not_unique_3",
                unique_id="not_unique_3",
                platform="test_domain",
            ),
            "test_domain.also_not_unique_changed_1": RegistryEntryWithDefaults(
                entity_id="test_domain.also_not_unique_changed_1",
                unique_id="also_not_unique_1",
                platform="test_domain",
            ),
            "test_domain.also_not_unique_changed_2": RegistryEntryWithDefaults(
                entity_id="test_domain.also_not_unique_changed_2",
                unique_id="also_not_unique_2",
                platform="test_domain",
            ),
            "test_domain.collision": RegistryEntryWithDefaults(
                entity_id="test_domain.collision",
                unique_id="uniq_collision",
                platform="test_platform",
            ),
        },
    )

    component = EntityComponent(_LOGGER, DOMAIN, hass)
    await component.async_setup({})
    entity2 = MockEntity(unique_id="uniq2", entity_id="test_domain.collision")
    entity3 = MockEntity(
        unique_id="uniq3", name="Entity Name 3", entity_id="test_domain.suggested_3"
    )
    entity4 = MockEntity(unique_id="uniq4", name="Entity Name 4")
    entity5 = MockEntity(unique_id="uniq5", name="Entity Name 5")
    entity6 = MockEntity(unique_id="uniq6", name="Entity Name 6")
    entity7 = MockEntity(
        unique_id="uniq7", name="Entity Name 7", entity_id="test_domain.test_7"
    )
    entity8 = MockEntity(
        unique_id="not_unique_1",
        name="Entity Name 8",
        entity_id="test_domain.not_unique",
    )
    entity9 = MockEntity(unique_id="not_unique_2", name="Entity Name 9")
    entity10 = MockEntity(
        unique_id="not_unique_3", name="Not unique", entity_id="test_domain.not_unique"
    )
    entity11 = MockEntity(unique_id="also_not_unique_1", name="Also not unique")
    entity12 = MockEntity(unique_id="also_not_unique_2", name="Also not unique")
    await component.async_add_entities(
        [
            entity2,
            entity3,
            entity4,
            entity5,
            entity6,
            entity7,
            entity8,
            entity9,
            entity10,
            entity11,
            entity12,
        ]
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/get_automatic_entity_ids",
            "entity_ids": [
                "test_domain.test_1",
                "test_domain.test_2",
                "test_domain.test_3",
                "test_domain.test_4",
                "test_domain.test_5",
                "test_domain.test_6",
                "test_domain.test_7",
                "test_domain.not_unique",
                "test_domain.not_unique_2",
                "test_domain.not_unique_3",
                "test_domain.also_not_unique_changed_1",
                "test_domain.also_not_unique_changed_2",
                "test_domain.unknown",
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        # No entity object for test_domain.test_1,
        # but still works thanks to stored object_id_base
        "test_domain.test_1": "test_domain.test_1",
        # The suggested_object_id is taken, fall back to suggested_object_id + _2
        "test_domain.test_2": "test_domain.collision_2",
        # name set by user has higher priority than suggested_object_id or entity
        "test_domain.test_3": "test_domain.name_by_user_3",
        # name set by user has higher priority than entity properties
        "test_domain.test_4": "test_domain.name_by_user_4",
        # No suggested_object_id or name, fall back to entity properties
        "test_domain.test_5": "test_domain.entity_name_5",
        # automatic entity id matches current entity id
        "test_domain.test_6": "test_domain.test_6",
        "test_domain.test_7": "test_domain.test_7",
        # colliding entity ids keep current entity id
        "test_domain.not_unique": "test_domain.not_unique",
        "test_domain.not_unique_2": "test_domain.not_unique_2",
        "test_domain.not_unique_3": "test_domain.not_unique_3",
        # Don't reuse entity id
        "test_domain.also_not_unique_changed_1": "test_domain.also_not_unique",
        "test_domain.also_not_unique_changed_2": "test_domain.also_not_unique_2",
        # no test_domain.unknown in registry
        "test_domain.unknown": None,
    }


@pytest.mark.parametrize(
    ("stored", "overrides", "expected_entity_id"),
    [
        pytest.param({}, {}, "sensor.living_room_lamp_power", id="no_overrides"),
        pytest.param(
            {"name": "Stored", "area_id": "kitchen"},
            {},
            "sensor.kitchen_stored",
            id="stored_without_overrides",
        ),
        pytest.param(
            {},
            {"sensor.lamp": {"name": "Energy"}},
            "sensor.living_room_lamp_energy",
            id="name",
        ),
        pytest.param(
            {"name": "Stored"},
            {"sensor.lamp": {"name": None}},
            "sensor.living_room_lamp_power",
            id="name_removed",
        ),
        pytest.param(
            {},
            {"sensor.lamp": {"area_id": "kitchen"}},
            "sensor.kitchen_power",
            id="area",
        ),
        pytest.param(
            {"area_id": "kitchen"},
            {"sensor.lamp": {"area_id": None}},
            "sensor.living_room_lamp_power",
            id="area_removed",
        ),
        pytest.param(
            {},
            {"sensor.lamp": {"area_id": "kitchen", "name": "Energy"}},
            "sensor.kitchen_energy",
            id="name_and_area",
        ),
        pytest.param(
            {"name": "Stored", "area_id": "kitchen"},
            {"sensor.lamp": {"area_id": None, "name": None}},
            "sensor.living_room_lamp_power",
            id="name_and_area_removed",
        ),
        pytest.param(
            {},
            {"sensor.other": {"name": "Energy"}},
            "sensor.living_room_lamp_power",
            id="other_entity",
        ),
    ],
)
async def test_get_automatic_entity_ids_overrides(
    hass: HomeAssistant,
    client: MockHAClientWebSocket,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    stored: dict[str, str],
    overrides: dict[str, dict[str, str | None]],
    expected_entity_id: str,
) -> None:
    """Test get_automatic_entity_ids uses unsaved name and area changes."""
    living_room = area_registry.async_create("Living room")
    area_registry.async_create("Kitchen")
    config_entry = MockConfigEntry(domain="test_platform")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test_platform", "lamp")},
        name="Lamp",
    )
    device_registry.async_update_device(device.id, area_id=living_room.id)
    entry = entity_registry.async_get_or_create(
        "sensor",
        "test_platform",
        "power",
        config_entry=config_entry,
        device_id=device.id,
        has_entity_name=True,
        object_id_base="Power",
        original_name="Power",
    )
    entity_registry.async_update_entity(
        entry.entity_id, new_entity_id="sensor.lamp", **stored
    )

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/get_automatic_entity_ids",
            "entity_ids": ["sensor.lamp"],
            "overrides": overrides,
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"sensor.lamp": expected_entity_id}
    # overrides are not stored
    entry = entity_registry.async_get("sensor.lamp")
    assert entry is not None
    assert entry.name == stored.get("name")
    assert entry.area_id == stored.get("area_id")


async def test_get_settings(client: MockHAClientWebSocket) -> None:
    """Test get settings."""
    await client.send_json_auto_id({"type": "config/entity_registry/settings/get"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"entity_id_parts": None}


async def test_update_settings(
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test update settings."""
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/settings/update",
            "entity_id_parts": ["floor", "area", "device", "entity"],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"entity_id_parts": ["floor", "area", "device", "entity"]}
    assert entity_registry.settings.entity_id_parts == (
        er.EntityNamePart.FLOOR,
        er.EntityNamePart.AREA,
        er.EntityNamePart.DEVICE,
        er.EntityNamePart.ENTITY,
    )

    await client.send_json_auto_id({"type": "config/entity_registry/settings/get"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"entity_id_parts": ["floor", "area", "device", "entity"]}

    # Clear the override
    await client.send_json_auto_id(
        {"type": "config/entity_registry/settings/update", "entity_id_parts": None}
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"entity_id_parts": None}
    assert entity_registry.settings.entity_id_parts is None


@pytest.mark.parametrize(
    "entity_id_parts",
    [
        pytest.param(["entity", "device", "bad_part"], id="unknown_part"),
        pytest.param(["entity", "device", "entity"], id="duplicate"),
        pytest.param(["entity"], id="missing_device"),
        pytest.param(["device"], id="missing_entity"),
        pytest.param([], id="empty"),
    ],
)
async def test_update_settings_invalid(
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
    entity_id_parts: list[str],
) -> None:
    """Test update settings with an invalid parts list."""
    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/settings/update",
            "entity_id_parts": entity_id_parts,
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"
    assert entity_registry.settings.entity_id_parts is None


async def test_update_settings_requires_admin(
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
    hass_admin_user: MockUser,
) -> None:
    """Test update settings fails for non admin."""
    hass_admin_user.groups = []

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/settings/update",
            "entity_id_parts": ["device", "entity"],
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"
    assert entity_registry.settings.entity_id_parts is None

    # Reading settings is not restricted
    await client.send_json_auto_id({"type": "config/entity_registry/settings/get"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"entity_id_parts": None}


async def test_update_entity_unknown_area(
    client: MockHAClientWebSocket,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test updating an entity to an unknown area returns an error."""
    entry = entity_registry.async_get_or_create("light", "hue", "5678")

    await client.send_json_auto_id(
        {
            "type": "config/entity_registry/update",
            "entity_id": entry.entity_id,
            "area_id": "unknown",
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_info"
    assert msg["error"]["message"] == "Area 'unknown' not found."
    assert entity_registry.async_get(entry.entity_id) == entry
