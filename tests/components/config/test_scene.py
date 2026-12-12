"""Test Automation config panel."""

from http import HTTPStatus
import json
from typing import Any
from unittest.mock import ANY, patch

import probatio
import pytest
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import config
from homeassistant.components.config import DOMAIN, scene
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component


@pytest.fixture
async def setup_scene(hass: HomeAssistant, scene_config: dict[str, Any]) -> None:
    """Set up scene integration."""
    assert await async_setup_component(hass, "scene", {"scene": scene_config})
    await hass.async_block_till_done()


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_create_scene(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test creating a scene."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("scene")) == []

    client = await hass_client()

    orig_data = {}
    hass_config_store["scenes.yaml"] = orig_data

    resp = await client.post(
        "/api/config/scene/config/light_off",
        data=json.dumps(
            {
                # "id": "light_off",  # The id should be added when writing
                "name": "Lights off",
                "entities": {"light.bedroom": {"state": "off"}},
            }
        ),
    )
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids("scene")) == [
        "scene.lights_off",
    ]

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    assert hass_config_store["scenes.yaml"] == [
        {
            "id": "light_off",
            "name": "Lights off",
            "entities": {"light.bedroom": {"state": "off"}},
        }
    ]


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_update_scene(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test updating a scene."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("scene")) == []

    client = await hass_client()

    orig_data = [{"id": "light_on"}, {"id": "light_off"}]
    hass_config_store["scenes.yaml"] = orig_data

    resp = await client.post(
        "/api/config/scene/config/light_off",
        data=json.dumps(
            {
                "id": "light_off",
                "name": "Lights off",
                "entities": {"light.bedroom": {"state": "off"}},
            }
        ),
    )
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids("scene")) == [
        "scene.lights_off",
    ]

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    assert hass_config_store["scenes.yaml"] == [
        {"id": "light_on"},
        {
            "id": "light_off",
            "name": "Lights off",
            "entities": {"light.bedroom": {"state": "off"}},
        },
    ]


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_update_scene_with_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test updating a scene with an invalid config."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    orig_data = [{"id": "light_on"}]
    hass_config_store["scenes.yaml"] = orig_data

    resp = await client.post(
        "/api/config/scene/config/light_on",
        data=json.dumps({"entities": {"light.test": {"state": "on"}}}),
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.BAD_REQUEST
    # There is no list of errors, the path is not a path in the posted config
    assert await resp.json() == {
        "message": "Message malformed: required key not provided at 'states[0].name'"
    }
    assert hass_config_store["scenes.yaml"] == [{"id": "light_on"}]


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            {
                "platform": "homeassistant",
                "states": [{"name": "Lights off", "entities": {}}],
            },
            "Message malformed: key not allowed at 'platform'",
            id="platform_config",
        ),
        pytest.param(
            {"platform": "homeassistant", "states": []},
            "Message malformed: key not allowed at 'platform'",
            id="platform_config_without_scenes",
        ),
        pytest.param(
            {"platform": "hue"},
            "Message malformed: key not allowed at 'platform'",
            id="other_platform",
        ),
        pytest.param(
            {"platform": "homeassistant", "name": "Lights off", "entities": {}},
            "Message malformed: key not allowed at 'platform'",
            id="scene_with_platform",
        ),
        pytest.param(
            [{"name": "Lights off", "entities": {}}],
            "Message malformed: expected a mapping",
            id="list_of_scenes",
        ),
        pytest.param(
            [{"id": "light_off", "name": "Lights off", "entities": {}}],
            "Message malformed: expected a mapping",
            id="list_of_scenes_with_id",
        ),
        pytest.param([], "Message malformed: expected a mapping", id="empty_list"),
        pytest.param("Lights off", "Message malformed: expected a mapping", id="str"),
        pytest.param(5, "Message malformed: expected a mapping", id="int"),
        pytest.param(None, "Message malformed: expected a mapping", id="null"),
    ],
)
@pytest.mark.usefixtures("setup_scene")
async def test_update_scene_not_a_single_scene(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
    body: Any,
    message: str,
) -> None:
    """Test a config which is not a single scene is rejected."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    orig_data = [{"id": "light_on"}]
    hass_config_store["scenes.yaml"] = orig_data

    resp = await client.post(
        "/api/config/scene/config/light_off", data=json.dumps(body)
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.BAD_REQUEST
    assert await resp.json() == {"message": message}
    assert hass_config_store["scenes.yaml"] == [{"id": "light_on"}]


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_get_and_update_scene_round_trip(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test a stored scene can be fetched and stored again unchanged."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    client = await hass_client()

    stored_scene = {
        "id": "light_off",
        "name": "Lights off",
        "entities": {
            "light.bedroom": {"state": "on", "brightness": 100},
            "light.kitchen": "off",
        },
        "icon": "mdi:lightbulb-off",
        "metadata": {"light.bedroom": {"entity_only": True}},
    }
    hass_config_store["scenes.yaml"] = [{"id": "light_on"}, stored_scene]

    resp = await client.get("/api/config/scene/config/light_off")
    assert resp.status == HTTPStatus.OK
    fetched_scene = await resp.json()
    assert fetched_scene == stored_scene

    resp = await client.post(
        "/api/config/scene/config/light_off", data=json.dumps(fetched_scene)
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.OK
    assert await resp.json() == {"result": "ok"}
    assert hass_config_store["scenes.yaml"] == [{"id": "light_on"}, stored_scene]
    assert list(hass_config_store["scenes.yaml"][1]) == list(stored_scene)
    assert sorted(hass.states.async_entity_ids("scene")) == ["scene.lights_off"]


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_bad_formatted_scene(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_config_store: dict[str, Any],
) -> None:
    """Test that we handle scene without ID."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("scene")) == []

    client = await hass_client()

    orig_data = [
        {
            # No ID
            "entities": {"light.bedroom": "on"}
        },
        {"id": "light_off"},
    ]
    hass_config_store["scenes.yaml"] = orig_data

    resp = await client.post(
        "/api/config/scene/config/light_off",
        data=json.dumps(
            {
                "id": "light_off",
                "name": "Lights off",
                "entities": {"light.bedroom": {"state": "off"}},
            }
        ),
    )
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids("scene")) == [
        "scene.lights_off",
    ]

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    # Verify ID added to orig_data
    assert hass_config_store["scenes.yaml"] == [
        {
            "id": ANY,
            "entities": {"light.bedroom": "on"},
        },
        {
            "id": "light_off",
            "name": "Lights off",
            "entities": {"light.bedroom": {"state": "off"}},
        },
    ]


@pytest.mark.parametrize(
    "scene_config",
    [
        [
            {"id": "light_on", "name": "Light on", "entities": {}},
            {"id": "light_off", "name": "Light off", "entities": {}},
        ],
    ],
)
@pytest.mark.usefixtures("setup_scene")
async def test_delete_scene(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    hass_config_store: dict[str, Any],
) -> None:
    """Test deleting a scene."""

    assert len(entity_registry.entities) == 2

    with patch.object(config, "SECTIONS", [scene]):
        assert await async_setup_component(hass, DOMAIN, {})

    assert sorted(hass.states.async_entity_ids("scene")) == [
        "scene.light_off",
        "scene.light_on",
    ]

    client = await hass_client()

    orig_data = [{"id": "light_on"}, {"id": "light_off"}]
    hass_config_store["scenes.yaml"] = orig_data

    resp = await client.delete("/api/config/scene/config/light_on")
    await hass.async_block_till_done()

    assert sorted(hass.states.async_entity_ids("scene")) == [
        "scene.light_off",
    ]

    assert resp.status == HTTPStatus.OK
    result = await resp.json()
    assert result == {"result": "ok"}

    assert hass_config_store["scenes.yaml"] == [
        {"id": "light_off"},
    ]

    assert len(entity_registry.entities) == 1


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_api_calls_require_admin(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    hass_config_store: dict[str, Any],
) -> None:
    """Test scene APIs endpoints do not work as a normal user."""
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})

    hass_config_store["scenes.yaml"] = [
        {
            "id": "light_off",
            "name": "Lights off",
            "entities": {"light.bedroom": {"state": "off"}},
        }
    ]

    client = await hass_client(hass_read_only_access_token)

    # Get
    resp = await client.get("/api/config/scene/config/light_off")
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Update
    resp = await client.post(
        "/api/config/scene/config/light_off",
        data=json.dumps(
            {
                "id": "light_off",
                "name": "Lights off",
                "entities": {"light.bedroom": {"state": "off"}},
            }
        ),
    )
    assert resp.status == HTTPStatus.UNAUTHORIZED

    # Delete
    resp = await client.delete("/api/config/scene/config/light_on")
    assert resp.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize("scene_config", [{}])
@pytest.mark.usefixtures("setup_scene")
async def test_edit_config_view(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_config_store: dict[str, Any],
) -> None:
    """Test another integration can edit the stored scenes."""
    assert config.async_get_edit_config_view(hass, "scene") is None
    with patch.object(config, "SECTIONS", [scene]):
        await async_setup_component(hass, DOMAIN, {})
    view = config.async_get_edit_config_view(hass, "scene")
    assert view is not None

    light_on = {"id": "light_on", "name": "Lights on", "entities": {}}
    light_off = {"name": "Lights off", "entities": {"light.bedroom": "off"}}
    hass_config_store["scenes.yaml"] = [light_on]
    assert await view.async_get_config(hass, "light_off") is None

    with pytest.raises(probatio.Invalid):
        await view.async_save_config(hass, "light_off", {"name": "Lights off"})
    assert hass_config_store["scenes.yaml"] == [light_on]

    await view.async_save_config(hass, "light_off", light_off)
    await hass.async_block_till_done()
    assert hass.states.get("scene.lights_off") is not None
    stored = {"id": "light_off", **light_off}
    assert await view.async_get_config(hass, "light_off") == stored

    assert await view.async_delete_config(hass, "light_off") == stored
    assert entity_registry.async_get("scene.lights_off") is None
    assert hass_config_store["scenes.yaml"] == [light_on]
    assert await view.async_delete_config(hass, "light_off") is None
