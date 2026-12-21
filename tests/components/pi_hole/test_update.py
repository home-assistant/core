"""Test pi_hole update entities."""

from http import HTTPStatus

from aiohttp.client_exceptions import ClientConnectionError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import pi_hole
from homeassistant.components.pi_hole.release_notes import _CacheEntry
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant

from . import CONFIG_DATA_DEFAULTS, _create_mocked_hole, _patch_init_hole


async def test_update(hass: HomeAssistant) -> None:
    """Tests update entity."""
    mocked_hole = _create_mocked_hole(api_version=6)
    entry = MockConfigEntry(
        domain=pi_hole.DOMAIN, title="Pi-Hole", data=CONFIG_DATA_DEFAULTS
    )
    entry.add_to_hass(hass)
    with _patch_init_hole(mocked_hole):
        assert await hass.config_entries.async_setup(entry.entry_id)

    await hass.async_block_till_done()

    state = hass.states.get("update.pi_hole_core_update_available")
    assert state is not None
    assert state.name == "Pi-Hole Core update available"
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "v5.5"
    assert state.attributes["latest_version"] == "v5.6"
    assert (
        state.attributes["release_url"]
        == "https://github.com/pi-hole/pi-hole/releases/tag/v5.6"
    )
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES

    state = hass.states.get("update.pi_hole_ftl_update_available")
    assert state is not None
    assert state.name == "Pi-Hole FTL update available"
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "v5.10"
    assert state.attributes["latest_version"] == "v5.11"
    assert (
        state.attributes["release_url"]
        == "https://github.com/pi-hole/FTL/releases/tag/v5.11"
    )
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES

    state = hass.states.get("update.pi_hole_web_update_available")
    assert state is not None
    assert state.name == "Pi-Hole Web update available"
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "v5.7"
    assert state.attributes["latest_version"] == "v5.8"
    assert (
        state.attributes["release_url"]
        == "https://github.com/pi-hole/web/releases/tag/v5.8"
    )
    assert state.attributes["supported_features"] & UpdateEntityFeature.RELEASE_NOTES


async def test_update_no_versions(hass: HomeAssistant) -> None:
    """Tests update entity when no version data available."""
    mocked_hole = _create_mocked_hole(has_versions=False, api_version=6)
    entry = MockConfigEntry(
        domain=pi_hole.DOMAIN, title="Pi-Hole", data=CONFIG_DATA_DEFAULTS
    )
    entry.add_to_hass(hass)
    with _patch_init_hole(mocked_hole):
        assert await hass.config_entries.async_setup(entry.entry_id)

    await hass.async_block_till_done()

    state = hass.states.get("update.pi_hole_core_update_available")
    assert state is not None
    assert state.name == "Pi-Hole Core update available"
    assert state.state == STATE_UNKNOWN
    assert state.attributes["installed_version"] is None
    assert state.attributes["latest_version"] is None
    assert state.attributes["release_url"] is None

    state = hass.states.get("update.pi_hole_ftl_update_available")
    assert state is not None
    assert state.name == "Pi-Hole FTL update available"
    assert state.state == STATE_UNKNOWN
    assert state.attributes["installed_version"] is None
    assert state.attributes["latest_version"] is None
    assert state.attributes["release_url"] is None

    state = hass.states.get("update.pi_hole_web_update_available")
    assert state is not None
    assert state.name == "Pi-Hole Web update available"
    assert state.state == STATE_UNKNOWN
    assert state.attributes["installed_version"] is None
    assert state.attributes["latest_version"] is None
    assert state.attributes["release_url"] is None


async def test_update_no_updates(hass: HomeAssistant) -> None:
    """Tests update entity when no latest data available."""
    mocked_hole = _create_mocked_hole(
        has_versions=True, has_update=False, api_version=6
    )
    entry = MockConfigEntry(
        domain=pi_hole.DOMAIN, title="Pi-Hole", data=CONFIG_DATA_DEFAULTS
    )
    entry.add_to_hass(hass)
    with _patch_init_hole(mocked_hole):
        assert await hass.config_entries.async_setup(entry.entry_id)

    await hass.async_block_till_done()

    state = hass.states.get("update.pi_hole_core_update_available")
    assert state is not None
    assert state.name == "Pi-Hole Core update available"
    assert state.state == STATE_OFF
    assert state.attributes["installed_version"] == "v5.5"
    assert state.attributes["latest_version"] == "v5.5"
    assert (
        state.attributes["release_url"]
        == "https://github.com/pi-hole/pi-hole/releases/tag/v5.5"
    )

    state = hass.states.get("update.pi_hole_ftl_update_available")
    assert state is not None
    assert state.name == "Pi-Hole FTL update available"
    assert state.state == STATE_OFF
    assert state.attributes["installed_version"] == "v5.10"
    assert state.attributes["latest_version"] == "v5.10"
    assert (
        state.attributes["release_url"]
        == "https://github.com/pi-hole/FTL/releases/tag/v5.10"
    )

    state = hass.states.get("update.pi_hole_web_update_available")
    assert state is not None
    assert state.name == "Pi-Hole Web update available"
    assert state.state == STATE_OFF
    assert state.attributes["installed_version"] == "v5.7"
    assert state.attributes["latest_version"] == "v5.7"
    assert (
        state.attributes["release_url"]
        == "https://github.com/pi-hole/web/releases/tag/v5.7"
    )


def _github_release_url(repo: str, tag: str) -> str:
    return f"https://api.github.com/repos/{repo}/releases/tags/{tag}"


async def _setup_update_entry(hass: HomeAssistant) -> None:
    mocked_hole = _create_mocked_hole(api_version=6)
    entry = MockConfigEntry(
        domain=pi_hole.DOMAIN, title="Pi-Hole", data=CONFIG_DATA_DEFAULTS
    )
    entry.add_to_hass(hass)
    with _patch_init_hole(mocked_hole):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_release_notes_core_ftl_web(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Release notes are fetched on demand for Core, FTL and Web."""
    await _setup_update_entry(hass)

    releases = {
        ("pi-hole/pi-hole", "v5.6"): "## Core notes\n\n- fix A",
        ("pi-hole/FTL", "v5.11"): "## FTL notes\n\n- fix B",
        ("pi-hole/web", "v5.8"): "## Web notes\n\n- fix C",
    }
    for (repo, tag), body in releases.items():
        aioclient_mock.get(
            _github_release_url(repo, tag),
            json={"tag_name": tag, "body": body},
        )

    client = await hass_ws_client(hass)

    for entity_id, expected in (
        ("update.pi_hole_core_update_available", "## Core notes\n\n- fix A"),
        ("update.pi_hole_ftl_update_available", "## FTL notes\n\n- fix B"),
        ("update.pi_hole_web_update_available", "## Web notes\n\n- fix C"),
    ):
        await client.send_json_auto_id(
            {"type": "update/release_notes", "entity_id": entity_id}
        )
        msg = await client.receive_json()
        assert msg["success"] is True
        assert msg["result"]["release_notes"] == expected

    assert len(aioclient_mock.mock_calls) == 3


async def test_release_notes_are_cached(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Successful release notes responses are cached per repository."""
    await _setup_update_entry(hass)
    aioclient_mock.get(
        _github_release_url("pi-hole/pi-hole", "v5.6"),
        json={"tag_name": "v5.6", "body": "cached body"},
    )
    client = await hass_ws_client(hass)

    for _ in range(2):
        await client.send_json_auto_id(
            {
                "type": "update/release_notes",
                "entity_id": "update.pi_hole_core_update_available",
            }
        )
        msg = await client.receive_json()
        assert msg["success"] is True
        assert msg["result"]["release_notes"] == "cached body"

    assert len(aioclient_mock.mock_calls) == 1


async def test_release_notes_github_unavailable(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """GitHub outages must not break local Pi-hole entities."""
    await _setup_update_entry(hass)

    aioclient_mock.get(
        _github_release_url("pi-hole/pi-hole", "v5.6"),
        exc=ClientConnectionError("boom"),
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "update/release_notes",
            "entity_id": "update.pi_hole_core_update_available",
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    assert msg["result"]["release_notes"] is None

    state = hass.states.get("update.pi_hole_core_update_available")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "v5.5"
    assert state.attributes["latest_version"] == "v5.6"


async def test_release_notes_http_errors(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """HTTP errors from GitHub return None without raising."""
    await _setup_update_entry(hass)
    client = await hass_ws_client(hass)
    entry = hass.config_entries.async_entries(pi_hole.DOMAIN)[0]
    cache = entry.runtime_data.coordinator.release_notes

    for status in (HTTPStatus.NOT_FOUND, HTTPStatus.FORBIDDEN, HTTPStatus.BAD_GATEWAY):
        aioclient_mock.clear_requests()
        aioclient_mock.get(
            _github_release_url("pi-hole/pi-hole", "v5.6"),
            status=status,
            text="error",
        )
        cache._cache.clear()

        await client.send_json_auto_id(
            {
                "type": "update/release_notes",
                "entity_id": "update.pi_hole_core_update_available",
            }
        )
        msg = await client.receive_json()
        assert msg["success"] is True
        assert msg["result"]["release_notes"] is None


async def test_release_notes_recover_after_failure_ttl(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Failed fetch can succeed after the failure TTL expires."""
    await _setup_update_entry(hass)
    entry = hass.config_entries.async_entries(pi_hole.DOMAIN)[0]
    cache = entry.runtime_data.coordinator.release_notes

    aioclient_mock.get(
        _github_release_url("pi-hole/pi-hole", "v5.6"),
        exc=ClientConnectionError("temporary"),
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "update/release_notes",
            "entity_id": "update.pi_hole_core_update_available",
        }
    )
    msg = await client.receive_json()
    assert msg["result"]["release_notes"] is None

    failed = cache._cache["pi-hole/pi-hole"]
    cache._cache["pi-hole/pi-hole"] = _CacheEntry(
        tag=failed.tag, body=None, expires_monotonic=0.0
    )

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        _github_release_url("pi-hole/pi-hole", "v5.6"),
        json={"tag_name": "v5.6", "body": "recovered notes"},
    )
    await client.send_json_auto_id(
        {
            "type": "update/release_notes",
            "entity_id": "update.pi_hole_core_update_available",
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    assert msg["result"]["release_notes"] == "recovered notes"
