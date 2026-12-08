"""Common fixtures for Hunter Douglas Powerview tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch
from urllib.parse import urlsplit

from aiopvapi.helpers.aiorequest import AioRequest
from aiopvapi.resources.shade import ShadePosition
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_value_fixture

from homeassistant.components.hunterdouglas_powerview.const import DOMAIN
from homeassistant.util.json import JsonObjectType

from .const import MOCK_MAC


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={"host": "1.2.3.4"},
        entry_id="01JHUNTERDOUGLASPOWERVIEW0",
        unique_id=MOCK_MAC,
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.hunterdouglas_powerview.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_hunterdouglas_hub(
    device_json: JsonObjectType,
    home_json: JsonObjectType,
    firmware_json: JsonObjectType,
    room_json: JsonObjectType,
    scene_json: JsonObjectType,
    scenemember_json: JsonObjectType,
    shade_json: JsonObjectType,
    automation_json: JsonObjectType,
) -> Generator[None]:
    """Return a mocked Powerview Hub with all data populated."""
    request_get = AioRequest.get
    scenes_by_id = (
        {str(scene["id"]): scene for scene in scene_json.get("sceneData", [])}
        if isinstance(scene_json, dict)
        else {}
    )

    async def get(
        request: AioRequest, url: str, *args: Any, **kwargs: Any
    ) -> JsonObjectType:
        path = urlsplit(url).path
        if path.startswith("/api/scenes/"):
            return {"scene": scenes_by_id[path.removeprefix("/api/scenes/")]}
        return await request_get(request, url, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.hunterdouglas_powerview.cover.BaseShade.refresh",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.hunterdouglas_powerview.cover.BaseShade.current_position",
            new_callable=PropertyMock,
            return_value=ShadePosition(primary=0, secondary=0, tilt=0, velocity=0),
        ),
        patch(
            "aiopvapi.hub.Hub.request_raw_data",
            new_callable=AsyncMock,
            return_value=device_json,
        ),
        patch(
            "aiopvapi.hub.Hub.request_home_data",
            new_callable=AsyncMock,
            return_value=home_json,
        ),
        patch(
            "aiopvapi.hub.Hub.request_raw_firmware",
            new_callable=AsyncMock,
            return_value=firmware_json,
        ),
        patch(
            "aiopvapi.shades.Shades.get_resources",
            new_callable=AsyncMock,
            return_value=shade_json,
        ),
        patch(
            "aiopvapi.rooms.Rooms.get_resources",
            new_callable=AsyncMock,
            return_value=room_json,
        ),
        patch(
            "aiopvapi.scenes.Scenes.get_resources",
            new_callable=AsyncMock,
            return_value=scene_json,
        ),
        patch(
            "aiopvapi.scene_members.SceneMembers.get_resources",
            new_callable=AsyncMock,
            return_value=scenemember_json,
        ),
        patch(
            "aiopvapi.automations.Automations.get_resources",
            new_callable=AsyncMock,
            return_value=automation_json,
        ),
        patch.object(AioRequest, "get", autospec=True, side_effect=get),
    ):
        yield


@pytest.fixture
def device_json(api_version: int) -> JsonObjectType:
    """Return the request_raw_data fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/userdata.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/userdata.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/gateway/primary.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def home_json(api_version: int) -> JsonObjectType:
    """Return the request_home_data fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/userdata.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/userdata.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/home/home.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def firmware_json(api_version: int) -> JsonObjectType:
    """Return the request_raw_firmware fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/fwversion.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/fwversion.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/gateway/info.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def room_json(api_version: int) -> JsonObjectType:
    """Return the get_resources fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/rooms.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/rooms.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/home/rooms.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def scene_json(api_version: int) -> JsonObjectType:
    """Return the get_resources fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/scenes.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/scenes.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/home/scenes.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def scenemember_json(api_version: int) -> JsonObjectType:
    """Return the get_resources fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/scenemembers.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/scenemembers.json", DOMAIN)
    if api_version == 3:
        return {}  # Gen 3 does not use the scene members endpoint
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def shade_json(api_version: int) -> JsonObjectType:
    """Return the get_resources fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/shades.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/shades.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/home/shades.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")


@pytest.fixture
def automation_json(api_version: int) -> JsonObjectType:
    """Return the automation resources fixture for a specific device."""
    if api_version == 1:
        return load_json_value_fixture("gen1/scheduledevents.json", DOMAIN)
    if api_version == 2:
        return load_json_value_fixture("gen2/scheduledevents.json", DOMAIN)
    if api_version == 3:
        return load_json_value_fixture("gen3/home/automations.json", DOMAIN)
    raise ValueError(f"Unsupported api_version: {api_version}")
