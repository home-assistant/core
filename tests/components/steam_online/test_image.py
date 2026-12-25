"""Tests for Steam image platform."""

from collections.abc import Generator
from datetime import timedelta
from http import HTTPStatus
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    snapshot_platform,
)
from pytest_homeassistant.typing import ClientSessionGenerator
import respx
import steam.api
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.steam_online.const import DOMAIN, STEAM_API_URL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def image_only() -> Generator[None]:
    """Enable only the image platform."""
    with patch(
        "homeassistant.components.steam_online.PLATFORMS",
        [Platform.IMAGE],
    ):
        yield


@pytest.fixture(autouse=True)
def mock_getrandbits():
    """Mock image access token which normally is randomized."""
    with patch(
        "homeassistant.components.image.entity.SystemRandom.getrandbits",
        return_value=1312,
    ):
        yield


@pytest.mark.usefixtures("steam_api", "entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2013-12-13 12:13:12")
async def test_images(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup of the Steam image platform."""

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@respx.mock
@pytest.mark.freeze_time("2013-12-13 12:13:12")
async def test_load_image_from_url(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    steam_api: MagicMock,
) -> None:
    """Test image platform loads image from url."""

    respx.get(
        f"{STEAM_API_URL}20900/0123456789abcdef0123456789abcdef01234567/capsule_616x353.jpg?t=1700000000"
    ).respond(status_code=HTTPStatus.OK, content_type="image/jpg", content=b"Test")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    assert (state := hass.states.get("image.testaccount1_main_capsule"))
    assert state.state == "2013-12-13T12:13:12+00:00"

    access_token = state.attributes["access_token"]
    assert (
        state.attributes["entity_picture"]
        == f"/api/image_proxy/image.testaccount1_main_capsule?token={access_token}"
    )

    client = await hass_client()
    resp = await client.get(state.attributes["entity_picture"])
    assert resp.status == HTTPStatus.OK
    body = await resp.read()
    assert body == b"Test"
    assert resp.content_type == "image/jpg"
    assert resp.content_length == 4

    steam_api.return_value.GetPlayerSummaries.return_value = (
        await async_load_json_object_fixture(hass, "GetPlayerSummaries2.json", DOMAIN)
    )

    # The store doesn't know 1180660, so its image keeps the old fixed path
    respx.get(f"{STEAM_API_URL}1180660/capsule_616x353.jpg").respond(
        status_code=HTTPStatus.OK, content_type="image/jpg", content=b"Test2"
    )

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get("image.testaccount1_main_capsule"))
    assert state.state == "2013-12-13T12:13:42+00:00"

    access_token = state.attributes["access_token"]
    assert (
        state.attributes["entity_picture"]
        == f"/api/image_proxy/image.testaccount1_main_capsule?token={access_token}"
    )

    client = await hass_client()
    resp = await client.get(state.attributes["entity_picture"])
    assert resp.status == HTTPStatus.OK
    body = await resp.read()
    assert body == b"Test2"
    assert resp.content_type == "image/jpg"
    assert resp.content_length == 5
    assert steam_api.return_value.GetItems.call_count == 2

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert steam_api.return_value.GetItems.call_count == 2


@respx.mock
@pytest.mark.parametrize(
    ("assets", "url"),
    [
        pytest.param(
            {"page_background_path": "app/20900?t=1700000000"},
            "https://store.fastly.steamstatic.com/images/storepagebackground/app/20900?t=1700000000",
            id="store_path",
        ),
        pytest.param(
            {}, f"{STEAM_API_URL}20900/page_bg_generated_v6b.jpg", id="fixed_path"
        ),
    ],
)
async def test_page_background(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    steam_api: MagicMock,
    assets: dict[str, str],
    url: str,
) -> None:
    """Test the page background is loaded from the store's own path for it."""

    respx.get(url).respond(
        status_code=HTTPStatus.OK, content_type="image/webp", content=b"Background"
    )
    steam_api.return_value.GetItems.return_value = {
        "response": {"store_items": [{"id": 20900, "assets": assets}]}
    }

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get("image.testaccount1_page_background"))
    client = await hass_client()
    resp = await client.get(state.attributes["entity_picture"])
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"Background"
    assert resp.content_type == "image/webp"


@respx.mock
@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(
            steam.api.HTTPError("Server connection failed: Forbidden (403)"),
            id="forbidden",
        ),
        pytest.param(steam.api.HTTPTimeoutError, id="timeout"),
    ],
)
@pytest.mark.freeze_time("2013-12-13 12:13:12")
async def test_store_assets_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    steam_api: MagicMock,
    exception: Exception,
) -> None:
    """Test images fall back to the fixed paths while the store fails."""

    respx.get(f"{STEAM_API_URL}20900/capsule_616x353.jpg").respond(
        status_code=HTTPStatus.OK, content_type="image/jpg", content=b"Fixed"
    )
    respx.get(
        f"{STEAM_API_URL}20900/0123456789abcdef0123456789abcdef01234567/capsule_616x353.jpg?t=1700000000"
    ).respond(status_code=HTTPStatus.OK, content_type="image/jpg", content=b"Hashed")
    get_items = steam_api.return_value.GetItems
    get_items.side_effect = exception

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # A store failure must not fail the update, nor start a reauthentication
    assert config_entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()

    assert (state := hass.states.get("image.testaccount1_main_capsule"))
    client = await hass_client()
    resp = await client.get(state.attributes["entity_picture"])
    assert await resp.read() == b"Fixed"

    get_items.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_items.call_count == 2
    assert (state := hass.states.get("image.testaccount1_main_capsule"))
    resp = await client.get(state.attributes["entity_picture"])
    assert await resp.read() == b"Hashed"
