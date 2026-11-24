"""Test the request handling of the Hikvision image settings coordinator."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
import contextlib
from contextlib import contextmanager
from datetime import timedelta
import logging
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyhik.image import ImageWriteResult
from pyhik.isapi import ISAPIAuthError, ISAPIConnectionError, ISAPINotSupportedError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from homeassistant.components.camera import async_get_image
from homeassistant.components.hikvision import (
    EVENT_PLATFORMS,
    async_retire_replaced_connection,
)
from homeassistant.components.hikvision.const import DOMAIN, EVENT_IMAGE_SETTING_CHANGED
from homeassistant.components.hikvision.coordinator import (
    SCAN_INTERVAL,
    STOP_RETRY_INTERVAL,
    HikvisionImageCoordinator,
    async_stop_later,
    async_stop_stream,
)
from homeassistant.components.hikvision.tasks import async_run_to_end
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component

from . import setup_integration

HLC_PATH = "HLC/enabled"
HLC = "switch.front_camera_highlight_compensation"


async def _turns() -> None:
    """Let the tasks started run up to where they wait, as for a request running.

    No sleeps, so that it works with a frozen clock too.
    """
    for _ in range(100):
        await asyncio.sleep(0)


def _write(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    coordinator: HikvisionImageCoordinator,
) -> asyncio.Task[Any]:
    """Start a write of a setting, as switching it off does."""
    return hass.async_create_task(
        hass.services.async_call(
            "switch", "turn_off", {ATTR_ENTITY_ID: HLC}, blocking=True
        )
    )


def _switch(hass: HomeAssistant, service: str) -> asyncio.Task[Any]:
    """Start an action on the highlight compensation switch."""
    return hass.async_create_task(
        hass.services.async_call(
            "switch", service, {ATTR_ENTITY_ID: HLC}, blocking=True
        )
    )


@pytest.fixture
async def update_service(hass: HomeAssistant) -> None:
    """Set up the service that updates entities, which a poll is started with."""
    assert await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})


def _poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    coordinator: HikvisionImageCoordinator,
) -> asyncio.Task[Any]:
    """Start a poll of the settings, as updating an entity does."""
    return hass.async_create_task(
        hass.services.async_call(
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {ATTR_ENTITY_ID: HLC},
            blocking=True,
        )
    )


async def _wait_until(event: threading.Event) -> None:
    """Wait until a worker thread has set the event, also with a frozen clock."""
    assert await asyncio.get_running_loop().run_in_executor(None, event.wait, 5)


async def test_a_write_queued_behind_the_unload_is_refused(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that gets its turn after the unload does not use the client.

    An action can be waiting for its turn while the entry is unloaded: stopping the
    polling does not stop it, and the client is closed by then.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _slow_poll() -> dict[str, str]:
        started.set()
        finish.wait(5)
        return {}

    # A poll is running: the unload, then the write, wait for it.
    mock_image_settings.get_image_values.side_effect = _slow_poll
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    stopped = threading.Event()
    mock_hikcamera.return_value.disconnect.side_effect = stopped.set
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    # The unload closes the client once it stopped the stream.
    await _wait_until(stopped)
    await _turns()
    # Through the coordinator: the switch is gone by then, and its action may have
    # been waiting for its turn since before.
    write = hass.async_create_task(coordinator.async_set_setting(HLC_PATH, "false"))
    await _turns()
    finish.set()

    assert await unload
    with pytest.raises(HomeAssistantError) as err:
        await write
    await hass.async_block_till_done(wait_background_tasks=True)
    assert err.value.translation_key == "image_settings_closed"
    mock_image_settings.set_image_setting.assert_not_called()
    mock_image_settings.close.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_cancelled_write_keeps_the_client_until_the_request_ends(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the lock is held until a cancelled write has really ended.

    The request runs in a worker thread that cannot be stopped: another request,
    or the unload closing the client, must not use the client at the same time.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        return ImageWriteResult(True, 200, "ok")

    mock_image_settings.set_image_setting = _slow_write
    write = _write(hass, freezer, coordinator)
    await _wait_until(started)

    write.cancel()
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    await _turns()
    # Still running: the client is not closed under it.
    assert not write.done()
    mock_image_settings.close.assert_not_called()

    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await write
    assert await unload
    mock_image_settings.close.assert_called_once()


async def test_a_cancelled_write_that_gets_a_401_still_rejects_the_password(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 is dealt with even when the action that sent it was cancelled.

    Otherwise the requests waiting for their turn, and the event stream, would keep
    sending the rejected password, which can lock the account.
    """
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    finish = threading.Event()
    writes: list[str] = []

    def _rejected_write(path: str, value: str) -> ImageWriteResult:
        writes.append(value)
        if len(writes) > 1:
            # Would be accepted: only the first one finds the password rejected.
            return ImageWriteResult(True, 200, "ok")
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.set_image_setting = _rejected_write
    write = _switch(hass, "turn_off")
    await _wait_until(started)
    # Another action waits for its turn.
    queued = _switch(hass, "turn_on")
    await _turns()

    write.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await write
    with pytest.raises(HomeAssistantError) as err:
        await queued
    await hass.async_block_till_done(wait_background_tasks=True)

    assert err.value.translation_key == "invalid_auth"
    assert writes == ["false"]
    # Nothing more is sent: the entities are unavailable until reauthenticated.
    assert hass.states.get(HLC).state == STATE_UNAVAILABLE
    mock_hikcamera.return_value.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize(("status", "rejected"), [(401, True), (403, False)])
@pytest.mark.usefixtures("mock_image_settings")
async def test_a_cancelled_download_that_gets_a_401_still_rejects_the_password(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    status: int,
    rejected: bool,
) -> None:
    """Test a 401 to a diagnostics request is dealt with though it was cancelled.

    A 403 only refuses that request: the password is not rejected.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _rejected_read() -> str:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Refused", status)

    request = hass.async_create_task(
        coordinator.async_diagnostics_request(_rejected_read)
    )
    await _wait_until(started)
    request.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.credentials_rejected is rejected
    assert mock_hikcamera.return_value.disconnect.call_count == int(rejected)
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH] * rejected


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_download_the_executor_starts_after_the_stream_is_refused_is_not_sent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a request already handed to a busy executor is not sent once refused.

    The download checked the password before handing the request over; the stream
    had it rejected before the executor started it.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    refused: list[asyncio.Task] = []
    # Once: the refusal's own stop of the stream is run to its end too.
    rejections = [coordinator.async_stream_rejected]

    async def _refused_while_queued(*args: Any, **kwargs: Any) -> Any:
        pending = list(rejections)
        rejections.clear()
        refused.extend(hass.async_create_task(reject()) for reject in pending)
        return await async_run_to_end(*args, **kwargs)

    with (
        patch(
            "homeassistant.components.hikvision.coordinator.async_run_to_end",
            _refused_while_queued,
        ),
        pytest.raises(ISAPIAuthError),
    ):
        await coordinator.async_diagnostics_request(
            mock_image_settings.request_raw, "GET", "/ISAPI/System/deviceInfo"
        )
    await asyncio.gather(*refused)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.request_raw.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera", "update_service")
async def test_a_write_waiting_when_the_stream_is_refused_is_not_sent(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that gets its turn after the stream had the password refused.

    It was waiting before the refusal: it must not send the password again.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _slow_poll() -> dict[str, str]:
        started.set()
        finish.wait(5)
        return {}

    # A poll is running: the write, then the refusal, wait for it.
    mock_image_settings.get_image_values.side_effect = _slow_poll
    poll = _poll(hass, freezer, coordinator)
    assert await hass.async_add_executor_job(started.wait, 5)
    write = _write(hass, freezer, coordinator)
    await _turns()
    refused = hass.async_create_task(coordinator.async_stream_rejected())
    await _turns()
    finish.set()

    with pytest.raises(HomeAssistantError) as err:
        await write
    await refused
    await poll
    await hass.async_block_till_done(wait_background_tasks=True)

    assert err.value.translation_key == "invalid_auth"
    mock_image_settings.set_image_setting.assert_not_called()


@pytest.mark.usefixtures("mock_image_settings")
async def test_a_refused_stream_stops_before_a_running_request_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the event stream stops at once, while a poll or a write holds the client.

    Its retries would go on sending the rejected password until the request ends,
    and can lock the account.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.reset_mock()

    async with coordinator.lock:
        refused = hass.async_create_task(coordinator.async_stream_rejected())
        # The disconnect runs in a worker.
        async with asyncio.timeout(5):
            while not disconnect.called:
                await asyncio.sleep(0.01)
    await refused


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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    caplog.set_level(logging.DEBUG, "homeassistant.components.hikvision")
    title = mock_config_entry.title

    await _switch(hass, "turn_off")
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
    hlc = "switch.front_camera_highlight_compensation"
    assert hass.states.get(hlc).state == STATE_ON
    values = mock_image_settings.get_image_values.return_value
    started = threading.Event()
    release = threading.Event()

    def _held_read(*args: Any, **kwargs: Any) -> dict[str, str]:
        started.set()
        release.wait(5)
        return {**values, HLC_PATH: "false"}

    mock_image_settings.get_image_values.side_effect = _held_read
    action = hass.async_create_task(
        hass.services.async_call(
            "switch", "turn_off", {ATTR_ENTITY_ID: hlc}, blocking=True
        )
    )
    assert await hass.async_add_executor_job(started.wait, 5)
    shown = hass.states.get(hlc).state
    release.set()
    await action

    assert shown == STATE_OFF
    assert hass.states.get(hlc).state == STATE_OFF


async def test_a_write_rejected_during_a_reload_does_not_ask_for_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 of a write that ends once shutdown has started starts no reauth.

    The reload may be the one that saved the corrected credentials. The rejection
    is still recorded, so nothing queued sends the old password again.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _rejected_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.set_image_setting = _rejected_write
    write = _switch(hass, "turn_off")
    await hass.async_add_executor_job(started.wait, 5)

    await coordinator.async_shutdown()
    finish.set()
    with pytest.raises(HomeAssistantError) as err:
        await write
    await hass.async_block_till_done(wait_background_tasks=True)

    assert err.value.translation_key == "invalid_auth"
    assert coordinator.credentials_rejected
    assert not hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.disconnect.assert_not_called()


async def test_a_poll_rejected_during_a_reload_does_not_ask_for_credentials(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 of a poll that ends once shutdown has started starts no reauth."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _rejected_read() -> dict[str, str]:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.get_image_values = _rejected_read
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_add_executor_job(started.wait, 5)

    await coordinator.async_shutdown()
    finish.set()
    await hass.async_add_executor_job(time.sleep, 0.1)
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.credentials_rejected
    assert not isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert not hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.disconnect.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_rejected_while_the_platforms_unload_does_not_ask_for_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 that comes while the unload waits for the platforms starts no reauth.

    The polling is only shut down after that, so the unload marks the coordinator
    first.
    """
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    finish = threading.Event()

    def _rejected_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.set_image_setting = _rejected_write
    write = _switch(hass, "turn_off")
    await hass.async_add_executor_job(started.wait, 5)
    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def _unload_platforms(*args: object) -> None:
        # The write ends while the platforms are being unloaded.
        finish.set()
        with pytest.raises(HomeAssistantError):
            await write
        await unload_platforms(*args)

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _unload_platforms
    ):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_failed_unload_still_asks_for_credentials_later(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test an unload that fails leaves the entry dealing with a 401 as before."""
    await setup_integration(hass, mock_config_entry)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD

    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    with pytest.raises(HomeAssistantError):
        await _switch(hass, "turn_off")
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_poll_queued_behind_a_rejected_write_during_shutdown_is_skipped(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a poll that gets its turn after shutdown began sends nothing.

    A write before it got a 401: the poll must not raise ConfigEntryAuthFailed,
    which would start a reauthentication while the entry reloads.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _rejected_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.set_image_setting = _rejected_write
    polls = mock_image_settings.get_image_values.call_count
    write = _switch(hass, "turn_off")
    await hass.async_add_executor_job(started.wait, 5)
    # A poll waits for its turn behind the write.
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await _turns()

    await coordinator.async_shutdown()
    finish.set()
    with pytest.raises(HomeAssistantError):
        await write
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_image_settings.get_image_values.call_count == polls
    assert not isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert not hass.config_entries.flow.async_progress()


async def test_a_poll_rejected_as_the_unload_begins_does_not_ask_for_credentials(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 whose stream stop overlaps the start of an unload starts no reauth."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    def _unload_begins() -> None:
        coordinator.unloading = True

    mock_hikcamera.return_value.disconnect.side_effect = _unload_begins
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert not isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert not hass.config_entries.flow.async_progress()


async def test_a_write_rejected_as_the_unload_begins_does_not_ask_for_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write's 401 whose stream stop overlaps an unload starts no reauth."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    def _unload_begins() -> None:
        coordinator.unloading = True

    mock_hikcamera.return_value.disconnect.side_effect = _unload_begins
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "turn_off")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert err.value.translation_key == "invalid_auth"
    assert coordinator.credentials_rejected
    assert not hass.config_entries.flow.async_progress()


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


@pytest.mark.usefixtures("update_service")
@pytest.mark.parametrize(
    ("method", "start"),
    [("set_image_setting", _write), ("get_image_values", _poll)],
    ids=["write", "poll"],
)
async def test_a_rejection_deferred_by_a_failed_unload_is_dealt_with(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    method: str,
    start: Callable[
        [HomeAssistant, FrozenDateTimeFactory, HikvisionImageCoordinator],
        asyncio.Task[Any],
    ],
) -> None:
    """Test a 401 that came while the entry was unloading is dealt with if it stays.

    The stream would otherwise keep sending the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _rejected(*args: object) -> None:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    # The request is running when the unload begins.
    setattr(mock_image_settings, method, _rejected)
    request = start(hass, freezer, coordinator)
    await hass.async_add_executor_job(started.wait, 5)

    async def _rejected_while_unloading() -> None:
        finish.set()
        await asyncio.gather(request, return_exceptions=True)
        assert coordinator.credentials_rejected
        # Only recorded so far.
        mock_hikcamera.return_value.disconnect.assert_not_called()
        assert not hass.config_entries.flow.async_progress()

    await _unload_that_fails_after(hass, mock_config_entry, _rejected_while_unloading)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_deferred_rejection_of_replaced_credentials_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test no reauthentication is asked for credentials that were replaced.

    The old stream is still stopped: the reload that would apply the new ones
    failed with the unload, so nothing else replaces it, and it would keep
    sending the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected_and_replaced() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "corrected"},
        )

    await _unload_that_fails_after(hass, mock_config_entry, _rejected_and_replaced)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert not hass.config_entries.flow.async_progress()

    # A refresh afterwards sends nothing, and does not ask for credentials either.
    polls = mock_image_settings.get_image_values.call_count
    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {ATTR_ENTITY_ID: "switch.front_camera_highlight_compensation"},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_image_settings.get_image_values.call_count == polls
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera", "freezer", "mock_image_settings")
async def test_an_unload_that_fails_to_stop_the_stream_leaves_the_entry_polling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a failure after the platforms unloaded does not leave it unloading."""
    await setup_integration(hass, mock_config_entry)
    mock_hikcamera.return_value.disconnect.side_effect = RuntimeError("stuck")

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    # The stream stops at the end of the test.
    mock_hikcamera.return_value.disconnect.side_effect = None


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_while_unloading_does_not_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that gets through while the entry unloads asks for no poll.

    The poll would only be refused, and make the entities unavailable.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    polls = mock_image_settings.get_image_values.call_count

    coordinator.unloading = True
    await _switch(hass, "turn_off")
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.set_image_setting.assert_called_once_with(HLC_PATH, "false")
    assert coordinator.data[HLC_PATH] == "false"
    assert coordinator.last_update_success
    assert mock_image_settings.get_image_values.call_count == polls
    coordinator.unloading = False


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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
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


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_error_resuming_after_a_failed_unload_does_not_hide_its_cause(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the unload's own error is the one reported, and the other is logged."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected_while_unloading() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")

    with patch.object(
        mock_config_entry, "async_start_reauth", side_effect=RuntimeError("stuck")
    ):
        await _unload_that_fails_after(
            hass, mock_config_entry, _rejected_while_unloading
        )

    assert "Error while resuming" in caplog.text
    assert "boom" in caplog.text


async def test_a_poll_after_the_credentials_were_replaced_asks_for_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a poll between saving new credentials and the reload starts no reauth.

    A 401 would be about the old credentials of this client, which the reload
    replaces.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_PASSWORD: "corrected"},
    )

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    assert not hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.disconnect.assert_not_called()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            ImageWriteResult(True, 200, "ok", also_changed={"WDR/enabled": "false"}),
            {HLC_PATH: "true", "WDR/enabled": "false"},
        ),
        (
            ImageWriteResult(
                False, 403, "refused", also_changed={"WDR/enabled": "false"}
            ),
            {HLC_PATH: "false", "WDR/enabled": "false"},
        ),
    ],
    ids=["accepted", "refused"],
)
@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_cancelled_write_still_shows_what_it_changed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    result: ImageWriteResult,
    expected: dict[str, str],
) -> None:
    """Test what a write changed is shown even when its action was cancelled.

    The camera made the change anyway; with polling disabled nothing else would show
    it. An accepted write is followed by a refresh, once the lock is free.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    coordinator.async_set_updated_data(
        {**coordinator.data, HLC_PATH: "false", "WDR/enabled": "true"}
    )
    started = threading.Event()
    finish = threading.Event()

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        return result

    mock_image_settings.set_image_setting = _slow_write
    polls = mock_image_settings.get_image_values.call_count
    mock_image_settings.get_image_values.return_value = {**coordinator.data, **expected}
    write = _switch(hass, "turn_on")
    await hass.async_add_executor_job(started.wait, 5)

    write.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await write
    await hass.async_block_till_done(wait_background_tasks=True)

    for path, value in expected.items():
        assert coordinator.data[path] == value
    refreshed = mock_image_settings.get_image_values.call_count > polls
    assert refreshed is result.success


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_cancelled_write_that_fails_still_shows_what_it_switched_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a blocker switched off before a failed request is shown, and logged.

    Also when the action was cancelled while the request ran: the camera is in that
    state anyway.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    events = async_capture_events(hass, EVENT_IMAGE_SETTING_CHANGED)
    started = threading.Event()
    finish = threading.Event()

    def _slow_failing_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        error = ISAPIConnectionError("Cannot connect")
        error.also_changed = {"hlc/ENABLED": "false"}
        raise error

    mock_image_settings.set_image_setting = _slow_failing_write
    write = hass.async_create_task(coordinator.async_set_setting("WDR/mode", "open"))
    await hass.async_add_executor_job(started.wait, 5)

    write.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await write
    await hass.async_block_till_done(wait_background_tasks=True)

    # Stored under the setting's own spelling.
    assert coordinator.data[HLC_PATH] == "false"
    assert [e.data["name"] for e in events] == ["Front Camera Highlight compensation"]


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({CONF_PASSWORD: "corrected"}, id="password"),
        pytest.param({CONF_HOST: "192.0.2.2"}, id="host"),
        pytest.param({CONF_PORT: 8080}, id="port"),
        pytest.param({CONF_SSL: True}, id="ssl"),
    ],
)
async def test_a_write_after_the_credentials_were_replaced_is_refused(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    changes: dict[str, object],
) -> None:
    """Test a write that gets its turn after new settings were saved sends nothing.

    The old credentials would only fail again, and count towards locking the
    account; the old address is the one the saved settings replaced.
    """
    await setup_integration(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **changes}
    )

    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "turn_off")

    assert err.value.translation_key == "image_settings_closed"
    mock_image_settings.set_image_setting.assert_not_called()


@contextmanager
def _saved_while_queued(
    hass: HomeAssistant, entry: MockConfigEntry, coordinator: HikvisionImageCoordinator
) -> Generator[None]:
    """Save new credentials once a request is queued for a worker of the executor.

    Its caller checked them before: a busy executor starts the job later. The
    request is the job queued while the coordinator holds the lock of its client.
    """
    add_job = hass.async_add_executor_job

    def _queue(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        if not coordinator.lock.locked():
            return add_job(target, *args)
        # Once: what follows the request runs as usual.
        hass.async_add_executor_job = add_job  # type: ignore[method-assign]
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PASSWORD: "corrected"}
        )
        return add_job(target, *args)

    with patch.object(hass, "async_add_executor_job", _queue):
        yield


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_poll_queued_when_new_credentials_are_saved_sends_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a poll that starts after new credentials were saved sends nothing."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.get_image_values.reset_mock()

    with _saved_while_queued(hass, mock_config_entry, coordinator):
        freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "image_settings_closed"
    mock_image_settings.get_image_values.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_queued_when_new_credentials_are_saved_sends_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that starts after new credentials were saved sends nothing."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    with (
        _saved_while_queued(hass, mock_config_entry, coordinator),
        pytest.raises(HomeAssistantError) as err,
    ):
        await coordinator.async_set_setting(HLC_PATH, "false")

    assert err.value.translation_key == "image_settings_closed"
    mock_image_settings.set_image_setting.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({CONF_HOST: "192.0.2.2"}, id="host"),
        pytest.param({CONF_PORT: 8080}, id="port"),
        pytest.param({CONF_SSL: True}, id="ssl"),
    ],
)
async def test_a_rejection_deferred_by_an_unload_with_new_settings_asks_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    changes: dict[str, object],
) -> None:
    """Test a 401 of the old connection asks for no credentials for the new one.

    A flow saved where and how the device is reached, and the reload's unload
    failed: the rejection was about the old settings. The old stream is stopped.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected_while_unloading(*args: object) -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        hass.config_entries.async_update_entry(
            mock_config_entry, data={**mock_config_entry.data, **changes}
        )
        raise HomeAssistantError("stuck")

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        _rejected_while_unloading,
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert not hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.disconnect.assert_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_client_made_for_a_cancelled_setup_is_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the client still being made when the setup is cancelled gets closed."""
    mock_config_entry.add_to_hass(hass)
    started = threading.Event()
    finish = threading.Event()
    client = MagicMock()

    def _slow_client(*args: object) -> MagicMock:
        started.set()
        finish.wait(5)
        return client

    # A plain function, so that it runs in the executor like the real class.
    with patch("homeassistant.components.hikvision.ISAPIClient", _slow_client):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await hass.async_add_executor_job(started.wait, 5)
        setup.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await setup

    client.close.assert_called_once()
    client.get_image_settings.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_close_of_an_unused_client_cancelled_before_it_ran_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the close of a client made for a cancelled setup runs though cancelled.

    Home Assistant cancels the queued executor jobs when it stops: nothing else
    knows the client, to close it.
    """
    mock_config_entry.add_to_hass(hass)
    started = threading.Event()
    finish = threading.Event()
    client = MagicMock()

    def _slow_client(*args: object) -> MagicMock:
        started.set()
        finish.wait(5)
        return client

    add_job = hass.async_add_executor_job
    queued: list[asyncio.Future[Any]] = []

    def _first_waits_for_nothing(
        target: Callable[..., Any], *args: Any
    ) -> asyncio.Future[Any]:
        if not queued:
            queued.append(asyncio.get_running_loop().create_future())
            return queued[0]
        return add_job(target, *args)

    with patch("homeassistant.components.hikvision.ISAPIClient", _slow_client):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await hass.async_add_executor_job(started.wait, 5)
        setup.cancel()
        await asyncio.sleep(0)
        with patch.object(hass, "async_add_executor_job", _first_waits_for_nothing):
            finish.set()
            for _ in range(500):
                if queued:
                    break
                await asyncio.sleep(0.01)
            assert queued
            queued[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await setup

    client.close.assert_called_once()


@pytest.mark.usefixtures("update_service")
@pytest.mark.parametrize("start", [_write, _poll], ids=["write", "poll"])
async def test_a_rejection_cancelled_while_the_stream_stops_still_completes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    start: Callable[
        [HomeAssistant, FrozenDateTimeFactory, HikvisionImageCoordinator],
        asyncio.Task[Any],
    ],
) -> None:
    """Test a 401 is fully dealt with when cancelled while the stream is stopped.

    Stopping halfway would leave the entities available and ask for no new
    credentials, while every later write fails.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    error = ISAPIAuthError("Invalid credentials", 401)
    mock_image_settings.set_image_setting.side_effect = error
    mock_image_settings.get_image_values.side_effect = error
    started = threading.Event()
    finish = threading.Event()

    def _slow_disconnect() -> None:
        started.set()
        finish.wait(5)

    mock_hikcamera.return_value.disconnect = _slow_disconnect
    request = start(hass, freezer, coordinator)
    await hass.async_add_executor_job(started.wait, 5)

    request.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    await hass.async_block_till_done(wait_background_tasks=True)

    # New credentials are asked for, and the entities are unavailable, for a poll
    # too.
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert not coordinator.last_update_success
    assert (
        hass.states.get("switch.front_camera_highlight_compensation").state
        == STATE_UNAVAILABLE
    )
    assert coordinator.credentials_rejected


@pytest.mark.usefixtures("update_service")
async def test_a_poll_cancelled_while_dealing_with_a_401_stops_the_polls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a poll cancelled while its 401 is dealt with polls no more.

    A cancelled poll raises no ConfigEntryAuthFailed, so the next one would send the
    rejected password again, and ask again for credentials once the prompt is
    dismissed.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    started = threading.Event()
    finish = threading.Event()

    def _slow_disconnect() -> None:
        started.set()
        finish.wait(5)

    mock_hikcamera.return_value.disconnect = _slow_disconnect
    poll = _poll(hass, freezer, coordinator)
    await hass.async_add_executor_job(started.wait, 5)

    poll.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await poll
    await hass.async_block_till_done(wait_background_tasks=True)
    [flow] = hass.config_entries.flow.async_progress()
    hass.config_entries.flow.async_abort(flow["flow_id"])
    polls = mock_image_settings.get_image_values.call_count

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_image_settings.get_image_values.call_count == polls
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_unload_cancelled_while_a_request_runs_still_closes_the_client(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client is closed once the request ends, though the unload is gone."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _slow_poll() -> dict[str, str]:
        started.set()
        finish.wait(5)
        return {}

    # A request is running: the unload waits for it before closing the client.
    mock_image_settings.get_image_values.side_effect = _slow_poll
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    await _turns()
    unload.cancel()
    await asyncio.sleep(0)
    mock_image_settings.close.assert_not_called()
    finish.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    # The release ran to its end: the unload is reported as done, or the entry
    # would stay unloading, unable to load again, until a restart.
    assert await unload is True
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.close.assert_called_once()
    assert coordinator.closed
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("state", "closes"),
    [
        (CoreState.running, 2),
        # Home Assistant's stop ends it, and the timer is not cancelled.
        (CoreState.stopping, 1),
    ],
)
async def test_a_client_that_failed_to_close_is_closed_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    state: CoreState,
    closes: int,
) -> None:
    """Test the client of a camera with no image settings is closed again later.

    Nothing else keeps it once its close failed.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPINotSupportedError(
        "Not supported"
    )
    mock_image_settings.close.side_effect = [OSError("stuck"), None]
    await setup_integration(hass, mock_config_entry)
    assert mock_image_settings.close.call_count == 1

    hass.set_state(state)
    for _ in range(2):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert mock_image_settings.close.call_count == closes
    hass.set_state(CoreState.running)


async def test_a_setup_clean_up_cancelled_halfway_still_closes_the_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the clean-up of a failed setup is not cut short by a cancellation.

    It is cancelled while the stream stops; the platforms must still be unloaded,
    and the client closed.
    """
    started = threading.Event()
    finish = threading.Event()

    def _slow_disconnect() -> None:
        started.set()
        finish.wait(5)

    mock_hikcamera.return_value.disconnect.side_effect = _slow_disconnect
    forward = hass.config_entries.async_forward_entry_setups

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        if platforms[0] not in EVENT_PLATFORMS:
            raise RuntimeError("boom")
        await forward(entry, platforms)

    mock_config_entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await hass.async_add_executor_job(started.wait, 5)
        setup.cancel()
        await asyncio.sleep(0)
        mock_image_settings.close.assert_not_called()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await setup
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    mock_image_settings.close.assert_called_once()
    states = [
        hass.states.get(entity_id)
        for entity_id in hass.states.async_entity_ids("binary_sensor")
    ]
    assert states
    assert all(state.state == STATE_UNAVAILABLE for state in states)


async def test_a_setup_cancelled_while_a_rejected_password_is_dealt_with(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the teardown after a 401 at discovery ends, and is not done twice.

    The setup is cancelled while the stream is stopped: the clean-up that follows
    must not close the client or stop the stream again.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIAuthError("Invalid credentials", 401)
    started = threading.Event()
    finish = threading.Event()
    stops = 0

    def _slow_disconnect() -> None:
        nonlocal stops
        stops += 1
        started.set()
        finish.wait(5)

    mock_hikcamera.return_value.disconnect = _slow_disconnect
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await hass.async_add_executor_job(started.wait, 5)
    setup.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await setup
    await hass.async_block_till_done(wait_background_tasks=True)

    client.close.assert_called_once()
    assert stops == 1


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


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_unload_cancelled_while_the_stream_stops_still_closes_the_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client is closed though the unload is cancelled during the stream stop.

    The platforms are gone by then: the client must not stay open.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _slow_disconnect() -> None:
        started.set()
        finish.wait(5)

    mock_hikcamera.return_value.disconnect = _slow_disconnect
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    await hass.async_add_executor_job(started.wait, 5)
    unload.cancel()
    await asyncio.sleep(0)
    mock_image_settings.close.assert_not_called()
    finish.set()
    # The release ran to its end: the unload is reported as done, or the entry
    # would stay unloading, unable to load again, until a restart.
    assert await unload is True
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.close.assert_called_once()
    assert coordinator.closed
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def _async_cancel_an_unload(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    platforms_error: Exception | None,
    cancels: int,
) -> tuple[bool, int]:
    """Cancel an unload while its platforms unload; return what it reported.

    And how many cancellations its task still had.
    """
    started = asyncio.Event()
    finish = asyncio.Event()
    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def _slow_unload_platforms(*args: Any) -> None:
        started.set()
        await finish.wait()
        if platforms_error is not None:
            raise platforms_error
        await unload_platforms(*args)

    async def _unload() -> tuple[bool, int]:
        unloaded = await hass.config_entries.async_unload(entry.entry_id)
        task = asyncio.current_task()
        assert task is not None
        return unloaded, task.cancelling()

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        _slow_unload_platforms,
    ):
        unload = hass.async_create_task(_unload())
        await started.wait()
        for _ in range(cancels):
            unload.cancel()
            await asyncio.sleep(0)
        finish.set()
        result = await unload
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


@pytest.mark.usefixtures("mock_image_settings")
@pytest.mark.parametrize("cancels", [1, 2])
@pytest.mark.parametrize(
    ("platforms_error", "unloaded", "state", "stops", "closed"),
    [
        (None, True, ConfigEntryState.NOT_LOADED, 1, True),
        # The entry stays loaded, polling, with its stream.
        (
            HomeAssistantError("stuck"),
            False,
            ConfigEntryState.FAILED_UNLOAD,
            0,
            False,
        ),
    ],
)
async def test_an_unload_cancelled_while_the_platforms_unload_still_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    platforms_error: Exception | None,
    unloaded: bool,
    state: ConfigEntryState,
    stops: int,
    closed: bool,
    cancels: int,
) -> None:
    """Test an unload cancelled while its platforms unload reports what it did.

    It runs to its end: once the platforms are gone, the stream is stopped and the
    client closed. A CancelledError would leave the entry unloading until a restart.
    Every cancellation requested meanwhile is withdrawn, also when there are two.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    result = await _async_cancel_an_unload(
        hass, mock_config_entry, platforms_error, cancels
    )

    # A cancellation that is not passed on is withdrawn from the task.
    assert result == (unloaded, 0)
    assert mock_config_entry.state is state
    assert mock_hikcamera.return_value.disconnect.call_count == stops
    assert coordinator.closed is closed
    # Polling again if it stays loaded.
    assert coordinator.unloading is unloaded


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_entry_whose_cancelled_unload_ended_is_set_up_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry unloaded despite a cancellation is not left unloading."""
    await setup_integration(hass, mock_config_entry)
    await _async_cancel_an_unload(hass, mock_config_entry, None, 1)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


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


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_whose_executor_future_is_cancelled_keeps_the_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the lock is held until the worker ends, not until its future is cancelled.

    Home Assistant cancels the futures of executor jobs when it stops, while the
    jobs keep running in their threads.
    """
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    finish = threading.Event()

    sent: list[str] = []

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        sent.append(value)
        started.set()
        finish.wait(5)
        return ImageWriteResult(True, 200, "ok")

    mock_image_settings.set_image_setting = _slow_write
    futures: list[asyncio.Future[Any]] = []
    with patch.object(
        hass, "async_add_executor_job", _spy_on_executor_futures(hass, futures)
    ):
        write = _switch(hass, "turn_off")
        await _wait_until(started)
    assert futures
    # As Home Assistant does when it stops.
    for future in futures:
        future.cancel()
    queued = _switch(hass, "turn_on")
    await _turns()
    assert not write.done()
    # Not sent while the first one runs.
    assert sent == ["false"]

    finish.set()
    await write
    await queued
    assert sent == ["false", "true"]


async def test_the_stream_stop_waits_for_the_thread_though_its_future_is_cancelled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the shared stream stop ends only once the stream is really stopped."""
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    started = threading.Event()
    finish = threading.Event()
    joined = threading.Event()

    def _slow_disconnect() -> None:
        started.set()
        finish.wait(5)
        joined.set()

    mock_hikcamera.return_value.disconnect = _slow_disconnect
    futures: list[asyncio.Future[Any]] = []
    with patch.object(
        hass, "async_add_executor_job", _spy_on_executor_futures(hass, futures)
    ):
        stop = hass.async_create_task(async_stop_stream(hass, data))
        await _wait_until(started)
    assert futures
    for future in futures:
        future.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    assert not stop.done()
    assert data.stream_stop is not None
    assert not data.stream_stop.done()

    # Another stop waits for the one in progress.
    again = hass.async_create_task(async_stop_stream(hass, data))
    for _ in range(10):
        await asyncio.sleep(0)
    assert not again.done()

    finish.set()
    await stop
    await again
    assert joined.is_set()
    assert not data.stream_stop.cancelled()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_close_keeps_the_client_though_its_future_is_cancelled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the coordinator's close holds the lock until the client is closed."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _slow_close() -> None:
        started.set()
        finish.wait(5)

    mock_image_settings.close = _slow_close
    futures: list[asyncio.Future[Any]] = []
    with patch.object(
        hass, "async_add_executor_job", _spy_on_executor_futures(hass, futures)
    ):
        close = hass.async_create_task(coordinator.async_close())
        await _wait_until(started)
    assert futures
    for future in futures:
        future.cancel()
    write = _switch(hass, "turn_off")
    await _turns()
    assert not close.done()
    assert not write.done()

    finish.set()
    await close
    # Refused once its turn came: the client is closed.
    with pytest.raises(HomeAssistantError) as err:
        await write
    assert err.value.translation_key == "image_settings_closed"
    mock_image_settings.set_image_setting.assert_not_called()


def _executor_that_starts_nothing(
    queued: list[asyncio.Future[Any]],
) -> Callable[..., asyncio.Future[Any]]:
    """Return an async_add_executor_job whose jobs wait for a thread that never comes."""

    def _add_job(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        queued.append(future)
        return future

    return _add_job


async def test_a_stream_stop_cancelled_before_it_ran_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a stop whose queued disconnect is cancelled tries again by itself.

    Home Assistant cancels the queued executor jobs when it stops, before its stop
    event: the stop handler waiting for the shared stop must not give up with the
    stream thread still running. The next stop has nothing left to do.
    """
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
    assert queued
    for future in queued:
        future.cancel()
    # The second attempt gets a thread.
    await stop
    disconnect.assert_called_once()
    assert not data.stream_stop.cancelled()

    await async_stop_stream(hass, data)
    disconnect.assert_called_once()


async def test_a_stream_stop_cancelled_twice_from_within_gives_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the stop is tried again once only, and then cancelled.

    The next stop starts it again.
    """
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
        queued[0].cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        assert len(queued) == 2
        queued[1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
    disconnect.assert_not_called()

    await async_stop_stream(hass, data)
    disconnect.assert_called_once()


async def test_a_second_stop_that_joined_before_the_cancel_disconnects_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test two stops waiting for a shared stop that is cancelled from within.

    During shutdown the stop handler can join a stop whose queued disconnect Home
    Assistant then cancels. Neither caller may give up with the stream thread still
    running, and the stream is disconnected once: the first to wake starts the stop
    again, and the other waits for that one.
    """
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.reset_mock()
    queued: list[asyncio.Future[Any]] = []

    with patch.object(
        hass, "async_add_executor_job", _executor_that_starts_nothing(queued)
    ):
        first = hass.async_create_task(async_stop_stream(hass, data))
        for _ in range(10):
            await asyncio.sleep(0)
        # The second stop joins the first before its disconnect is cancelled.
        second = hass.async_create_task(async_stop_stream(hass, data))
        for _ in range(10):
            await asyncio.sleep(0)
        assert len(queued) == 1
        assert not first.done()
        assert not second.done()
        queued[0].cancel()
    # The new attempt gets a thread.
    await first
    await second

    disconnect.assert_called_once()
    assert data.stream_stop.done()
    assert not data.stream_stop.cancelled()


async def test_a_cancelled_caller_waits_for_the_stop_it_starts_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a caller cancelled itself starts the stop again, then passes it on.

    The stop it waited for was cancelled before the disconnect ran: whatever waits
    for the stop, such as the shutdown, needs it to run, and what cleans up after
    the caller must not end before the stream's thread is joined.
    """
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
        for _ in range(10):
            await asyncio.sleep(0)
        started_again = len(queued) == 2 and not queued[1].done()
        still_waiting = not stop.done()
        # Let the test end: this executor starts nothing.
        for future in queued:
            future.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
    assert started_again
    assert still_waiting
    disconnect.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_close_cancelled_before_it_ran_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a close whose queued job is cancelled runs once more by itself.

    Home Assistant cancels the queued executor jobs when it stops: the unload would
    fail after its platforms are gone, with the client left open.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    close = mock_image_settings.close
    close.reset_mock()
    queued: list[asyncio.Future[Any]] = []

    with patch.object(
        hass, "async_add_executor_job", _executor_that_starts_nothing(queued)
    ):
        closing = hass.async_create_task(coordinator.async_close())
        for _ in range(10):
            await asyncio.sleep(0)
    assert len(queued) == 1
    queued[0].cancel()
    await closing

    close.assert_called_once()
    assert coordinator.closed


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_close_cancelled_before_it_ran_is_still_owed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client only counts as closed once its close has run."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    close = mock_image_settings.close
    close.reset_mock()
    queued: list[asyncio.Future[Any]] = []

    with patch.object(
        hass, "async_add_executor_job", _executor_that_starts_nothing(queued)
    ):
        closing = hass.async_create_task(coordinator.async_close())
        # The close and the one more try, both cancelled before they ran.
        for _ in range(2):
            for _ in range(10):
                await asyncio.sleep(0)
            queued[-1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
    assert len(queued) == 2
    close.assert_not_called()
    assert not coordinator.closed

    await coordinator.async_close()
    close.assert_called_once()
    assert coordinator.closed


@pytest.mark.parametrize(
    ("failing_step", "state", "closes"),
    [
        # The platforms may still be set up: not retried.
        ("unload_platforms", ConfigEntryState.SETUP_ERROR, 1),
        # Tried again as the setup ends.
        ("close", ConfigEntryState.SETUP_RETRY, 2),
    ],
)
async def test_a_failed_clean_up_step_does_not_skip_the_others(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
    failing_step: str,
    state: ConfigEntryState,
    closes: int,
) -> None:
    """Test every clean-up step of a failed setup runs.

    A stream left running would keep the process from ending. A setup whose
    platforms may be left is not retried, as the next one would find them;
    otherwise the setup's own error is kept.
    """
    forward = hass.config_entries.async_forward_entry_setups
    calls = 0

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        nonlocal calls
        calls += 1
        if platforms[0] not in EVENT_PLATFORMS:
            raise ConfigEntryNotReady("image platforms not ready")
        await forward(entry, platforms)

    failures = {
        "unload_platforms": patch.object(
            hass.config_entries,
            "async_unload_platforms",
            side_effect=RuntimeError("unload failed"),
        ),
        "close": patch.object(
            mock_image_settings.close, "side_effect", RuntimeError("close failed")
        ),
    }
    mock_config_entry.add_to_hass(hass)
    with (
        patch.object(hass.config_entries, "async_forward_entry_setups", _forward),
        failures[failing_step],
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is state
    assert "Error while cleaning up after a failed setup" in caplog.text
    assert mock_image_settings.close.call_count == closes
    mock_hikcamera.return_value.disconnect.assert_called_once()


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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _rejected_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.set_image_setting = _rejected_write
    write = _switch(hass, "turn_off")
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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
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


@pytest.mark.parametrize(
    "cancel", [lambda task: None, asyncio.Task.cancel], ids=["finished", "cancelled"]
)
@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_write_that_ends_while_home_assistant_stops_does_not_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    cancel: Callable[[asyncio.Task[None]], object],
) -> None:
    """Test a write that ends while Home Assistant stops asks for no refresh.

    Also when it was cancelled: the refresh would only send another request.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    polls = mock_image_settings.get_image_values.call_count
    started = threading.Event()
    finish = threading.Event()

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        started.set()
        finish.wait(5)
        return ImageWriteResult(True, 200, "ok")

    mock_image_settings.set_image_setting = _slow_write
    write = _switch(hass, "turn_off")
    await _wait_until(started)

    hass.set_state(CoreState.stopping)
    cancel(write)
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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()
    sent: list[str] = []

    def _slow_write(path: str, value: str) -> ImageWriteResult:
        sent.append(value)
        started.set()
        finish.wait(5)
        return ImageWriteResult(True, 200, "ok")

    mock_image_settings.set_image_setting = _slow_write
    first = _switch(hass, "turn_off")
    await _wait_until(started)
    queued = _switch(hass, "turn_on")
    await _turns()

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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    mock_hikcamera.return_value.disconnect.side_effect = RuntimeError("stuck")

    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "turn_off")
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


@pytest.mark.usefixtures("mock_hikcamera")
async def test_no_request_is_sent_once_another_worker_got_a_401(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write queued behind a 401 a retry's worker got is not sent.

    The worker marks it before the loop deals with it.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_config_entry.runtime_data.rejected_in_a_worker = True

    with (
        patch(
            "homeassistant.components.hikvision.coordinator.async_mark_login_rejected"
        ),
        pytest.raises(ISAPIAuthError),
    ):
        await coordinator._async_send(mock_image_settings.set_image_setting)

    mock_image_settings.set_image_setting.assert_not_called()


async def test_a_failed_stream_stop_after_a_rejection_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the stop is tried again later, without waiting for new credentials.

    The polling no longer runs: the stream would keep sending the rejected password
    meanwhile, which can lock the account.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.side_effect = RuntimeError("stuck")
    with pytest.raises(HomeAssistantError):
        await _switch(hass, "turn_off")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert disconnect.call_count == 1

    errors = len([record for record in caplog.records if record.levelname == "ERROR"])

    # Failing again is only debugged: the first failure was logged.
    disconnect.side_effect = [RuntimeError("stuck"), None]
    for _ in range(2):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert disconnect.call_count == 3
    assert "Still unable to stop" in caplog.text
    assert (
        len([record for record in caplog.records if record.levelname == "ERROR"])
        == errors
    )
    # Stopped: the unload does not stop it again.
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert disconnect.call_count == 3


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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        False, 403, "WDROrDehazeMutexHLC", also_changed={"WDR/mode": "close"}
    )

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_setting("HLC/enabled", "true")

    assert err.value.translation_key == "image_setting_refused"


async def test_a_rejection_after_an_unload_that_closed_the_client_is_dealt_with(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a 401 deferred by an unload whose stream stop failed still asks again.

    The unload closes the client, and shuts the coordinator down, even when the
    stream could not be stopped: the entry stays loaded, its stream still sending
    the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    mock_hikcamera.return_value.disconnect.side_effect = [RuntimeError("stuck"), None]

    async def _rejected_while_unloading(*args: object) -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        # Only recorded so far.
        assert not hass.config_entries.flow.async_progress()

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        _rejected_while_unloading,
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert coordinator.closed
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert mock_hikcamera.return_value.disconnect.call_count == 2
    # The credentials were not replaced: the reauthentication asks for them.
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
        )
        is None
    )


async def test_a_stream_the_reload_with_new_credentials_cannot_stop_first_is_stopped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a stream that could not be stopped is stopped once the platforms are gone.

    The first stop fails, and reauthentication starts all the same. The reload
    that applies the new credentials fails to stop it before the platforms too:
    that is logged, and the stop after the platforms, tried again, ends it. The
    reload goes on with the new credentials.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    disconnect = mock_hikcamera.return_value.disconnect
    failures = [RuntimeError("stuck"), RuntimeError("stuck")]

    def _disconnect() -> None:
        if failures:
            raise failures.pop(0)

    disconnect.side_effect = _disconnect

    with pytest.raises(HomeAssistantError):
        await _switch(hass, "turn_off")
    await hass.async_block_till_done(wait_background_tasks=True)
    (flow,) = hass.config_entries.flow.async_progress()
    assert disconnect.call_count == 1

    await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    # The reload's stop before the platforms, then the one after them.
    assert disconnect.call_count == 3
    assert not failures
    assert not issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )


@pytest.mark.parametrize(
    ("changes", "asked"),
    [
        pytest.param({CONF_HOST: "192.0.2.2"}, True, id="host"),
        pytest.param({CONF_PORT: 8080}, True, id="port"),
        pytest.param({CONF_SSL: True}, True, id="ssl"),
        pytest.param({CONF_VERIFY_SSL: False}, True, id="verify_ssl"),
        pytest.param({CONF_PASSWORD: "new-password"}, True, id="password"),
        pytest.param({}, False, id="unchanged"),
    ],
)
async def test_saved_settings_that_a_failed_unload_holds_back_need_a_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    changes: dict[str, object],
    asked: bool,
) -> None:
    """Test any connection setting a flow saved asks for a restart if not applied.

    The flow saves them, then reloads the entry; when the unload fails, the entry
    keeps what it was set up with until a restart. Nothing connects with the old
    settings meanwhile: the device may reject them now.
    """
    await setup_integration(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **changes}
    )

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("stuck"),
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)

    issue = issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )
    assert (issue is not None) is asked
    assert mock_config_entry.runtime_data.login_rejected is asked
    assert mock_hikcamera.return_value.disconnect.called is asked
    assert mock_image_settings.close.called is asked
    # The image entities stay until the restart: shown unavailable once their client
    # is closed, as their writes are refused.
    state = hass.states.get("switch.front_camera_highlight_compensation")
    assert (state.state == STATE_UNAVAILABLE) is asked


async def test_new_credentials_after_a_failed_unload_need_a_restart(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the reauth flow after a failed unload saves and asks for a restart.

    Home Assistant does not reload an entry whose unload failed, so the flow
    must not say it was reloaded.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")

    await _unload_that_fails_after(hass, mock_config_entry, _rejected)
    (flow,) = hass.config_entries.flow.async_progress()
    # The stream sending the rejected password is stopped all the same.
    mock_hikcamera.return_value.disconnect.assert_called_once()

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_restart_required"
    # The message can be dismissed: a repair issue asks for the restart.
    issue = issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )
    assert issue is not None
    assert mock_config_entry.data[CONF_USERNAME] == "new-user"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert "OperationNotAllowed" not in caplog.text
    # Nothing is sent with the rejected or the new password until the restart.
    mock_image_settings.get_image_values.reset_mock()
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_image_settings.get_image_values.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize(
    ("stop_error", "unloaded", "state", "asked", "calls"),
    [
        (
            RuntimeError("stuck"),
            False,
            ConfigEntryState.FAILED_UNLOAD,
            [SOURCE_REAUTH],
            2,
        ),
        (None, True, ConfigEntryState.NOT_LOADED, [], 1),
    ],
)
async def test_a_rejection_deferred_by_a_cancelled_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    stop_error: Exception | None,
    unloaded: bool,
    state: ConfigEntryState,
    asked: list[str],
    calls: int,
) -> None:
    """Test a 401 deferred by an unload cancelled during the stream stop.

    If the stop then fails, the entry stays loaded, its stream still sending the
    rejected password: new credentials are asked for, and the stream stopped again.
    If it works, the entry is gone, and nothing is asked for.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    started = threading.Event()
    finish = threading.Event()

    def _slow_first_stop() -> None:
        started.set()
        finish.wait(5)
        if stop_error is not None:
            raise stop_error

    # The first stop is slow, and fails or not; the one tried again works.
    stops: list[Callable[[], None]] = [_slow_first_stop, lambda: None]
    disconnect = mock_hikcamera.return_value.disconnect

    def _next_stop() -> None:
        stops.pop(0)()

    disconnect.side_effect = _next_stop

    async def _rejected_while_unloading(*args: object) -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        # Only recorded so far.
        assert not hass.config_entries.flow.async_progress()

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        _rejected_while_unloading,
    ):
        unload = hass.async_create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        await hass.async_add_executor_job(started.wait, 5)
        unload.cancel()
        await asyncio.sleep(0)
        finish.set()
        # What the release did is what the unload reports.
        assert await unload is unloaded
    await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.closed
    assert mock_config_entry.state is state
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == asked
    assert disconnect.call_count == calls
    # Polling again if it stays loaded.
    assert coordinator.unloading is unloaded


async def test_a_rejection_deferred_by_an_unload_as_home_assistant_stops_is_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a failed unload while Home Assistant stops asks for no credentials."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected_while_unloading() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        hass.set_state(CoreState.stopping)

    await _unload_that_fails_after(hass, mock_config_entry, _rejected_while_unloading)
    hass.set_state(CoreState.running)

    assert coordinator.credentials_rejected
    assert not hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.disconnect.assert_not_called()


@pytest.mark.parametrize("meanwhile", ["stopping", "replaced"])
async def test_a_deferred_rejection_called_off_while_the_stream_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    meanwhile: str,
) -> None:
    """Test the recovery after a failed unload asks for nothing it no longer needs.

    Home Assistant began to stop, or new credentials were saved, while the stream
    was being stopped.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    def _change() -> None:
        if meanwhile == "stopping":
            hass.set_state(CoreState.stopping)
        else:
            hass.config_entries.async_update_entry(
                mock_config_entry,
                data={**mock_config_entry.data, CONF_PASSWORD: "corrected"},
            )

    mock_hikcamera.return_value.disconnect.side_effect = lambda: (
        hass.loop.call_soon_threadsafe(_change)
    )

    async def _rejected_while_unloading() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")

    await _unload_that_fails_after(hass, mock_config_entry, _rejected_while_unloading)
    hass.set_state(CoreState.running)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert not hass.config_entries.flow.async_progress()


async def test_a_deferred_rejection_of_replaced_credentials_as_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a failed unload as Home Assistant stops leaves the stream to its stop."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected_and_replaced() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "corrected"},
        )
        hass.set_state(CoreState.stopping)

    await _unload_that_fails_after(hass, mock_config_entry, _rejected_and_replaced)
    hass.set_state(CoreState.running)

    mock_hikcamera.return_value.disconnect.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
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
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    values = dict(mock_image_settings.get_image_values.return_value)
    mock_image_settings.get_image_values.side_effect = ISAPIConnectionError("timeout")
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        hass.states.get("switch.front_camera_highlight_compensation").state
        == STATE_UNAVAILABLE
    )

    # Home Assistant runs no action on an unavailable entity: as one that waited
    # for its turn since before. The refresh that follows it fails too.
    polls = mock_image_settings.get_image_values.call_count
    await coordinator.async_set_setting("HLC/enabled", "false")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_image_settings.get_image_values.call_count == polls + 1

    mock_image_settings.set_image_setting.assert_called_once_with(
        "HLC/enabled", "false"
    )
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


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_a_refusal_whose_settings_were_checked_meanwhile_asks_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a refusal waiting for a request is dropped once the settings checked.

    A reconfiguration checked them with the device, and saved them, while it
    waited: dealt with as a new refusal, it would ask for credentials again.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    data = mock_config_entry.runtime_data

    async with coordinator.lock:
        refused = hass.async_create_task(coordinator.async_stream_rejected())
        await _turns()
        data.refusals_checked = data.refusals
    await refused
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("update_service")
@pytest.mark.parametrize(
    ("method", "start"),
    [("set_image_setting", _write), ("get_image_values", _poll)],
    ids=["write", "poll"],
)
async def test_a_refusal_whose_settings_were_checked_as_the_stream_stops_asks_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    method: str,
    start: Callable[..., asyncio.Task[Any]],
) -> None:
    """Test a request's refusal is dropped once the settings checked meanwhile.

    A reconfiguration checked them with the device, and saved them, while the
    stream stopped: dealt with as a new refusal, it would ask for credentials
    again.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    data = mock_config_entry.runtime_data
    stopping = threading.Event()
    release = threading.Event()

    def _slow_disconnect() -> None:
        stopping.set()
        release.wait(5)

    mock_hikcamera.return_value.disconnect.side_effect = _slow_disconnect
    getattr(mock_image_settings, method).side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    request = start(hass, freezer, coordinator)
    assert await hass.async_add_executor_job(stopping.wait, 5)
    data.refusals_checked = data.refusals
    release.set()
    with contextlib.suppress(HomeAssistantError):
        await request
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_same_credentials_after_a_failed_unload_need_a_restart(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the reauth flow asks for a restart even with the same credentials.

    Nothing is retired then, but only a restart sets the entry up again: the issue
    of the flow goes once it ends.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _rejected() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")

    await _unload_that_fails_after(hass, mock_config_entry, _rejected)
    (flow,) = hass.config_entries.flow.async_progress()

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            CONF_USERNAME: mock_config_entry.data[CONF_USERNAME],
            CONF_PASSWORD: mock_config_entry.data[CONF_PASSWORD],
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["reason"] == "reauth_restart_required"
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )


@pytest.mark.usefixtures("mock_image_settings")
async def test_a_failed_stop_of_the_old_connection_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the stream of the old credentials is stopped again until it stops.

    Nothing else stops it before the restart, and the device may reject them now.
    """
    await setup_integration(hass, mock_config_entry)

    async def _nothing() -> None:
        pass

    await _unload_that_fails_after(hass, mock_config_entry, _nothing)
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.side_effect = [OSError("stuck")] * 3 + [None] * 2
    flow = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "reauth_restart_required"
    assert disconnect.call_count == 1
    # Failed again by another flow meanwhile: still one try at a time.
    assert await async_retire_replaced_connection(hass, mock_config_entry)
    assert disconnect.call_count == 2

    for calls in (3, 4, 4):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert disconnect.call_count == calls


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_credentials_saved_while_the_unload_fails_need_a_restart(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reauth flow waits for an unload under way before it decides.

    The unload fails after the flow saved: the reload the flow would schedule
    cannot run, and only a restart applies the credentials.
    """
    await setup_integration(hass, mock_config_entry)
    flow = await mock_config_entry.start_reauth_flow(hass)
    saving = asyncio.Event()
    configure: asyncio.Task[Any] | None = None

    async def _save_during_the_unload() -> None:
        nonlocal configure
        configure = hass.async_create_task(
            hass.config_entries.flow.async_configure(
                flow["flow_id"],
                {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"},
            )
        )
        for _ in range(20):
            await asyncio.sleep(0)
        saving.set()

    await _unload_that_fails_after(hass, mock_config_entry, _save_during_the_unload)
    assert saving.is_set()
    assert configure is not None
    result = await configure

    assert result["reason"] == "reauth_restart_required"
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_new_credentials_stop_the_old_ones_before_the_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test credentials the user saves stop the cameras sending the old ones.

    Also from a reauthentication the user started, with nothing rejected yet: the
    device may reject the old ones now, while the reload waits.
    """
    await setup_integration(hass, mock_config_entry)
    old = mock_config_entry.runtime_data
    flow = await mock_config_entry.start_reauth_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_USERNAME: "new-user", CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert old.login_rejected
    assert mock_config_entry.runtime_data is not old
    assert not mock_config_entry.runtime_data.login_rejected


async def test_settings_saved_while_a_failed_unload_resumes_are_retired(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test settings saved while the entry resumes after a failed unload are retired.

    Checked before, they were not replaced yet. Requests are then refused with a
    restart to do, not as if the device rejected them.
    """
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _save() -> None:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
        )

    def _disconnect() -> None:
        # The stream is stopped as the entry resumes: saved while that runs.
        asyncio.run_coroutine_threadsafe(_save(), hass.loop).result(5)

    async def _rejected() -> None:
        with pytest.raises(HomeAssistantError):
            await _switch(hass, "turn_off")
        mock_hikcamera.return_value.disconnect.side_effect = _disconnect

    await _unload_that_fails_after(hass, mock_config_entry, _rejected)

    mock_hikcamera.return_value.disconnect.assert_called()
    assert data.connection_retired
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )
    # Its entities wait for the restart.
    assert hass.states.get(HLC).state == STATE_UNAVAILABLE
    assert await async_setup_component(hass, "camera", {})
    with pytest.raises(HomeAssistantError) as err:
        await async_get_image(hass, "camera.front_camera")
    assert err.value.translation_key == "restart_required"


async def test_a_request_is_not_sent_once_home_assistant_stops_waiting_for_a_worker(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that waited for a worker is not sent once Home Assistant stops.

    It would delay the shutdown while the request runs.
    """
    await setup_integration(hass, mock_config_entry)
    add_job = hass.async_add_executor_job

    def _add_job(target: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
        # The shutdown begins while the job waits for a worker.
        hass.set_state(CoreState.stopping)
        return add_job(target, *args)

    with (
        patch.object(hass, "async_add_executor_job", _add_job),
        pytest.raises(HomeAssistantError),
    ):
        await _switch(hass, "turn_off")
    hass.set_state(CoreState.running)

    mock_image_settings.set_image_setting.assert_not_called()


async def test_a_rejection_after_a_cancelled_poll_makes_the_switches_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 shows the switches unavailable after a cancelled refresh.

    A cancelled refresh records that it failed without telling the entities.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()
    values = mock_image_settings.get_image_values.return_value

    def _slow_read() -> dict[str, str]:
        started.set()
        finish.wait(5)
        return values

    mock_image_settings.get_image_values.side_effect = _slow_read
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    # Not _wait_until: the clock is frozen.
    assert await hass.async_add_executor_job(started.wait, 5)
    # Cancelled as the background tasks of the entry are, such as on an unload.
    [refresh] = [
        task
        for task in asyncio.all_tasks()
        if task.get_name()
        == f"{coordinator.name} - {mock_config_entry.title} - refresh"
    ]
    refresh.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await refresh
    assert not coordinator.last_update_success
    assert hass.states.get("switch.front_camera_highlight_compensation").state == (
        STATE_ON
    )
    mock_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_setting(HLC_PATH, "false")
    await hass.async_block_till_done()

    assert hass.states.get("switch.front_camera_highlight_compensation").state == (
        STATE_UNAVAILABLE
    )


async def test_a_retirement_after_a_cancelled_poll_makes_the_switches_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a retired connection shows the switches unavailable after a cancelled poll.

    A cancelled refresh records that it failed without telling the entities.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()
    values = mock_image_settings.get_image_values.return_value

    def _slow_read() -> dict[str, str]:
        started.set()
        finish.wait(5)
        return values

    mock_image_settings.get_image_values.side_effect = _slow_read
    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    [refresh] = [
        task
        for task in asyncio.all_tasks()
        if task.get_name()
        == f"{coordinator.name} - {mock_config_entry.title} - refresh"
    ]
    refresh.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await refresh
    assert hass.states.get("switch.front_camera_highlight_compensation").state == (
        STATE_ON
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
    )

    assert await async_retire_replaced_connection(hass, mock_config_entry)
    await hass.async_block_till_done()

    assert hass.states.get("switch.front_camera_highlight_compensation").state == (
        STATE_UNAVAILABLE
    )


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_action_queued_as_the_connection_is_retired_asks_for_a_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write retired while it waits for a worker says a restart is needed.

    Settings saved after a failed unload retire the connection: neither a reload
    nor a removal can finish before a restart.
    """
    await setup_integration(hass, mock_config_entry)
    executor_job = hass.async_add_executor_job

    def _retire_first(target: Any, *args: Any) -> asyncio.Future[Any]:
        # As a failed unload, then new settings, do while the job is queued.
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
        )
        mock_config_entry.runtime_data.connection_retired = True
        return executor_job(target, *args)

    with (
        patch.object(hass, "async_add_executor_job", _retire_first),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _switch(hass, "turn_off")

    assert err.value.translation_key == "restart_required"
    mock_image_settings.set_image_setting.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_an_action_after_a_successful_unload_is_refused_as_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an action that waited for its turn while the entry unloaded is refused.

    The unload removed the entry's runtime data meanwhile.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_setting(HLC_PATH, "false")

    assert err.value.translation_key == "image_settings_closed"


async def test_a_stop_started_again_by_one_caller_is_not_started_twice(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test two callers of a stop cancelled from within start one more, not two.

    One of them is cancelled itself: it leaves the stop the other one started.
    """
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    queued: list[asyncio.Future[Any]] = []

    with patch.object(
        hass, "async_add_executor_job", _executor_that_starts_nothing(queued)
    ):
        waiting = hass.async_create_task(async_stop_stream(hass, data))
        cancelled = hass.async_create_task(async_stop_stream(hass, data))
        for _ in range(10):
            await asyncio.sleep(0)
        cancelled.cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        queued[0].cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        started_again = len(queued) - 1
        # Let the test end: this executor starts nothing.
        for future in queued:
            future.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        with pytest.raises(asyncio.CancelledError):
            await waiting

    assert started_again == 1


async def test_a_retry_failing_as_home_assistant_stops_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a timed retry that fails once the stop began is tried once more.

    The stop listener stays while it runs: gone, nothing would try again, and an
    external go2rtc server would go on preloading with retired credentials.
    """
    release = asyncio.Event()
    tries: list[str] = []

    async def _stop() -> None:
        tries.append("try")
        if len(tries) == 1:
            await release.wait()
            raise HomeAssistantError("still registered")

    async_stop_later(hass, "the preloading", _stop)
    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await _turns()
    assert tries == ["try"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await _turns()
    release.set()
    await hass.async_block_till_done()

    assert tries == ["try", "try"]


async def test_a_stop_failing_once_home_assistant_stops_is_tried_at_once(
    hass: HomeAssistant,
) -> None:
    """Test a stop that failed after the stop event is tried again right away.

    The stop listener would never run then, and the timer skips its try.
    """
    tries: list[str] = []

    async def _stop() -> None:
        tries.append("try")

    hass.set_state(CoreState.stopping)
    async_stop_later(hass, "the preloading", _stop)
    await hass.async_block_till_done()
    hass.set_state(CoreState.running)

    assert tries == ["try"]


async def test_a_retry_cancelled_within_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a retry whose stop is cancelled from within counts as failed.

    Home Assistant cancels the queued executor jobs as it stops: the retry is
    armed again, and the stop listener tries once more.
    """
    tries: list[str] = []

    async def _stop() -> None:
        tries.append("try")
        if len(tries) == 1:
            raise asyncio.CancelledError

    async_stop_later(hass, "the preloading", _stop)
    for _ in range(2):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert tries == ["try", "try"]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_close_that_fails_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a failed close of the client is tried again until it works.

    What failed, such as the clean-up of a failed setup, may not come back to it.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    close = mock_image_settings.close
    close.reset_mock()
    close.side_effect = [OSError("stuck"), OSError("stuck"), None]

    with pytest.raises(OSError):
        await coordinator.async_close()
    # Once more fails: one retry at a time all the same.
    with pytest.raises(OSError):
        await coordinator.async_close()
    for _ in range(2):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert close.call_count == 3
    assert coordinator.closed


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_close_that_fails_while_cancelled_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a close cancelled while it runs, then failing, is still owed.

    The cancellation passes on, and the client is closed by a retry.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()
    closes: list[int] = []

    def _close() -> None:
        closes.append(1)
        if len(closes) > 1:
            return
        started.set()
        finish.wait(5)
        raise OSError("stuck")

    mock_image_settings.close = _close
    closing = hass.async_create_task(coordinator.async_close())
    await _wait_until(started)
    closing.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await closing

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(closes) == 2
    assert coordinator.closed


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_setup_close_that_fails_while_cancelled_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the setup's client is closed later if its closes fail as it is cancelled.

    A camera without image settings has its client closed by the setup, which is
    cancelled while it closes. The close of the failed setup's clean-up fails too.
    """
    mock_config_entry.add_to_hass(hass)
    started = threading.Event()
    finish = threading.Event()
    closes: list[int] = []
    client = MagicMock()
    client.get_image_settings.side_effect = ISAPINotSupportedError("Not supported")
    # Nor any detection: nothing is set up for it.
    client.get_detection_enabled.side_effect = ISAPINotSupportedError("Not supported")

    def _fail() -> None:
        started.set()
        finish.wait(5)
        raise OSError("stuck")

    def _fail_at_once() -> None:
        raise OSError("still stuck")

    # One that fails as the setup is cancelled, one at its clean-up, then one
    # that works.
    outcomes = [_fail, _fail_at_once, lambda: None]

    def _close() -> None:
        closes.append(1)
        outcomes.pop(0)()

    client.close = _close
    with patch("homeassistant.components.hikvision.ISAPIClient", return_value=client):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await hass.async_add_executor_job(started.wait, 5)
        setup.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await setup
    assert len(closes) == 2

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(closes) == 3
