"""Test pi_hole update entities."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp.client_exceptions import ClientConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import WebSocketGenerator
from yarl import URL

from homeassistant.components import pi_hole
from homeassistant.components.pi_hole.release_notes import (
    FAILURE_TTL_SECONDS,
    NOT_FOUND_TTL_SECONDS,
    SUCCESS_TTL_SECONDS,
)
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant

from . import CONFIG_DATA_DEFAULTS, _create_mocked_hole, _patch_init_hole

_JSON_HEADERS = {"Content-Type": "application/json"}


def _github_release_url(repo: str, tag: str) -> str:
    return f"https://api.github.com/repos/{repo}/releases/tags/{tag}"


def _mock_github_release(
    aioclient_mock: AiohttpClientMocker,
    repo: str,
    tag: str,
    *,
    body: str | None = None,
    status: HTTPStatus = HTTPStatus.OK,
    text: str | None = None,
    exc: BaseException | None = None,
    side_effect: Any = None,
) -> None:
    """Register a GitHub release mock with a JSON content type."""
    kwargs: dict[str, Any] = {"headers": dict(_JSON_HEADERS)}
    if side_effect is not None:
        kwargs["side_effect"] = side_effect
    elif exc is not None:
        kwargs["exc"] = exc
    elif text is not None:
        kwargs["status"] = status
        kwargs["text"] = text
    else:
        kwargs["status"] = status
        kwargs["json"] = {"tag_name": tag, "body": body}
    aioclient_mock.get(_github_release_url(repo, tag), **kwargs)


async def _setup_update_entry(hass: HomeAssistant) -> MagicMock:
    """Set up Pi-hole update entities; return the live mocked Hole instance."""
    hole_factory = _create_mocked_hole(api_version=6)
    entry = MockConfigEntry(
        domain=pi_hole.DOMAIN, title="Pi-Hole", data=CONFIG_DATA_DEFAULTS
    )
    entry.add_to_hass(hass)
    with _patch_init_hole(hole_factory):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Factory records each constructed instance; the entry uses the last one.
    return hole_factory.instances[-1]


async def _ws_release_notes(
    client: Any, entity_id: str = "update.pi_hole_core_update_available"
) -> Any:
    """Request release notes over the update websocket command."""
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": entity_id}
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    return msg["result"]["release_notes"]


async def test_update(hass: HomeAssistant) -> None:
    """Tests update entity."""
    await _setup_update_entry(hass)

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
        _mock_github_release(aioclient_mock, repo, tag, body=body)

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
    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.6", body="cached body")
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

    _mock_github_release(
        aioclient_mock,
        "pi-hole/pi-hole",
        "v5.6",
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


@pytest.mark.parametrize(
    ("status", "text", "headers"),
    [
        (
            HTTPStatus.NOT_FOUND,
            '{"message":"Not Found"}',
            {"Content-Type": "application/json"},
        ),
        (
            HTTPStatus.FORBIDDEN,
            '{"message":"Bad credentials"}',
            {"Content-Type": "application/json"},
        ),
        (
            HTTPStatus.BAD_GATEWAY,
            "<html><body>Bad Gateway</body></html>",
            {"Content-Type": "text/html; charset=utf-8"},
        ),
    ],
)
async def test_release_notes_http_errors(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    status: HTTPStatus,
    text: str,
    headers: dict[str, str],
) -> None:
    """Each HTTP error path uses an independent cache and performs one HTTP call."""
    await _setup_update_entry(hass)
    client = await hass_ws_client(hass)

    aioclient_mock.get(
        _github_release_url("pi-hole/pi-hole", "v5.6"),
        status=status,
        text=text,
        headers=headers,
    )

    assert await _ws_release_notes(client) is None
    assert len(aioclient_mock.mock_calls) == 1

    # Cached failure for this entry: no additional HTTP traffic.
    assert await _ws_release_notes(client) is None
    assert len(aioclient_mock.mock_calls) == 1


@pytest.mark.parametrize(
    "failure_mode",
    [
        "connection_error",
        "bad_gateway",
        "malformed_payload",
        "missing_body_field",
        "non_string_body",
    ],
)
async def test_release_notes_recover_after_failure_ttl(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    failure_mode: str,
) -> None:
    """Failed fetch can succeed after the failure TTL expires."""
    await _setup_update_entry(hass)
    client = await hass_ws_client(hass)

    if failure_mode == "connection_error":
        _mock_github_release(
            aioclient_mock,
            "pi-hole/pi-hole",
            "v5.6",
            exc=ClientConnectionError("temporary"),
        )
    elif failure_mode == "bad_gateway":
        aioclient_mock.get(
            _github_release_url("pi-hole/pi-hole", "v5.6"),
            status=HTTPStatus.BAD_GATEWAY,
            text="<html><body>Bad Gateway</body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )
    elif failure_mode == "malformed_payload":
        # HTTP 200 with a non-object body must not use the success TTL.
        aioclient_mock.get(
            _github_release_url("pi-hole/pi-hole", "v5.6"),
            status=HTTPStatus.OK,
            text="not-a-json-object",
            headers={"Content-Type": "text/plain"},
        )
    elif failure_mode == "missing_body_field":
        aioclient_mock.get(
            _github_release_url("pi-hole/pi-hole", "v5.6"),
            status=HTTPStatus.OK,
            json={"tag_name": "v5.6"},
            headers={"Content-Type": "application/json"},
        )
    else:
        aioclient_mock.get(
            _github_release_url("pi-hole/pi-hole", "v5.6"),
            status=HTTPStatus.OK,
            json={"tag_name": "v5.6", "body": ["not", "a", "string"]},
            headers={"Content-Type": "application/json"},
        )

    assert await _ws_release_notes(client) is None
    assert len(aioclient_mock.mock_calls) == 1

    # Immediately before expiry the failed result stays cached.
    freezer.tick(timedelta(seconds=FAILURE_TTL_SECONDS - 1))
    assert await _ws_release_notes(client) is None
    assert len(aioclient_mock.mock_calls) == 1

    freezer.tick(timedelta(seconds=2))
    aioclient_mock.clear_requests()
    _mock_github_release(
        aioclient_mock, "pi-hole/pi-hole", "v5.6", body="recovered notes"
    )
    assert await _ws_release_notes(client) == "recovered notes"
    assert len(aioclient_mock.mock_calls) == 1


async def test_release_notes_empty_body(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Empty release body is a resolved miss."""
    await _setup_update_entry(hass)
    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.6", body="  ")
    client = await hass_ws_client(hass)
    assert await _ws_release_notes(client) is None


async def test_release_notes_timeout(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A hung GitHub request returns None after the request timeout."""

    async def _hang(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        await asyncio.sleep(60)
        return AiohttpClientMockResponse(
            method=method,
            url=url,
            json={"tag_name": "v5.6", "body": "too late"},
            headers=dict(_JSON_HEADERS),
        )

    await _setup_update_entry(hass)
    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.6", side_effect=_hang)
    client = await hass_ws_client(hass)
    with patch(
        "homeassistant.components.pi_hole.release_notes.REQUEST_TIMEOUT_SECONDS",
        0.05,
    ):
        assert await _ws_release_notes(client) is None


async def test_release_notes_concurrent_single_fetch(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Concurrent release-note requests share one in-flight GitHub fetch."""
    started = asyncio.Event()
    release = asyncio.Event()
    in_flight = 0

    async def _slow(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        nonlocal in_flight
        in_flight += 1
        started.set()
        await release.wait()
        return AiohttpClientMockResponse(
            method=method,
            url=url,
            json={"tag_name": "v5.6", "body": "shared notes"},
            headers=dict(_JSON_HEADERS),
        )

    await _setup_update_entry(hass)
    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.6", side_effect=_slow)
    client_a = await hass_ws_client(hass)
    client_b = await hass_ws_client(hass)

    task_a = asyncio.create_task(_ws_release_notes(client_a))
    await started.wait()
    task_b = asyncio.create_task(_ws_release_notes(client_b))
    # Let task_b block on the per-repo lock before releasing the HTTP response.
    await asyncio.sleep(0)
    release.set()
    notes_a, notes_b = await asyncio.gather(task_a, task_b)

    assert notes_a == "shared notes"
    assert notes_b == "shared notes"
    assert in_flight == 1
    assert len(aioclient_mock.mock_calls) == 1


@pytest.mark.parametrize(
    ("initial_status", "initial_body", "ttl_seconds", "recovered_body"),
    [
        (
            HTTPStatus.OK,
            "first body",
            SUCCESS_TTL_SECONDS,
            "body after success ttl",
        ),
        (
            HTTPStatus.NOT_FOUND,
            None,
            NOT_FOUND_TTL_SECONDS,
            "body after not-found ttl",
        ),
    ],
)
async def test_release_notes_ttl_expiry(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    initial_status: HTTPStatus,
    initial_body: str | None,
    ttl_seconds: int,
    recovered_body: str,
) -> None:
    """Cached hits stay valid just before expiry and refresh right after."""
    await _setup_update_entry(hass)
    client = await hass_ws_client(hass)

    if initial_status is HTTPStatus.OK:
        _mock_github_release(
            aioclient_mock, "pi-hole/pi-hole", "v5.6", body=initial_body
        )
        assert await _ws_release_notes(client) == initial_body
    else:
        aioclient_mock.get(
            _github_release_url("pi-hole/pi-hole", "v5.6"),
            status=initial_status,
            text='{"message":"Not Found"}',
            headers={"Content-Type": "application/json"},
        )
        assert await _ws_release_notes(client) is None

    assert len(aioclient_mock.mock_calls) == 1

    # Still within TTL (including immediately before expiry): no extra HTTP traffic.
    assert await _ws_release_notes(client) == initial_body
    assert len(aioclient_mock.mock_calls) == 1

    freezer.tick(timedelta(seconds=ttl_seconds - 1))
    assert await _ws_release_notes(client) == initial_body
    assert len(aioclient_mock.mock_calls) == 1

    freezer.tick(timedelta(seconds=2))
    aioclient_mock.clear_requests()
    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.6", body=recovered_body)
    assert await _ws_release_notes(client) == recovered_body
    assert len(aioclient_mock.mock_calls) == 1


async def test_release_notes_version_change_refetches(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A new latest version for the same repo replaces the cached entry."""
    mocked_hole = await _setup_update_entry(hass)
    client = await hass_ws_client(hass)

    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.6", body="notes-v5.6")
    assert await _ws_release_notes(client) == "notes-v5.6"
    assert len(aioclient_mock.mock_calls) == 1

    mocked_hole.core_latest = "v5.7"
    mocked_hole.core_update = True
    _mock_github_release(aioclient_mock, "pi-hole/pi-hole", "v5.7", body="notes-v5.7")
    assert await _ws_release_notes(client) == "notes-v5.7"
    assert len(aioclient_mock.mock_calls) == 2
