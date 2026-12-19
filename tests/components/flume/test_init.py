"""Test the flume init."""

from collections.abc import Generator
from datetime import timedelta
from threading import Condition, Event
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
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
    NOTIFICATIONS_URL,
    REFRESH_TOKEN,
    SENSOR_DEVICE,
    TOKEN_URL,
    USER_ID,
    encode_access_token,
)


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Keep cached Flume tokens isolated between tests."""
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
def platforms(request: pytest.FixtureRequest) -> Generator[None]:
    """Load binary sensors unless the test also needs usage polling."""
    with patch(
        "homeassistant.components.flume.PLATFORMS",
        getattr(request, "param", [Platform.BINARY_SENSOR]),
    ):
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


@pytest.mark.usefixtures("access_token", "device_list", "notifications_list")
@pytest.mark.parametrize(
    "platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]], indirect=True
)
async def test_short_lived_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Overlapping usage and notification polls share a single token refresh."""
    values = {
        key: [{"value": 1}]
        for key in (
            "current_interval",
            "today",
            "month_to_date",
            "week_to_date",
            "last_60_min",
            "last_24_hrs",
            "last_30_days",
        )
    }
    usage = requests_mock.post(
        f"https://api.flumetech.com/users/{USER_ID}/devices/{SENSOR_DEVICE['id']}/query",
        json={"data": [values]},
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    freezer.tick(timedelta(hours=3, minutes=52))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert usage.called
    assert sum(req.url == TOKEN_URL for req in requests_mock.request_history) == 1

    freezer.tick(timedelta(minutes=6))
    notifications = requests_mock.get(NOTIFICATIONS_URL, json={"data": []})
    access_token = encode_access_token()
    refresh = requests_mock.post(
        TOKEN_URL,
        json={"data": [{"access_token": access_token, "refresh_token": "rotated"}]},
    )
    auth = config_entry.runtime_data.auth
    verify_token = auth.verify_token
    refresh_token = auth.refresh_token
    polls = Condition()

    def verify() -> None:
        """Signal that a scheduled poll reached the expiry check."""
        with polls:
            polls.notify_all()
        verify_token()

    def refresh_once() -> None:
        """Keep the first refresh in progress until the other poll arrives."""
        with polls:
            assert polls.wait_for(lambda: check.call_count >= 2, timeout=5)
        refresh_token()

    with (
        patch.object(auth, "verify_token", side_effect=verify) as check,
        patch.object(auth, "refresh_token", side_effect=refresh_once),
    ):
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert refresh.call_count == 1
    assert refresh.last_request.json()["refresh_token"] == REFRESH_TOKEN
    assert (
        notifications.last_request.headers["Authorization"] == f"Bearer {access_token}"
    )
    assert usage.last_request.headers["Authorization"] == f"Bearer {access_token}"

    freezer.tick(timedelta(hours=4))
    second_refresh = requests_mock.post(
        TOKEN_URL,
        json={
            "data": [{"access_token": encode_access_token(), "refresh_token": "next"}]
        },
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert second_refresh.call_count == 1
    assert second_refresh.last_request.json()["refresh_token"] == "rotated"


async def test_cached_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A bridge-only account refreshes on connection polls and reuses the cache."""
    devices = requests_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    login = requests_mock.post(
        TOKEN_URL,
        json={
            "data": [
                {"access_token": encode_access_token(), "refresh_token": REFRESH_TOKEN}
            ]
        },
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert login.call_count == 1

    freezer.tick(timedelta(hours=3, minutes=58))
    token = encode_access_token()
    refresh = requests_mock.post(
        TOKEN_URL,
        json={"data": [{"access_token": token, "refresh_token": "rotated"}]},
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
    assert refresh.last_request.json()["refresh_token"] == REFRESH_TOKEN
    assert devices.last_request.headers["Authorization"] == f"Bearer {token}"

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
    assert devices.last_request.headers["Authorization"] == f"Bearer {token}"

    freezer.tick(timedelta(hours=3, minutes=58))
    new_token = encode_access_token()
    next_refresh = requests_mock.post(
        TOKEN_URL,
        json={"data": [{"access_token": new_token, "refresh_token": "next"}]},
    )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert next_refresh.call_count == 1
    assert next_refresh.last_request.json()["refresh_token"] == "rotated"
    assert devices.last_request.headers["Authorization"] == f"Bearer {new_token}"


async def _setup_bridge(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Set up a bridge with a cached token at the refresh boundary."""
    requests_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    requests_mock.post(
        TOKEN_URL,
        json={
            "data": [
                {"access_token": encode_access_token(), "refresh_token": REFRESH_TOKEN}
            ]
        },
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(timedelta(hours=3, minutes=58))


async def test_reload_during_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Reload waits for an in-flight refresh to write its single-use token."""
    await _setup_bridge(hass, config_entry, requests_mock, freezer)
    devices = requests_mock.get(DEVICE_LIST_URL, json={"data": [BRIDGE_DEVICE]})
    auth = config_entry.runtime_data.auth
    write_token = auth.write_token_file
    stop = auth.stop_refreshing
    refreshing = Event()
    unloading = Event()

    def delayed_write() -> None:
        """Keep the old token on disk until unload begins."""
        refreshing.set()
        assert unloading.wait(timeout=5)
        write_token()

    def stop_refreshing() -> None:
        """Let the executor finish writing as the entry unloads."""
        unloading.set()
        stop()

    token = encode_access_token()
    refresh = requests_mock.post(
        TOKEN_URL,
        json={"data": [{"access_token": token, "refresh_token": "rotated"}]},
    )
    with (
        patch.object(auth, "write_token_file", delayed_write),
        patch.object(auth, "stop_refreshing", stop_refreshing),
    ):
        async_fire_time_changed(hass)
        assert await hass.async_add_executor_job(refreshing.wait, 5)
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
    assert devices.last_request.headers["Authorization"] == f"Bearer {token}"


async def test_reload_before_expiry_check(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    requests_mock: Mocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A delayed poll from the unloaded entry must not reuse the refresh token."""
    await _setup_bridge(hass, config_entry, requests_mock, freezer)
    auth = config_entry.runtime_data.auth
    verify_token = auth.verify_token
    paused = Event()
    resume = Event()
    finished = Event()

    def delayed_check() -> None:
        """Keep the old executor thread alive until the new entry has loaded."""
        paused.set()
        assert resume.wait(timeout=5)
        verify_token()
        finished.set()

    token = encode_access_token()
    refresh = requests_mock.post(
        TOKEN_URL,
        json={"data": [{"access_token": token, "refresh_token": "rotated"}]},
    )
    with patch.object(auth, "verify_token", delayed_check):
        async_fire_time_changed(hass)
        try:
            assert await hass.async_add_executor_job(paused.wait, 5)
            assert await hass.config_entries.async_reload(config_entry.entry_id)
            assert refresh.call_count == 1
            assert refresh.last_request.json()["refresh_token"] == REFRESH_TOKEN
        finally:
            resume.set()
        assert await hass.async_add_executor_job(finished.wait, 5)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.call_count == 1
