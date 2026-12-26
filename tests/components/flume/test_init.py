"""Test the flume init."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant import config_entries
from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import (
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    Platform,
)
from homeassistant.core import Event, HassJob, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .conftest import (
    BRIDGE_DEVICE,
    DEVICE_LIST_URL,
    NOTIFICATION,
    NOTIFICATIONS_LIST,
    NOTIFICATIONS_URL,
    TOKEN_URL,
    USER_ID,
    calls_to,
    encode_access_token,
    mock_login,
    sequence,
)

FIRST_PAGE = [{**NOTIFICATION, "id": i} for i in range(1, 51)]
NEXT_PAGE_URL = NOTIFICATIONS_URL.replace("offset=0", "offset=50")


@pytest.fixture(autouse=True)
def platforms_fixture() -> Generator[None]:
    """Return the platforms to be loaded for this test."""
    # Arbitrary platform to ensure notifications are loaded
    with patch("homeassistant.components.flume.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


@pytest.mark.usefixtures("access_token", "device_list")
async def test_setup_config_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test load and unload of a ConfigEntry."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is config_entries.ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("access_token", "device_list_timeout")
async def test_device_list_timeout(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test error handling for a timeout when listing devices."""
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("access_token", "device_list_unauthorized")
async def test_reauth_when_unauthorized(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test error handling for an authentication error when listing devices."""
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


@pytest.mark.usefixtures("access_token", "device_list")
@pytest.mark.parametrize(
    ("page", "next_url", "expected"),
    [
        pytest.param(FIRST_PAGE, NEXT_PAGE_URL, FIRST_PAGE, id="full-page"),
        pytest.param(NOTIFICATION, None, NOTIFICATIONS_LIST, id="single-notification"),
    ],
)
async def test_list_notifications_service(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    page: list[dict] | dict,
    next_url: str | None,
    expected: list[dict],
) -> None:
    """Preserve the original notification order and 50-result limit."""
    aioclient_mock.get(
        NOTIFICATIONS_URL,
        json={"data": page, "pagination": {"next": next_url}},
    )
    aioclient_mock.get(NEXT_PAGE_URL, json={"data": [{"id": 51}]})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is config_entries.ConfigEntryState.LOADED

    response = await hass.services.async_call(
        DOMAIN,
        "list_notifications",
        {},
        target={
            "config_entry": config_entry.entry_id,
        },
        blocking=True,
        return_response=True,
    )
    assert len(calls_to(aioclient_mock, NOTIFICATIONS_URL)) == 1
    assert response == {"notifications": expected}


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
async def test_list_notifications_service_config_entry_errors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test error handling for notification service with invalid config entries."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is config_entries.ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is config_entries.ConfigEntryState.NOT_LOADED

    with pytest.raises(
        ServiceValidationError,
        match="Config entry test-username for integration flume is not loaded",
    ):
        await hass.services.async_call(
            DOMAIN,
            "list_notifications",
            {},
            target={
                "config_entry": config_entry.entry_id,
            },
            blocking=True,
            return_response=True,
        )

    with pytest.raises(
        ServiceValidationError,
        match="Integration flume config entry with ID does-not-exist was not found",
    ):
        await hass.services.async_call(
            DOMAIN,
            "list_notifications",
            {},
            target={
                "config_entry": "does-not-exist",
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.usefixtures("device_list", "notifications_list")
@pytest.mark.parametrize(
    ("errors", "grants"),
    [
        pytest.param([], ["refresh_token"], id="refresh"),
        pytest.param(
            [{"status": 400, "json": {"error": "invalid_grant"}}],
            ["refresh_token", "password"],
            id="password-fallback",
        ),
    ],
)
async def test_saved_token_refresh(
    errors: list[dict[str, Any]],
    grants: list[str],
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
    tmp_path: Path,
) -> None:
    """Refresh the old PyFlume token once and reuse the replacement after reload."""
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    saved = {"access_token": encode_access_token(expires_in=60), "refresh_token": "old"}
    await hass.async_add_executor_job(path.write_text, json.dumps(saved))
    replacement = {"access_token": encode_access_token(), "refresh_token": "new"}
    aioclient_mock.post(
        TOKEN_URL, side_effect=sequence(*errors, {"json": {"data": [replacement]}})
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert calls_to(aioclient_mock, TOKEN_URL)[0][2]["grant_type"] == "refresh_token"
    assert calls_to(aioclient_mock, TOKEN_URL)[0][2]["refresh_token"] == "old"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [
        call[2]["grant_type"] for call in calls_to(aioclient_mock, TOKEN_URL)
    ] == grants


@pytest.fixture
async def blocked_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> AsyncGenerator[asyncio.Event]:
    """Hold an OAuth response until the lifecycle transition starts."""
    aioclient_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "data": [
                {
                    "access_token": encode_access_token(expires_in=3600),
                    "refresh_token": "old",
                }
            ]
        },
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    refreshing = asyncio.Event()
    release_refresh = asyncio.Event()
    replacement = {
        "access_token": encode_access_token(expires_in=24 * 3600),
        "refresh_token": "rotated",
    }

    async def delayed_refresh(
        method: str, url: URL, data: dict
    ) -> AiohttpClientMockResponse:
        refreshing.set()
        await asyncio.wait_for(release_refresh.wait(), 5)
        return AiohttpClientMockResponse(method, url, json={"data": [replacement]})

    aioclient_mock.clear_requests()
    aioclient_mock.post(TOKEN_URL, side_effect=delayed_refresh)
    aioclient_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await asyncio.wait_for(refreshing.wait(), 5)

    try:
        yield release_refresh
    finally:
        release_refresh.set()
    assert len(calls_to(aioclient_mock, TOKEN_URL)) == 1
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["refresh_token"] == "old"
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement


async def _start_reload(
    hass: HomeAssistant, entry: MockConfigEntry
) -> asyncio.Task[bool]:
    """Wait for Home Assistant to start unloading the entry."""
    unloading = asyncio.Event()
    remove = entry.async_on_state_change(unloading.set)
    task = asyncio.create_task(hass.config_entries.async_reload(entry.entry_id))
    try:
        await asyncio.wait_for(unloading.wait(), 5)
    finally:
        remove()
    assert entry.state is config_entries.ConfigEntryState.UNLOAD_IN_PROGRESS
    assert not task.done()
    return task


async def test_reload_during_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    blocked_refresh: asyncio.Event,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Reload reads the rotated token once the old poll finishes."""
    reload_task = await _start_reload(hass, config_entry)
    blocked_refresh.set()
    assert await reload_task
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls_to(aioclient_mock, DEVICE_LIST_URL)


async def test_reload_during_cancelled_poll(
    hass: HomeAssistant, config_entry: MockConfigEntry, blocked_refresh: asyncio.Event
) -> None:
    """Shutdown cancelling the background poll cannot release a concurrent reload."""
    reload_task = await _start_reload(hass, config_entry)
    stopping = asyncio.Event()
    hass.bus.async_listen_once(
        EVENT_HOMEASSISTANT_STOP, callback(lambda _: stopping.set())
    )
    with patch("homeassistant.core.STOPPING_STAGE_SHUTDOWN_TIMEOUT", -1):
        shutdown_task = asyncio.create_task(hass.async_stop())
        await asyncio.wait_for(stopping.wait(), 5)
        await asyncio.sleep(0)
        assert config_entry.state is config_entries.ConfigEntryState.UNLOAD_IN_PROGRESS
        assert not reload_task.done()
        blocked_refresh.set()
        await reload_task
        await shutdown_task


async def test_shutdown_during_poll(
    hass: HomeAssistant, blocked_refresh: asyncio.Event
) -> None:
    """Normal shutdown waits for the token write before stopping."""
    started = asyncio.Event()

    async def shutdown_started() -> None:
        started.set()

    hass.async_add_shutdown_job(HassJob(shutdown_started))
    task = asyncio.create_task(hass.async_stop())
    await asyncio.wait_for(started.wait(), 5)
    assert not task.done()
    blocked_refresh.set()
    await task


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
async def test_reauth_after_poll_retry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Start reauth when the API rejects the refreshed credentials during a poll."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    aioclient_mock.get(NOTIFICATIONS_URL, json={"data": []})
    aioclient_mock.get(DEVICE_LIST_URL, status=401)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls_to(aioclient_mock, DEVICE_LIST_URL)) == 2
    assert (
        hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["step_id"]
        == "reauth_confirm"
    )


@pytest.mark.usefixtures("device_list", "notifications_list")
@pytest.mark.parametrize("contents", ["{", "[]", '{"access_token": 42}'])
async def test_invalid_saved_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
    contents: str,
) -> None:
    """Replace an unreadable token format with a fresh login."""
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    await hass.async_add_executor_job(path.write_text, contents)
    token = {"access_token": encode_access_token(), "refresh_token": "new"}
    aioclient_mock.post(TOKEN_URL, json={"data": [token]})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["grant_type"] == "password"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == token


@pytest.mark.usefixtures("access_token")
async def test_device_list_rate_limit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Respect Retry-After for initial discovery."""
    aioclient_mock.get(
        DEVICE_LIST_URL,
        side_effect=sequence(
            {"status": 429, "headers": {"Retry-After": "120"}, "json": {}},
            {"json": {"data": [BRIDGE_DEVICE]}},
        ),
    )
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY

    freezer.tick(timedelta(seconds=119))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls_to(aioclient_mock, DEVICE_LIST_URL)) == 1

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls_to(aioclient_mock, DEVICE_LIST_URL)) >= 2
    assert config_entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
@pytest.mark.parametrize("username", ["a~b@example.com", "a..b@example.com"])
async def test_legacy_token_filename(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
    username: str,
) -> None:
    """Preserve the token cache path for valid legacy account names."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_USERNAME: username}
    )
    path = tmp_path / f"FLUME_TOKEN_FILE-{username}"
    saved = {"access_token": encode_access_token(), "refresh_token": "saved"}
    await hass.async_add_executor_job(path.write_text, json.dumps(saved))
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not calls_to(aioclient_mock, TOKEN_URL)


@pytest.mark.usefixtures("device_list", "notifications_list")
async def test_concurrent_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Usage and notifications polls share one rotated refresh token."""
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "data": [
                {
                    "access_token": encode_access_token(expires_in=600),
                    "refresh_token": "old",
                }
            ]
        },
    )
    hass.config.units = US_CUSTOMARY_SYSTEM
    value = 1.0
    query_url = f"https://api.flumewater.com/users/{USER_ID}/devices/1234/query"

    async def usage_response(
        method: str, url: URL, data: dict
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method,
            url,
            json={
                "data": [
                    {
                        query["request_id"]: [{"value": value}]
                        for query in data["queries"]
                    }
                ]
            },
        )

    aioclient_mock.post(query_url, side_effect=usage_response)
    aioclient_mock.get(NOTIFICATIONS_URL, json={"data": []})
    with patch(
        "homeassistant.components.flume.PLATFORMS",
        [Platform.BINARY_SENSOR, Platform.SENSOR],
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    replacement = {
        "access_token": encode_access_token(expires_in=24 * 3600),
        "refresh_token": "rotated",
    }
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    refreshing = asyncio.Event()
    release_refresh = asyncio.Event()

    async def delayed_refresh(
        method: str, url: URL, data: dict
    ) -> AiohttpClientMockResponse:
        refreshing.set()
        await asyncio.wait_for(release_refresh.wait(), 5)
        return AiohttpClientMockResponse(method, url, json={"data": [replacement]})

    notification = {
        "id": 22,
        "device_id": "1234",
        "user_id": USER_ID,
        "type": 16,
        "message": "High flow",
        "extra": {"event_rule_name": "High Flow Alert"},
    }

    current = "sensor.flume_sensor_sensor_location_current"
    alert = "binary_sensor.flume_sensor_sensor_location_high_flow"
    assert hass.states.is_state(current, "1.0")
    assert hass.states.is_state(alert, STATE_OFF)
    value = 2.0

    aioclient_mock.clear_requests()
    aioclient_mock.post(TOKEN_URL, side_effect=delayed_refresh)
    aioclient_mock.post(query_url, side_effect=usage_response)
    aioclient_mock.get(NOTIFICATIONS_URL, json={"data": [notification]})
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    try:
        await asyncio.wait_for(refreshing.wait(), 5)
    finally:
        release_refresh.set()

    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls_to(aioclient_mock, TOKEN_URL)) == 1
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["grant_type"] == "refresh_token"
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["refresh_token"] == "old"
    assert hass.states.is_state(current, "2.0")
    assert hass.states.is_state(alert, STATE_ON)
    for url in (query_url, NOTIFICATIONS_URL):
        (request,) = calls_to(aioclient_mock, url)
        assert request[3]["Authorization"] == f"Bearer {replacement['access_token']}"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement


@pytest.mark.parametrize("username", ["a/b", "a\\b", "a\0b"])
async def test_invalid_token_filename(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    username: str,
) -> None:
    """Reject token filename path separators and NUL before authentication."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_USERNAME: username}
    )
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert not hass.config_entries.flow.async_progress()
    assert not aioclient_mock.mock_calls


@pytest.mark.usefixtures("device_list", "notifications_list")
async def test_four_hour_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Reuse a four-hour token until the two-minute renewal window."""
    first = {
        "access_token": encode_access_token(expires_in=4 * 3600),
        "refresh_token": "first",
    }
    aioclient_mock.post(TOKEN_URL, json={"data": [first]})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(calls_to(aioclient_mock, TOKEN_URL)) == 1
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["grant_type"] == "password"
    initial_count = len(calls_to(aioclient_mock, NOTIFICATIONS_URL))
    for count, minutes in enumerate((5, 5, 222), start=1):
        freezer.tick(timedelta(minutes=minutes, seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(calls_to(aioclient_mock, NOTIFICATIONS_URL)) == initial_count + count
        assert (
            calls_to(aioclient_mock, NOTIFICATIONS_URL)[-1][3]["Authorization"]
            == f"Bearer {first['access_token']}"
        )
        assert len(calls_to(aioclient_mock, TOKEN_URL)) == 1

    replacement = {
        "access_token": encode_access_token(expires_in=4 * 3600),
        "refresh_token": "second",
    }
    aioclient_mock.clear_requests()
    aioclient_mock.get(NOTIFICATIONS_URL, json={"data": []})
    aioclient_mock.post(TOKEN_URL, json={"data": [replacement]})
    freezer.tick(timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls_to(aioclient_mock, TOKEN_URL)) == 1
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["grant_type"] == "refresh_token"
    assert calls_to(aioclient_mock, TOKEN_URL)[-1][2]["refresh_token"] == "first"
    assert (
        calls_to(aioclient_mock, NOTIFICATIONS_URL)[-1][3]["Authorization"]
        == f"Bearer {replacement['access_token']}"
    )
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
async def test_cancelled_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
) -> None:
    """Cancellation waits for initial discovery to save its single-use token."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    expired = {
        "access_token": encode_access_token(expires_in=30),
        "refresh_token": "old",
    }
    await hass.async_add_executor_job(path.write_text, json.dumps(expired))
    replacement = {"access_token": encode_access_token(), "refresh_token": "rotated"}
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_refresh(
        method: str, url: URL, data: dict
    ) -> AiohttpClientMockResponse:
        started.set()
        await asyncio.wait_for(release.wait(), 5)
        return AiohttpClientMockResponse(method, url, json={"data": [replacement]})

    aioclient_mock.clear_requests()
    aioclient_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    aioclient_mock.post(TOKEN_URL, side_effect=delayed_refresh)
    task = asyncio.create_task(hass.config_entries.async_setup(config_entry.entry_id))
    try:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert config_entry.state is config_entries.ConfigEntryState.SETUP_IN_PROGRESS
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement
    assert len(calls_to(aioclient_mock, TOKEN_URL)) == 1


async def test_unreadable_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tmp_path: Path,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Retry without replacing an inaccessible cache or requesting a password grant."""
    await hass.async_add_executor_job(
        (tmp_path / "FLUME_TOKEN_FILE-test-username").mkdir
    )
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY
    assert not aioclient_mock.mock_calls


@pytest.mark.usefixtures("access_token")
async def test_shutdown_prevents_new_polls(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A scheduled poll during shutdown cannot start a new token writer."""
    aioclient_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    before = len(calls_to(aioclient_mock, DEVICE_LIST_URL))

    async def poll_during_shutdown(_event: Event) -> None:
        freezer.tick(timedelta(hours=1, seconds=1))
        async_fire_time_changed(hass)
        await asyncio.sleep(0)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, poll_during_shutdown)
    await hass.async_stop()
    assert len(calls_to(aioclient_mock, DEVICE_LIST_URL)) == before
