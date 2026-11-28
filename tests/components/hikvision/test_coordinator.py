"""Test the request handling of the Hikvision image settings coordinator."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
import threading
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyhik.image import ImageWriteResult
from pyhik.isapi import ISAPIAuthError, ISAPIConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.hikvision.coordinator import (
    SCAN_INTERVAL,
    async_stop_stream,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.setup import async_setup_component

from . import setup_integration

HLC_PATH = "HLC/enabled"


async def _wait_for_waiters(lock: asyncio.Lock, count: int) -> None:
    """Let the loop run until the lock has the given number of waiters.

    Many turns: what comes before can wait for a worker thread, which takes longer
    on a busy machine. No sleeps, so that it works with a frozen clock too.
    """
    for _ in range(100_000):
        if len(lock._waiters or ()) == count:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"{count} waiters expected, got {len(lock._waiters or ())}")


async def _wait_until(event: threading.Event) -> None:
    """Let the loop run until a worker thread has set the event.

    Not in a test that freezes the clock: the sleeps would never end.
    """
    for _ in range(500):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("The worker did not start")


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_queued_behind_the_unload_is_refused(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that gets its turn after the unload does not use the client.

    An action can be waiting for its turn while the entry is unloaded: stopping the
    polling does not stop it, and the client is closed by then.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator

    async with coordinator.lock:
        unload = hass.async_create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        await _wait_for_waiters(coordinator.lock, 1)
        write = hass.async_create_task(coordinator.async_set_setting(HLC_PATH, "false"))
        await _wait_for_waiters(coordinator.lock, 2)

    assert await unload
    with pytest.raises(HomeAssistantError) as err:
        await write
    assert err.value.translation_key == "image_settings_closed"
    mock_image_settings.set_image_setting.assert_not_called()
    mock_image_settings.close.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_refused_write_shows_what_was_switched_off_for_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the entity of a setting switched off to make room shows it at once.

    The camera refused the change itself, so no poll follows.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    hlc = "switch.front_camera_highlight_compensation"
    assert hass.states.get(hlc).state == STATE_ON
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, "badParameters", also_changed={"HLC/enabled": "false"}
    )

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_setting(
            "Exposure/OverexposeSuppress/enabled", "true"
        )

    assert hass.states.get(hlc).state == STATE_OFF


@pytest.mark.usefixtures("mock_hikcamera")
async def test_each_write_is_logged_with_what_the_camera_answered(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the debug log shows each write, then the camera's answer."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    caplog.set_level(logging.DEBUG, "homeassistant.components.hikvision")
    title = mock_config_entry.title

    await coordinator.async_set_setting(HLC_PATH, "false")
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, "badParameters", also_changed={"HLC/enabled": "false"}
    )
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_setting(
            "Exposure/OverexposeSuppress/enabled", "true"
        )

    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert f"{title}: setting {HLC_PATH} to false" in messages
    assert f"{title}: set {HLC_PATH} to false (status 200, ok)" in messages
    assert f"{title}: setting Exposure/OverexposeSuppress/enabled to true" in messages
    assert (
        f"{title}: not set Exposure/OverexposeSuppress/enabled to true "
        "(status 403, badParameters), also changed {'HLC/enabled': 'false'}"
    ) in messages


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_shows_its_value_before_the_poll_that_follows(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the entity shows the new value as soon as the camera took it.

    The poll that follows can be held back by the ones just before.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    hlc = "switch.front_camera_highlight_compensation"
    assert hass.states.get(hlc).state == STATE_ON

    with patch.object(coordinator, "async_request_refresh") as refresh:
        await coordinator.async_set_setting(HLC_PATH, "false")

    refresh.assert_awaited_once()
    assert hass.states.get(hlc).state == STATE_OFF


async def _unload_that_fails_after(
    hass: HomeAssistant, entry: MockConfigEntry, during: Callable[[], Awaitable[None]]
) -> None:
    """Unload the entry, run something while its platforms unload, then fail."""

    async def _unload_platforms(*args: object) -> None:
        await during()
        raise HomeAssistantError("boom")

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _unload_platforms
    ):
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.FAILED_UNLOAD


async def test_refreshes_after_a_rejected_poll_send_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the refreshes after a 401 do not send the rejected password again.

    The log says so, once.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    polls = mock_image_settings.get_image_values.call_count

    # The polling stops after a rejection; a refresh asked for by hand still comes.
    await async_setup_component(hass, "homeassistant", {})
    for _ in range(2):
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: "switch.front_camera_highlight_compensation"},
            blocking=True,
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_image_settings.get_image_values.call_count == polls
    assert isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert len(hass.config_entries.flow.async_progress()) == 1
    assert [
        record.getMessage()
        for record in caplog.records
        if "nothing more is sent" in record.getMessage()
    ] == [
        f"{mock_config_entry.title} rejected the username or password: nothing "
        "more is sent to it until it is reauthenticated"
    ]


async def test_the_stream_stopped_for_a_rejected_password_is_not_stopped_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the unload does not stop a stream a 401 has already stopped."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_hikcamera.return_value.disconnect.assert_called_once()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    mock_hikcamera.return_value.disconnect.assert_called_once()


async def _start_a_slow_stream_stop(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> tuple[threading.Event, list[int]]:
    """Have a poll's 401 start stopping the stream, and keep it stopping."""
    started = threading.Event()
    finish = threading.Event()
    stops: list[int] = []

    def _slow_disconnect() -> None:
        stops.append(1)
        started.set()
        finish.wait(5)

    mock_hikcamera.return_value.disconnect = _slow_disconnect
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_add_executor_job(started.wait, 5)
    return finish, stops


async def test_an_unload_during_a_stream_stop_shares_the_disconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test an unload that starts while a 401 stops the stream waits for that stop."""
    await setup_integration(hass, mock_config_entry)
    finish, stops = await _start_a_slow_stream_stop(
        hass, freezer, mock_hikcamera, mock_image_settings
    )

    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    for _ in range(10):
        await asyncio.sleep(0)
    finish.set()
    assert await unload
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(stops) == 1


async def test_home_assistant_stopping_during_a_stream_stop_shares_the_disconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the stop of Home Assistant waits for a stream stop already running."""
    await setup_integration(hass, mock_config_entry)
    finish, stops = await _start_a_slow_stream_stop(
        hass, freezer, mock_hikcamera, mock_image_settings
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    for _ in range(10):
        await asyncio.sleep(0)
    finish.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(stops) == 1


def _spy_on_executor_futures(
    hass: HomeAssistant, futures: list[asyncio.Future[Any]]
) -> Callable[..., asyncio.Future[Any]]:
    """Return an async_add_executor_job that keeps the futures it returns."""
    add_job = hass.async_add_executor_job

    def _add_job(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        future = add_job(target, *args)
        futures.append(future)
        return future

    return _add_job


def _executor_that_starts_nothing(
    queued: list[asyncio.Future[Any]],
) -> Callable[..., asyncio.Future[Any]]:
    """Return an async_add_executor_job whose jobs wait for a thread that never comes."""

    def _add_job(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        queued.append(future)
        return future

    return _add_job


async def test_a_cancelled_caller_does_not_start_the_stop_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a caller that is cancelled itself is not kept for another attempt."""
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.reset_mock()
    queued: list[asyncio.Future[Any]] = []

    with patch.object(
        hass, "async_add_executor_job", _executor_that_starts_nothing(queued)
    ):
        stop = hass.async_create_task(async_stop_stream(hass, data))
        for _ in range(10):
            await asyncio.sleep(0)
        stop.cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        # The stop it waits for is cancelled from within meanwhile.
        queued[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
    assert len(queued) == 1
    disconnect.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_close_cancelled_before_it_ran_is_still_owed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client only counts as closed once its close has run."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    close = mock_image_settings.close
    close.reset_mock()
    queued: list[asyncio.Future[Any]] = []

    with patch.object(
        hass, "async_add_executor_job", _executor_that_starts_nothing(queued)
    ):
        closing = hass.async_create_task(coordinator.async_close())
        for _ in range(10):
            await asyncio.sleep(0)
    assert queued
    for future in queued:
        future.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    close.assert_not_called()
    assert not coordinator.closed
    assert not coordinator.lock.locked()

    await coordinator.async_close()
    close.assert_called_once()
    assert coordinator.closed


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_rejected_while_home_assistant_stops_asks_for_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 of a write that ends while Home Assistant stops starts no reauth.

    Home Assistant's stop only stops the stream: the coordinator is not shut down.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    started = threading.Event()
    finish = threading.Event()

    def _rejected_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.set_image_setting = _rejected_write
    write = hass.async_create_task(coordinator.async_set_setting(HLC_PATH, "false"))
    await _wait_until(started)

    hass.set_state(CoreState.stopping)
    finish.set()
    with pytest.raises(HomeAssistantError):
        await write
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.set_state(CoreState.running)

    assert coordinator.credentials_rejected
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_poll_rejected_while_home_assistant_stops_asks_for_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 of a poll that ends while Home Assistant stops starts no reauth."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    started = threading.Event()
    finish = threading.Event()

    def _rejected_read() -> dict[str, str]:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.get_image_values = _rejected_read
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    # Not _wait_until(): its sleeps do not end while the clock is frozen.
    await hass.async_add_executor_job(started.wait, 5)

    hass.set_state(CoreState.stopping)
    finish.set()
    await hass.async_add_executor_job(time.sleep, 0.1)
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.set_state(CoreState.running)

    assert not isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_that_ends_while_home_assistant_stops_does_not_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that ends while Home Assistant stops asks for no refresh."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    polls = mock_image_settings.get_image_values.call_count
    started = threading.Event()
    finish = threading.Event()

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        return ImageWriteResult(True, 200, "ok")

    mock_image_settings.set_image_setting = _slow_write
    write = hass.async_create_task(coordinator.async_set_setting(HLC_PATH, "false"))
    await _wait_until(started)

    hass.set_state(CoreState.stopping)
    finish.set()
    await asyncio.wait([write])
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.set_state(CoreState.running)

    assert coordinator.data[HLC_PATH] == "false"
    assert mock_image_settings.get_image_values.call_count == polls


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_queued_while_home_assistant_stops_is_refused(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write waiting for the lock sends nothing once Home Assistant stops.

    The one already sent still ends, and shows what it changed.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    started = threading.Event()
    finish = threading.Event()
    sent: list[str] = []

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        sent.append(value)
        started.set()
        finish.wait(5)
        return ImageWriteResult(True, 200, "ok")

    mock_image_settings.set_image_setting = _slow_write
    first = hass.async_create_task(coordinator.async_set_setting(HLC_PATH, "false"))
    await _wait_until(started)
    queued = hass.async_create_task(coordinator.async_set_setting(HLC_PATH, "true"))
    await _wait_for_waiters(coordinator.lock, 1)

    hass.set_state(CoreState.stopping)
    finish.set()
    await first
    with pytest.raises(HomeAssistantError) as err:
        await queued
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.set_state(CoreState.running)

    assert err.value.translation_key == "image_settings_closed"
    assert sent == ["false"]
    assert coordinator.data[HLC_PATH] == "false"


async def test_a_failed_stream_stop_after_a_rejected_write_still_asks_for_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an error stopping the stream keeps the 401's error and its reauth.

    With polling disabled, nothing else would ask for new credentials.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    mock_hikcamera.return_value.disconnect.side_effect = RuntimeError("stuck")

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_setting(HLC_PATH, "false")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert err.value.translation_key == "invalid_auth"
    assert "Error stopping the event stream after rejected credentials" in caplog.text
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    # The unload stops the stream again, once it works.
    mock_hikcamera.return_value.disconnect.side_effect = None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_hikcamera.return_value.disconnect.call_count == 2


@pytest.mark.parametrize("sub_status", ["HLCMutexWDROrDehaze", "WDROrDehazeMutexHLC"])
@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_conflict_on_another_setting_shows_the_cameras_code(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    sub_status: str,
) -> None:
    """Test the conflict messages are only used for the settings in the conflict.

    A write to anything else did not turn highlight compensation, WDR or defog on.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, sub_status
    )

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_setting("Color/brightnessLevel", "60")

    assert err.value.translation_key == "image_setting_refused"
    assert err.value.translation_placeholders == {"code": sub_status}


@pytest.mark.parametrize(
    ("path", "value", "sub_status", "key"),
    [
        # Turning highlight compensation on while WDR or defog is on, in any
        # spelling of the path or the value.
        ("HLC/enabled", "true", "WDROrDehazeMutexHLC", "image_setting_conflict_wdr"),
        ("hlc/HLCMode", "open", "WDROrDehazeMutexHLC", "image_setting_conflict_wdr"),
        # Turning WDR or defog on while highlight compensation is on.
        ("WDR/mode", "open", "HLCMutexWDROrDehaze", "image_setting_conflict_hlc"),
        ("WDR/mode", "auto", "HLCMutexWDROrDehaze", "image_setting_conflict_hlc"),
        (
            "Dehaze/DehazeMode",
            "OPEN",
            "HLCMutexWDROrDehaze",
            "image_setting_conflict_hlc",
        ),
        # Turning one off: the message would tell to turn something off first.
        ("HLC/enabled", "false", "WDROrDehazeMutexHLC", "image_setting_refused"),
        ("WDR/mode", "close", "HLCMutexWDROrDehaze", "image_setting_refused"),
        # Firmware that sends the code of the other side: the message follows the
        # setting that was turned on.
        ("WDR/mode", "open", "WDROrDehazeMutexHLC", "image_setting_conflict_hlc"),
        ("HLC/enabled", "true", "HLCMutexWDROrDehaze", "image_setting_conflict_wdr"),
        # Another conflict code says nothing about these two.
        ("HLC/enabled", "true", "otherMutex", "image_setting_refused"),
    ],
)
@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_conflict_message_fits_the_setting_and_its_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    path: str,
    value: str,
    sub_status: str,
    key: str,
) -> None:
    """Test the conflict messages are only used for the write they describe.

    Each code says which side was being turned on. Anything else gets the
    camera's code.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, sub_status
    )

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_setting(path, value)

    assert err.value.translation_key == key


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_conflict_whose_blocker_was_switched_off_shows_the_cameras_code(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a refusal after the camera switched the blocker off is not about it.

    Telling to turn WDR off first would be wrong: it is off already.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, "WDROrDehazeMutexHLC", also_changed={"WDR/mode": "close"}
    )

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_setting("HLC/enabled", "true")

    assert err.value.translation_key == "image_setting_refused"


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_refused_write_after_a_failed_poll_keeps_the_entities_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test what a refused write switched off does not count as a successful poll.

    Only those values are known: the others are stale since the poll failed.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    mock_image_settings.get_image_values.side_effect = ISAPIConnectionError("timeout")
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not coordinator.last_update_success
    assert (
        hass.states.get("switch.front_camera_highlight_compensation").state
        == STATE_UNAVAILABLE
    )
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, "badParameters", also_changed={"HLC/enabled": "false"}
    )

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_setting(
            "Exposure/OverexposeSuppress/enabled", "true"
        )
    await hass.async_block_till_done()

    assert coordinator.data["HLC/enabled"] == "false"
    assert not coordinator.last_update_success
    assert (
        hass.states.get("switch.front_camera_highlight_compensation").state
        == STATE_UNAVAILABLE
    )


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_after_a_failed_poll_waits_for_a_poll_to_be_available(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that worked does not count as a successful poll either.

    Only what it changed is known. The refresh that follows it makes the entities
    available again, once a poll works.
    """
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.image_coordinator
    values = dict(mock_image_settings.get_image_values.return_value)
    mock_image_settings.get_image_values.side_effect = ISAPIConnectionError("timeout")
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        hass.states.get("switch.front_camera_highlight_compensation").state
        == STATE_UNAVAILABLE
    )

    # What the write itself leaves, before the refresh that follows it.
    with patch.object(coordinator, "async_request_refresh", AsyncMock()) as refresh:
        await coordinator.async_set_setting("HLC/enabled", "false")
        await hass.async_block_till_done()
    refresh.assert_called_once()

    assert coordinator.data["HLC/enabled"] == "false"
    assert not coordinator.last_update_success
    assert (
        hass.states.get("switch.front_camera_highlight_compensation").state
        == STATE_UNAVAILABLE
    )

    # The camera answers again.
    mock_image_settings.get_image_values.side_effect = None
    mock_image_settings.get_image_values.return_value = {
        **values,
        "HLC/enabled": "false",
    }
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success
    assert hass.states.get("switch.front_camera_highlight_compensation").state == "off"
