"""Test the flume init."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
import json
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from requests_mock.mocker import Mocker

from homeassistant import config_entries
from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import CONF_USERNAME, Platform
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError

from .conftest import (
    BRIDGE_DEVICE,
    DEVICE_LIST_URL,
    NOTIFICATIONS_URL,
    TOKEN_URL,
    USER_ID,
    encode_access_token,
)


@pytest.fixture(autouse=True)
def platforms_fixture() -> Generator[None]:
    """Return the platforms to be loaded for this test."""
    # Arbitrary platform to ensure notifications are loaded
    with patch("homeassistant.components.flume.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


@pytest.mark.usefixtures("access_token", "device_list")
async def test_setup_config_entry(
    hass: HomeAssistant,
    requests_mock: Mocker,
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
    requests_mock: Mocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test error handling for a timeout when listing devices."""
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("access_token", "device_list_unauthorized")
async def test_reauth_when_unauthorized(
    hass: HomeAssistant,
    requests_mock: Mocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test error handling for an authentication error when listing devices."""
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
async def test_list_notifications_service(
    hass: HomeAssistant,
    requests_mock: Mocker,
    config_entry: MockConfigEntry,
) -> None:
    """Test the list notifications service."""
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
    notifications = response.get("notifications")
    assert notifications
    assert len(notifications) == 1
    assert notifications[0].get("user_id") == USER_ID


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
async def test_list_notifications_service_config_entry_errors(
    hass: HomeAssistant,
    requests_mock: Mocker,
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
@pytest.mark.parametrize("rejected", [False, True])
async def test_saved_token_refresh(
    rejected: bool,
    hass: HomeAssistant,
    requests_mock: Mocker,
    config_entry: MockConfigEntry,
    tmp_path: Path,
) -> None:
    """Refresh the old PyFlume token once and reuse the replacement after reload."""
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    saved = {"access_token": encode_access_token(expires_in=60), "refresh_token": "old"}
    await hass.async_add_executor_job(path.write_text, json.dumps(saved))
    replacement = {"access_token": encode_access_token(), "refresh_token": "new"}
    responses = [{"json": {"data": [replacement]}}]
    if rejected:
        responses.insert(0, {"status_code": 400, "json": {"error": "invalid_grant"}})
    token_request = requests_mock.post(TOKEN_URL, responses)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert token_request.request_history[0].json()["grant_type"] == "refresh_token"
    assert token_request.request_history[0].json()["refresh_token"] == "old"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert token_request.call_count == (2 if rejected else 1)
    if rejected:
        assert token_request.last_request.json()["grant_type"] == "password"


@pytest.mark.parametrize("action", ["reload", "shutdown", "cancelled_reload"])
async def test_reload_during_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
    action: str,
) -> None:
    """A reload or shutdown waits for an HTTP refresh to persist the token."""
    devices = requests_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    requests_mock.post(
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
    unloading = asyncio.Event()
    release_refresh = Event()
    replacement = {
        "access_token": encode_access_token(expires_in=24 * 3600),
        "refresh_token": "rotated",
    }

    def delayed_refresh(_request: Any, _context: Any) -> dict:
        hass.loop.call_soon_threadsafe(refreshing.set)
        assert release_refresh.wait(timeout=5)
        return {"data": [replacement]}

    refresh = requests_mock.post(TOKEN_URL, json=delayed_refresh)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await asyncio.wait_for(refreshing.wait(), 5)

    if action == "cancelled_reload":
        tasks = [
            task
            for task in config_entry._background_tasks
            if not task.done() and task.get_name().endswith(" - refresh")
        ]
        assert len(tasks) == 1
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        assert len(config_entry.runtime_data._polls) == 1

    @callback
    def entry_state_changed() -> None:
        if config_entry.state is config_entries.ConfigEntryState.UNLOAD_IN_PROGRESS:
            unloading.set()

    if action == "shutdown":

        async def shutdown_started() -> None:
            unloading.set()

        hass.async_add_shutdown_job(HassJob(shutdown_started))
        task = asyncio.create_task(hass.async_stop())
    else:
        config_entry.async_on_state_change(entry_state_changed)
        task = asyncio.create_task(
            hass.config_entries.async_reload(config_entry.entry_id)
        )

    try:
        await asyncio.wait_for(unloading.wait(), 5)
        assert not task.done()
        if action == "shutdown":
            assert config_entry.runtime_data._stopped
            assert hass.is_running
    finally:
        release_refresh.set()
    await task
    if action != "shutdown":
        await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
    assert refresh.last_request.json()["refresh_token"] == "old"
    assert (
        devices.last_request.headers["Authorization"]
        == f"Bearer {replacement['access_token']}"
    )
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
async def test_reauth_after_poll_retry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Start reauth when the API rejects the refreshed credentials during a poll."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    devices = requests_mock.get(DEVICE_LIST_URL, status_code=401)
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert devices.call_count == 2
    assert (
        hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["step_id"]
        == "reauth_confirm"
    )


@pytest.mark.usefixtures("device_list", "notifications_list")
@pytest.mark.parametrize("contents", ["{", "[]", '{"access_token": 42}'])
async def test_invalid_saved_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    tmp_path: Path,
    contents: str,
) -> None:
    """Replace an unreadable token format with a fresh login."""
    path = tmp_path / "FLUME_TOKEN_FILE-test-username"
    await hass.async_add_executor_job(path.write_text, contents)
    token = {"access_token": encode_access_token(), "refresh_token": "new"}
    login = requests_mock.post(TOKEN_URL, json={"data": [token]})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert login.last_request.json()["grant_type"] == "password"
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == token


@pytest.mark.usefixtures("access_token")
async def test_device_list_rate_limit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Respect Retry-After for initial discovery."""
    devices = requests_mock.get(
        DEVICE_LIST_URL,
        [
            {"status_code": 429, "headers": {"Retry-After": "120"}, "json": {}},
            {"json": {"data": [BRIDGE_DEVICE]}},
        ],
    )
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY

    freezer.tick(timedelta(seconds=119))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert devices.call_count == 1

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert devices.call_count >= 2
    assert config_entry.state is config_entries.ConfigEntryState.LOADED


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
@pytest.mark.parametrize("username", ["a~b@example.com", "a..b@example.com"])
async def test_legacy_token_filename(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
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
    assert all(request.url != TOKEN_URL for request in requests_mock.request_history)


@pytest.mark.usefixtures("device_list", "notifications_list")
async def test_concurrent_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Usage and notifications polls share one rotated refresh token."""
    requests_mock.post(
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
    query_url = f"https://api.flumewater.com/users/{USER_ID}/devices/1234/query"

    def usage_response(request: Any, _context: Any) -> dict:
        return {
            "data": [
                {
                    query["request_id"]: [{"value": 1.0}]
                    for query in request.json()["queries"]
                }
            ]
        }

    requests_mock.post(query_url, json=usage_response)
    requests_mock.get(NOTIFICATIONS_URL, json={"data": []})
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
    release_refresh = Event()

    def delayed_refresh(_request: Any, _context: Any) -> dict:
        hass.loop.call_soon_threadsafe(refreshing.set)
        assert release_refresh.wait(timeout=5)
        return {"data": [replacement]}

    def check_token(request: Any) -> None:
        assert (
            request.headers["Authorization"] == f"Bearer {replacement['access_token']}"
        )
        assert json.loads(path.read_text()) == replacement

    def refreshed_usage(request: Any, context: Any) -> dict:
        check_token(request)
        return usage_response(request, context)

    def refreshed_notifications(request: Any, _context: Any) -> dict:
        check_token(request)
        return {"data": []}

    refresh = requests_mock.post(TOKEN_URL, json=delayed_refresh)
    usage = requests_mock.post(query_url, json=refreshed_usage)
    notifications = requests_mock.get(NOTIFICATIONS_URL, json=refreshed_notifications)
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    try:
        await asyncio.wait_for(refreshing.wait(), 5)
        assert len(config_entry.runtime_data._polls) == 2
    finally:
        release_refresh.set()

    await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
    assert refresh.last_request.json()["grant_type"] == "refresh_token"
    assert refresh.last_request.json()["refresh_token"] == "old"
    assert usage.call_count == 1
    assert notifications.call_count == 1
    assert json.loads(await hass.async_add_executor_job(path.read_text)) == replacement


@pytest.mark.parametrize("username", ["a/b", "a\\b", "a\0b"])
async def test_invalid_token_filename(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    username: str,
) -> None:
    """Reject token filename path separators and NUL before authentication."""
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_USERNAME: username}
    )
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert not requests_mock.request_history
