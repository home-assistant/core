"""Test KNX config store."""

import dataclasses
import json
import string
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import async_load_json_object_fixture
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.knx.const import (
    DOMAIN,
    KNX_MODULE_KEY,
    REPAIR_ISSUE_ENTITY_VALIDATION_ERROR,
    REPAIR_ISSUE_EXPOSE_VALIDATION_ERROR,
    REPAIR_ISSUE_TIME_SERVER_VALIDATION_ERROR,
)
from homeassistant.components.knx.project import STORAGE_KEY as KNX_PROJECT_STORAGE_KEY
from homeassistant.components.knx.storage.config_store import (
    STORAGE_KEY as KNX_CONFIG_STORAGE_KEY,
    _async_get_or_create_area,
    to_storage_dict,
)
from homeassistant.components.knx.storage.const import CONF_DATA
from homeassistant.components.knx.storage.entity_store_schema import (
    BaseEntityConfig,
    BinarySensorKnxConfig,
    ButtonKnxConfig,
    ClimateKnxConfig,
    CoverKnxConfig,
    DateKnxConfig,
    DatetimeKnxConfig,
    FanKnxConfig,
    KnxEntityData,
    LightKnxConfig,
    NotifyKnxConfig,
    NumberKnxConfig,
    SceneKnxConfig,
    SelectKnxConfig,
    SensorKnxConfig,
    SwitchKnxConfig,
    TextKnxConfig,
    TimeKnxConfig,
    WeatherKnxConfig,
)
from homeassistant.components.knx.storage.entity_store_validation import (
    EntityStoreValidationException,
    ValidatedRegistryOptions,
    async_validate_registry_options,
    validate_entity_data,
)
from homeassistant.components.knx.storage.entity_suggestions.const import SuggestedArea
from homeassistant.components.knx.storage.expose_controller import validate_expose_data
from homeassistant.components.knx.storage.serialize import get_serialized_schema
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import CONF_PLATFORM, EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    floor_registry as fr,
    issue_registry as ir,
)
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import slugify

from . import KnxEntityGenerator
from .conftest import KNXTestKit


async def test_create_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test entity creation."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_name = "Test no device"
    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": test_name},
    )

    # Test if entity is correctly registered for its group address
    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    # expect group address "1/2/3" to reference the created entity
    group_mapping = res["result"]
    assert "1/2/3" in group_mapping
    # identifiers are returned as a list of dicts; check unique_id present
    identifiers = group_mapping["1/2/3"]
    assert identifiers[0]["unique_id"] == test_entity.unique_id
    assert identifiers[0]["entity_id"] == test_entity.entity_id
    assert identifiers[0]["platform"] == Platform.SWITCH
    assert identifiers[0]["ui"] is True
    assert identifiers[0]["disabled"] is False
    # Test if entity is correctly stored in config store
    test_storage_data = next(
        iter(
            hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["entities"]["switch"].values()
        )
    )
    assert test_storage_data == {
        "entity": {
            "name": test_name,
        },
        "knx": {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "invert": False,
            "respond_to_read": False,
            "sync_state": True,
        },
    }


async def test_create_entity_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test unsuccessful entity creation."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    # create entity with invalid platform
    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": "invalid_platform",
            "data": {
                "entity": {"name": "Test invalid platform"},
                "knx": {"ga_switch": {"write": "1/2/3"}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == ["platform"]
    assert res["result"]["error_base"].startswith("expected EntityPlatforms or one of")

    # create entity with unsupported platform
    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            # "tts" is not a supported platform
            # (and is unlikely to ever be)
            "platform": Platform.TTS,
            "data": {
                "entity": {"name": "Test invalid platform"},
                "knx": {"ga_switch": {"write": "1/2/3"}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == ["platform"]
    assert res["result"]["error_base"].startswith("value must be one of")


SWITCH_ENTITY_DATA = {
    "entity": {"name": "Test"},
    "knx": {"ga_switch": {"write": "1/2/3"}},
}


def _space(type_: str, identifier: str, name: str, *spaces: dict) -> dict[str, Any]:
    return {
        "type": type_,
        "identifier": identifier,
        "name": name,
        "spaces": {space["identifier"]: space for space in spaces},
    }


def _project_data(locations: dict[str, Any]) -> dict[str, Any]:
    return {
        "info": {
            "xknxproject_version": "3.11.1",
            "group_address_style": "ThreeLevel",
        },
        "group_addresses": {},
        "devices": {},
        "communication_objects": {},
        "locations": locations,
    }


@pytest.fixture
def areas(
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Create areas and floors, and a project with a building structure.

    "Living room" and "Bedroom" have no floor, like the areas of onboarding.
    """
    first_floor = floor_registry.async_create("First floor")
    floor_registry.async_create("Ground floor")
    area_registry.async_create("Kitchen", floor_id=first_floor.floor_id)
    area_registry.async_create("Living room")
    area_registry.async_create("Bedroom")
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {
        "version": 1,
        "data": _project_data(
            {
                "B-1": _space(
                    "Building",
                    "B-1",
                    "House",
                    _space(
                        "Floor",
                        "F-0",
                        "Ground floor",
                        _space("Room", "R-1", "kitchen"),
                        _space("Room", "R-2", "Bath", _space("Segment", "S-1", "Tub")),
                        _space("Room", "R-5", "Living room"),
                    ),
                    _space(
                        "Floor",
                        "F-2",
                        "Second floor",
                        _space("Room", "R-3", "Attic"),
                        _space("Room", "R-6", "Bedroom"),
                    ),
                    _space("Room", "R-4", "Garden"),
                ),
                # its floor is told apart as "Garage / Ground floor"
                "B-2": _space(
                    "Building",
                    "B-2",
                    "Garage",
                    _space(
                        "Floor", "F-3", "Ground floor", _space("Room", "R-7", "Carport")
                    ),
                ),
            }
        ),
    }


@pytest.mark.usefixtures("areas")
@pytest.mark.parametrize(
    ("registry", "expected"),
    [
        pytest.param(
            {"area": {"area_id": "kitchen"}}, ("Kitchen", "first_floor"), id="area_id"
        ),
        pytest.param(
            {"area": {"area_from_space": "R-1"}},
            ("Kitchen", "first_floor"),
            id="existing_area_keeps_its_floor",
        ),
        pytest.param(
            {"area": {"area_from_space": "R-2"}},
            ("Bath", "ground_floor"),
            id="new_area_on_existing_floor",
        ),
        pytest.param(
            {"area": {"area_from_space": "S-1"}},
            ("Bath", "ground_floor"),
            id="area_of_segment",
        ),
        pytest.param(
            {"area": {"area_from_space": "R-7"}},
            ("Carport", "ground_floor"),
            id="new_area_on_floor_by_its_own_name",
        ),
        pytest.param(
            {"area": {"area_from_space": "R-3"}},
            ("Attic", None),
            id="new_area_on_missing_floor",
        ),
        pytest.param(
            {"area": {"area_from_space": "R-5"}},
            ("Living room", None),
            id="existing_area_without_floor_stays_without_floor",
        ),
        pytest.param(
            {"area": {"area_from_space": "R-4"}},
            ("Garden", None),
            id="new_area_without_floor",
        ),
    ],
)
async def test_create_entity_area(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    entity_registry: er.EntityRegistry,
    registry: dict[str, str],
    expected: tuple[str, str | None],
) -> None:
    """Test an entity is created in an existing or a new area, on an existing floor."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": Platform.SWITCH,
            "data": SWITCH_ENTITY_DATA | {"registry": registry},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    entity = entity_registry.async_get(res["result"]["entity_id"])
    area_entry = area_registry.async_get_area(entity.area_id)
    assert (area_entry.name, area_entry.floor_id) == expected
    # the entity id is prefixed with the area, as if it was created in it
    assert entity.entity_id == f"switch.{slugify(area_entry.name)}_test"
    assert hass.states.get(entity.entity_id) is not None
    # floors are never created
    assert [floor.name for floor in floor_registry.async_list_floors()] == [
        "First floor",
        "Ground floor",
    ]


async def test_create_area_on_deleted_floor(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test a new area is created without a floor deleted since the suggestion."""
    floor = floor_registry.async_create("Ground floor")
    suggested_area = SuggestedArea(
        name="Bath", floor="Ground floor", area_id=None, floor_id=floor.floor_id
    )
    floor_registry.async_delete(floor.floor_id)

    area_id = _async_get_or_create_area(hass, suggested_area)
    assert area_registry.async_get_area(area_id).floor_id is None


async def test_create_entity_area_after_project_update(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a room getting a namesake in an updated project.

    The area is resolved once, when an entity is created: existing entities keep
    their area, a new one resolves to the area of the new, prefixed name.
    """
    ground_floor = _space("Floor", "F-0", "EG", _space("Room", "A", "Flur"))
    hass_storage[KNX_PROJECT_STORAGE_KEY] = {
        "version": 1,
        "data": _project_data({"B-1": _space("Building", "B-1", "Haus", ground_floor)}),
    }
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    async def _create_entity_in_space_a() -> str:
        await client.send_json_auto_id(
            {
                "type": "knx/create_entity",
                "platform": Platform.SWITCH,
                "data": SWITCH_ENTITY_DATA
                | {"registry": {"area": {"area_from_space": "A"}}},
            }
        )
        res = await client.receive_json()
        assert res["success"], res
        return res["result"]["entity_id"]

    def _area_name(entity_id: str) -> str:
        entity = entity_registry.async_get(entity_id)
        return area_registry.async_get_area(entity.area_id).name

    first_entity_id = await _create_entity_in_space_a()
    assert _area_name(first_entity_id) == "Flur"

    await hass.data[KNX_MODULE_KEY].project.async_store_project(
        _project_data(
            {
                "B-1": _space(
                    "Building",
                    "B-1",
                    "Haus",
                    ground_floor,
                    _space("Floor", "F-1", "OG", _space("Room", "B", "Flur")),
                )
            }
        )
    )
    await client.send_json_auto_id({"type": "knx/get_suggested_areas"})
    res = await client.receive_json()
    assert [(area["space_id"], area["name"]) for area in res["result"]] == [
        ("A", "EG / Flur"),
        ("B", "OG / Flur"),
    ]

    second_entity_id = await _create_entity_in_space_a()
    assert _area_name(second_entity_id) == "EG / Flur"
    # existing assignments are never touched
    assert _area_name(first_entity_id) == "Flur"


@pytest.mark.usefixtures("areas")
@pytest.mark.parametrize("command", ["knx/validate_entity", "knx/create_entity"])
@pytest.mark.parametrize(
    ("registry", "path", "message", "translation_key"),
    [
        pytest.param(
            {"area": {"area_id": "unknown"}},
            ["data", "registry", "area", "area_id"],
            "Area unknown not found",
            "area_not_found",
            id="unknown_area_id",
        ),
        pytest.param(
            {"area": {"area_from_space": "unknown"}},
            ["data", "registry", "area", "area_from_space"],
            "Space unknown not found",
            "space_not_found",
            id="unknown_space",
        ),
        pytest.param(
            {"area": {"area_from_space": "F-0"}},
            ["data", "registry", "area", "area_from_space"],
            "Space F-0 has no area",
            "space_without_area",
            id="space_without_area",
        ),
    ],
)
async def test_entity_area_invalid(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    command: str,
    registry: dict[str, str],
    path: list[str],
    message: str,
    translation_key: str,
) -> None:
    """Test an area that can't be set is a validation error, and nothing is created."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": command,
            "platform": Platform.SWITCH,
            "data": SWITCH_ENTITY_DATA | {"registry": registry},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == path
    assert res["result"]["errors"][0]["message"] == message
    await _assert_errors_translated(hass, res["result"]["errors"], translation_key)
    assert KNX_CONFIG_STORAGE_KEY not in hass_storage


@pytest.mark.usefixtures("areas")
async def test_validate_entity_area(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test validating an entity with an area creates nothing."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/validate_entity",
            "platform": Platform.SWITCH,
            "data": SWITCH_ENTITY_DATA
            | {"registry": {"area": {"area_from_space": "R-2"}}},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {"success": True, "entity_id": None}
    assert area_registry.async_get_area_by_name("Bath") is None


@pytest.mark.parametrize(
    ("platform", "registry", "path", "translation_key"),
    [
        pytest.param(
            Platform.SWITCH,
            {"area": {"area_id": "kitchen", "area_from_space": "R-2"}},
            ["data", "registry", "area", "<area>"],
            "exclusive_group",
            id="area_id_and_area_from_space",
        ),
        pytest.param(
            Platform.SWITCH,
            {"name": "Bath"},
            ["data", "registry", "name"],
            "not_a_valid_option",
            id="unknown_key",
        ),
        pytest.param(
            Platform.SWITCH,
            {"device_class": "window"},
            ["data", "registry", "device_class"],
            "value_one_of",
            id="device_class_of_other_platform",
        ),
        pytest.param(
            Platform.LIGHT,
            {"device_class": "outlet"},
            ["data", "registry", "device_class"],
            "not_a_valid_option",
            id="platform_without_device_class",
        ),
    ],
)
@pytest.mark.parametrize("command", ["knx/create_entity", "knx/validate_entity"])
async def test_entity_registry_options_invalid(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    command: str,
    platform: Platform,
    registry: dict[str, str],
    path: list[str],
    translation_key: str,
) -> None:
    """Test registry options the platform doesn't accept are a validation error."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": command,
            "platform": platform,
            "data": SWITCH_ENTITY_DATA | {"registry": registry},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == path
    await _assert_errors_translated(hass, res["result"]["errors"], translation_key)
    assert KNX_CONFIG_STORAGE_KEY not in hass_storage


@pytest.mark.usefixtures("areas")
@pytest.mark.parametrize(
    ("platform", "knx_data", "registry", "expected_entity_id"),
    [
        pytest.param(
            Platform.BINARY_SENSOR,
            {"ga_sensor": {"state": "1/2/3"}, "sync_state": False},
            {"device_class": "window"},
            "binary_sensor.test",
            id="binary_sensor",
        ),
        pytest.param(
            Platform.COVER,
            {"ga_up_down": {"write": "1/2/3"}},
            {"device_class": "shutter"},
            "cover.test",
            id="cover",
        ),
        pytest.param(
            Platform.SWITCH,
            {"ga_switch": {"write": "1/2/3"}},
            {"device_class": "outlet"},
            "switch.test",
            id="switch",
        ),
        pytest.param(
            Platform.SWITCH,
            {"ga_switch": {"write": "1/2/3"}},
            {"device_class": "outlet", "area": {"area_id": "kitchen"}},
            "switch.kitchen_test",
            id="with_area",
        ),
    ],
)
async def test_create_entity_device_class(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    platform: Platform,
    knx_data: dict[str, Any],
    registry: dict[str, str],
    expected_entity_id: str,
) -> None:
    """Test the device class is set as registry override of a new entity."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": platform,
            "data": {"entity": {"name": "Test"}, "knx": knx_data, "registry": registry},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {"success": True, "entity_id": expected_entity_id}
    entity = entity_registry.async_get(expected_entity_id)
    assert entity.device_class == registry["device_class"]
    assert entity.area_id == registry.get("area", {}).get("area_id")
    await client.send_json_auto_id(
        {"type": "knx/get_entity_config", "entity_id": expected_entity_id}
    )
    res = await client.receive_json()
    assert "registry" not in res["result"]["data"]
    await hass.async_block_till_done()
    state = hass.states.get(expected_entity_id)
    assert state.attributes["device_class"] == registry["device_class"]


async def test_create_entity_device_class_of_device_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity named after its device can get a device class."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "knx/create_device", "name": "Device"})
    res = await client.receive_json()
    device_info = res["result"]["identifiers"][0][1]

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": Platform.SWITCH,
            "data": {
                "entity": {"device_info": device_info},
                "knx": {"ga_switch": {"write": "1/2/3"}},
                "registry": {"device_class": "outlet"},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"], res
    entity = entity_registry.async_get(res["result"]["entity_id"])
    assert entity.device_class == "outlet"


async def test_update_entity_has_no_registry(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test knx/update_entity doesn't accept registry options."""
    await knx.setup_integration()
    entity = await create_ui_entity(
        Platform.SWITCH, SWITCH_ENTITY_DATA["knx"], SWITCH_ENTITY_DATA["entity"]
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/update_entity",
            "entity_id": entity.entity_id,
            "platform": Platform.SWITCH,
            "data": SWITCH_ENTITY_DATA | {"registry": {"area": {"area_id": "kitchen"}}},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == ["data", "registry"]


@pytest.mark.usefixtures("areas")
@pytest.mark.parametrize(
    "registry",
    [
        pytest.param({"area": {"area_id": "kitchen"}}, id="area_id"),
        pytest.param({"area": {"area_from_space": "R-3"}}, id="area_from_space"),
    ],
)
async def test_create_entity_area_of_device_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    registry: dict[str, str],
) -> None:
    """Test an entity named after its device can't get an area of its own."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "knx/create_device", "name": "Device"})
    res = await client.receive_json()
    device_info = res["result"]["identifiers"][0][1]

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": Platform.SWITCH,
            "data": {
                "entity": {"device_info": device_info},
                "knx": {"ga_switch": {"write": "1/2/3"}},
                "registry": registry,
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == ["data", "registry", "area"]
    await _assert_errors_translated(
        hass, res["result"]["errors"], "area_of_device_entity"
    )
    # the request leaves nothing behind
    assert KNX_CONFIG_STORAGE_KEY not in hass_storage
    assert area_registry.async_get_area_by_name("Attic") is None
    assert floor_registry.async_get_floor_by_name("Second floor") is None


async def test_create_entity_area_deleted_meanwhile(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an area deleted while the entity is created is left out."""
    kitchen = area_registry.async_create("Kitchen")
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    async def _delete_area_after_validation(
        *args: Any,
    ) -> ValidatedRegistryOptions:
        result = await async_validate_registry_options(*args)
        area_registry.async_delete(kitchen.id)
        return result

    with patch(
        "homeassistant.components.knx.storage.config_store.async_validate_registry_options",
        _delete_area_after_validation,
    ):
        await client.send_json_auto_id(
            {
                "type": "knx/create_entity",
                "platform": Platform.SWITCH,
                "data": SWITCH_ENTITY_DATA
                | {"registry": {"area": {"area_id": kitchen.id}}},
            }
        )
        res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"]
    assert entity_registry.async_get(res["result"]["entity_id"]).area_id is None


@pytest.mark.usefixtures("areas")
async def test_create_entity_invalid_data_creates_no_area(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    area_registry: ar.AreaRegistry,
) -> None:
    """Test an area is not created when the entity data is invalid."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": Platform.SWITCH,
            "data": {
                "entity": {"name": "Test"},
                "knx": {},
                "registry": {"area": {"area_from_space": "R-2"}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert area_registry.async_get_area_by_name("Bath") is None


@pytest.mark.usefixtures("areas")
async def test_ws_get_suggested_areas(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test the areas of the project are listed in project order."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "knx/get_suggested_areas"})
    res = await client.receive_json()
    assert res["success"], res
    # the segment S-1 shares the area of its room
    assert res["result"] == [
        {
            "space_id": "R-1",
            "name": "kitchen",
            "floor": "House / Ground floor",
            "area_id": "kitchen",
            "floor_id": "ground_floor",
        },
        {
            "space_id": "R-2",
            "name": "Bath",
            "floor": "House / Ground floor",
            "area_id": None,
            "floor_id": "ground_floor",
        },
        {
            "space_id": "R-5",
            "name": "Living room",
            "floor": "House / Ground floor",
            "area_id": "living_room",
            "floor_id": "ground_floor",
        },
        {
            "space_id": "R-3",
            "name": "Attic",
            "floor": "Second floor",
            "area_id": None,
            "floor_id": None,
        },
        {
            "space_id": "R-6",
            "name": "Bedroom",
            "floor": "Second floor",
            "area_id": "bedroom",
            "floor_id": None,
        },
        {
            "space_id": "R-4",
            "name": "Garden",
            "floor": None,
            "area_id": None,
            "floor_id": None,
        },
        {
            "space_id": "R-7",
            "name": "Carport",
            "floor": "Garage / Ground floor",
            "area_id": None,
            "floor_id": "ground_floor",
        },
    ]


async def test_ws_get_suggested_areas_without_project(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test there are no areas without a project."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "knx/get_suggested_areas"})
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == []


@pytest.mark.parametrize(
    ("platform", "knx_data", "read_response"),
    [
        pytest.param(
            Platform.SENSOR,
            {"ga_sensor": {"state": "1/2/3", "dpt": "5.001"}},
            (0,),
            id="sensor",
        ),
        pytest.param(
            Platform.BINARY_SENSOR,
            {"ga_sensor": {"state": "1/2/3", "dpt": "1"}},
            0,
            id="binary_sensor",
        ),
    ],
)
async def test_create_entity_unsupported_entity_category(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    create_ui_entity: KnxEntityGenerator,
    platform: Platform,
    knx_data: dict[str, Any],
    read_response: int | tuple[int, ...],
) -> None:
    """Test read-only platforms reject `EntityCategory.CONFIG`."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": platform,
            "data": {
                "entity": {
                    "name": "Test config category",
                    "entity_category": EntityCategory.CONFIG,
                },
                "knx": knx_data,
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == ["data", "entity", "entity_category"]
    assert "is not supported by the" in res["result"]["error_base"]
    assert KNX_CONFIG_STORAGE_KEY not in hass_storage

    entity_entry = await create_ui_entity(
        platform=platform,
        entity_data={
            "name": "Test diagnostic category",
            "entity_category": EntityCategory.DIAGNOSTIC,
        },
        knx_data=knx_data,
    )
    await knx.assert_read("1/2/3", response=read_response)
    assert (
        entity_registry.async_get(entity_entry.entity_id).entity_category
        is EntityCategory.DIAGNOSTIC
    )


async def test_update_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test entity update."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": "Test"},
    )
    test_entity_id = test_entity.entity_id

    # update entity
    new_name = "Updated name"
    new_ga_switch_write = "4/5/6"
    await client.send_json_auto_id(
        {
            "type": "knx/update_entity",
            "platform": Platform.SWITCH,
            "entity_id": test_entity_id,
            "data": {
                "entity": {"name": new_name},
                "knx": {"ga_switch": {"write": new_ga_switch_write}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"]

    entity = entity_registry.async_get(test_entity_id)
    assert entity
    assert entity.original_name == new_name

    assert (
        hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["entities"]["switch"][
            test_entity.unique_id
        ]["knx"]["ga_switch"]["write"]
        == new_ga_switch_write
    )


async def test_update_entity_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test entity update."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": "Test"},
    )

    # update unsupported platform
    new_name = "Updated name"
    new_ga_switch_write = "4/5/6"
    await client.send_json_auto_id(
        {
            "type": "knx/update_entity",
            "platform": Platform.TTS,
            "entity_id": test_entity.entity_id,
            "data": {
                "entity": {"name": new_name},
                "knx": {"ga_switch": {"write": new_ga_switch_write}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not res["result"]["success"]
    assert res["result"]["errors"][0]["path"] == ["platform"]
    assert res["result"]["error_base"].startswith("value must be one of")

    # entity not found
    await client.send_json_auto_id(
        {
            "type": "knx/update_entity",
            "platform": Platform.SWITCH,
            "entity_id": "non_existing_entity_id",
            "data": {
                "entity": {"name": new_name},
                "knx": {"ga_switch": {"write": new_ga_switch_write}},
            },
        }
    )
    res = await client.receive_json()
    assert not res["success"], res
    assert res["error"]["code"] == "home_assistant_error"
    assert res["error"]["message"].startswith("Entity not found:")

    # entity not in storage
    await client.send_json_auto_id(
        {
            "type": "knx/update_entity",
            "platform": Platform.SWITCH,
            # `sensor` isn't yet supported, but we only have sensor
            # entities automatically created with no configuration -
            # it doesn't matter for the test though
            "entity_id": "sensor.knx_interface_individual_address",
            "data": {
                "entity": {"name": new_name},
                "knx": {"ga_switch": {"write": new_ga_switch_write}},
            },
        }
    )
    res = await client.receive_json()
    assert not res["success"], res
    assert res["error"]["code"] == "home_assistant_error"
    assert res["error"]["message"].startswith("Entity not found in storage")


async def test_delete_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test entity deletion."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": "Test"},
    )
    test_entity_id = test_entity.entity_id

    # delete entity
    await client.send_json_auto_id(
        {
            "type": "knx/delete_entity",
            "entity_id": test_entity_id,
        }
    )
    res = await client.receive_json()
    assert res["success"], res

    assert not entity_registry.async_get(test_entity_id)
    assert not hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["entities"].get("switch")


async def test_disabled_ui_entity_at_setup(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a stored entity disabled before setup is tracked for its group addresses."""
    entity_registry.async_get_or_create(
        Platform.SWITCH,
        DOMAIN,
        "knx_es_9d97829f47f1a2a3176a7c5b4216070c",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await knx.setup_integration(config_store_fixture="config_store_light_switch.json")
    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)
    assert hass.states.get("light.test") is not None
    # only the light reads its state - the disabled switch is not set up
    await knx.assert_read("1/0/21", response=True)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    switch_identifier = {
        "platform": "switch",
        "unique_id": "knx_es_9d97829f47f1a2a3176a7c5b4216070c",
        "entity_id": "switch.knx_knx_es_9d97829f47f1a2a3176a7c5b4216070c",
        "ui": True,
        "disabled": True,
    }
    light_identifier = {
        "platform": "light",
        "unique_id": "knx_es_01J85ZKTFHSZNG4X9DYBE592TF",
        "entity_id": "light.test",
        "ui": True,
        "disabled": False,
    }
    assert res["result"] == {
        "1/1/45": [switch_identifier],
        "1/0/45": [switch_identifier],
        "1/1/21": [light_identifier],
        "1/0/21": [light_identifier],
    }


async def test_update_disabled_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test updating a disabled entity replaces its tracked group addresses."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": "Test"},
    )
    test_entity_id = test_entity.entity_id
    entity_registry.async_update_entity(
        test_entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(test_entity_id) is None

    await client.send_json_auto_id(
        {
            "type": "knx/update_entity",
            "platform": Platform.SWITCH,
            "entity_id": test_entity_id,
            "data": {
                "entity": {"name": "Updated name"},
                "knx": {"ga_switch": {"write": "4/5/6"}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"]
    assert hass.states.get(test_entity_id) is None
    assert (
        hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["entities"]["switch"][
            test_entity.unique_id
        ]["knx"]["ga_switch"]["write"]
        == "4/5/6"
    )

    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {
        "4/5/6": [
            {
                "platform": "switch",
                "unique_id": test_entity.unique_id,
                "entity_id": test_entity_id,
                "ui": True,
                "disabled": True,
            }
        ]
    }


async def test_delete_disabled_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test deleting a disabled entity drops its tracked group addresses."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": "Test"},
    )
    test_entity_id = test_entity.entity_id
    entity_registry.async_update_entity(
        test_entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await client.send_json_auto_id(
        {"type": "knx/delete_entity", "entity_id": test_entity_id}
    )
    res = await client.receive_json()
    assert res["success"], res
    assert not entity_registry.async_get(test_entity_id)
    assert not hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["entities"].get("switch")

    await client.send_json_auto_id({"type": "knx/get_entities_by_group"})
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"] == {}


async def test_delete_entity_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test unsuccessful entity deletion."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    # delete unknown entity
    await client.send_json_auto_id(
        {
            "type": "knx/delete_entity",
            "entity_id": "switch.non_existing_entity",
        }
    )
    res = await client.receive_json()
    assert not res["success"], res
    assert res["error"]["code"] == "home_assistant_error"
    assert res["error"]["message"].startswith("Entity not found")

    # delete entity not in config store
    test_entity_id = "sensor.knx_interface_individual_address"
    assert entity_registry.async_get(test_entity_id)
    await client.send_json_auto_id(
        {
            "type": "knx/delete_entity",
            "entity_id": test_entity_id,
        }
    )
    res = await client.receive_json()
    assert not res["success"], res
    assert res["error"]["code"] == "home_assistant_error"
    assert res["error"]["message"].startswith("Entity not found")


async def test_get_entity_config(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test entity config retrieval."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    test_entity = await create_ui_entity(
        platform=Platform.SWITCH,
        knx_data={"ga_switch": {"write": "1/2/3"}},
        entity_data={"name": "Test"},
    )

    await client.send_json_auto_id(
        {
            "type": "knx/get_entity_config",
            "entity_id": test_entity.entity_id,
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["platform"] == Platform.SWITCH
    assert res["result"]["data"] == {
        "entity": {
            "name": "Test",
        },
        "knx": {
            "ga_switch": {"write": "1/2/3", "passive": [], "state": None},
            "respond_to_read": False,
            "invert": False,
            "sync_state": True,
        },
    }


@pytest.mark.parametrize(
    ("test_entity_id", "error_message_start"),
    [
        ("switch.non_existing_entity", "Entity not found"),
        ("sensor.knx_interface_individual_address", "Entity data not found"),
    ],
)
async def test_get_entity_config_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    test_entity_id: str,
    error_message_start: str,
) -> None:
    """Test entity config retrieval errors."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/get_entity_config",
            "entity_id": test_entity_id,
        }
    )
    res = await client.receive_json()
    assert not res["success"], res
    assert res["error"]["code"] == "home_assistant_error"
    assert res["error"]["message"].startswith(error_message_start)


async def test_validate_entity(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test entity validation."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    # valid data
    await client.send_json_auto_id(
        {
            "type": "knx/validate_entity",
            "platform": Platform.SWITCH,
            "data": {
                "entity": {"name": "test_name"},
                "knx": {"ga_switch": {"write": "1/2/3"}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is True

    # invalid data
    await client.send_json_auto_id(
        {
            "type": "knx/validate_entity",
            "platform": Platform.SWITCH,
            "data": {
                "entity": {"name": "test_name"},
                "knx": {"ga_switch": {}},
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is False
    assert res["result"]["errors"][0]["path"] == ["data", "knx", "ga_switch", "write"]
    assert res["result"]["errors"][0]["message"] == "required key not provided"
    assert res["result"]["errors"][0]["code"] == "required"
    assert res["result"]["error_base"].startswith("required key not provided")

    # invalid group_select data
    await client.send_json_auto_id(
        {
            "type": "knx/validate_entity",
            "platform": Platform.LIGHT,
            "data": {
                "entity": {"name": "test_name"},
                "knx": {
                    "color": {
                        "ga_red_brightness": {"write": "1/2/3"},
                        "ga_green_brightness": {"write": "1/2/4"},
                        # ga_blue_brightness is missing - which is required
                    }
                },
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is False
    # This shall test that a required key of the second GroupSelect schema is missing
    # and not yield the "not a valid option" error of the first GroupSelect Schema
    assert res["result"]["errors"][0]["path"] == [
        "data",
        "knx",
        "color",
        "ga_blue_brightness",
    ]
    assert res["result"]["errors"][0]["message"] == "required key not provided"
    assert res["result"]["errors"][0]["code"] == "required"
    assert res["result"]["error_base"].startswith("required key not provided")

    # partially configured group_select option
    await client.send_json_auto_id(
        {
            "type": "knx/validate_entity",
            "platform": Platform.LIGHT,
            "data": {
                "entity": {"name": "test_name"},
                "knx": {
                    "color": {
                        "ga_hue": {"write": "1/2/3"},
                        # ga_saturation is missing - which is required
                    }
                },
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is False
    # the error of the option the user started configuring shall be reported,
    # not a "required key" error of one of the other options
    assert res["result"]["errors"][0]["path"] == [
        "data",
        "knx",
        "color",
        "ga_saturation",
    ]
    assert res["result"]["errors"][0]["code"] == "required"


########
# EXPOSE
########


async def test_update_expose_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test expose update validation errors."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/update_expose",
            "entity_id": "switch.test",
            "data": {"options": [{"ga": {"dpt": "1.001"}}]},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is False
    assert res["result"]["errors"][0]["path"] == ["data", "options", "0", "ga", "write"]
    assert res["result"]["errors"][0]["message"] == "required key not provided"
    assert res["result"]["errors"][0]["code"] == "required"


async def test_validate_expose(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test expose validation endpoint."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/validate_expose",
            "entity_id": "switch.test",
            "data": {"options": [{"ga": {"write": "1/2/3", "dpt": "1.001"}}]},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is True

    await client.send_json_auto_id(
        {
            "type": "knx/validate_expose",
            "entity_id": "switch.test",
            "data": {"options": [{"ga": {"write": "1/2/3", "dpt": "invalid"}}]},
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is False
    assert res["result"]["errors"][0]["path"] == ["data", "options", "0", "ga", "dpt"]


async def test_delete_expose(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test expose deletion."""
    ENTITY_ID = "switch.test"

    await knx.setup_integration()
    client = await hass_ws_client(hass)

    expose_options = {"options": [{"ga": {"write": "2/2/2", "dpt": "1.001"}}]}

    await client.send_json_auto_id(
        {
            "type": "knx/update_expose",
            "entity_id": ENTITY_ID,
            "data": expose_options,
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert ENTITY_ID in hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["expose"]

    await client.send_json_auto_id(
        {
            "type": "knx/delete_expose",
            "entity_id": ENTITY_ID,
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert ENTITY_ID not in hass_storage[KNX_CONFIG_STORAGE_KEY]["data"]["expose"]


async def test_delete_expose_error(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test expose deletion errors."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/delete_expose",
            "entity_id": "switch.non_existing_entity",
        }
    )
    res = await client.receive_json()
    assert not res["success"], res
    assert res["error"]["code"] == "home_assistant_error"
    assert res["error"]["message"].startswith(
        "Entity not found in expose configuration"
    )


##################
# STORE VALIDATION
##################

VALID_SWITCH_UID = "knx_es_01JWDFHP1ZG6NT62BX6ENR3MG7"
INVALID_SWITCH_UID = "knx_es_01JWDFKBG3PYPPRQDJZ3N3PMCB"
LIGHT_UID = "knx_es_01J85ZKTFHSZNG4X9DYBE592TF"


async def test_load_skips_invalid_entity_config(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an invalid stored config is skipped without failing its platform."""
    await knx.setup_integration(
        config_store_fixture="config_store_invalid.json", state_updater=False
    )
    assert entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, VALID_SWITCH_UID
    )
    assert (
        entity_registry.async_get_entity_id(Platform.SWITCH, DOMAIN, INVALID_SWITCH_UID)
        is None
    )

    issue = issue_registry.async_get_issue(
        DOMAIN, f"{REPAIR_ISSUE_ENTITY_VALIDATION_ERROR}_{Platform.SWITCH}"
    )
    assert issue is not None
    assert issue.config_entry_id == knx.mock_config_entry.entry_id
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {
        "platform": Platform.SWITCH,
        "entities": f"- {INVALID_SWITCH_UID}",
    }

    await hass.config_entries.async_remove(knx.mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{REPAIR_ISSUE_ENTITY_VALIDATION_ERROR}_{Platform.SWITCH}"
        )
        is None
    )


async def test_load_skips_invalid_expose_and_time_server_config(
    hass: HomeAssistant,
    knx: KNXTestKit,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test invalid stored exposes and time server configs are skipped."""
    await knx.setup_integration(
        config_store_fixture="config_store_invalid.json", state_updater=False
    )
    # the time server isn't started - it would write its addresses on startup
    await knx.assert_no_telegram()

    hass.states.async_set("light.valid", "on", {"brightness": 50})
    hass.states.async_set("light.valid", "on", {"brightness": 100})
    await hass.async_block_till_done()
    await knx.assert_write("5/5/5", (100,))

    expose_issue = issue_registry.async_get_issue(
        DOMAIN, REPAIR_ISSUE_EXPOSE_VALIDATION_ERROR
    )
    assert expose_issue is not None
    assert expose_issue.config_entry_id == knx.mock_config_entry.entry_id
    assert expose_issue.severity is ir.IssueSeverity.ERROR
    assert expose_issue.translation_placeholders == {"entities": "- light.invalid"}
    time_server_issue = issue_registry.async_get_issue(
        DOMAIN, REPAIR_ISSUE_TIME_SERVER_VALIDATION_ERROR
    )
    assert time_server_issue is not None
    assert time_server_issue.config_entry_id == knx.mock_config_entry.entry_id
    assert time_server_issue.severity is ir.IssueSeverity.ERROR

    # invalid configs stay in storage so they can be corrected
    config_store = hass.data[KNX_MODULE_KEY].config_store
    assert "light.invalid" in config_store.data["expose"]
    assert config_store.get_time_server_config() == {
        "time": {"write": "6/6/6"},
        "date": {"state": "6/6/7"},
    }

    await hass.config_entries.async_remove(knx.mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(DOMAIN, REPAIR_ISSUE_EXPOSE_VALIDATION_ERROR)
        is None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, REPAIR_ISSUE_TIME_SERVER_VALIDATION_ERROR
        )
        is None
    )


async def test_get_entity_configs_wrong_type(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test requesting a config type the platform schema doesn't yield fails."""
    await knx.setup_integration(
        config_store_fixture="config_store_invalid.json", state_updater=False
    )
    config_store = hass.data[KNX_MODULE_KEY].config_store
    with pytest.raises(
        TypeError, match="light schema yields LightKnxConfig, not SwitchKnxConfig"
    ):
        config_store.get_entity_configs(Platform.LIGHT, SwitchKnxConfig)


async def test_load_applies_schema_defaults_and_coercion(
    hass: HomeAssistant,
    knx: KNXTestKit,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test stored configs are normalized on load.

    The light in the fixture predates `color_temp_min` / `color_temp_max`, which
    `KnxUiLight.__init__` reads by direct key access, and the switch stores
    `entity_category` as a plain string.
    """
    await knx.setup_integration(
        config_store_fixture="config_store_invalid.json", state_updater=False
    )
    assert hass.states.get("light.missing_defaults") is not None
    config_store = hass.data[KNX_MODULE_KEY].config_store
    light_config = config_store.get_entity_configs(Platform.LIGHT, LightKnxConfig)[
        LIGHT_UID
    ].knx
    assert light_config.color_temp_min == 2700
    assert light_config.color_temp_max == 6000

    switch_id = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, VALID_SWITCH_UID
    )
    assert entity_registry.async_get(switch_id).entity_category is EntityCategory.CONFIG


async def test_load_valid_store_creates_no_issue(
    hass: HomeAssistant,
    knx: KNXTestKit,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a valid store doesn't raise a repair issue."""
    await knx.setup_integration(
        config_store_fixture="config_store_light_switch.json", state_updater=False
    )
    assert not [
        issue
        for issue in issue_registry.issues.values()
        if issue.issue_id.startswith(REPAIR_ISSUE_ENTITY_VALIDATION_ERROR)
    ]


###########
# MIGRATION
###########


async def test_migration_1_to_2(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration from schema 1 to schema 2."""
    await knx.setup_integration(
        config_store_fixture="config_store_light_v1.json", state_updater=False
    )
    new_data = await async_load_json_object_fixture(
        hass, "config_store_light.json", "knx"
    )
    assert hass_storage[KNX_CONFIG_STORAGE_KEY] == {
        **new_data,
        "owner": {"domain": "knx", "entry_id": knx.mock_config_entry.entry_id},
    }


async def test_migration_2_1_to_2_5(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration from schema 2.1 to schema 2.5."""
    await knx.setup_integration(
        config_store_fixture="config_store_binarysensor_v2_1.json",
        state_updater=False,
    )
    new_data = await async_load_json_object_fixture(
        hass, "config_store_binarysensor.json", "knx"
    )
    assert hass_storage[KNX_CONFIG_STORAGE_KEY] == {
        **new_data,
        "owner": {"domain": "knx", "entry_id": knx.mock_config_entry.entry_id},
    }


async def test_migration_2_4_to_2_5(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_storage: dict[str, Any],
) -> None:
    """Test migration from schema 2.4 to schema 2.5."""
    await knx.setup_integration(
        config_store_fixture="config_store_entity_category_v2_4.json",
        state_updater=False,
    )
    new_data = await async_load_json_object_fixture(
        hass, "config_store_entity_category.json", "knx"
    )
    assert hass_storage[KNX_CONFIG_STORAGE_KEY] == {
        **new_data,
        "owner": {"domain": "knx", "entry_id": knx.mock_config_entry.entry_id},
    }

    # entities that could not be set up before are now created
    assert hass.states.get("sensor.test_sensor")
    assert hass.states.get("binary_sensor.test_binary_sensor")


TYPED_CONFIG_CASES = [
    pytest.param(
        Platform.SWITCH,
        SwitchKnxConfig,
        {"ga_switch": {"write": "1/2/3"}},
        {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "invert": False,
            "respond_to_read": False,
            "sync_state": True,
        },
        id="switch",
    ),
    pytest.param(
        Platform.DATE,
        DateKnxConfig,
        {
            "ga_date": {"write": "1/2/3", "passive": ["1/2/4"]},
            "sync_state": "expire 60",
        },
        {
            "ga_date": {"write": "1/2/3", "state": None, "passive": ["1/2/4"]},
            "respond_to_read": False,
            "sync_state": "expire 60",
        },
        id="date",
    ),
    pytest.param(
        Platform.DATETIME,
        DatetimeKnxConfig,
        {"ga_datetime": {"write": "1/2/3", "state": "1/2/4"}, "respond_to_read": True},
        {
            "ga_datetime": {"write": "1/2/3", "state": "1/2/4", "passive": []},
            "respond_to_read": True,
            "sync_state": True,
        },
        id="datetime",
    ),
    pytest.param(
        Platform.TIME,
        TimeKnxConfig,
        {"ga_time": {"write": "1/2/3"}},
        {
            "ga_time": {"write": "1/2/3", "state": None, "passive": []},
            "respond_to_read": False,
            "sync_state": True,
        },
        id="time",
    ),
    pytest.param(
        Platform.NOTIFY,
        NotifyKnxConfig,
        {"ga_send": {"write": "1/2/3", "dpt": "16.000"}},
        {"ga_send": {"write": "1/2/3", "dpt": "16.000"}},
        id="notify",
    ),
    pytest.param(
        Platform.SCENE,
        SceneKnxConfig,
        {"ga_scene": {"write": "1/2/3"}, "scene_number": 4.0},
        {"ga_scene": {"write": "1/2/3"}, "scene_number": 4},
        id="scene",
    ),
    pytest.param(
        Platform.BINARY_SENSOR,
        BinarySensorKnxConfig,
        {"ga_sensor": {"state": "1/2/3"}, "context_timeout": 1.5},
        {
            "ga_sensor": {"state": "1/2/3", "passive": []},
            "invert": False,
            "ignore_internal_state": False,
            "context_timeout": 1.5,
            "sync_state": True,
        },
        id="binary_sensor",
    ),
    pytest.param(
        Platform.SENSOR,
        SensorKnxConfig,
        {"ga_sensor": {"state": "1/2/3", "dpt": "9.001"}, "sync_state": False},
        {
            "ga_sensor": {"state": "1/2/3", "passive": [], "dpt": "9.001"},
            "always_callback": False,
            "sync_state": False,
        },
        id="sensor",
    ),
    pytest.param(
        Platform.NUMBER,
        NumberKnxConfig,
        {"ga_sensor": {"write": "1/2/3", "dpt": "9.001"}, "max": 50},
        {
            "ga_sensor": {
                "write": "1/2/3",
                "state": None,
                "passive": [],
                "dpt": "9.001",
            },
            "respond_to_read": False,
            "mode": "auto",
            "max": 50,
            "sync_state": True,
        },
        id="number",
    ),
    pytest.param(
        Platform.TEXT,
        TextKnxConfig,
        {"ga_text": {"write": "1/2/3", "dpt": "16.000"}},
        {
            "ga_text": {
                "write": "1/2/3",
                "state": None,
                "passive": [],
                "dpt": "16.000",
            },
            "mode": "text",
            "respond_to_read": False,
            "sync_state": True,
        },
        id="text",
    ),
    pytest.param(
        Platform.WEATHER,
        WeatherKnxConfig,
        {
            "ga_temperature": {"state": "1/2/3"},
            "ga_rain_alarm": {"state": "1/2/4", "passive": ["1/2/5"]},
        },
        {
            "ga_temperature": {"state": "1/2/3", "passive": []},
            "invert_day_night": False,
            "ga_rain_alarm": {"state": "1/2/4", "passive": ["1/2/5"]},
            "sync_state": True,
        },
        id="weather",
    ),
    pytest.param(
        Platform.COVER,
        CoverKnxConfig,
        {
            "ga_up_down": {"write": "1/2/3"},
            "ga_angle": {"write": "1/2/4", "state": "1/2/5"},
            "travelling_time_down": 10,
        },
        {
            "ga_up_down": {"write": "1/2/3", "passive": []},
            "invert_updown": False,
            "invert_position": False,
            "ga_angle": {"write": "1/2/4", "state": "1/2/5", "passive": []},
            "invert_angle": False,
            "open_tilt_position": 100,
            "travelling_time_up": 25.0,
            "travelling_time_down": 10.0,
            "sync_state": True,
        },
        id="cover",
    ),
    pytest.param(
        Platform.FAN,
        FanKnxConfig,
        {"speed": {"ga_step": {"write": "1/2/3"}, "max_step": 4.0}},
        {
            "speed": {
                "ga_step": {"write": "1/2/3", "state": None, "passive": []},
                "max_step": 4,
            },
            "sync_state": True,
        },
        id="fan_step",
    ),
    pytest.param(
        Platform.FAN,
        FanKnxConfig,
        {"ga_switch": {"write": "1/2/3"}, "speed": {"ga_speed": {"write": "1/2/4"}}},
        {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "speed": {"ga_speed": {"write": "1/2/4", "state": None, "passive": []}},
            "sync_state": True,
        },
        id="fan_percentage",
    ),
    pytest.param(
        Platform.FAN,
        FanKnxConfig,
        {"ga_switch": {"write": "1/2/3"}},
        {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "sync_state": True,
        },
        id="fan_switch_only",
    ),
    pytest.param(
        Platform.LIGHT,
        LightKnxConfig,
        {
            "ga_switch": {"write": "1/2/3"},
            "color": {"ga_color": {"write": "1/2/4", "dpt": "251.600"}},
        },
        {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "color_temp_min": 2700,
            "color_temp_max": 6000,
            "color": {
                "ga_color": {
                    "write": "1/2/4",
                    "state": None,
                    "passive": [],
                    "dpt": "251.600",
                }
            },
            "sync_state": True,
        },
        id="light_single_address",
    ),
    pytest.param(
        Platform.LIGHT,
        LightKnxConfig,
        {"ga_switch": {"write": "1/2/3"}},
        {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "color_temp_min": 2700,
            "color_temp_max": 6000,
            "sync_state": True,
        },
        id="light_switch_only",
    ),
    pytest.param(
        Platform.LIGHT,
        LightKnxConfig,
        {
            "color": {
                "ga_red_brightness": {"write": "1/2/1"},
                "ga_green_brightness": {"write": "1/2/2"},
                "ga_blue_brightness": {"write": "1/2/3"},
                "ga_white_switch": {"write": "1/2/4"},
            }
        },
        {
            "color_temp_min": 2700,
            "color_temp_max": 6000,
            "color": {
                "ga_red_brightness": {"write": "1/2/1", "state": None, "passive": []},
                "ga_green_brightness": {"write": "1/2/2", "state": None, "passive": []},
                "ga_blue_brightness": {"write": "1/2/3", "state": None, "passive": []},
                "ga_white_switch": {"write": "1/2/4", "state": None, "passive": []},
            },
            "sync_state": True,
        },
        id="light_individual_addresses",
    ),
    pytest.param(
        Platform.LIGHT,
        LightKnxConfig,
        {
            "ga_switch": {"write": "1/2/3"},
            "ga_brightness": {"write": "1/2/4"},
            "color": {
                "ga_hue": {"write": "1/2/5"},
                "ga_saturation": {"write": "1/2/6"},
            },
        },
        {
            "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
            "ga_brightness": {"write": "1/2/4", "state": None, "passive": []},
            "color_temp_min": 2700,
            "color_temp_max": 6000,
            "color": {
                "ga_hue": {"write": "1/2/5", "state": None, "passive": []},
                "ga_saturation": {"write": "1/2/6", "state": None, "passive": []},
            },
            "sync_state": True,
        },
        id="light_hsv_addresses",
    ),
    pytest.param(
        Platform.CLIMATE,
        ClimateKnxConfig,
        {
            "ga_temperature_current": {"state": "1/2/1"},
            "target_temperature": {
                "ga_temperature_target": {"state": "1/2/2"},
                "ga_setpoint_shift": {
                    "write": "1/2/3",
                    "state": "1/2/4",
                    "dpt": "6.010",
                },
            },
        },
        {
            "ga_temperature_current": {"state": "1/2/1", "passive": []},
            "target_temperature": {
                "ga_temperature_target": {"state": "1/2/2", "passive": []},
                "ga_setpoint_shift": {
                    "write": "1/2/3",
                    "state": "1/2/4",
                    "passive": [],
                    "dpt": "6.010",
                },
                "setpoint_shift_min": -6,
                "setpoint_shift_max": 6,
                "temperature_step": 0.1,
            },
            "ignore_auto_mode": False,
            "on_off_invert": False,
            "default_controller_mode": "heat",
            "fan_max_step": 3,
            "fan_zero_mode": "off",
            "sync_state": True,
        },
        id="climate_setpoint_shift",
    ),
    pytest.param(
        Platform.BUTTON,
        ButtonKnxConfig,
        {"ga_send": {"write": "1/2/3"}, "data": {"payload": "1F", "payload_length": 1}},
        {
            "ga_send": {"write": "1/2/3"},
            "data": {"payload": "0x1f", "payload_length": 1},
        },
        id="button_raw",
    ),
    pytest.param(
        Platform.BUTTON,
        ButtonKnxConfig,
        {"ga_send": {"write": "1/2/3", "dpt": "5.001"}, "data": {"value": 50}},
        {"ga_send": {"write": "1/2/3", "dpt": "5.001"}, "data": {"value": 50}},
        id="button_value",
    ),
    pytest.param(
        Platform.SELECT,
        SelectKnxConfig,
        {"options_source": {"ga_enum": {"write": "1/2/3", "dpt": "20.102"}}},
        {
            "options_source": {
                "ga_enum": {
                    "write": "1/2/3",
                    "state": None,
                    "passive": [],
                    "dpt": "20.102",
                }
            },
            "respond_to_read": False,
            "sync_state": True,
        },
        id="select_from_dpt",
    ),
    pytest.param(
        Platform.SELECT,
        SelectKnxConfig,
        {
            "options_source": {
                "ga_custom": {"write": "1/2/3", "dpt": "5.010"},
                "custom_options": [
                    {"option": "a", "value": 1},
                    {"option": "b", "payload": "2", "payload_length": 1},
                ],
            }
        },
        {
            "options_source": {
                "ga_custom": {
                    "write": "1/2/3",
                    "state": None,
                    "passive": [],
                    "dpt": "5.010",
                },
                "custom_options": [
                    {"option": "a", "value": 1},
                    {"option": "b", "payload": "0x2", "payload_length": 1},
                ],
            },
            "respond_to_read": False,
            "sync_state": True,
        },
        id="select_custom",
    ),
]


@pytest.mark.parametrize(
    ("platform", "config_type", "knx_input", "knx_stored"), TYPED_CONFIG_CASES
)
def test_typed_config_storage_roundtrip(
    platform: Platform,
    config_type: type,
    knx_input: dict[str, Any],
    knx_stored: dict[str, Any],
) -> None:
    """Test typed configs render to the stored shape and load back unchanged."""
    entity_input = {"name": "test"}
    validated = validate_entity_data(
        {CONF_PLATFORM: platform, CONF_DATA: {"entity": entity_input, "knx": knx_input}}
    )[CONF_DATA]
    assert isinstance(validated, KnxEntityData)
    assert validated.entity == BaseEntityConfig(name="test")
    assert isinstance(validated.knx, config_type)

    stored = to_storage_dict(validated)
    assert stored["entity"] == {
        "name": "test",
    }
    assert stored["knx"] == knx_stored
    assert json.loads(json.dumps(stored)) == stored  # storage is JSON

    reloaded = validate_entity_data({CONF_PLATFORM: platform, CONF_DATA: stored})[
        CONF_DATA
    ]
    assert reloaded == validated
    assert to_storage_dict(reloaded) == stored


@pytest.mark.parametrize(
    ("platform", "config_type", "knx_stored", "null_keys"),
    [
        pytest.param(
            Platform.LIGHT,
            LightKnxConfig,
            {
                "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
                "ga_brightness": None,
                "ga_color_temp": None,
                "color_temp_min": 2700,
                "color_temp_max": 6000,
                "color": None,
                "sync_state": True,
            },
            ["ga_brightness", "ga_color_temp", "color"],
            id="light",
        ),
        pytest.param(
            Platform.FAN,
            FanKnxConfig,
            {
                "ga_switch": {"write": "1/2/3", "state": None, "passive": []},
                "speed": None,
                "ga_oscillation": None,
                "sync_state": True,
            },
            ["speed", "ga_oscillation"],
            id="fan",
        ),
    ],
)
def test_null_optional_keys_load_and_are_dropped(
    platform: Platform,
    config_type: type,
    knx_stored: dict[str, Any],
    null_keys: list[str],
) -> None:
    """Test unset optional keys stored as `null` load and are rendered without them.

    Storage written by 2026.11.0 holds unset group addresses and group selects
    as `null`. The frontend reads those as unset; a re-render drops them.
    """
    stored = {
        "entity": {"name": "test", "device_info": None, "entity_category": None},
        "knx": knx_stored,
    }
    validated = validate_entity_data({CONF_PLATFORM: platform, CONF_DATA: stored})[
        CONF_DATA
    ]
    assert isinstance(validated.knx, config_type)
    assert all(getattr(validated.knx, key) is None for key in null_keys)

    rendered = to_storage_dict(validated)
    assert rendered["entity"] == {"name": "test"}
    assert not set(null_keys) & rendered["knx"].keys()
    assert rendered["knx"] == {
        key: value for key, value in knx_stored.items() if value is not None
    }


@pytest.mark.parametrize(
    ("platform", "config_type", "knx_input", "knx_stored"), TYPED_CONFIG_CASES
)
def test_typed_config_field_order_is_ui_order(
    platform: Platform,
    config_type: type,
    knx_input: dict[str, Any],
    knx_stored: dict[str, Any],
) -> None:
    """Test the serialized schema lists fields in dataclass declaration order."""
    serialized = get_serialized_schema(platform)
    assert serialized is not None
    assert [field["name"] for field in serialized] == [
        field.name for field in dataclasses.fields(config_type)
    ]


@pytest.mark.parametrize(
    "knx_data",
    [
        pytest.param({"ga_stop": {"write": "1/2/3"}}, id="no_control"),
        pytest.param({"ga_up_down": {"passive": ["1/2/3"]}}, id="up_down_not_writable"),
        pytest.param(
            {"ga_position_set": {"passive": ["1/2/3"]}},
            id="position_set_not_writable",
        ),
    ],
)
def test_cover_requires_writable_control(knx_data: dict[str, Any]) -> None:
    """Test a cover needs a writable open/close or set position address."""
    with pytest.raises(EntityStoreValidationException) as exc_info:
        validate_entity_data(
            {
                CONF_PLATFORM: Platform.COVER,
                CONF_DATA: {"entity": {"name": "test"}, "knx": knx_data},
            }
        )
    errors = exc_info.value.validation_error["errors"]
    assert len(errors) == 1
    assert errors[0]["path"] == ["data", "knx"]
    assert errors[0]["message"] == (
        "At least one of 'Open/Close control' or 'Position - Set position' is required."
    )


_HSV_MSG = (
    "'Hue', 'Saturation' and 'Brightness' addresses are required for HSV configuration"
)


@pytest.mark.parametrize(
    ("platform", "knx_data", "message"),
    [
        pytest.param(
            Platform.FAN,
            {"ga_oscillation": {"write": "1/2/3"}},
            "At least one of 'Switch' or 'Fan speed' is required.",
            id="fan_no_switch_or_speed",
        ),
        pytest.param(
            Platform.LIGHT,
            {"ga_brightness": {"write": "1/2/3"}},
            "At least one of 'Switch' or 'Individual addresses' is required.",
            id="light_no_switch_or_individual_colors",
        ),
        pytest.param(
            Platform.LIGHT,
            {
                "ga_switch": {"write": "1/2/3"},
                "color": {
                    "ga_hue": {"write": "1/2/4"},
                    "ga_saturation": {"write": "1/2/5"},
                },
            },
            _HSV_MSG,
            id="light_hsv_without_brightness",
        ),
    ],
)
def test_cross_field_rules(
    platform: Platform, knx_data: dict[str, Any], message: str
) -> None:
    """Test cross field rules report on the platform config."""
    with pytest.raises(EntityStoreValidationException) as exc_info:
        validate_entity_data(
            {
                CONF_PLATFORM: platform,
                CONF_DATA: {"entity": {"name": "test"}, "knx": knx_data},
            }
        )
    errors = exc_info.value.validation_error["errors"]
    assert len(errors) == 1
    assert errors[0]["path"] == ["data", "knx"]
    assert errors[0]["message"] == message
    assert errors[0]["code"] == "no_match"


_GA = {"write": "1/2/3"}
_NAME = {"name": "test"}

VALIDATION_ERROR_CASES = [
    pytest.param("switch", {}, {"ga_switch": _GA}, "name_or_device_required"),
    pytest.param(
        "switch",
        {"name": "test", "entity_category": "invalid"},
        {"ga_switch": _GA},
        "invalid_entity_category",
    ),
    pytest.param(
        "sensor",
        {"name": "test", "entity_category": "config"},
        {"ga_sensor": {"state": "1/2/3", "dpt": "9.001"}},
        "entity_category_not_supported",
    ),
    pytest.param(
        "switch", _NAME, {"ga_switch": {"write": "1/2/3/4"}}, "invalid_group_address"
    ),
    pytest.param(
        "climate",
        _NAME,
        {
            "ga_temperature_current": {"state": "1/2/1"},
            "target_temperature": {"ga_temperature_target": _GA},
            "ga_active": {},
        },
        "group_address_required",
    ),
    pytest.param(
        "switch", _NAME, {"ga_switch": _GA, "sync_state": False}, "sync_state_disabled"
    ),
    pytest.param("switch", _NAME, {"ga_switch": _GA, "bogus": 1}, "not_a_valid_option"),
    pytest.param("switch", _NAME, {}, "required"),
    pytest.param("switch", _NAME, "invalid", "expected_mapping"),
    pytest.param(
        "switch",
        _NAME,
        {"ga_switch": {"write": "1/2/3", "passive": "invalid"}},
        "expected_sequence",
    ),
    pytest.param(
        "scene", _NAME, {"ga_scene": _GA, "scene_number": "x"}, "expected_type"
    ),
    pytest.param("invalid", _NAME, {}, "expected_type_or_one_of"),
    pytest.param(
        "text",
        _NAME,
        {"ga_text": {"write": "1/2/3", "dpt": "16.000"}, "mode": "invalid"},
        "value_one_of",
    ),
    pytest.param("cover", _NAME, {"ga_stop": _GA}, "cover_control_required"),
    pytest.param("fan", _NAME, {}, "fan_switch_or_speed_required"),
    pytest.param(
        "light",
        _NAME,
        {"ga_brightness": _GA},
        "light_switch_or_individual_colors_required",
    ),
    pytest.param(
        "light",
        _NAME,
        {"ga_switch": _GA, "color": {"ga_hue": _GA, "ga_saturation": _GA}},
        "light_hsv_requires_brightness",
    ),
    pytest.param(
        "number",
        _NAME,
        {"ga_sensor": {"write": "1/2/3", "dpt": "14.000"}},
        "number_min_required",
    ),
    pytest.param(
        "number",
        _NAME,
        {"ga_sensor": {"write": "1/2/3", "dpt": "14.000"}, "min": 0},
        "number_max_required",
    ),
    pytest.param(
        "number",
        _NAME,
        {"ga_sensor": {"write": "1/2/3", "dpt": "5.001"}, "min": -5},
        "number_min_below_dpt_min",
    ),
    pytest.param(
        "number",
        _NAME,
        {"ga_sensor": {"write": "1/2/3", "dpt": "5.001"}, "max": 500},
        "number_max_above_dpt_max",
    ),
    pytest.param(
        "number",
        _NAME,
        {"ga_sensor": {"write": "1/2/3", "dpt": "5.001"}, "step": 0.0001},
        "number_step_below_dpt_resolution",
    ),
    pytest.param(
        "number",
        _NAME,
        {"ga_sensor": {"write": "1/2/3", "dpt": "5.001"}, "device_class": "voltage"},
        "unit_invalid_for_device_class",
    ),
    pytest.param(
        "sensor",
        _NAME,
        {"ga_sensor": {"state": "1/2/3", "dpt": "9.001"}, "state_class": "total"},
        "state_class_invalid_for_device_class",
    ),
    pytest.param(
        "sensor",
        _NAME,
        {
            "ga_sensor": {"state": "1/2/3", "dpt": "7.001"},
            "state_class": "measurement_angle",
        },
        "unit_invalid_for_state_class",
    ),
    pytest.param(
        "sensor",
        _NAME,
        {"ga_sensor": {"state": "1/2/3", "dpt": "9.001"}, "device_class": "enum"},
        "sensor_enum_device_class_unsupported",
    ),
    pytest.param(
        "button",
        _NAME,
        {"ga_send": _GA, "data": {"value": 1}},
        "value_requires_dpt",
    ),
    pytest.param(
        "button",
        _NAME,
        {"ga_send": {"write": "1/2/3", "dpt": "5.001"}, "data": {"value": 500}},
        "value_invalid_for_dpt",
    ),
    pytest.param(
        "button",
        _NAME,
        {
            "ga_send": {"write": "1/2/3", "dpt": "5.001"},
            "data": {"payload": "0x1", "payload_length": 2},
        },
        "payload_length_invalid_for_dpt",
    ),
    pytest.param(
        "button",
        _NAME,
        {"ga_send": _GA, "data": {"payload": "zz", "payload_length": 1}},
        "payload_invalid_format",
    ),
    pytest.param(
        "button",
        _NAME,
        {"ga_send": _GA, "data": {"payload": "-1", "payload_length": 1}},
        "payload_negative",
    ),
    pytest.param(
        "button",
        _NAME,
        {"ga_send": _GA, "data": {"payload": "0x40", "payload_length": 0}},
        "payload_exceeds_6_bit",
    ),
    pytest.param(
        "button",
        _NAME,
        {"ga_send": _GA, "data": {"payload": "0x100", "payload_length": 1}},
        "payload_exceeds_length",
    ),
    pytest.param(
        "select",
        _NAME,
        {"options_source": {"ga_enum": {"write": "1/2/3", "dpt": "5.010"}}},
        "enum_dpt_required",
    ),
    pytest.param(
        "select",
        _NAME,
        {"options_source": {"ga_custom": _GA, "custom_options": []}},
        "select_option_required",
    ),
    pytest.param(
        "select",
        _NAME,
        {"options_source": {"ga_custom": _GA, "custom_options": ["invalid"]}},
        "select_option_not_a_mapping",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": _GA,
                "custom_options": [{"option": "", "value": 1}],
            }
        },
        "select_option_name_required",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": _GA,
                "custom_options": [
                    {"option": "a", "payload": "0", "payload_length": 1},
                    {"option": "a", "payload": "1", "payload_length": 1},
                ],
            }
        },
        "select_option_duplicate",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": _GA,
                "custom_options": [{"option": "a", "value": 1}],
            }
        },
        "select_option_value_requires_dpt",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": {"write": "1/2/3", "dpt": "5.010"},
                "custom_options": [{"option": "a", "value": 1000}],
            }
        },
        "select_option_value_invalid_for_dpt",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": _GA,
                "custom_options": [
                    {"option": "a", "payload": "0", "payload_length": 1},
                    {"option": "b", "payload": "1", "payload_length": 2},
                ],
            }
        },
        "select_option_payload_length_mismatch",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": {"write": "1/2/3", "dpt": "5.010"},
                "custom_options": [
                    {"option": "a", "payload": "0", "payload_length": 2}
                ],
            }
        },
        "select_option_payload_length_mismatch_dpt",
    ),
    pytest.param(
        "select",
        _NAME,
        {
            "options_source": {
                "ga_custom": _GA,
                "custom_options": [
                    {"option": "a", "payload": "1", "payload_length": 1},
                    {"option": "b", "payload": "0x01", "payload_length": 1},
                ],
            }
        },
        "select_option_payload_duplicate",
    ),
]


@pytest.mark.parametrize(
    ("platform", "entity", "knx_data", "translation_key"), VALIDATION_ERROR_CASES
)
async def test_validation_errors_are_translated(
    hass: HomeAssistant,
    platform: str,
    entity: dict[str, Any],
    knx_data: Any,
    translation_key: str,
) -> None:
    """Test entity validation errors carry a translation with matching placeholders."""
    with pytest.raises(EntityStoreValidationException) as exc_info:
        validate_entity_data(
            {CONF_PLATFORM: platform, CONF_DATA: {"entity": entity, "knx": knx_data}}
        )
    await _assert_errors_translated(
        hass, exc_info.value.validation_error["errors"], translation_key
    )


@pytest.mark.parametrize(
    ("option_data", "translation_key"),
    [
        pytest.param({"value_template": "static"}, "static_template", id="static"),
        pytest.param(
            {"value_template": "{{ invalid"}, "invalid_template", id="invalid"
        ),
        pytest.param({"cooldown": -1}, "range_min", id="negative"),
    ],
)
async def test_expose_validation_errors_are_translated(
    hass: HomeAssistant, option_data: dict[str, Any], translation_key: str
) -> None:
    """Test expose validation errors carry a translation with matching placeholders."""
    option = {"ga": {"write": "1/2/3", "dpt": "5.001"}, **option_data}
    with pytest.raises(EntityStoreValidationException) as exc_info:
        validate_expose_data({"entity_id": "light.test", "data": {"options": [option]}})
    await _assert_errors_translated(
        hass, exc_info.value.validation_error["errors"], translation_key
    )


async def _assert_errors_translated(
    hass: HomeAssistant, errors: list[dict[str, Any]], translation_key: str
) -> None:
    """Assert the expected key is raised and every error has a usable translation."""
    translations = await async_get_translations(hass, "en", "config_panel", [DOMAIN])
    assert translation_key in [error["translation_key"] for error in errors]
    for error in errors:
        translation = translations.get(
            f"component.{DOMAIN}.config_panel.validation_error.{error['translation_key']}"
        )
        assert translation is not None, error
        fields = {
            field for _, field, _, _ in string.Formatter().parse(translation) if field
        }
        assert fields <= error["placeholders"].keys(), error
        json.dumps(error)  # sent over the websocket
