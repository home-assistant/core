"""Test the flume init."""

from collections.abc import Generator
from datetime import timedelta
import json
from pathlib import Path
from threading import Event
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pyflumeng import Device
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from requests_mock.mocker import Mocker

from homeassistant import config_entries
from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import (
    BRIDGE_DEVICE,
    DEVICE_LIST_URL,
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


async def test_reload_during_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A reload waits for a delayed poll to rotate and persist the token."""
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
    await hass.async_block_till_done(wait_background_tasks=True)
    runtime = config_entry.runtime_data
    list_devices = runtime.client.list_devices
    wait_for_polls = runtime.async_wait_for_polls
    polling = Event()
    unloading = Event()

    def delayed_poll() -> list[Device]:
        polling.set()
        assert unloading.wait(timeout=5)
        return list_devices()

    async def unload() -> None:
        unloading.set()
        await wait_for_polls()

    token = encode_access_token()
    refresh = requests_mock.post(
        TOKEN_URL, json={"data": [{"access_token": token, "refresh_token": "rotated"}]}
    )
    with (
        patch.object(runtime.client, "list_devices", delayed_poll),
        patch.object(runtime, "async_wait_for_polls", unload),
    ):
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        assert await hass.async_add_executor_job(polling.wait, 5)
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
    assert refresh.last_request.json()["refresh_token"] == "old"
    assert devices.last_request.headers["Authorization"] == f"Bearer {token}"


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
