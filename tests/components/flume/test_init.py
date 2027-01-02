"""Test the flume init."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyflumeng import FlumeAuthError, FlumeRateLimitError, Notification
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant import config_entries
from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import CONF_TOKEN, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HassJob, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import CREDENTIALS, NOTIFICATION, TOKEN


@pytest.fixture(autouse=True)
def platforms_fixture() -> Generator[None]:
    """Return the platforms to be loaded for this test."""
    # Arbitrary platform to ensure notifications are loaded
    with patch("homeassistant.components.flume.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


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


async def test_device_list_timeout(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test error handling for a timeout when listing devices."""
    mock_client.list_devices.side_effect = TimeoutError()
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY


async def test_reauth_when_unauthorized(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test error handling for an authentication error when listing devices."""
    mock_client.list_devices.side_effect = FlumeAuthError()
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is config_entries.ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_list_notifications_service(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Return the coordinator's cached notifications in the original order."""
    expected = [{**NOTIFICATION, "id": i} for i in range(1, 51)]
    mock_client.list_notifications.return_value = [
        Notification(item) for item in expected
    ]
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
    mock_client.list_notifications.assert_awaited_once_with(
        read=None, sort_direction="ASC", limit=50
    )
    assert response == {"notifications": expected}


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


@pytest.mark.parametrize(
    ("cached", "expected"),
    [
        pytest.param(TOKEN, TOKEN, id="saved"),
        pytest.param({}, None, id="missing"),
        pytest.param(HomeAssistantError(), None, id="unreadable"),
    ],
)
async def test_migrate_token(
    hass: HomeAssistant,
    mock_auth: MagicMock,
    cached: dict | HomeAssistantError,
    expected: dict | None,
) -> None:
    """Read the legacy cache once and reuse rotated credentials on reload."""
    entry = MockConfigEntry(domain=DOMAIN, data=CREDENTIALS, minor_version=1)
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.flume.load_json_object", side_effect=[cached]
    ) as load:
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert entry.minor_version == 2
        assert mock_auth.call_args.kwargs["flume_token"] == expected
        save = mock_auth.call_args.kwargs["on_token_change"]
        await save({"access_token": "first"})
        rotated = {"access_token": "new", "refresh_token": "next"}
        await save(rotated)
        assert entry.data == {**CREDENTIALS, CONF_TOKEN: rotated}
        assert await hass.config_entries.async_reload(entry.entry_id)
        assert mock_auth.call_args.kwargs["flume_token"] == rotated
        load.assert_called_once_with(hass.config.path("FLUME_TOKEN_FILE-test-username"))


async def test_device_list_rate_limit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Respect Retry-After for initial discovery."""
    mock_client.list_devices.side_effect = FlumeRateLimitError(
        "Rate limited", MagicMock(headers={"Retry-After": "120"})
    )
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is config_entries.ConfigEntryState.SETUP_RETRY

    mock_client.list_devices.side_effect = None
    freezer.tick(timedelta(seconds=119))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_client.list_devices.assert_awaited_once()

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_client.list_devices.await_count >= 2
    assert config_entry.state is config_entries.ConfigEntryState.LOADED


ROTATED_TOKEN = {"access_token": "replacement", "refresh_token": "rotated"}


@pytest.fixture
async def blocked_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_auth: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> AsyncGenerator[asyncio.Event]:
    """Hold a scheduled poll until the lifecycle transition starts."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    save = mock_auth.call_args.kwargs["on_token_change"]
    refreshing = asyncio.Event()
    release = asyncio.Event()

    async def delayed_poll() -> list:
        mock_client.list_devices.side_effect = None
        refreshing.set()
        await asyncio.wait_for(release.wait(), 5)
        await save(ROTATED_TOKEN)
        return mock_client.list_devices.return_value

    mock_client.list_devices.side_effect = delayed_poll
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await asyncio.wait_for(refreshing.wait(), 5)
    try:
        yield release
    finally:
        release.set()
    assert config_entry.data[CONF_TOKEN] == ROTATED_TOKEN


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
    mock_auth: MagicMock,
) -> None:
    """Reload reads the rotated token once the old poll finishes."""
    reload_task = await _start_reload(hass, config_entry)
    blocked_refresh.set()
    assert await reload_task
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_auth.call_args.kwargs["flume_token"] == ROTATED_TOKEN


@pytest.fixture
def bridge_only(mock_client: MagicMock) -> None:
    """Use one connection sensor so the first timed refresh is a scheduled poll."""
    mock_client.list_devices.return_value = mock_client.list_devices.return_value[:1]


@pytest.mark.usefixtures("bridge_only")
async def test_shutdown_during_poll(
    hass: HomeAssistant, blocked_refresh: asyncio.Event
) -> None:
    """Normal shutdown waits for the token update before stopping."""
    started = asyncio.Event()

    async def shutdown_started() -> None:
        started.set()

    hass.async_add_shutdown_job(HassJob(shutdown_started))
    task = asyncio.create_task(hass.async_stop())
    await asyncio.wait_for(started.wait(), 5)
    assert not task.done()
    blocked_refresh.set()
    await task


async def test_reauth_after_poll_retry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Start reauth when the API rejects the refreshed credentials during a poll."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.list_devices.side_effect = FlumeAuthError()
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["step_id"]
        == "reauth_confirm"
    )


async def test_shutdown_prevents_new_polls(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A scheduled poll during shutdown cannot start a new token writer."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    before = mock_client.list_devices.await_count

    async def poll_during_shutdown(_event: Event) -> None:
        freezer.tick(timedelta(hours=1, seconds=1))
        async_fire_time_changed(hass)
        await asyncio.sleep(0)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, poll_during_shutdown)
    await hass.async_stop()
    assert mock_client.list_devices.await_count == before
