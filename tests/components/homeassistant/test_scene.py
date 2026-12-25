"""Test Home Assistant scenes."""

from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_mock_service,
    patch_yaml_files,
)
import yaml

from homeassistant import config
from homeassistant.components.homeassistant import scene as ha_scene
from homeassistant.components.homeassistant.scene import EVENT_SCENE_RELOADED
from homeassistant.components.scene import (
    SceneEntityStateAttribute,
    SceneService,
    SceneServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component


async def test_reload_config_service(hass: HomeAssistant) -> None:
    """Test the reload config service."""
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()

    test_reloaded_event = async_capture_events(hass, EVENT_SCENE_RELOADED)

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={"scene": {"name": "Hallo", "entities": {"light.kitchen": "on"}}},
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get("scene.hallo") is not None
    assert len(test_reloaded_event) == 1

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={"scene": {"name": "Bye", "entities": {"light.kitchen": "on"}}},
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert len(test_reloaded_event) == 2
    assert hass.states.get("scene.hallo") is None
    assert hass.states.get("scene.bye") is not None


@pytest.mark.parametrize(
    ("files_patch", "expected_error"),
    [
        (
            {config.YAML_CONFIG_FILE: yaml.dump(["invalid", "config"])},
            "YAML file .*configuration.yaml does not contain a dict",
        ),
        ({"not_existing": "blabla"}, "File not found: .*configuration.yaml"),
    ],
)
async def test_reload_config_service_failed(
    hass: HomeAssistant, files_patch: dict[str, str], expected_error: str
) -> None:
    """Test error handling when the reload config service fails."""
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()

    with (
        patch_yaml_files(files_patch, True),
        pytest.raises(
            HomeAssistantError,
            match=(
                "Failed to reload the Home Assistant scene platform configuration - "
                f"{expected_error}"
            ),
        ),
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)


async def test_apply_service(hass: HomeAssistant) -> None:
    """Test the apply service."""
    assert await async_setup_component(hass, "scene", {})
    # demo needs the homeassistant component, set up by scene in the background
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "light", {"light": {"platform": "demo"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "scene",
        SceneService.APPLY,
        {SceneServiceArgument.ENTITIES: {"light.bed_light": "off"}},
        blocking=True,
    )

    assert hass.states.get("light.bed_light").state == "off"

    await hass.services.async_call(
        "scene",
        SceneService.APPLY,
        {
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            }
        },
        blocking=True,
    )

    state = hass.states.get("light.bed_light")
    assert state.state == "on"
    assert state.attributes["brightness"] == 50

    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene",
        SceneService.APPLY,
        {
            SceneServiceArgument.TRANSITION: 42,
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )

    assert len(turn_on_calls) == 1
    assert turn_on_calls[0].domain == "light"
    assert turn_on_calls[0].service == "turn_on"
    assert turn_on_calls[0].data.get("transition") == 42
    assert turn_on_calls[0].data.get("entity_id") == "light.bed_light"
    assert turn_on_calls[0].data.get("brightness") == 50


async def test_create_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the create service."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": {"name": "hallo_2", "entities": {"light.kitchen": "on"}}},
    )
    await hass.async_block_till_done()
    assert hass.states.get("scene.hallo") is None
    assert hass.states.get("scene.hallo_2") is not None

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {},
            SceneServiceArgument.SNAPSHOT_ENTITIES: [],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "Empty scenes are not allowed" in caplog.text
    assert hass.states.get("scene.hallo") is None

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    scene = hass.states.get("scene.hallo")
    assert scene is not None
    assert scene.domain == "scene"
    assert scene.name == "hallo"
    assert scene.state == STATE_UNKNOWN
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.bed_light"
    ]

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {
                "light.kitchen_light": {"state": "on", "brightness": 100}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    scene = hass.states.get("scene.hallo")
    assert scene is not None
    assert scene.domain == "scene"
    assert scene.name == "hallo"
    assert scene.state == STATE_UNKNOWN
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.kitchen_light"
    ]

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo_2",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert "The scene scene.hallo_2 already exists" in caplog.text
    scene = hass.states.get("scene.hallo_2")
    assert scene is not None
    assert scene.domain == "scene"
    assert scene.name == "hallo_2"
    assert scene.state == STATE_UNKNOWN
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.kitchen"
    ]


async def test_delete_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the delete service."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": {"name": "hallo_2", "entities": {"light.kitchen": "on"}}},
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "scene",
            SceneService.DELETE,
            {
                "entity_id": "scene.hallo_3",
            },
            blocking=True,
        )

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "scene",
            SceneService.DELETE,
            {
                "entity_id": "scene.hallo_2",
            },
            blocking=True,
        )
    assert hass.states.get("scene.hallo_2") is not None

    assert hass.states.get("scene.hallo") is not None

    await hass.services.async_call(
        "scene",
        SceneService.DELETE,
        {
            "entity_id": "scene.hallo",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get("state.hallo") is None


async def test_snapshot_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the snapshot option."""
    assert await async_setup_component(hass, "scene", {"scene": {}})
    await hass.async_block_till_done()
    hass.states.async_set("light.my_light", "on", {"hs_color": (345, 75)})
    assert hass.states.get("scene.hallo") is None

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    scene = hass.states.get("scene.hallo")
    assert scene is not None
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.my_light"
    ]

    hass.states.async_set("light.my_light", "off", {"hs_color": (123, 45)})
    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene", "turn_on", {"entity_id": "scene.hallo"}, blocking=True
    )
    await hass.async_block_till_done()
    assert len(turn_on_calls) == 1
    assert turn_on_calls[0].data.get("entity_id") == "light.my_light"
    assert turn_on_calls[0].data.get("hs_color") == (345, 75)

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo_2",
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.not_existent"],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("scene.hallo_2") is None
    assert (
        "Entity light.not_existent does not exist and therefore cannot be snapshotted"
        in caplog.text
    )

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo_3",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    scene = hass.states.get("scene.hallo_3")
    assert scene is not None
    assert "light.my_light" in scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID)
    assert "light.bed_light" in scene.attributes.get(
        SceneEntityStateAttribute.ENTITY_ID
    )


async def test_ensure_no_intersection(hass: HomeAssistant) -> None:
    """Test that entities and snapshot_entities do not overlap."""
    assert await async_setup_component(hass, "scene", {"scene": {}})
    await hass.async_block_till_done()

    with pytest.raises(probatio.MultipleInvalid) as ex:
        await hass.services.async_call(
            "scene",
            SceneService.CREATE,
            {
                SceneServiceArgument.SCENE_ID: "hallo",
                SceneServiceArgument.ENTITIES: {
                    "light.my_light": {"state": "on", "brightness": 50}
                },
                SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
            },
            blocking=True,
        )
    assert "entities and snapshot_entities must not overlap" in str(ex.value)
    assert hass.states.get("scene.hallo") is None


async def test_scenes_with_entity(hass: HomeAssistant) -> None:
    """Test finding scenes with a specific entity."""
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {"name": "scene_1", "entities": {"light.kitchen": "on"}},
                {"name": "scene_2", "entities": {"light.living_room": "off"}},
                {
                    "name": "scene_3",
                    "entities": {"light.kitchen": "on", "light.living_room": "off"},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    assert sorted(ha_scene.scenes_with_entity(hass, "light.kitchen")) == [
        "scene.scene_1",
        "scene.scene_3",
    ]


async def test_entities_in_scene(hass: HomeAssistant) -> None:
    """Test finding entities in a scene."""
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {"name": "scene_1", "entities": {"light.kitchen": "on"}},
                {"name": "scene_2", "entities": {"light.living_room": "off"}},
                {
                    "name": "scene_3",
                    "entities": {"light.kitchen": "on", "light.living_room": "off"},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    for scene_id, entities in (
        ("scene.scene_1", ["light.kitchen"]),
        ("scene.scene_2", ["light.living_room"]),
        ("scene.scene_3", ["light.kitchen", "light.living_room"]),
    ):
        assert ha_scene.entities_in_scene(hass, scene_id) == entities


async def test_config(hass: HomeAssistant) -> None:
    """Test passing config in YAML."""
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {
                    "id": "scene_id",
                    "name": "Scene Icon",
                    "icon": "mdi:party",
                    "entities": {"light.kitchen": "on"},
                },
                {
                    "name": "Scene No Icon",
                    "entities": {"light.kitchen": {"state": "on"}},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    icon = hass.states.get("scene.scene_icon")
    assert icon is not None
    assert icon.attributes["icon"] == "mdi:party"

    no_icon = hass.states.get("scene.scene_no_icon")
    assert no_icon is not None
    assert "icon" not in no_icon.attributes


def test_validator() -> None:
    """Test validators."""
    parsed = ha_scene.STATES_SCHEMA({"light.Test": {"state": "on"}})
    assert len(parsed) == 1
    assert "light.test" in parsed
    assert parsed["light.test"].entity_id == "light.test"
    assert parsed["light.test"].state == "on"


async def test_reload_config_service_invalid_config(hass: HomeAssistant) -> None:
    """Test the reload config service keeps the scenes when the config is invalid."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": {"name": "Hallo", "entities": {"light.kitchen": "on"}}},
    )
    await hass.async_block_till_done()

    with (
        patch("homeassistant.config.load_yaml_config_file", return_value={}),
        patch(
            "homeassistant.config.async_process_component_and_handle_errors",
            return_value=None,
        ),
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get("scene.hallo") is not None


async def test_reload_config_service_other_platform(hass: HomeAssistant) -> None:
    """Test the reload config service ignores the config of other scene platforms."""
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            "scene": [
                {"name": "Hallo", "entities": {"light.kitchen": "on"}},
                {"platform": "hue", "name": "Bye"},
            ]
        },
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get("scene.hallo") is not None
    assert hass.states.get("scene.bye") is None


async def test_scene_helpers_without_scenes(hass: HomeAssistant) -> None:
    """Test the scene helpers before the scene platform is set up."""
    assert ha_scene.scenes_with_entity(hass, "light.kitchen") == []
    assert ha_scene.entities_in_scene(hass, "scene.scene_1") == []


async def test_entities_in_unknown_scene(hass: HomeAssistant) -> None:
    """Test finding entities in a scene that does not exist."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": [{"name": "scene_1", "entities": {"light.kitchen": "on"}}]},
    )
    await hass.async_block_till_done()

    assert ha_scene.entities_in_scene(hass, "scene.unknown") == []


def test_validator_boolean_states() -> None:
    """Test the validator converts boolean states."""
    parsed = ha_scene.STATES_SCHEMA({"light.on": True, "light.off": {"state": False}})

    assert parsed["light.on"].state == "on"
    assert parsed["light.off"].state == "off"


def test_validator_invalid_state() -> None:
    """Test the validator rejects states that are not strings."""
    with pytest.raises(
        probatio.Invalid, match="State for light.test should be a string"
    ):
        ha_scene.STATES_SCHEMA({"light.test": 5})
