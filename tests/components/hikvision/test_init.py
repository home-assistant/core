"""Test Hikvision integration setup and unload."""

import asyncio
from collections.abc import Callable
import contextlib
import dataclasses
from datetime import timedelta
from functools import partial
import json
import logging
import threading
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch
import uuid
from xml.etree.ElementTree import ParseError

from freezegun.api import FrozenDateTimeFactory
from pyhik.constants import CAM_DEVICE
from pyhik.image import ImageChannelInfo, ImageSetting
from pyhik.isapi import (
    ISAPIAuthError,
    ISAPIConnectionError,
    ISAPIError,
    ISAPINotSupportedError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
import requests

from homeassistant.components.hikvision import (
    EVENT_PLATFORMS,
    IMAGE_SETTINGS_RETRY_INTERVAL,
    PLATFORMS,
    STREAM_CREDENTIALS,
    HikvisionData,
    async_needs_a_restart,
    binary_sensor,
    switch,
)
from homeassistant.components.hikvision.const import (
    CONF_CAMERA_ENDPOINTS,
    CONF_CONFIRMED_ID,
    CONF_DISABLED_FOR_A_MOVE,
    CONF_OWN_IDS,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_STABLE_ID,
    DOMAIN,
)
from homeassistant.components.hikvision.coordinator import (
    REAUTH_RETRY_INTERVAL,
    SCAN_INTERVAL,
    STOP_RETRY_INTERVAL,
    async_run_to_end,
    async_start_reauth,
)
from homeassistant.components.hikvision.identity import (
    async_link_entity,
    async_restore_device_disabled,
)
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    CoreState,
    HomeAssistant,
    callback,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import async_track_time_interval

from . import setup_integration
from .conftest import TEST_DEVICE_ID, TEST_HOST, TEST_PASSWORD, TEST_PORT, TEST_USERNAME

HLC_SWITCH = "switch.front_camera_highlight_compensation"


async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test successful setup and unload of config entry."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hikcamera.return_value.start_stream.assert_called_once()

    mock_hikcamera.assert_called_once_with(
        f"http://{TEST_HOST}", TEST_PORT, TEST_USERNAME, TEST_PASSWORD, True
    )

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_stream_stopped_on_shutdown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the event stream thread is joined before the event loop closes."""
    await setup_integration(hass, mock_config_entry)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_a_failed_stop_on_shutdown_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a disconnect that fails when Home Assistant stops is tried again at once.

    It is the last chance to join the stream's thread before the process ends.
    """
    await setup_integration(hass, mock_config_entry)
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.side_effect = [OSError("closed"), None]
    hass.set_state(CoreState.stopping)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert disconnect.call_count == 2


async def test_unload_after_shutdown_logs_no_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an entry unloaded once Home Assistant stopped removes its listener cleanly.

    A setup that fails or is cancelled while Home Assistant stops is unloaded after
    the stop listener has run.
    """
    await setup_integration(hass, mock_config_entry)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert "Unable to remove unknown job listener" not in caplog.text
    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_image_settings_client_closed_on_shutdown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the image settings client is closed when Home Assistant stops.

    Home Assistant does not unload the entry when it stops.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    mock_hikcamera.return_value.disconnect.assert_called_once()
    mock_image_settings.close.assert_called_once()
    assert coordinator.closed


async def test_no_image_settings_client_is_left_when_the_stream_does_not_start(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test no image settings client is left when the setup fails as it starts.

    The image settings are read once the stream runs.
    """
    mock_hikcamera.return_value.start_stream.side_effect = RuntimeError("no stream")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_isapi_client.assert_not_called()


async def test_a_failed_stop_of_a_stream_started_as_it_stops_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a stream started as Home Assistant stops is stopped, even if that fails.

    No stop listener is there yet to try again: its thread would keep the process
    from ending.
    """
    camera = mock_hikcamera.return_value

    def _stop_meanwhile() -> None:
        hass.loop.call_soon_threadsafe(hass.set_state, CoreState.stopping)

    camera.start_stream.side_effect = _stop_meanwhile
    camera.disconnect.side_effect = [OSError("closed"), None]
    await setup_integration(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert camera.disconnect.call_count == 2


@pytest.mark.usefixtures("mock_hikcamera")
async def test_image_settings_discovered_while_shutting_down_are_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a client that the stop did not find yet is closed once discovered."""
    read = mock_image_settings.get_image_settings.side_effect
    settings = mock_image_settings.get_image_settings.return_value

    def _stop_meanwhile(*args: object, **kwargs: object) -> object:
        hass.loop.call_soon_threadsafe(hass.set_state, CoreState.stopping)
        return settings if read is None else read(*args, **kwargs)

    mock_image_settings.get_image_settings.side_effect = _stop_meanwhile
    await setup_integration(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert not mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.close.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_image_settings_read_while_shutting_down_are_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test a client whose first values came in as the stop began is closed.

    The stop found nothing to close then, and no entity is set up for it.
    """

    def _stop_meanwhile(*args: object, **kwargs: object) -> dict[str, str]:
        hass.loop.call_soon_threadsafe(hass.set_state, CoreState.stopping)
        return image_values

    mock_image_settings.get_image_values.side_effect = _stop_meanwhile
    await setup_integration(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert not mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.close.assert_called_once()
    assert not hass.states.async_entity_ids("switch")


async def test_stream_stopped_when_shutdown_starts_during_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test nothing is started when shutdown begins while it connects."""
    hass.set_state(CoreState.stopping)

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    # Not even started.
    mock_hikcamera.return_value.start_stream.assert_not_called()


@pytest.mark.parametrize(
    ("ssl", "entry_data", "expected_url", "expected_verify_ssl"),
    [
        (True, {CONF_VERIFY_SSL: False}, f"https://{TEST_HOST}", False),
        (True, {CONF_VERIFY_SSL: True}, f"https://{TEST_HOST}", True),
        # Entries created before the option existed verified only when using SSL
        (True, None, f"https://{TEST_HOST}", True),
        (False, None, f"http://{TEST_HOST}", False),
    ],
    ids=["unverified", "verified", "legacy_https_entry", "legacy_http_entry"],
)
async def test_setup_entry_ssl_verification(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    ssl: bool,
    entry_data: dict[str, bool] | None,
    expected_url: str,
    expected_verify_ssl: bool,
) -> None:
    """Test the certificate verification choice is passed to HikCamera."""
    data = {**mock_config_entry.data, CONF_SSL: ssl}
    data.pop(CONF_VERIFY_SSL)
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**data, **(entry_data or {})}
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hikcamera.assert_called_once_with(
        expected_url,
        TEST_PORT,
        TEST_USERNAME,
        TEST_PASSWORD,
        expected_verify_ssl,
    )


async def test_setup_entry_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test setup fails on connection error."""
    mock_hikcamera.side_effect = requests.exceptions.RequestException(
        "Connection failed"
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_no_device_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test setup fails when device_id is None."""
    mock_hikcamera.return_value.get_id = None

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("amount_of_channels", [2])
@pytest.mark.parametrize("verify_ssl", [True, False])
async def test_setup_entry_nvr_channels_ssl_verification(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    mock_hik_get_channels: MagicMock,
    verify_ssl: bool,
) -> None:
    """Test the certificate verification choice is used to list NVR channels."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_SSL: True, CONF_VERIFY_SSL: verify_ssl},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_get_channels.assert_called_once_with(
        TEST_HOST, TEST_PORT, TEST_USERNAME, TEST_PASSWORD, True, verify_ssl
    )


async def test_setup_entry_nvr_fetches_events(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
) -> None:
    """Test setup fetches NVR events for NVR devices."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.get_event_triggers.assert_called_once()
    mock_hik_nvr.return_value.inject_events.assert_called_once()


async def test_a_camera_keeps_its_type_and_its_events(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a camera that reports events is not read as an NVR."""
    camera = mock_hikcamera.return_value
    camera.device_type = CAM_DEVICE

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert camera.device_type == CAM_DEVICE
    camera.get_event_triggers.assert_not_called()


async def test_a_camera_without_events_reads_them_as_an_nvr_does(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a camera that reports no events gets them from its triggers."""
    camera = mock_hikcamera.return_value
    camera.current_event_states = {}
    camera.get_event_triggers.return_value = {"VMD": [1]}

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    camera.get_event_triggers.assert_called_once()
    camera.inject_events.assert_called_once()


async def test_setup_entry_nvr_skips_videoloss(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
) -> None:
    """Test NVR event injection skips videoloss (watchdog event)."""
    mock_hik_nvr.return_value.get_event_triggers.return_value = {
        "VMD": [1, 2],
        "videoloss": [1, 2, 3],
    }

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.inject_events.assert_called_once_with({"Motion": [1, 2]})


async def test_setup_entry_nvr_skips_unmapped_events(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test NVR event injection skips events not in SENSOR_MAP."""
    mock_hik_nvr.return_value.get_event_triggers.return_value = {
        "VMD": [1],
        "audioexception": [1, 2],
    }

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.inject_events.assert_called_once_with({"Motion": [1]})
    assert "Skipping unmapped event type: audioexception" in caplog.text


async def test_setup_entry_nvr_skips_all_unknown_events(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
) -> None:
    """Test NVR event injection with only unknown events does not inject."""
    mock_hik_nvr.return_value.get_event_triggers.return_value = {
        "videoloss": [1],
        "audioexception": [2],
    }

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.inject_events.assert_not_called()


async def test_setup_entry_nvr_event_fetch_request_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup continues when NVR event fetch fails with request error."""
    mock_hik_nvr.return_value.get_event_triggers.side_effect = (
        requests.exceptions.RequestException("Connection error")
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.get_event_triggers.assert_called_once()
    mock_hik_nvr.return_value.inject_events.assert_not_called()
    assert f"Unable to fetch event triggers from {TEST_HOST}" in caplog.text


async def test_setup_entry_nvr_event_fetch_parse_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test setup continues when NVR event fetch fails with parse error."""
    mock_hik_nvr.return_value.get_event_triggers.side_effect = ParseError("Invalid XML")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.get_event_triggers.assert_called_once()
    mock_hik_nvr.return_value.inject_events.assert_not_called()
    assert f"Unable to fetch event triggers from {TEST_HOST}" in caplog.text


async def test_setup_entry_nvr_no_events_returned(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
) -> None:
    """Test setup continues when NVR returns no events."""
    mock_hik_nvr.return_value.get_event_triggers.return_value = None

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.get_event_triggers.assert_called_once()
    mock_hik_nvr.return_value.inject_events.assert_not_called()


async def test_setup_entry_nvr_empty_events_returned(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
) -> None:
    """Test setup continues when NVR returns empty events."""
    mock_hik_nvr.return_value.get_event_triggers.return_value = {}

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_hik_nvr.return_value.get_event_triggers.assert_called_once()
    mock_hik_nvr.return_value.inject_events.assert_not_called()


async def test_setup_with_rejected_credentials_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a rejected password asks for new credentials instead of retrying."""
    mock_hikcamera.return_value.get_id = None
    mock_hikcamera.return_value.auth_failed = True

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
    # Core also raises a repair for the entry, linking to the reauth flow.
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN,
        f"config_entry_reauth_{DOMAIN}_{mock_config_entry.entry_id}",
    )


async def test_setup_unreachable_device_is_retried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a device that gives no ID, without rejecting the login, is retried."""
    mock_hikcamera.return_value.get_id = None

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


async def test_nvr_without_image_settings_still_loads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test that an NVR whose cameras have no image settings loads as before."""
    mock_hikcamera.return_value.get_type = "NVR"

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_isapi_client.return_value.get_image_channels.assert_called_once_with(
        proxy=True
    )
    mock_isapi_client.return_value.get_image_settings.assert_not_called()
    mock_isapi_client.return_value.close.assert_called_once()
    assert not mock_config_entry.runtime_data.image_coordinators


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("ssl", "verify_ssl"), [(False, True), (True, True), (True, False)]
)
async def test_image_settings_client_uses_the_entry_settings(
    hass: HomeAssistant,
    mock_isapi_client: MagicMock,
    ssl: bool,
    verify_ssl: bool,
) -> None:
    """Test that the image settings client connects like the camera does."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: 8080,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: ssl,
            CONF_VERIFY_SSL: verify_ssl,
        },
        unique_id=TEST_DEVICE_ID,
    )

    await setup_integration(hass, entry)

    mock_isapi_client.assert_called_once_with(
        TEST_HOST, 8080, TEST_USERNAME, TEST_PASSWORD, ssl, verify_ssl
    )


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("error", "warnings"),
    [
        pytest.param(ISAPINotSupportedError("not supported"), [], id="not_supported"),
        pytest.param(
            ISAPIAuthError("Insufficient permissions"),
            [
                f"Not allowed to read the image settings of {TEST_HOST}: Insufficient permissions"
            ],
            id="not_allowed",
        ),
        pytest.param(
            ISAPIError("Request failed with status 500"),
            [
                f"Unable to read the image settings of {TEST_HOST}: Request failed with status 500"
            ],
            id="error",
        ),
    ],
)
async def test_camera_without_readable_image_settings_still_loads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: ISAPIError,
    warnings: list[str],
) -> None:
    """Test that failing to read image settings never stops the camera loading."""
    mock_isapi_client.return_value.get_image_settings.side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not mock_config_entry.runtime_data.image_coordinators
    mock_isapi_client.return_value.close.assert_called_once()
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == "homeassistant.components.hikvision"
        and record.levelno == logging.WARNING
    ] == warnings


@pytest.mark.usefixtures("mock_hikcamera")
async def test_unreadable_image_values_do_not_stop_the_camera_loading(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a failing first read of the values never stops the camera loading."""
    mock_image_settings.get_image_values.side_effect = ISAPIError("timeout")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.close.assert_called_once()
    assert "Unable to read the image values" in caplog.text
    assert hass.states.async_entity_ids("binary_sensor")


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize("failing", ["get_image_settings", "get_image_values"])
async def test_image_settings_are_tried_again_after_a_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    failing: str,
) -> None:
    """Test a camera that was busy gets its image entities without a manual reload."""
    getattr(mock_image_settings, failing).side_effect = ISAPIConnectionError("timeout")

    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators

    getattr(mock_image_settings, failing).side_effect = None
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.image_coordinators


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIError("busy", 500),
        ISAPIError("busy", 503),
        # As some firmware answers busy.
        ISAPINotSupportedError("not supported", 503, "serviceUnavailable"),
    ],
    ids=["500", "503", "service_unavailable"],
)
async def test_image_settings_are_tried_again_after_a_server_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    error: ISAPIError,
) -> None:
    """Test a camera that answered busy gets its image entities when it recovers."""
    mock_image_settings.get_image_settings.side_effect = error

    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators

    mock_image_settings.get_image_settings.side_effect = None
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.image_coordinators


@pytest.mark.usefixtures("mock_hikcamera")
async def test_image_settings_are_not_retried_after_an_unexpected_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a camera that answers with an error is not reloaded again and again."""
    mock_isapi_client.return_value.get_image_settings.side_effect = ISAPIError("bad")
    await setup_integration(hass, mock_config_entry)
    mock_isapi_client.reset_mock()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_isapi_client.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "error",
    [
        ISAPINotSupportedError("Not found", 404),
        # A server error status, but one that says the feature is not there.
        ISAPINotSupportedError("Not implemented", 501),
    ],
)
async def test_image_values_are_not_retried_when_the_camera_will_not_give_them(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    error: ISAPIError,
) -> None:
    """Test a camera that refuses the values is not reloaded again and again."""
    mock_image_settings.get_image_values.side_effect = error
    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators
    mock_image_settings.reset_mock()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.get_image_values.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_hikcamera")
async def test_image_settings_whose_values_are_forbidden_come_back_with_access(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test image settings found, whose values the user may not read, are kept.

    Unavailable, without a detection to show either: the polls read them once
    the user's access is given back.
    """
    mock_image_settings.get_detection_enabled.side_effect = ISAPINotSupportedError(
        "not supported", 403, "notSupport"
    )
    mock_image_settings.get_image_values.side_effect = [
        ISAPIAuthError("Forbidden", 403),
        image_values,
    ]
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_SWITCH).state == STATE_UNAVAILABLE

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_SWITCH).state == STATE_ON


async def test_no_retry_of_the_image_settings_once_the_stream_was_refused(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry does not reload the entry with a password the stream had refused.

    The reload would send it again, and end the reauthentication that waits for a
    new one. Nor does it send the password itself.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    [flow] = hass.config_entries.flow.async_progress()
    mock_isapi_client.reset_mock()

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_schedule_reload.assert_not_called()
    mock_isapi_client.assert_not_called()
    assert [f["flow_id"] for f in hass.config_entries.flow.async_progress()] == [
        flow["flow_id"]
    ]


@pytest.mark.parametrize("when", ["before_the_retry", "once_its_client_is_made"])
async def test_no_retry_once_the_stream_was_refused_before_its_callback_ran(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
    when: str,
) -> None:
    """Test the retry heeds pyHik's flag, set in the stream's thread at once.

    The callback that marks the login rejected runs later, in the event loop:
    meanwhile the retry must not send the refused password, nor reload the entry.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    client = mock_isapi_client.return_value
    mock_isapi_client.reset_mock()
    if when == "before_the_retry":
        camera.stream_auth_failed = True
    else:

        def _refused_meanwhile(*args: object) -> MagicMock:
            camera.stream_auth_failed = True
            return client

        mock_isapi_client.side_effect = _refused_meanwhile

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_not_called()
    client.get_image_settings.assert_not_called()
    assert mock_isapi_client.called is (when != "before_the_retry")


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_that_finds_a_lasting_error_is_not_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera that was busy, then refuses the read, is left alone."""
    mock_image_settings.get_image_settings.side_effect = ISAPIError("busy", 503)
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_settings.side_effect = ISAPIAuthError(
        "Forbidden", 403
    )
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        mock_isapi_client.reset_mock()

        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_not_called()
    mock_isapi_client.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize("meanwhile", ["unloading", "new_host"])
async def test_a_retry_stops_once_the_entry_unloads_or_its_settings_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    meanwhile: str,
) -> None:
    """Test a probe sends nothing more, and reloads nothing, once that happened.

    During an unload the entry still has the retry's setup; new settings are those
    a reload connects with, not the ones this retry has.
    """
    settings = mock_image_settings.get_image_settings.return_value
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)

    def _change() -> None:
        if meanwhile == "unloading":
            mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
        else:
            hass.config_entries.async_update_entry(
                mock_config_entry,
                data={**mock_config_entry.data, CONF_HOST: "192.168.1.200"},
            )

    def get_image_settings() -> list[ImageSetting]:
        hass.loop.call_soon_threadsafe(_change)
        return settings

    mock_image_settings.get_image_settings.side_effect = get_image_settings
    mock_image_settings.get_image_values.reset_mock()
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    mock_image_settings.get_image_values.assert_not_called()
    reload.assert_not_called()


@pytest.mark.parametrize(
    "meanwhile", ["login_rejected", "stream_auth_failed", "unloading", "new_settings"]
)
async def test_a_retry_step_the_executor_starts_late_is_not_sent_once_stale(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    meanwhile: str,
) -> None:
    """Test a request of the retry already handed to a busy executor is not sent.

    After the retry checked: the stream had the password rejected (pyHik's flag,
    set in the stream's thread, counts before the callback that marks the login
    rejected has run), the entry began to unload, or its settings changed.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    mock_image_settings.get_image_settings.reset_mock()

    async def _stale_while_queued(
        hass: HomeAssistant, job: Any, *args: Any, **kwargs: Any
    ) -> Any:
        if args and args[-1] is mock_image_settings:
            # A step, handed to the executor: it is no longer wanted now.
            if meanwhile == "login_rejected":
                data.login_rejected = True
            elif meanwhile == "stream_auth_failed":
                mock_hikcamera.return_value.stream_auth_failed = True
            elif meanwhile == "unloading":
                mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
            else:
                hass.config_entries.async_update_entry(
                    mock_config_entry,
                    data={**mock_config_entry.data, CONF_HOST: "192.168.1.200"},
                )
        return await async_run_to_end(hass, job, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.hikvision.async_run_to_end",
            _stale_while_queued,
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)

    mock_image_settings.get_image_settings.assert_not_called()
    reload.assert_not_called()


@pytest.mark.parametrize(
    ("meanwhile", "deferred"),
    [
        pytest.param("unloading", True, id="unloading"),
        pytest.param("new_settings", False, id="new_settings"),
    ],
)
async def test_a_retry_refused_while_the_entry_unloads_asks_if_the_unload_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    meanwhile: str,
    deferred: bool,
) -> None:
    """Test a 401 that a retry gets while the entry unloads is kept for later.

    If the unload fails, the stream would keep using the refused password with no
    prompt. Not for settings saved meanwhile: the refused ones are not the entry's.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    changed = threading.Event()

    def _change() -> None:
        if meanwhile == "unloading":
            mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
        else:
            hass.config_entries.async_update_entry(
                mock_config_entry,
                data={**mock_config_entry.data, CONF_HOST: "192.168.1.200"},
            )
        changed.set()

    def get_image_settings() -> list[ImageSetting]:
        # Sent, then the entry changes while the camera answers.
        hass.loop.call_soon_threadsafe(_change)
        changed.wait(timeout=10)
        raise ISAPIAuthError("No", 401)

    mock_image_settings.get_image_settings.side_effect = get_image_settings
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert bool(data.stream_rejection_deferred) is deferred
    assert data.login_rejected is deferred
    assert mock_hikcamera.return_value.disconnect.called is deferred
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_cancelled_while_its_client_is_made_closes_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client of a retry the unload cancelled is closed once it exists."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    release = threading.Event()

    def make_client(*args: Any) -> MagicMock:
        started.set()
        assert release.wait(5)
        return mock_image_settings

    mock_isapi_client.side_effect = make_client
    mock_image_settings.close.reset_mock()
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    async with asyncio.timeout(5):
        while not started.is_set():
            await asyncio.sleep(0)

    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    for _ in range(10):
        await asyncio.sleep(0)
    release.set()
    await unload
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.close.assert_called_once()
    mock_image_settings.get_image_settings.assert_called_once()


def _retry_client_failing_its_first_close() -> MagicMock:
    """Return a client for a retry whose camera is still busy, and whose first close fails."""
    client = MagicMock()
    client.get_image_settings.side_effect = ISAPIConnectionError("busy")
    client.close.side_effect = [OSError("closing failed"), None]
    return client


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_client_whose_close_fails_is_closed_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a retry's client whose close fails is closed again later.

    Nothing else knows it.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    client = _retry_client_failing_its_first_close()
    mock_isapi_client.side_effect = None
    mock_isapi_client.return_value = client

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert client.close.call_count == 1
    freezer.tick(timedelta(seconds=STOP_RETRY_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.close.call_count == 2


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_cancelled_retry_client_whose_close_fails_is_closed_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client of a retry the unload cancelled is closed again if that fails."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    client = _retry_client_failing_its_first_close()
    started = threading.Event()
    release = threading.Event()

    def make_client(*args: Any) -> MagicMock:
        started.set()
        assert release.wait(5)
        return client

    mock_isapi_client.side_effect = make_client
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    for _ in range(10):
        await asyncio.sleep(0)
    release.set()
    await unload
    await hass.async_block_till_done(wait_background_tasks=True)
    assert client.close.call_count == 1
    freezer.tick(timedelta(seconds=STOP_RETRY_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.close.call_count == 2
    client.get_image_settings.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_still_running_is_not_started_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera that is slow to answer the retry is not asked twice at once."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    release = threading.Event()

    def get_image_settings() -> None:
        started.set()
        assert release.wait(5)
        raise ISAPIConnectionError("busy")

    mock_image_settings.get_image_settings.side_effect = get_image_settings
    mock_isapi_client.reset_mock()
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    async with asyncio.timeout(5):
        while not started.is_set():
            await asyncio.sleep(0)

    # The timer runs its callback at once: no wait, the first retry is blocked.
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_isapi_client.call_count == 1


@pytest.mark.usefixtures("mock_hikcamera")
async def test_retry_of_the_image_settings_is_cancelled_on_unload(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test that an unloaded entry is not loaded again by the retry."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    mock_image_settings.get_image_settings.side_effect = None
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_rejected_password_while_reading_image_values_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a rejected password on the first read of the values asks for new credentials."""
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_image_settings.close.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_a_failed_stream_stop_after_a_rejected_first_read_still_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an error stopping the stream does not turn a 401 into events-only.

    The clean-up of the failed setup tries the stop again.
    """
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    mock_hikcamera.return_value.disconnect.side_effect = RuntimeError("stuck")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert "Error stopping the event stream after rejected credentials" in caplog.text
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert mock_hikcamera.return_value.disconnect.call_count == 2


async def test_rejected_password_while_discovering_image_settings_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a rejected password on the image settings discovery asks for new credentials."""
    mock_isapi_client.return_value.get_image_settings.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    # By the worker that got it: a snapshot queued behind it does not send it.
    assert mock_config_entry.runtime_data.rejected_in_a_worker
    mock_isapi_client.return_value.close.assert_called_once()
    # The stream would otherwise keep retrying the rejected password.
    mock_hikcamera.return_value.disconnect.assert_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


def _replace_password(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Save a new password, as a flow does, from a job of the setup.

    The tests run a mocked job in the event loop, others in the executor.
    """

    async def _update() -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PASSWORD: "new-password"}
        )

    if hass.loop_thread_id == threading.get_ident():
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PASSWORD: "new-password"}
        )
    else:
        asyncio.run_coroutine_threadsafe(_update(), hass.loop).result(5)


async def test_a_setup_whose_settings_are_replaced_while_it_connects_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a setup ends when settings are saved while it connects.

    The reload that applies them waits for it: nothing more is sent with the old
    ones, neither the event stream nor the image settings.
    """
    camera = mock_hikcamera.return_value

    def _connect(*args: object) -> MagicMock:
        _replace_password(hass, mock_config_entry)
        return camera

    mock_hikcamera.side_effect = _connect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    camera.start_stream.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


async def test_a_stream_that_failed_to_stop_is_stopped_at_shutdown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the stream of a failed setup is stopped again when Home Assistant stops.

    Its thread would keep the process from ending, and the setup's own listener
    goes with it.
    """
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    disconnect = mock_hikcamera.return_value.disconnect
    disconnect.side_effect = [RuntimeError("stuck"), RuntimeError("stuck"), None]
    await setup_integration(hass, mock_config_entry)
    assert disconnect.call_count == 2

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert disconnect.call_count == 3


async def test_a_stream_that_failed_to_stop_while_stopping_is_stopped_at_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a failed stop is tried again at once once Home Assistant is stopping.

    Its stop event may have been fired already: a listener for it would not hear it.
    """
    camera = mock_hikcamera.return_value

    async def _stop() -> None:
        hass.set_state(CoreState.stopping)

    def _start() -> None:
        asyncio.run_coroutine_threadsafe(_stop(), hass.loop).result(5)
        raise RuntimeError("no stream")

    camera.start_stream.side_effect = _start
    camera.disconnect.side_effect = [RuntimeError("stuck"), None]

    await setup_integration(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert camera.disconnect.call_count == 2


async def test_a_rejection_of_credentials_replaced_while_connecting_asks_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a setup rejected after new credentials were saved starts no reauth.

    The reload that applies them aborts the reauthentication flows before it waits
    for this setup, so a flow started by its failure would stay, asking again.
    """
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True

    def _connect(*args: object) -> MagicMock:
        _replace_password(hass, mock_config_entry)
        return camera

    mock_hikcamera.side_effect = _connect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


def _stop_home_assistant(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Mark Home Assistant as stopping, from a worker thread."""

    async def _stop() -> None:
        hass.set_state(CoreState.stopping)

    asyncio.run_coroutine_threadsafe(_stop(), hass.loop).result(5)


@pytest.mark.parametrize(
    ("meanwhile", "stopping"),
    [(_replace_password, False), (_stop_home_assistant, True)],
    ids=["replaced", "stopping"],
)
async def test_a_rejection_while_discovering_after_a_change_asks_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    meanwhile: Callable[[HomeAssistant, MockConfigEntry], None],
    stopping: bool,
) -> None:
    """Test a discovery rejected after new credentials were saved starts no reauth.

    Nor once Home Assistant is stopping. The setup still cleans up.
    """
    client = mock_isapi_client.return_value

    def _discover() -> None:
        meanwhile(hass, mock_config_entry)
        raise ISAPIAuthError("Invalid credentials", 401)

    client.get_image_settings.side_effect = _discover

    await setup_integration(hass, mock_config_entry)
    was_stopping = hass.is_stopping
    hass.set_state(CoreState.running)

    assert was_stopping is stopping
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()
    client.close.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_rejection_while_discovering_is_recorded_before_the_clean_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the cameras stop sending the rejected password before anything waits.

    They are set up before the image settings are read: a snapshot while the
    client closes must not log in again.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIAuthError("Invalid credentials", 401)
    rejected_when_closed: list[bool] = []
    client.close.side_effect = lambda: rejected_when_closed.append(
        mock_config_entry.runtime_data.login_rejected
    )

    await setup_integration(hass, mock_config_entry)

    assert rejected_when_closed == [True]


@pytest.mark.parametrize("blocked", ["get_image_settings", "close"])
async def test_a_rejection_while_discovering_asks_for_credentials_when_cancelled(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    blocked: str,
) -> None:
    """Test a setup cancelled while a rejection is dealt with still asks for credentials.

    Cancelled while the request runs, which then comes back rejected, or while the
    client closes after it: the setup raises no error that would ask for them.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIAuthError("Invalid credentials", 401)
    started = threading.Event()
    release = threading.Event()
    job = getattr(client, blocked)
    raised = job.side_effect

    def _blocked() -> None:
        started.set()
        release.wait(5)
        if raised is not None:
            raise raised

    job.side_effect = _blocked
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await hass.async_add_executor_job(started.wait, 5)
    setup.cancel()
    await asyncio.sleep(0)
    release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await setup
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    mock_hikcamera.return_value.disconnect.assert_called()


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
@pytest.mark.parametrize("platforms", [PLATFORMS])
async def test_the_platforms_are_set_up_one_at_a_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test each platform is set up on its own, to its end.

    Together, one that fails would end the wait while the others still add their
    entities, after the clean-up.
    """
    real = hass.config_entries.async_forward_entry_setups
    calls: list[list[Platform]] = []

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        calls.append(list(platforms))
        await real(entry, platforms)

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert sorted(calls) == sorted([platform] for platform in PLATFORMS)


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
@pytest.mark.parametrize("platforms", [PLATFORMS])
async def test_a_failed_platform_stops_the_ones_after_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test no platform is set up after one fails, before the clean-up."""
    real = hass.config_entries.async_forward_entry_setups
    calls: list[list[Platform]] = []

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        calls.append(list(platforms))
        if len(calls) == 1:
            raise HomeAssistantError("failed")
        await real(entry, platforms)

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(calls) == 1


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
@pytest.mark.parametrize("platforms", [PLATFORMS])
async def test_no_platform_is_set_up_once_new_settings_are_saved(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test settings saved while a platform is set up stop the ones after it.

    The cameras would preload their video with the old credentials.
    """
    real = hass.config_entries.async_forward_entry_setups
    calls: list[list[Platform]] = []

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        calls.append(list(platforms))
        await real(entry, platforms)
        if len(calls) == 1:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_PASSWORD: "new-password"}
            )

    with (
        patch.object(hass.config_entries, "async_forward_entry_setups", _forward),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert calls == [[Platform.BINARY_SENSOR]]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_discovery_close_cancelled_before_it_ran_is_tried_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the client of a camera without image settings is still closed.

    Home Assistant cancels the queued executor jobs when it stops: the cancellation
    would replace the setup's own outcome, with the client left open.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPINotSupportedError("none")
    # Its first job cancelled, as Home Assistant cancels them.
    client.close.side_effect = [asyncio.CancelledError(), None]

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert client.close.call_count == 2


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_unload_whose_client_close_fails_still_unloads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a failed close of the image settings client does not fail the unload.

    The platforms are gone, and the client closes itself later: the entry can be
    set up again without a restart.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.close.side_effect = [OSError("stuck"), None]

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_image_settings.close.call_count == 2
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_a_refusal_while_the_image_platforms_are_set_up_fails_the_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a password refused while the image entities are added stops the setup.

    The stream and the polling stop with the refusal: a setup that goes on would be
    loaded with nothing running.
    """
    setup_switches = switch.async_setup_entry

    async def _refused_meanwhile(
        hass: HomeAssistant, entry: MockConfigEntry, add_entities: Any
    ) -> None:
        await setup_switches(hass, entry, add_entities)
        # As a worker records a 401, before the event loop marks it.
        entry.runtime_data.rejected_in_a_worker = True

    with patch.object(switch, "async_setup_entry", _refused_meanwhile):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert any(
        flow["context"]["source"] == SOURCE_REAUTH
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )


@pytest.mark.usefixtures("mock_hikcamera")
async def test_image_settings_client_closed_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test that the image settings client is closed when the entry unloads."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = None
    client.get_image_settings.return_value = []
    client.get_image_values.return_value = {}

    await setup_integration(hass, mock_config_entry)
    client.close.assert_not_called()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    client.close.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_recorder_listing_is_tried_again_after_a_timeout(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a recorder that reports itself as a camera is read again after a timeout."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPINotSupportedError("Not found", 404)
    client.get_image_channels.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    assert client.get_image_channels.call_count == 1

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.get_image_channels.call_count == 2


def _credentials_callback(camera: MagicMock):
    """Return what the integration registered to watch the credentials."""
    registered = [
        call.args
        for call in camera.add_update_callback.call_args_list
        if call.args[1] == f"{TEST_DEVICE_ID}.{STREAM_CREDENTIALS}"
    ]
    assert len(registered) == 1
    return registered[0][0]


async def test_credentials_rejected_by_the_event_stream_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera without image settings still asks for new credentials."""
    await setup_integration(hass, mock_config_entry)
    assert not hass.config_entries.flow.async_progress()

    # pyHik stops the stream and calls its callbacks, from the stream thread.
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    # pyHik only slows the stream down, so it is stopped here.
    camera.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id
    # The log says nothing more is tried.
    assert (
        "rejected the username or password: nothing more is sent to it until it is "
        "reauthenticated"
    ) in caplog.text


@pytest.mark.parametrize("when", ["while_unloading", "dealt_with_after", "after"])
@pytest.mark.parametrize(
    ("replaced", "asked"),
    [
        pytest.param({}, True, id="same_settings"),
        pytest.param({CONF_PASSWORD: "corrected"}, False, id="new_password"),
        pytest.param({CONF_HOST: "192.0.2.2"}, False, id="new_host"),
    ],
)
async def test_a_stream_refused_around_a_failed_unload_asks_after_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    replaced: dict[str, object],
    asked: bool,
    when: str,
) -> None:
    """Test a refusal around an unload that fails still asks for credentials.

    The entry stays loaded, and has no image settings to resume the request: the
    refusal came while it unloaded, or after the unload failed. Not for settings
    saved meanwhile: the old ones were refused.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)

    async def _refused(wait_background_tasks: bool) -> None:
        camera.stream_auth_failed = True
        await hass.async_add_executor_job(callback, "")
        await hass.async_block_till_done(wait_background_tasks=wait_background_tasks)

    async def _failing_unload(*args: object) -> None:
        if when != "after":
            # Dealt with in the background: before the unload fails, or after.
            await _refused(when == "while_unloading")
        if replaced:
            hass.config_entries.async_update_entry(
                mock_config_entry, data={**mock_config_entry.data, **replaced}
            )
        raise HomeAssistantError("stuck")

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _failing_unload
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
    if when == "after":
        await _refused(True)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert mock_config_entry.runtime_data.unload_failed
    camera.disconnect.assert_called()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == (
        [SOURCE_REAUTH] if asked else []
    )


@pytest.mark.parametrize("forms", [0, 1])
async def test_a_stream_refused_while_its_stop_fails_is_left_to_the_next_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    forms: int,
) -> None:
    """Test a refusal while the unload stops the stream asks for nothing.

    The platforms are gone: the entry is unloaded all the same, and the stop is
    tried again until it works. The next setup asks, if the device still refuses
    the password. Also with a reconfigure form open.
    """
    await setup_integration(hass, mock_config_entry)
    opened = [
        await mock_config_entry.start_reconfigure_flow(hass) for _ in range(forms)
    ]
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)
    stopping = threading.Event()
    refused = threading.Event()

    def _stuck_disconnect() -> None:
        stopping.set()
        refused.wait(5)
        # Once: the stop at the end of the test works.
        camera.disconnect.side_effect = None
        raise RuntimeError("stuck")

    camera.disconnect.side_effect = _stuck_disconnect
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    assert await hass.async_add_executor_job(stopping.wait, 5)
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(callback, "")
    for _ in range(10):
        await asyncio.sleep(0)
    refused.set()
    await unload
    await hass.async_block_till_done(wait_background_tasks=True)
    for form in opened:
        hass.config_entries.flow.async_abort(form["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.config_entries.flow.async_progress()
    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The stop that failed, then the one tried again, which worked.
    assert camera.disconnect.call_count == 2


async def test_a_refusal_queued_before_the_unload_ended_is_ignored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a stream refusal heard as the unload ends finds the entry gone.

    The stop of the stream failed, so nothing holds it back: queued in the loop,
    it runs once the entry no longer has this setup.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)
    camera.disconnect.side_effect = [RuntimeError("stuck"), None]

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(callback, "")
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert "Exception in callback" not in caplog.text
    assert not hass.config_entries.flow.async_progress()


async def test_a_refusal_after_the_entry_was_removed_asks_for_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a stream left running by a failed unload asks nothing once removed.

    Home Assistant no longer knows the entry: starting its reauthentication fails.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("stuck"),
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.config_entries.async_remove(mock_config_entry.entry_id)

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(callback, "")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


async def test_a_poll_refused_after_the_entry_was_removed_asks_for_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a poll a failed unload left running asks nothing once removed.

    Home Assistant no longer knows the entry: starting its reauthentication fails.
    """
    await setup_integration(hass, mock_config_entry)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("stuck"),
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    started = threading.Event()
    finish = threading.Event()

    def _refused(*args: object, **kwargs: object) -> None:
        started.set()
        finish.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.get_image_values.side_effect = _refused
    freezer.tick(coordinator.update_interval + timedelta(seconds=1))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    finish.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("unload_failed", [False, True])
async def test_a_stream_refused_once_the_unload_failed_asks_at_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    unload_failed: bool,
) -> None:
    """Test a refusal dealt with after the unload failed, still unloading, asks.

    Home Assistant marks the entry as failed to unload a moment after the unload
    dealt with what it deferred: a refusal deferred then would never be asked for.
    """
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    camera = mock_hikcamera.return_value
    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    data.unload_failed = unload_failed

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == (
        [SOURCE_REAUTH] if unload_failed else []
    )
    assert bool(data.stream_rejection_deferred) is not unload_failed
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)


async def _async_save_checked_settings_while_refused(
    hass: HomeAssistant, entry: MockConfigEntry, camera: MagicMock
) -> None:
    """Fail the unload, refuse the stream, and save the same settings meanwhile.

    The form saves them while the refusal is being dealt with, its stream stopping.
    """
    await setup_integration(hass, entry)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(entry.entry_id)
    started, release = threading.Event(), threading.Event()

    def _disconnect() -> None:
        started.set()
        release.wait(5)

    camera.disconnect.side_effect = _disconnect
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    assert await hass.async_add_executor_job(started.wait, 5)

    form = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    assert result["reason"] == "reconfigure_restart_required"
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_settings_checked_while_a_refusal_is_dealt_with_ask_for_none(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test settings a form checked and saved, unchanged, call off the prompt.

    After a failed unload, the refusal is dealt with while the form saves them:
    the device took them, as the password was set back on it.
    """
    await _async_save_checked_settings_while_refused(
        hass, mock_config_entry, mock_hikcamera.return_value
    )

    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_a_refusal_deferred_by_the_reload_of_checked_settings_asks_for_none(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a refusal whose stop ends while checked settings reload asks nothing.

    The form saves the same settings, which the device took, while the stream of an
    old refusal still stops: the reload's unload defers it, and then fails.
    """
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data
    camera = mock_hikcamera.return_value
    started, release = threading.Event(), threading.Event()

    def _disconnect() -> None:
        started.set()
        release.wait(5)

    camera.disconnect.side_effect = _disconnect
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    assert await hass.async_add_executor_job(started.wait, 5)

    async def _failing_unload(*args: object) -> None:
        release.set()
        async with asyncio.timeout(5):
            while not data.stream_rejection_deferred:
                await asyncio.sleep(0.01)
        raise HomeAssistantError("stuck")

    form = await mock_config_entry.start_reconfigure_flow(hass)
    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _failing_unload
    ):
        await hass.config_entries.flow.async_configure(
            form["flow_id"],
            {
                CONF_HOST: TEST_HOST,
                CONF_PORT: TEST_PORT,
                CONF_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_USERNAME: TEST_USERNAME,
            },
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert data.unload_failed
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.usefixtures("mock_image_settings")
async def test_settings_checked_while_the_image_settings_deal_with_a_refusal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the image settings, which share the stream's login, ask for none either."""
    await _async_save_checked_settings_while_refused(
        hass, mock_config_entry, mock_hikcamera.return_value
    )

    assert mock_config_entry.runtime_data.image_coordinators
    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def _async_refused_after_an_unload_that_failed_to_stop(
    hass: HomeAssistant, entry: MockConfigEntry, camera: MagicMock
) -> None:
    """Fail the unload before the stream is stopped, then refuse the stream."""
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("stuck"),
    ):
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.FAILED_UNLOAD
    camera.disconnect.reset_mock()

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_stream_refused_after_a_failed_stop_asks_for_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a stream left running by an unload that failed to stop it is dealt with.

    The stop failed, so the stream may still be sending the rejected password: it
    is stopped again, and new credentials are asked for.
    """
    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators
    camera = mock_hikcamera.return_value

    await _async_refused_after_an_unload_that_failed_to_stop(
        hass, mock_config_entry, camera
    )

    camera.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_a_refusal_after_settings_were_checked_still_asks(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test settings checked and saved call off only the refusals heard before.

    The device can refuse them again later, as when the password is changed on it.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("stuck"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    form = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    assert result["reason"] == "reconfigure_restart_required"

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_image_settings")
async def test_a_stream_refused_after_a_failed_stop_stops_the_image_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the same with image settings, whose coordinators the unload shut down."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    camera = mock_hikcamera.return_value

    await _async_refused_after_an_unload_that_failed_to_stop(
        hass, mock_config_entry, camera
    )

    camera.disconnect.assert_called_once()
    assert isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_a_stream_that_is_only_down_does_not_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the callback is called for every change of the stream."""
    await setup_integration(hass, mock_config_entry)

    camera = mock_hikcamera.return_value
    camera.stream_connected = False
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


async def test_credentials_refused_before_the_watch_started_start_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a refusal that came while the entry was still being set up is not lost.

    Nor is the rejected password sent again to discover the image settings.
    """
    mock_hikcamera.return_value.stream_auth_failed = True

    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.get_image_settings.assert_not_called()
    mock_hikcamera.return_value.disconnect.assert_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_the_first_read_is_not_sent_once_the_stream_was_refused(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a refusal during the discovery stops the first read of the values too."""
    camera = mock_hikcamera.return_value
    settings = mock_image_settings.get_image_settings.return_value

    def _discover() -> list:
        camera.stream_auth_failed = True
        return settings

    mock_image_settings.get_image_settings.side_effect = _discover

    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.get_image_values.assert_not_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_a_discovery_queued_when_the_stream_is_refused_is_not_sent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a discovery request that starts after the stream was refused is not sent.

    The request was checked before it was queued, but a busy executor started it
    late.
    """
    reads = iter([False])
    type(mock_hikcamera.return_value).stream_auth_failed = PropertyMock(
        side_effect=lambda: next(reads, True)
    )

    await setup_integration(hass, mock_config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.get_image_settings.assert_not_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_credentials_rejected_by_the_event_stream_stop_the_image_settings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the image settings do not send the rejected password either."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "number.front_camera_brightness"
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE
    reads = mock_image_settings.get_image_values.call_count

    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(SCAN_INTERVAL * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert mock_image_settings.get_image_values.call_count == reads
    camera.disconnect.assert_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_a_read_that_ends_after_the_stream_was_refused_shows_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a read running when the stream is refused does not bring the entities back.

    It ends with the old password's answer: the entities stay unavailable, and the
    polling stays stopped.
    """
    await setup_integration(hass, mock_config_entry)
    entity_id = "number.front_camera_brightness"
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    values = mock_image_settings.get_image_values.return_value
    started = threading.Event()
    release = threading.Event()

    def _slow_read(*args: object, **kwargs: object) -> object:
        started.set()
        release.wait(10)
        return values

    mock_image_settings.get_image_values.side_effect = _slow_read
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_add_executor_job(started.wait, 10)

    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    try:
        await hass.async_add_executor_job(_credentials_callback(camera), "")
        for _ in range(10):
            await asyncio.sleep(0)
    finally:
        release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    reads = mock_image_settings.get_image_values.call_count
    freezer.tick(SCAN_INTERVAL * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert coordinator.credentials_rejected
    assert mock_image_settings.get_image_values.call_count == reads
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_credentials_rejected_by_the_stream_are_dealt_with_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the callback, which is called for every change, does not repeat itself."""
    await setup_integration(hass, mock_config_entry)

    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    callback = _credentials_callback(camera)
    for _ in range(3):
        await hass.async_add_executor_job(callback, "")
        await hass.async_block_till_done(wait_background_tasks=True)

    camera.disconnect.assert_called_once()
    assert len(hass.config_entries.flow.async_progress()) == 1


async def test_nothing_is_sent_while_the_stream_is_being_stopped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a write that comes while the stream is stopped does not send the password."""
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    started = threading.Event()
    release = threading.Event()

    def disconnect() -> None:
        started.set()
        release.wait(10)

    # A plain function, so that it runs in a thread and blocks only itself.
    camera.disconnect = disconnect
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_add_executor_job(started.wait, 10)

    try:
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                NUMBER_DOMAIN,
                NumberService.SET_VALUE,
                {
                    TargetKey.ENTITY_ID: "number.front_camera_brightness",
                    NumberServiceArgument.VALUE: 20,
                },
                blocking=True,
            )
    finally:
        release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.set_image_setting.assert_not_called()


async def test_a_failed_stream_stop_after_the_stream_was_refused_still_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test new credentials are asked for even if the stream could not be stopped.

    Nothing else would ask for them: the refusal is dealt with once. Nor stop the
    stream, which still sends the rejected ones: the stop is tried again.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    camera.disconnect.side_effect = [RuntimeError("thread stuck"), None]
    camera.stream_auth_failed = True

    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Error while stopping the event stream of Front Camera" in caplog.text
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert camera.disconnect.call_count == 1

    freezer.tick(STOP_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert camera.disconnect.call_count == 2
    camera.disconnect.side_effect = None


async def test_no_reauth_once_home_assistant_stops_while_the_stream_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the refusal of the stream starts no flow once Home Assistant stops."""
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value

    def _stopping_meanwhile() -> None:
        hass.loop.call_soon_threadsafe(hass.set_state, CoreState.stopping)

    camera.disconnect.side_effect = _stopping_meanwhile
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.set_state(CoreState.running)

    camera.disconnect.assert_called_once()
    assert not hass.config_entries.flow.async_progress()


async def test_no_reauth_for_a_refusal_heard_after_the_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a refusal that was queued before the unload asks for nothing.

    The unload stopped the stream: a reauthentication would outlive the entry.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(callback, "")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_image_settings")
async def test_refusals_heard_together_are_dealt_with_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test two refusals heard while a request runs are dealt with once.

    The first waits for the request to end before it stops the stream.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)
    camera.stream_auth_failed = True

    def heard_twice() -> None:
        callback("")
        callback("")

    with patch.object(
        coordinator, "async_stream_rejected", wraps=coordinator.async_stream_rejected
    ) as rejected:
        async with coordinator.lock:
            await hass.async_add_executor_job(heard_twice)
            await hass.async_block_till_done()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert rejected.await_count == 1
    assert len(hass.config_entries.flow.async_progress()) == 1


@pytest.mark.parametrize("meanwhile", ["reloaded", "unloading"])
async def test_no_reauth_once_the_entry_changed_while_the_stream_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    meanwhile: str,
) -> None:
    """Test a refusal asks for nothing once the entry was set up again, or unloads.

    A new setup has a stream of its own; an entry that unloads needs nothing.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)

    async def stop(hass: HomeAssistant, data: HikvisionData) -> None:
        if meanwhile == "reloaded":
            mock_config_entry.runtime_data = dataclasses.replace(data)
        else:
            mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)

    camera.stream_auth_failed = True
    with patch("homeassistant.components.hikvision.async_stop_stream", stop):
        await hass.async_add_executor_job(callback, "")
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)


async def test_credentials_watch_is_removed_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test nothing is left registered on a camera that is shut down."""
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    camera.remove_update_callback.assert_any_call(
        callback, f"{TEST_DEVICE_ID}.{STREAM_CREDENTIALS}"
    )


async def test_reauth_is_asked_again_when_a_reconfigure_form_is_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entry does not stay stopped, without a prompt, behind a form."""
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    # Home Assistant does not start a reauthentication next to the form.
    camera.disconnect.assert_called_once()
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_RECONFIGURE]

    # Still open: nothing changes.
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_RECONFIGURE]

    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]


async def test_a_dismissed_prompt_is_not_brought_back_by_a_closed_form(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refusal while the prompt and a form are open asks nothing later."""
    await setup_integration(hass, mock_config_entry)
    mock_config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    form = await mock_config_entry.start_reconfigure_flow(hass)

    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    for flow in hass.config_entries.flow.async_progress():
        hass.config_entries.flow.async_abort(flow["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert form["type"] is FlowResultType.FORM
    assert hass.config_entries.flow.async_progress() == []


async def test_a_prompt_home_assistant_opened_itself_ends_the_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a prompt dismissed is not brought back by the wait for a closed form.

    Home Assistant opens one itself after a setup that failed with the credentials,
    as when the form closes while the setup cleans up.
    """
    await setup_integration(hass, mock_config_entry)
    form = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    hass.config_entries.flow.async_abort(form["flow_id"])
    mock_config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    for flow in hass.config_entries.flow.async_progress():
        hass.config_entries.flow.async_abort(flow["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []


async def test_settings_saved_unchanged_after_a_failed_unload_end_the_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test settings the device took, the refused ones too, ask for no credentials.

    The password was set back on the device: the entry waits for the restart.
    """
    await setup_integration(hass, mock_config_entry)
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("boom"),
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    form = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await hass.config_entries.flow.async_configure(
        form["flow_id"],
        {
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_USERNAME: TEST_USERNAME,
        },
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_restart_required"
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.parametrize(
    "refused",
    [
        # While discovering the image settings...
        "get_image_settings",
        # ...or reading their first values.
        "get_image_values",
    ],
)
@pytest.mark.usefixtures("mock_hikcamera")
async def test_reauth_is_asked_once_a_form_closes_after_a_failed_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    freezer: FrozenDateTimeFactory,
    refused: str,
) -> None:
    """Test a setup refused while a form is open still asks once it is closed.

    Home Assistant cleans up the failed setup as it would unload it: the wait for
    the form must outlive that, as the entry stays stopped.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    getattr(mock_image_settings, refused).side_effect = ISAPIAuthError("No", 401)

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_RECONFIGURE]

    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_reauth_is_asked_once_a_form_closes_after_a_cancelled_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a setup refused, then cancelled, while a form is open still asks.

    Home Assistant marks the setup failed before it cleans it up: the wait for the
    form must outlive that, as the entry stays stopped.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    settings = mock_image_settings.get_image_settings.return_value
    started, release = threading.Event(), threading.Event()

    def _discover(*args: object, **kwargs: object) -> object:
        started.set()
        release.wait(5)
        return settings

    mock_image_settings.get_image_settings.side_effect = _discover
    reload = hass.async_create_task(
        hass.config_entries.async_reload(mock_config_entry.entry_id)
    )
    assert await hass.async_add_executor_job(started.wait, 5)
    # Refused meanwhile, as by the event stream.
    async_start_reauth(hass, mock_config_entry)
    reload.cancel()
    release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await reload
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_RECONFIGURE]

    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_failed_setups_behind_a_form_keep_one_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test two setups refused while a form is open bring one prompt, once.

    Each has its own runtime data, half a wait apart: a second wait would bring
    the prompt back once the user closed it.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError("No", 401)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(REAUTH_RETRY_INTERVAL / 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR

    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL / 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    [reauth] = hass.config_entries.flow.async_progress()
    assert reauth["context"]["source"] == SOURCE_REAUTH
    hass.config_entries.flow.async_abort(reauth["flow_id"])
    for _ in range(2):
        freezer.tick(REAUTH_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert not hass.config_entries.flow.async_progress()


async def _async_tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _sources(hass: HomeAssistant) -> list[str]:
    return [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ]


async def test_reauth_is_asked_once_a_form_closes_after_a_refused_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a setup refused at its first connection, while a form is open, asks later.

    It has no runtime data yet: the wait keeps the settings it connected with.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert _sources(hass) == [SOURCE_RECONFIGURE]
    hass.config_entries.flow.async_abort(result["flow_id"])
    await _async_tick(hass, freezer)
    assert _sources(hass) == [SOURCE_REAUTH]


async def test_a_wait_does_not_ask_while_a_setup_runs(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a check of the wait during a setup waits for its outcome.

    The setup loads: the wait ends, with no prompt for credentials that work.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.config_entries.flow.async_abort(result["flow_id"])
    camera.get_id = TEST_DEVICE_ID
    camera.auth_failed = False
    states: list[ConfigEntryState] = []

    @callback
    def check() -> None:
        states.append(mock_config_entry.state)
        async_fire_time_changed(hass)

    def start_stream() -> None:
        # The next check of the wait comes while the setup runs.
        freezer.tick(REAUTH_RETRY_INTERVAL)
        hass.loop.call_soon_threadsafe(check)

    camera.start_stream.side_effect = start_stream
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert states == [ConfigEntryState.SETUP_IN_PROGRESS]
    assert mock_config_entry.state is ConfigEntryState.LOADED
    await _async_tick(hass, freezer)
    assert not hass.config_entries.flow.async_progress()


async def test_a_setup_refused_after_a_failed_one_takes_over_its_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the wait a failed setup kept is for the later setup it refused too.

    That one loaded: a wait still for the failed one would end at its next check,
    as the entry is set up again, and nothing would ask once the form is closed.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    camera.get_id = TEST_DEVICE_ID
    camera.auth_failed = False
    camera.add_update_callback.reset_mock()
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    await _async_tick(hass, freezer)
    assert _sources(hass) == [SOURCE_RECONFIGURE]

    hass.config_entries.flow.async_abort(result["flow_id"])
    await _async_tick(hass, freezer)
    assert _sources(hass) == [SOURCE_REAUTH]


async def test_a_wait_taken_over_ends_when_that_setup_unloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the setup that took over the wait ends it when it unloads, as its own.

    The next setup cannot connect at all: it is retried, and asks if refused.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    camera.get_id = TEST_DEVICE_ID
    camera.auth_failed = False
    camera.add_update_callback.reset_mock()
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    camera.get_id = None
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    hass.config_entries.flow.async_abort(result["flow_id"])
    await _async_tick(hass, freezer)

    assert not hass.config_entries.flow.async_progress()


async def test_the_wait_kept_after_a_failed_setup_ends_once_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a wait kept through a setup that loaded ends once the entry is unloaded.

    The failed setup's clean up took the unload callback that would end it.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    camera.get_id = TEST_DEVICE_ID
    camera.auth_failed = False
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.config_entries.flow.async_abort(result["flow_id"])
    await _async_tick(hass, freezer)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("ended_by", ["removed", "disabled", "loaded_again"])
async def test_the_wait_kept_after_a_failed_setup_ends_with_the_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
    ended_by: str,
) -> None:
    """Test the wait a failed setup keeps asks nothing once the entry is gone.

    Nor once it was set up again with the credentials working.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    values = mock_image_settings.get_image_values.return_value
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError("No", 401)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.config_entries.flow.async_abort(result["flow_id"])

    if ended_by == "removed":
        await hass.config_entries.async_remove(mock_config_entry.entry_id)
    elif ended_by == "disabled":
        await hass.config_entries.async_set_disabled_by(
            mock_config_entry.entry_id, ConfigEntryDisabler.USER
        )
    else:
        mock_image_settings.get_image_values.side_effect = None
        mock_image_settings.get_image_values.return_value = values
        mock_hikcamera.return_value.stream_auth_failed = False
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        assert mock_config_entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not hass.config_entries.flow.async_progress()


async def test_reauth_is_asked_again_only_once_behind_a_closed_form(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the prompt that came back is not brought back again once it is closed.

    The user may close it on purpose: the entry stays as it is until a reload.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    [reauth] = hass.config_entries.flow.async_progress()

    hass.config_entries.flow.async_abort(reauth["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


async def test_reauth_is_not_asked_again_once_the_entry_is_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the wait for a closed form ends with the entry."""
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({CONF_PASSWORD: "corrected"}, id="password"),
        pytest.param({CONF_HOST: "192.0.2.2"}, id="host"),
        pytest.param({CONF_PORT: 8080}, id="port"),
        pytest.param({CONF_SSL: True}, id="ssl"),
    ],
)
async def test_reauth_is_not_asked_again_once_new_credentials_were_saved(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
    changes: dict[str, object],
) -> None:
    """Test the wait for a closed form ends without asking once it has no reason to.

    Saving the form reloads the entry, and the unload of that reload can fail,
    with the new settings saved: a password, or where and how the device is
    reached, which the form checked already.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **changes}
    )
    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Nor later: the wait is over.
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


async def test_reauth_is_waited_for_once_however_often_it_is_asked(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a second request behind the same form does not add a second wait.

    An unload that fails asks again: a second wait would bring the prompt back
    after the user closed the one the first brought.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(REAUTH_RETRY_INTERVAL / 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # Asked again, half a wait later.
    async_start_reauth(hass, mock_config_entry)

    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL / 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    [reauth] = hass.config_entries.flow.async_progress()
    hass.config_entries.flow.async_abort(reauth["flow_id"])
    for _ in range(2):
        freezer.tick(REAUTH_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


async def test_a_wait_ends_once_reauth_is_asked_after_the_form_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a request that opens the prompt ends the wait for the form.

    An unload that fails can ask again before the wait looks: the prompt opens
    then, and the wait must not bring it back once the user closed it.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.config_entries.flow.async_abort(result["flow_id"])

    async_start_reauth(hass, mock_config_entry)
    [reauth] = hass.config_entries.flow.async_progress()
    assert reauth["context"]["source"] == SOURCE_REAUTH
    hass.config_entries.flow.async_abort(reauth["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("when", ["while_unloading", "after"])
async def test_a_stream_refused_around_a_failed_unload_waits_for_the_form(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
    when: str,
) -> None:
    """Test a refusal around a failed unload asks once an open form is closed.

    Home Assistant asks for nothing while a form of the entry is open. Closed
    without a change, the device would stay stopped without a prompt.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)

    async def _refused() -> None:
        camera.stream_auth_failed = True
        await hass.async_add_executor_job(callback, "")
        await hass.async_block_till_done(wait_background_tasks=True)

    async def _failing_unload(*args: object) -> None:
        if when == "while_unloading":
            await _refused()
        raise HomeAssistantError("stuck")

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _failing_unload
    ):
        assert not await hass.config_entries.async_unload(mock_config_entry.entry_id)
    if when == "after":
        await _refused()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_RECONFIGURE]

    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    [reauth] = hass.config_entries.flow.async_progress()
    assert reauth["context"]["source"] == SOURCE_REAUTH


async def test_reauth_is_asked_after_an_unload_that_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the wait goes on while the entry unloads, and asks if the unload fails.

    The entry is then still stopped, with the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True
    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_config_entry.mock_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS)
    hass.config_entries.flow.async_abort(result["flow_id"])
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not hass.config_entries.flow.async_progress()

    # The unload failed.
    mock_config_entry.mock_state(hass, ConfigEntryState.FAILED_UNLOAD)
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == [SOURCE_REAUTH]


async def test_the_wait_for_a_closed_form_ends_when_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the timer is one Home Assistant cancels as it stops.

    Stopping does not unload the entry.
    """
    await setup_integration(hass, mock_config_entry)
    await mock_config_entry.start_reconfigure_flow(hass)
    camera = mock_hikcamera.return_value
    camera.stream_auth_failed = True

    with patch(
        "homeassistant.components.hikvision.coordinator.async_track_time_interval",
        wraps=async_track_time_interval,
    ) as track:
        await hass.async_add_executor_job(_credentials_callback(camera), "")
        await hass.async_block_till_done(wait_background_tasks=True)

    track.assert_called_once()
    assert track.call_args.kwargs["cancel_on_shutdown"] is True


async def test_a_stream_callback_queued_before_the_unload_does_nothing_after_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test an old stream does not start a reauthentication on an unloaded entry."""
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    callback = _credentials_callback(camera)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    camera.disconnect.reset_mock()

    camera.stream_auth_failed = True
    await hass.async_add_executor_job(callback, "")
    await hass.async_block_till_done(wait_background_tasks=True)

    camera.disconnect.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


async def test_a_camera_that_stays_out_of_reach_does_not_stop_the_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the entry is not reloaded, which restarts the stream, to try again."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    reads = mock_image_settings.get_image_settings.call_count

    for _ in range(3):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # It was read again each time, with a client that was closed after use.
    assert mock_image_settings.get_image_settings.call_count == reads + 3
    assert mock_image_settings.close.call_count == 3 + 1
    # The entry, and its event stream, were left alone.
    assert mock_hikcamera.call_count == 1
    mock_hikcamera.return_value.disconnect.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Once it can be read the entry is loaded again, once.
    mock_image_settings.get_image_settings.side_effect = None
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_hikcamera.call_count == 2
    assert mock_config_entry.runtime_data.image_coordinators


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_retry_stops_when_the_camera_rejects_the_password(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry does not send a rejected password again."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_settings.side_effect = ISAPIAuthError("No", 401)
    mock_image_settings.get_image_settings.reset_mock()

    for _ in range(3):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_image_settings.get_image_settings.call_count == 1
    assert not mock_config_entry.runtime_data.image_coordinators


@pytest.mark.usefixtures("mock_hikcamera")
async def test_no_reload_when_the_password_is_refused_during_the_last_probe(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a reload would not send the refused password again."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data

    def get_image_values() -> dict[str, str]:
        # The event stream is refused the password while the probe is running.
        data.login_rejected = True
        return {}

    mock_image_settings.get_image_settings.side_effect = None
    mock_image_settings.get_image_values.side_effect = get_image_values
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data is data
    assert data.image_coordinators == []


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_probe_that_ends_during_the_unload_does_not_load_the_entry_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a probe that was running when the entry was unloaded does not reload it."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    release = threading.Event()

    def get_image_values() -> dict[str, str]:
        started.set()
        assert release.wait(5)
        return {}

    mock_image_settings.get_image_settings.side_effect = None
    # A plain function, so that it runs in a thread and blocks only itself.
    mock_image_settings.get_image_values = get_image_values
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    async with asyncio.timeout(5):
        while not started.is_set():
            await asyncio.sleep(0)

    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    # The clock is frozen, so wait for the state, not for time.
    async with asyncio.timeout(5):
        while mock_config_entry.state is ConfigEntryState.LOADED:
            await asyncio.sleep(0)
    release.set()
    await unload
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_values_are_not_read_if_the_password_is_refused_meanwhile(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a probe checks again between its two requests."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    data = mock_config_entry.runtime_data

    def get_image_settings() -> list:
        # The event stream is refused the password while this is being read.
        data.login_rejected = True
        return []

    mock_image_settings.get_image_settings.side_effect = get_image_settings
    mock_image_settings.get_image_values.reset_mock()
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.get_image_values.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_probe_refused_the_password_asks_for_new_credentials(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the rejection is entry-wide, so that nothing else sends the password."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)

    mock_image_settings.get_image_settings.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.runtime_data.login_rejected
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_401_is_marked_in_its_worker(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 a probe gets is marked before the loop deals with it.

    A snapshot or a request queued behind it must not send the password again.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_settings.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with patch("homeassistant.components.hikvision._async_login_rejected"):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    data = mock_config_entry.runtime_data
    assert data.rejected_in_a_worker
    assert not data.login_rejected


@pytest.mark.usefixtures("mock_hikcamera")
async def test_no_retry_once_a_worker_got_a_401(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry heeds a 401 a worker marked, before the loop records it."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    client = mock_isapi_client.return_value
    client.reset_mock()
    mock_config_entry.runtime_data.rejected_in_a_worker = True

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_not_called()
    client.get_image_settings.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_probe_of_an_earlier_setup_does_not_reload_the_new_one(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a slow probe that ends after a reload leaves the new setup alone."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    old = mock_config_entry.runtime_data
    started = threading.Event()
    release = threading.Event()

    def get_image_values() -> dict[str, str]:
        started.set()
        assert release.wait(5)
        return {}

    mock_image_settings.get_image_settings.side_effect = None
    # A plain function, so that it runs in a thread and blocks only itself.
    mock_image_settings.get_image_values = get_image_values
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    async with asyncio.timeout(5):
        while not started.is_set():
            await asyncio.sleep(0)

    # A new setup took the place of the one that started the probe.
    new = dataclasses.replace(old)
    mock_config_entry.runtime_data = new
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data is new


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_probe_of_an_earlier_setup_does_not_reject_the_new_password(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a refusal that comes after a reload is not held against the new setup."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    release = threading.Event()

    def get_image_values() -> dict[str, str]:
        started.set()
        assert release.wait(5)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.get_image_settings.side_effect = None
    mock_image_settings.get_image_values = get_image_values
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    async with asyncio.timeout(5):
        while not started.is_set():
            await asyncio.sleep(0)

    new = dataclasses.replace(mock_config_entry.runtime_data)
    mock_config_entry.runtime_data = new
    mock_hikcamera.return_value.disconnect.reset_mock()
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not new.login_rejected
    mock_hikcamera.return_value.disconnect.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_busy_recorder_is_read_as_a_recorder_when_it_answers_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a camera endpoint that is not there leads to the channels of a recorder."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)

    client.get_image_settings.side_effect = ISAPINotSupportedError("Not found", 404)
    client.get_image_channels.side_effect = None
    client.get_image_channels.reset_mock()
    client.get_image_channels.return_value = [ImageChannelInfo(1, True, 1)]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    client.get_image_channels.assert_called_once()
    reload.assert_called_once_with(mock_config_entry.entry_id)
    # Set up again as an NVR at once.
    assert mock_config_entry.data[CONF_RECORDER] is True


async def test_a_busy_recorder_that_makes_up_its_id_is_not_read_as_one_by_a_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a retry does not set up again as a recorder a device of a made-up ID.

    It makes one up anew at each connection, which the entry does not keep, as the
    setup checks: set up again as a recorder, its entities would be registered
    under yet another ID.
    """
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)

    client.get_image_settings.side_effect = ISAPINotSupportedError("Not found", 404)
    client.get_image_channels.side_effect = None
    client.get_image_channels.reset_mock()
    client.get_image_channels.return_value = [ImageChannelInfo(1, True, 1)]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_not_called()
    assert CONF_RECORDER not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_that_lists_no_camera_is_not_a_recorder(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a device that lists no camera is not set up again as an NVR."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("busy")
    await setup_integration(hass, mock_config_entry)

    client.get_image_settings.side_effect = ISAPINotSupportedError("Not found", 404)
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(1, False, None)]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_not_called()
    assert CONF_RECORDER not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize("status", [500, 503])
async def test_a_camera_that_answered_busy_is_read_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    status: int,
) -> None:
    """Test a server error of the camera is tried again, without a manual reload."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIError("busy", status)
    await setup_integration(hass, mock_config_entry)

    client.get_image_settings.side_effect = None
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIError("unavailable", 503),
        ISAPIAuthError("Insufficient permissions", 403),
    ],
    ids=["server_error", "forbidden"],
)
async def test_a_retry_falls_back_to_the_recorder_on_a_server_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
) -> None:
    """Test a recorder that refuses the camera endpoint is not retried forever.

    Also with a 403, as the setup does.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)

    # Its recorder endpoints work, the camera's does not.
    client.get_image_settings.side_effect = error
    client.get_image_channels.side_effect = None
    client.get_image_channels.reset_mock()
    client.get_image_channels.return_value = [ImageChannelInfo(1, True, 1)]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    client.get_image_channels.assert_called_once()
    reload.assert_called_once_with(mock_config_entry.entry_id)
    # Set up again as an NVR at once.
    assert mock_config_entry.data[CONF_RECORDER] is True


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_that_reads_the_camera_settings_finds_no_recorder(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a camera whose settings answer is not taken for a recorder.

    Its values fail, and it also lists channels: as an NVR, its image entities
    would be replaced. Recorded as a camera, as the setup does.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)

    client.get_image_settings.side_effect = None
    client.get_image_settings.return_value = []
    client.get_image_values.side_effect = ISAPIError("unavailable", 503)
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(1, True, 1)]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert CONF_RECORDER not in mock_config_entry.data
    assert mock_config_entry.data[CONF_CAMERA_ENDPOINTS] == TEST_DEVICE_ID
    reload.assert_not_called()


async def test_entities_a_disabled_recorder_found_by_a_retry_disabled_stay_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the reload after a retry found a recorder keeps them disabled.

    Its platforms move the reported ones to their cameras' devices, enabled: they
    stay disabled there. One not reported stays on the recorder, disabled by it.
    """
    mock_hikcamera.return_value.current_event_states = {"Motion": [(False, 1)]}
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    mock_config_entry.add_to_hass(hass)
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    motion, staying = (
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{TEST_DEVICE_ID}_Motion_{channel}",
            config_entry=mock_config_entry,
            device_id=recorder.id,
        )
        for channel in (1, 3)
    )
    device_registry.async_update_device(
        recorder.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await setup_integration(hass, mock_config_entry)

    client.get_image_settings.side_effect = ISAPIError("unavailable", 503)
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(1, True, 1)]
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.data[CONF_RECORDER] is True
    assert mock_config_entry.state is ConfigEntryState.LOADED
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    kept = entity_registry.async_get(motion.entity_id)
    assert kept.device_id == channel.id
    assert kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    left = entity_registry.async_get(staying.entity_id)
    assert left.device_id == recorder.id
    assert left.disabled_by is er.RegistryEntryDisabler.DEVICE


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_does_not_take_a_camera_read_before_for_a_recorder(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a camera whose image settings were read before stays a camera.

    Set up as an NVR, its image entities would be replaced by new ones.
    """
    client = mock_isapi_client.return_value
    # It lists no setting: its camera endpoints still answered.
    client.get_image_settings.side_effect = None
    client.get_image_settings.return_value = []
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.data[CONF_CAMERA_ENDPOINTS] == TEST_DEVICE_ID
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    client.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    client.get_image_settings.side_effect = ISAPIError("unavailable", 503)
    client.get_image_channels.side_effect = None
    client.get_image_channels.reset_mock()
    client.get_image_channels.return_value = [ImageChannelInfo(1, True, 1)]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    client.get_image_channels.assert_not_called()
    reload.assert_not_called()
    assert CONF_RECORDER not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_busy_camera_and_recorder_list_are_each_read_once_a_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the list of a recorder is read once per retry, though both failed."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIError("busy", 503)
    client.get_image_channels.side_effect = ISAPIError("busy", 503)
    await setup_integration(hass, mock_config_entry)
    client.get_image_channels.reset_mock()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.get_image_channels.call_count == 1


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_camera_error_is_logged_once_when_it_is_no_recorder_either(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the recorder endpoints a camera fails on too only log for debugging.

    The device may simply not be a recorder: its own error is the one that matters.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIError("bad request", 400)
    client.get_image_channels.side_effect = ISAPIError("busy", 503)

    await setup_integration(hass, mock_config_entry)

    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == "homeassistant.components.hikvision"
        and record.levelno >= logging.WARNING
    ] == [f"Unable to read the image settings of {TEST_HOST}: bad request"]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_event_platforms_do_not_wait_for_the_image_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the entities of the events exist before the image settings are read."""
    steps: list[tuple[str, set[Platform]]] = []
    forward = hass.config_entries.async_forward_entry_setups
    discover = mock_image_settings.get_image_settings.return_value

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        steps.append(("forward", set(platforms)))
        await forward(entry, platforms)

    def _read(*args: object, **kwargs: object) -> object:
        steps.append(("read", set()))
        return discover

    mock_image_settings.get_image_settings.side_effect = _read
    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)

    # One platform at a time.
    assert steps == [
        *(("forward", {p}) for p in EVENT_PLATFORMS if p in PLATFORMS),
        ("read", set()),
        *(("forward", {p}) for p in PLATFORMS if p not in EVENT_PLATFORMS),
    ]


async def test_no_connection_is_made_with_settings_replaced_before_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the device is not connected to once new settings were saved.

    Saved while the job waited for a worker.
    """
    executor_job = hass.async_add_executor_job
    jobs: list[Any] = []

    def _late_job(target: Any, *args: Any) -> asyncio.Future[Any]:
        # The first job of the entry's setup is the connection.
        if mock_config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
            if not jobs:
                _replace_password(hass, mock_config_entry)
            jobs.append(target)
        return executor_job(target, *args)

    with patch.object(hass, "async_add_executor_job", _late_job):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_hikcamera.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_cancelled_setup_waits_for_the_channels_it_reads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_get_channels: MagicMock,
) -> None:
    """Test a setup cancelled while it reads the channels waits for the request.

    A reload must not connect while it still runs with the old settings.
    """
    channels = mock_hik_get_channels.return_value
    started, release = threading.Event(), threading.Event()

    def _read_channels(*args: object) -> list[MagicMock]:
        started.set()
        release.wait(5)
        return channels

    mock_hik_get_channels.side_effect = _read_channels
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    assert await hass.async_add_executor_job(started.wait, 5)
    setup.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    still_waiting = not setup.done()
    release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await setup
    await hass.async_block_till_done()

    assert still_waiting


async def test_a_reload_with_new_settings_stops_the_stream_first(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the stream is stopped before the platforms once new settings are saved.

    The cameras can wait a while for what got their source as they unload.
    """
    await setup_integration(hass, mock_config_entry)
    disconnect = mock_hikcamera.return_value.disconnect
    unload = hass.config_entries.async_unload_platforms_or_raise
    stopped_first: list[bool] = []

    async def _unload(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        stopped_first.append(disconnect.called)
        await unload(entry, platforms)

    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
    )
    with patch.object(hass.config_entries, "async_unload_platforms_or_raise", _unload):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert stopped_first == [True]
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_events_of_an_nvr_are_not_read_with_settings_replaced_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_hik_get_channels: MagicMock,
) -> None:
    """Test the events are not asked for once new settings were saved.

    Saved while the channels were read: the old ones must not be sent again.
    """
    channels = mock_hik_get_channels.return_value

    def _read_channels(*args: object) -> list[MagicMock]:
        _replace_password(hass, mock_config_entry)
        return channels

    mock_hik_get_channels.side_effect = _read_channels

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_hik_get_channels.assert_called_once()
    mock_hikcamera.return_value.get_event_triggers.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_channels_of_an_nvr_are_not_read_with_settings_replaced(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_hik_get_channels: MagicMock,
) -> None:
    """Test the channels are not asked for once new settings were saved.

    Saved before the job runs, as a busy executor can start it late.
    """
    executor_job = hass.async_add_executor_job

    replaced: list[bool] = []

    def _late_job(target: Any, *args: Any) -> asyncio.Future[Any]:
        # The first job once the device is connected to: the first request.
        if mock_hikcamera.called and not replaced:
            replaced.append(True)
            _replace_password(hass, mock_config_entry)
        return executor_job(target, *args)

    with patch.object(hass, "async_add_executor_job", _late_job):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_hik_get_channels.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_stream_is_not_started_with_settings_replaced_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the stream is not started once new settings were saved before it starts.

    The events of an NVR are read in the executor first, and a busy executor can
    start the stream later still.
    """
    camera = mock_hikcamera.return_value

    def _read_events(*args: object) -> dict[str, list[int]]:
        _replace_password(hass, mock_config_entry)
        return {"VMD": [1, 2]}

    camera.get_event_triggers.side_effect = _read_events

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    camera.start_stream.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_nvr_whose_settings_were_replaced_during_its_platforms_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test an NVR's setup ends when new settings were saved as its platforms set up.

    Its event stream must not go on with the old ones.
    """
    forward = hass.config_entries.async_forward_entry_setups

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        await forward(entry, platforms)
        _replace_password(hass, entry)

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_a_setup_that_fails_while_reading_the_image_settings_leaves_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test nothing the setup started stays behind when it fails after the events.

    A setup that fails does not call async_unload_entry.
    """
    # What stops a setup, as new settings saved meanwhile do.
    mock_image_settings.get_image_settings.side_effect = ConfigEntryError("boom")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    # The entities were unloaded: what is left is what Home Assistant shows for
    # an entry that is not loaded, not entities that are still running.
    states = [
        hass.states.get(entity_id)
        for domain in ("binary_sensor", "camera")
        for entity_id in hass.states.async_entity_ids(domain)
    ]
    assert states
    assert all(state.state == STATE_UNAVAILABLE for state in states)
    # The client is closed, and the stream is stopped.
    mock_image_settings.close.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_unexpected_error_reading_the_image_settings_leaves_them_out(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera whose image settings cannot be parsed is still set up.

    They are optional: the video and the events go on without them.
    """
    mock_image_settings.get_image_settings.side_effect = ValueError("bad XML")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not mock_config_entry.runtime_data.image_coordinators
    assert "Unexpected error reading the image settings" in caplog.text


async def test_a_setup_that_fails_after_reading_the_image_settings_leaves_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the client and the stream are released when the image platforms fail."""
    forward = hass.config_entries.async_forward_entry_setups
    calls = 0

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        nonlocal calls
        calls += 1
        if platforms[0] not in EVENT_PLATFORMS:
            raise RuntimeError("boom")
        await forward(entry, platforms)

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_image_settings.close.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called_once()


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_image_platforms_set_up_before_a_failure_are_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the next setup works after one that failed once the switches were set up.

    A failed setup does not remove its entity platforms: one left behind would make
    the next setup fail with "has already been setup".
    """
    forward = hass.config_entries.async_forward_entry_setups
    calls = 0

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        nonlocal calls
        calls += 1
        await forward(entry, platforms)
        if Platform.SWITCH in platforms:
            raise RuntimeError("boom")

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.states.get(HLC_SWITCH).state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_SWITCH).state == STATE_ON


async def test_image_platforms_set_up_before_a_cancel_are_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test the next setup works after one cancelled once the switches were set up.

    A platform left behind would make the next setup fail with "has already been
    setup", and the client it uses is closed.
    """
    forward = hass.config_entries.async_forward_entry_setups
    calls = 0

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        nonlocal calls
        calls += 1
        await forward(entry, platforms)
        if Platform.SWITCH in platforms:
            raise asyncio.CancelledError

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)
    # Core reports a setup cancelled from within as failed.
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_image_settings.close.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert hass.states.get(HLC_SWITCH).state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_SWITCH).state == STATE_ON


@pytest.mark.usefixtures("mock_image_settings")
@pytest.mark.parametrize("platform", [binary_sensor, switch])
async def test_a_setup_cancelled_while_a_platform_sets_up_waits_for_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    platform: ModuleType,
) -> None:
    """Test the clean-up of a cancelled setup waits for the platforms' setups.

    Home Assistant shields them: one still running would add its entities after
    its platform was unloaded, and the next setup would fail.
    """
    started = asyncio.Event()
    release = asyncio.Event()
    setup_entry = platform.async_setup_entry

    async def _slow_setup_entry(*args: Any) -> None:
        started.set()
        await release.wait()
        await setup_entry(*args)

    unload = hass.config_entries.async_unload_platforms
    unloaded: list[bool] = []

    async def _unload(*args: Any) -> bool:
        unloaded.append(release.is_set())
        return await unload(*args)

    mock_config_entry.add_to_hass(hass)
    with (
        patch.object(platform, "async_setup_entry", _slow_setup_entry),
        patch.object(hass.config_entries, "async_unload_platforms", _unload),
    ):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await started.wait()
        setup.cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        with contextlib.suppress(asyncio.CancelledError):
            await setup
        await hass.async_block_till_done()

    assert unloaded == [True]
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_a_setup_cancelled_while_the_stream_starts_stops_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a setup cancelled while the stream starts stops it once it has started.

    Its thread would keep the process from ending, with nothing left to stop it.
    """
    camera = mock_hikcamera.return_value
    started = threading.Event()
    release = threading.Event()

    def _start_stream() -> None:
        started.set()
        release.wait(5)

    camera.start_stream.side_effect = _start_stream
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await hass.async_add_executor_job(started.wait, 5)
    setup.cancel()
    await asyncio.sleep(0)
    # Not before the start has ended: the disconnect would find no thread.
    camera.disconnect.assert_not_called()
    release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await setup
    await hass.async_block_till_done()

    camera.disconnect.assert_called_once()


async def test_a_setup_that_fails_while_setting_up_the_event_platforms_leaves_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the event platforms and the stream are stopped when their setup fails.

    A failed setup does not call async_unload_entry, so the stream would keep
    running, and a platform left behind would make the next setup fail.
    """
    forward = hass.config_entries.async_forward_entry_setups
    unload = hass.config_entries.async_unload_platforms
    stopped_first: list[bool] = []

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        await forward(entry, platforms)
        raise RuntimeError("boom")

    async def _unload(entry: MockConfigEntry, platforms: list[Platform]) -> bool:
        # The stream logs in no more while the cameras wait for their users.
        stopped_first.append(mock_hikcamera.return_value.disconnect.called)
        return await unload(entry, platforms)

    with (
        patch.object(hass.config_entries, "async_forward_entry_setups", _forward),
        patch.object(hass.config_entries, "async_unload_platforms", _unload),
    ):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert stopped_first == [True]
    states = [
        hass.states.get(entity_id)
        for entity_id in hass.states.async_entity_ids("binary_sensor")
    ]
    assert states
    assert all(state.state == STATE_UNAVAILABLE for state in states)

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED


def _identities(
    hass: HomeAssistant, entry: MockConfigEntry
) -> tuple[set[str], set[tuple[str, str]]]:
    """Return the unique IDs of an entry's entities, and its devices' identifiers."""
    entities = {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    devices = {
        identifier
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for identifier in device.identifiers
    }
    return entities, devices


async def test_a_random_flag_is_cleared_once_the_device_gives_the_id_as_its_own(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an ID taken for a random one is the device's once it gives it.

    Also with no derived ID learned: pyHik gives only a device's own ID as text.
    Left random, a camera giving a made-up ID at the address would take its
    entities.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = stored

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_RANDOM_ID] is False


async def test_a_device_with_a_made_up_id_keeps_its_entities(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a device whose ID pyHik makes up keeps its device and entities.

    pyHik makes up a new UUID at every connection for a device whose own ID is too
    short. The entities are registered under the entry's own ID instead, while the
    events of the stream are still matched with the ID pyHik gives now.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    camera = mock_hikcamera.return_value
    first = uuid.uuid4()
    camera.get_id = first
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities, devices = _identities(hass, mock_config_entry)
    assert entities
    assert all(unique_id.startswith(stored) for unique_id in entities)
    assert (DOMAIN, stored) in devices
    callbacks = {call.args[1] for call in camera.add_update_callback.call_args_list}
    assert callbacks
    assert all(callback.startswith(f"{first}.") for callback in callbacks)

    # A reauthentication reloads the entry, and pyHik makes up another ID.
    result = await mock_config_entry.start_reauth_flow(hass)
    second = uuid.uuid4()
    camera.get_id = second
    camera.add_update_callback.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert _identities(hass, mock_config_entry) == (entities, devices)
    callbacks = {call.args[1] for call in camera.add_update_callback.call_args_list}
    assert callbacks
    assert all(callback.startswith(f"{second}.") for callback in callbacks)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_entry_with_a_made_up_id_does_not_take_a_real_one(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a device that answers with its own ID keeps it, whatever the entry has.

    An entry created with an ID pyHik made up cannot be checked against the device:
    a device with an ID of its own, such as another one at the same address, is
    registered under that ID.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities, devices = _identities(hass, mock_config_entry)
    assert entities
    assert all(unique_id.startswith(TEST_DEVICE_ID) for unique_id in entities)
    assert devices == {(DOMAIN, TEST_DEVICE_ID)}


async def test_an_entry_without_an_id_keeps_the_first_one_made_up_for_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entry without an ID keeps its entities over a new made-up ID.

    pyHik makes up another one at each connection: the next setup, as the reload
    of a recorder found, would register replacements.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=None)
    camera = mock_hikcamera.return_value
    first = uuid.uuid4()
    camera.get_id = first
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    before, _ = _identities(hass, mock_config_entry)

    camera.get_id = uuid.uuid4()
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.unique_id == str(first)
    assert mock_config_entry.data[CONF_RANDOM_ID] is True
    assert before
    assert _identities(hass, mock_config_entry)[0] == before


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("entity_suffixes", "device_suffixes"),
    [(["_Motion_1"], []), ([], [""])],
    ids=["entity", "device"],
)
async def test_another_device_whose_id_extends_this_one_does_not_hold_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    entity_suffixes: list[str],
    device_suffixes: list[str],
) -> None:
    """Test an entry whose own ID is this device's ID, "_" and more holds nothing.

    It is another device: its entities and devices are under its complete ID.
    """
    longer = f"{TEST_DEVICE_ID}_camera"
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id=longer,
        # Not set up with this one: the mocked device gives this one's ID.
        disabled_by=ConfigEntryDisabler.USER,
    )
    other.add_to_hass(hass)
    for suffix in entity_suffixes:
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR, DOMAIN, f"{longer}{suffix}", config_entry=other
        )
    for suffix in device_suffixes:
        device_registry.async_get_or_create(
            config_entry_id=other.entry_id, identifiers={(DOMAIN, f"{longer}{suffix}")}
        )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED


_KNOWN_ONLY_BY = uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:known-only-by")


@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param({CONF_STABLE_ID: str(_KNOWN_ONLY_BY)}, id="stable_id"),
        pytest.param({CONF_CONFIRMED_ID: str(_KNOWN_ONLY_BY)}, id="confirmed_id"),
    ],
)
async def test_a_device_another_entry_knows_only_by_a_recorded_id_is_not_set_up(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    recorded: dict[str, str],
) -> None:
    """Test a device another entry recorded as its own is not taken by this one.

    The other keeps a random ID, with nothing registered under the device's, and
    is not loaded: once this one had it, the other could not be set up again.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, **recorded},
        unique_id=str(uuid.uuid4()),
        disabled_by=ConfigEntryDisabler.USER,
    )
    other.add_to_hass(hass)
    mock_hikcamera.return_value.get_id = _KNOWN_ONLY_BY

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(
        DOMAIN, f"identity_taken_{mock_config_entry.entry_id}"
    )


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_discovery_whose_settings_were_replaced_meanwhile_records_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test what the old connection found is not recorded for the new one.

    New connection settings were saved while the camera endpoints answered: the
    device may be another, which the reload that follows reads again.
    """
    mock_config_entry.add_to_hass(hass)

    def _get_image_settings(*args: object, **kwargs: object) -> list[object]:
        hass.loop.call_soon_threadsafe(
            lambda: hass.config_entries.async_update_entry(
                mock_config_entry,
                data={**mock_config_entry.data, CONF_HOST: "192.168.1.200"},
            )
        )
        return []

    mock_isapi_client.return_value.get_image_settings.side_effect = _get_image_settings
    with patch.object(hass.config_entries, "async_schedule_reload"):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert CONF_CAMERA_ENDPOINTS not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_device_whose_entities_another_entry_has_is_not_set_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the entities of another entry under the device's ID are not taken over.

    The registry would give them to the entry that registers them: the user is
    asked which entry stays instead.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id="other",
    )
    other.add_to_hass(hass)
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=other,
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    issue = issue_registry.async_get_issue(
        DOMAIN, f"identity_taken_{mock_config_entry.entry_id}"
    )
    assert issue.translation_placeholders == {
        "name": mock_config_entry.title,
        "other": "Other",
    }
    assert entity_registry.async_get(motion.entity_id).config_entry_id == (
        other.entry_id
    )


@pytest.mark.parametrize(
    ("identifier", "model", "state"),
    [
        # A device's own ID, registered before such IDs were recorded.
        (f"{TEST_DEVICE_ID}_camera", "Camera", ConfigEntryState.LOADED),
        # A channel of the device's ID: the other entry has it.
        (f"{TEST_DEVICE_ID}_1", "NVR channel", ConfigEntryState.SETUP_ERROR),
        # A camera's own ID that only ends as a channel's would.
        (f"{TEST_DEVICE_ID}_1", "Camera", ConfigEntryState.LOADED),
    ],
    ids=["complete_id", "channel", "numbered_complete_id"],
)
@pytest.mark.parametrize(
    "nvr_ids",
    [[], ["an-nvr-of-the-other-entry"]],
    ids=["camera_entry", "entry_with_an_nvr"],
)
@pytest.mark.usefixtures("mock_hikcamera")
async def test_another_entry_s_device_under_a_longer_id_is_not_the_device_s(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    identifier: str,
    model: str,
    state: ConfigEntryState,
    nvr_ids: list[str],
) -> None:
    """Test a device of another entry that only starts with the device's ID.

    The other entry recorded no own IDs: its device's complete ID is another
    device's, and so are the entities under it.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id="other",
    )
    other.add_to_hass(hass)
    # Its channels are told apart from standalone cameras all the same.
    for nvr_id in nvr_ids:
        device_registry.async_get_or_create(
            config_entry_id=other.entry_id,
            identifiers={(DOMAIN, nvr_id)},
            model="NVR",
        )
    device = device_registry.async_get_or_create(
        config_entry_id=other.entry_id,
        identifiers={(DOMAIN, identifier)},
        model=model,
    )
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{identifier}_Motion_1",
        config_entry=other,
        device_id=device.id,
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is state


async def test_a_made_up_entry_whose_derived_id_another_entry_has_is_not_set_up(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an entry keeping a made-up ID checks the derived ID the device gives.

    Another entry set up for the same camera with that ID would share its events.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id=str(DERIVED_ID),
    )
    other.add_to_hass(hass)
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED_ID}_Motion_1",
        config_entry=other,
    )
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = DERIVED_ID

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(
        DOMAIN, f"identity_taken_{mock_config_entry.entry_id}"
    )
    assert entity_registry.async_get(motion.entity_id).config_entry_id == (
        other.entry_id
    )
    # Not learned: the entry's own camera, back, would not be its device any more.
    assert CONF_STABLE_ID not in mock_config_entry.data


@pytest.mark.parametrize("other_disabled", [False, True], ids=["enabled", "disabled"])
async def test_a_derived_id_another_entry_is_known_by_is_held_for_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    other_disabled: bool,
) -> None:
    """Test the ID of another entry is not taken, also before it registered any.

    As when it is disabled, or its first setup failed: set up, it would find its
    device streaming to this one.
    """
    MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id=str(DERIVED_ID),
        disabled_by=ConfigEntryDisabler.USER if other_disabled else None,
    ).add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = DERIVED_ID

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(
        DOMAIN, f"identity_taken_{mock_config_entry.entry_id}"
    )


@pytest.mark.parametrize("on_its_device", [True, False], ids=["on_it", "none"])
async def test_a_device_under_a_longer_id_is_not_taken_for_a_camera_s(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    on_its_device: bool,
) -> None:
    """Test a complete ID that starts with the kept one stays another device's.

    As an older setup registered it, before the IDs devices give as their own
    were recorded: its entities are not moved to the entry's device.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, stored)}
    )
    longer = f"{stored}_camera"
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, longer)}
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{longer}_Motion_1",
        config_entry=mock_config_entry,
    )
    device = other.id if on_its_device else None
    entity_registry.async_update_entity(motion.entity_id, device_id=device)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(motion.entity_id).device_id == device


async def test_a_camera_under_a_numbered_longer_id_keeps_its_entities(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a camera whose own ID only ends as a channel's would keeps its entities.

    Not registered as a channel, of an entry that is a standalone camera's: its
    entities are not moved onto the entry's camera.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{stored}_1")},
        model="Camera",
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{stored}_1_Motion_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(motion.entity_id).device_id == other.id


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_whose_id_only_starts_like_the_nvrs_keeps_its_entities(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity under an ID that only starts with the NVR's is not the NVR's.

    The ID ends where "_" follows it: a longer one is another camera's.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    camera = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{stored}camera")},
        model="Camera",
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{stored}camera_Motion_1",
        config_entry=mock_config_entry,
        device_id=camera.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(motion.entity_id).device_id == camera.id


@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param({}, id="not_recorded"),
        # Recorded as one a device at its address gave.
        pytest.param({CONF_OWN_IDS: ["DS-REAL"]}, id="recorded"),
    ],
)
async def test_a_device_with_its_own_id_is_not_adopted_through_a_random_alias(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    recorded: dict[str, list[str]],
) -> None:
    """Test a device holding a native ID is not a copy.

    A legacy device can hold its own ID besides a random alias: it is that camera's,
    with its entities, whether or not the entry recorded its ID.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, **recorded},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    alias = str(uuid.uuid4())
    identifiers = {(DOMAIN, "DS-REAL"), (DOMAIN, alias)}
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers=identifiers,
        model="Camera",
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        "DS-REAL_Motion_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )

    # Under its random alias too: not a copy of the entry's.
    alias_motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{alias}_Motion_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(other.id).identifiers == identifiers
    assert entity_registry.async_get(motion.entity_id).device_id == other.id
    assert entity_registry.async_get(alias_motion.entity_id).unique_id == (
        f"{alias}_Motion_1"
    )


async def test_a_device_with_a_complete_id_is_not_adopted_through_another_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device holding another camera's complete ID is not a copy.

    Also through a random ID it holds besides: it is that camera's device, with
    its entities under that ID.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    alias = str(uuid.uuid4())
    identifiers = {(DOMAIN, f"{uuid.uuid4()}_camera"), (DOMAIN, alias)}
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers=identifiers,
        model="Camera",
    )
    alias_motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{alias}_Motion_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(other.id).identifiers == identifiers
    assert entity_registry.async_get(alias_motion.entity_id).unique_id == (
        f"{alias}_Motion_1"
    )


async def test_a_camera_under_a_numbered_longer_id_beside_an_nvr_is_not_a_copy(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a standalone camera beside an NVR, under a numbered ID, is not adopted.

    Registered as a camera, not linked through the NVR: its own ID, not an earlier
    channel of the entry's.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, stored)},
        model="NVR",
    )
    complete = f"{uuid.uuid4()}_1"
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, complete)},
        model="Camera",
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{complete}_Motion_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(motion.entity_id).unique_id == (
        f"{complete}_Motion_1"
    )
    assert device_registry.async_get(other.id).identifiers == {(DOMAIN, complete)}


@pytest.mark.parametrize(
    "suffix",
    [
        "_camera",
        # As a channel's, but nothing shows it is one: not registered as one, not
        # linked through an NVR, and the entry has none.
        "_1",
    ],
    ids=["named", "numbered"],
)
async def test_a_device_under_a_longer_made_up_looking_id_is_not_a_copy(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    suffix: str,
) -> None:
    """Test a complete ID that starts with another random one is not adopted.

    Its own, as an older setup registered it before such IDs were recorded:
    renamed under the entry's ID, its camera would get replacements once back.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    complete = f"{uuid.uuid4()}{suffix}"
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, complete)}
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{complete}_Motion_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(motion.entity_id).unique_id == (
        f"{complete}_Motion_1"
    )
    assert device_registry.async_get(other.id).identifiers == {(DOMAIN, complete)}


@pytest.mark.usefixtures("mock_hikcamera")
async def test_the_id_of_another_entry_s_device_met_at_the_address_is_not_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the ID of another entry's device is not recorded as a device's own.

    A temporary connection to it: once the entry's own camera is back, or the
    other device is added again, the recorded ID would still claim it.
    """
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id=TEST_DEVICE_ID,
    )
    other.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=other,
    )
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id="mine")

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert CONF_OWN_IDS not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hikcamera")
async def test_entries_for_the_same_device_set_up_together_do_not_share_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test two entries for one device set up at once: one only is set up.

    Both check the device's ID before the stream starts, and neither has
    registered anything yet: the second would take the first one's entities.
    """
    mock_config_entry.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
    )
    other.add_to_hass(hass)

    # Home Assistant sets up the integration's other entries together with it.
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    [loaded] = hass.config_entries.async_loaded_entries(DOMAIN)
    assert {mock_config_entry.state, other.state} == {
        ConfigEntryState.LOADED,
        ConfigEntryState.SETUP_ERROR,
    }
    assert {
        entity.config_entry_id
        for entity in entity_registry.entities.values()
        if entity.platform == DOMAIN
    } == {loaded.entry_id}


async def test_an_entry_streaming_a_derived_id_holds_it_from_another_entry(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the ID an entry with a made-up one streams under is not set up again.

    Its entities are under its made-up ID: another entry for the derived ID would
    open a second stream of the device. Nor once it is unloaded: it recorded the
    derived ID as its device's, and could not be set up again.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = DERIVED_ID
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={**mock_config_entry.data, CONF_HOST: "192.0.2.9"},
        unique_id=str(DERIVED_ID),
    )
    other.add_to_hass(hass)

    await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()

    assert other.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(DOMAIN, f"identity_taken_{other.entry_id}")

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.config_entries.async_reload(other.entry_id)
    await hass.async_block_till_done()
    assert other.state is ConfigEntryState.SETUP_ERROR


# An own ID can have a "_" in it, after what has the form of a made-up one: also
# after the entry's.
@pytest.mark.parametrize(
    "own_form",
    ["{uuid}", "{uuid}_camera", "{stored}_camera"],
    ids=["uuid", "with_underscore", "under_the_entrys_id"],
)
async def test_copies_of_another_device_s_own_id_are_not_taken_for_made_up_ones(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    own_form: str,
) -> None:
    """Test the copies under an ID a device gave as its own are not adopted.

    Even with the form of a made-up one: a camera that replaced the entry's, at its
    address, registered them, and the entry's camera back does not take them.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    camera = mock_hikcamera.return_value
    # The entry's camera first: its device stays.
    camera.get_id = uuid.uuid4()
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    own = own_form.format(uuid=uuid.uuid4(), stored=stored)
    camera.get_id = own
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.data[CONF_OWN_IDS] == [own]
    entities, _ = _identities(hass, mock_config_entry)
    replacement = {unique_id for unique_id in entities if unique_id.startswith(own)}
    assert replacement
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    own_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    # It holds an earlier made-up identity of the entry's too.
    device_registry.async_update_device(
        own_device.id,
        new_identifiers={*own_device.identifiers, (DOMAIN, str(uuid.uuid4()))},
    )

    camera.get_id = uuid.uuid4()
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities, devices = _identities(hass, mock_config_entry)
    assert replacement <= entities
    assert {
        entity.device_id
        for entity in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entity.unique_id.startswith(own)
    } == {own_device.id}
    assert any(unique_id.startswith(stored) for unique_id in entities)
    assert (DOMAIN, own) in devices
    assert (DOMAIN, stored) in devices


async def test_a_device_of_an_own_id_is_not_adopted_by_its_made_up_alias(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device that gave its own ID is not taken for a copy of a made-up one.

    It holds a made-up identity of the entry's too, and the entry has no device of
    its ID: the only copy, it would be adopted, and this camera put on it.
    """
    stored = str(uuid.uuid4())
    own = "a-device-with-its-own-id"
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, CONF_OWN_IDS: [own]},
    )
    alias = str(uuid.uuid4())
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, own), (DOMAIN, alias)},
        name="Other camera",
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    kept = device_registry.async_get(other.id)
    assert kept.identifiers == {(DOMAIN, own), (DOMAIN, alias)}
    assert kept.name == "Other camera"
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, stored), mock_config_entry.entry_id
    ) not in (None, kept)


@pytest.mark.parametrize(
    ("stored", "data"),
    [
        (TEST_DEVICE_ID, {}),
        (str(uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1")), {}),
        # The device's own ID can be a random UUID too, recorded as its own.
        (str(uuid.uuid4()), {CONF_RANDOM_ID: False}),
    ],
    ids=["real_id", "derived_id", "own_random_uuid"],
)
async def test_an_entry_with_a_real_id_does_not_lend_it_to_a_made_up_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    stored: str,
    data: dict[str, bool],
) -> None:
    """Test a camera with a made-up ID does not take over a real device's identity.

    A replacement camera at the same address, whose own ID is too short, would
    otherwise be registered under the original device and its entities.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id=stored, data={**mock_config_entry.data, **data}
    )
    made_up = uuid.uuid4()
    mock_hikcamera.return_value.get_id = made_up

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities, devices = _identities(hass, mock_config_entry)
    assert entities
    assert all(unique_id.startswith(str(made_up)) for unique_id in entities)
    assert devices == {(DOMAIN, str(made_up))}


async def test_entities_of_an_earlier_made_up_id_are_kept_on_upgrade(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the entities registered before the entry kept its ID are not replaced.

    Before, the user flow and each setup got different random IDs from pyHik, so
    the entities are registered under another ID than the entry's own. They move to
    it, with their entity IDs: automations that use them keep working.
    """
    earlier = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=earlier,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.UUID(earlier)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entities, devices = _identities(hass, mock_config_entry)
    assert entities
    assert devices == {(DOMAIN, earlier)}
    entity_ids = {
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    }
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # The entry was created with another ID than the one its entities have, and
    # before it recorded where its ID came from.
    own = str(uuid.uuid4())
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=own,
        data={
            key: value
            for key, value in mock_config_entry.data.items()
            if key != CONF_RANDOM_ID
        },
    )
    camera.get_id = uuid.uuid4()
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    registered = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {entry.entity_id for entry in registered} == entity_ids
    assert {entry.unique_id for entry in registered} == {
        own + unique_id.removeprefix(earlier) for unique_id in entities
    }
    assert _identities(hass, mock_config_entry)[1] == {(DOMAIN, own)}
    enabled = [entry.entity_id for entry in registered if not entry.disabled_by]
    assert enabled
    assert all(
        hass.states.get(entity_id).state != STATE_UNAVAILABLE for entity_id in enabled
    )


async def test_the_oldest_entity_of_earlier_made_up_ids_is_kept(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test of several earlier random IDs, the oldest entity moves to the entry's.

    Each setup registered a new one, with a suffixed entity ID; the first one has
    the entity ID automations use. The others are left as they are.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    oldest = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        suggested_object_id="front_camera_motion",
    )
    newer = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Motion_1",
        config_entry=mock_config_entry,
        suggested_object_id="front_camera_motion",
    )
    assert newer.entity_id != oldest.entity_id
    oldest_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, first)}
    )
    newer_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, later)}
    )
    # An entity of the camera's real ID, from a firmware that reported one, is not
    # an earlier made-up one.
    real = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Tamper Detection_1",
        config_entry=mock_config_entry,
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(oldest.entity_id).unique_id == f"{own}_Motion_1"
    assert entity_registry.async_get(newer.entity_id).unique_id == f"{later}_Motion_1"
    assert entity_registry.async_get(real.entity_id).unique_id == (
        f"{TEST_DEVICE_ID}_Tamper Detection_1"
    )
    assert device_registry.async_get(oldest_device.id).identifiers == {(DOMAIN, own)}
    assert device_registry.async_get(newer_device.id).identifiers == {(DOMAIN, later)}


DERIVED_ID = uuid.uuid5(uuid.NAMESPACE_OID, "DS-2CD2143G0-I20200101AAWR123456789")


def _callbacks(camera: MagicMock) -> set[str]:
    """Return what the stream's callbacks are registered for."""
    return {call.args[1] for call in camera.add_update_callback.call_args_list}


async def test_a_made_up_entry_adopts_its_earlier_identities_with_a_derived_id(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the upgrade to pyHik 0.5.1, which derives a stable ID from the device.

    The entry keeps the random ID it was created with: the first entity and device
    of the earlier random ones move to it, and the events are matched with the
    derived ID.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    oldest = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        suggested_object_id="front_camera_motion",
    )
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Motion_1",
        config_entry=mock_config_entry,
        suggested_object_id="front_camera_motion",
    )
    oldest_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, first)}
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, later)}
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_id = DERIVED_ID

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(oldest.entity_id).unique_id == f"{own}_Motion_1"
    assert device_registry.async_get(oldest_device.id).identifiers == {(DOMAIN, own)}
    assert hass.states.get(oldest.entity_id).state != STATE_UNAVAILABLE
    assert _callbacks(camera)
    assert all(callback.startswith(f"{DERIVED_ID}.") for callback in _callbacks(camera))


async def test_identities_of_the_derived_id_alone_are_adopted(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the ones a setup with pyHik 0.5.1 registered, before the entry kept its ID.

    They are under the derived ID, which is not random: they move to the entry's
    ID too, with their entity IDs, and keep getting the events. The entry recorded
    its ID was made up.
    """
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_RANDOM_ID: True}
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{DERIVED_ID}_Motion_1",
        config_entry=mock_config_entry,
        suggested_object_id="front_camera_motion",
    )
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(DERIVED_ID))},
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_id = DERIVED_ID

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(motion.entity_id).unique_id == f"{own}_Motion_1"
    assert device_registry.async_get(device.id).identifiers == {(DOMAIN, own)}
    assert hass.states.get(motion.entity_id).state != STATE_UNAVAILABLE
    assert _callbacks(camera)
    assert all(callback.startswith(f"{DERIVED_ID}.") for callback in _callbacks(camera))


async def test_identities_of_the_derived_id_and_earlier_ones_are_asked_about(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test copies under the derived ID and earlier random ones are not guessed.

    The first random one has the entity ID older automations use, the derived one
    worked since pyHik 0.5.1: the repair issue asks which to keep.
    """
    first, own = str(uuid.uuid4()), str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    copies = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{made_up}_Motion_1",
            config_entry=mock_config_entry,
            suggested_object_id="front_camera_motion",
        )
        for made_up in (first, str(DERIVED_ID))
    ]
    devices = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, made_up)},
        )
        for made_up in (first, str(DERIVED_ID))
    ]
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = DERIVED_ID

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert [entity_registry.async_get(c.entity_id).unique_id for c in copies] == [
        f"{first}_Motion_1",
        f"{DERIVED_ID}_Motion_1",
    ]
    assert [device_registry.async_get(d.id).identifiers for d in devices] == [
        {(DOMAIN, first)},
        {(DOMAIN, str(DERIVED_ID))},
    ]
    issue = issue_registry.async_get_issue(
        DOMAIN, f"ambiguous_identities_{mock_config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.data == {
        "entry_id": mock_config_entry.entry_id,
        "devices": '[""]',
        "entities": '[["binary_sensor", "_Motion_1"]]',
        "stream_ids": json.dumps([str(DERIVED_ID)]),
    }


@pytest.mark.parametrize(
    "camera_id",
    [uuid.uuid4(), uuid.uuid5(uuid.NAMESPACE_OID, "aa:bb:cc:dd:ee:ff")],
    ids=["random", "other_derived"],
)
@pytest.mark.parametrize("rests", [["_Motion_1"], []], ids=["entity", "device_only"])
async def test_copies_under_a_derived_id_the_device_no_longer_gives_are_asked_about(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
    camera_id: uuid.UUID,
    rests: list[str],
) -> None:
    """Test copies a setup with pyHik 0.5.1 registered, of a derived ID not given now.

    The first setup after the upgrade can get a random ID, or another derived one:
    the copies are found in the registry, and the repair issue asks about them.
    """
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=own,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    entities = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{DERIVED_ID}{rest}",
            config_entry=mock_config_entry,
        )
        for rest in rests
    ]
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, str(DERIVED_ID))},
    )
    mock_hikcamera.return_value.get_id = camera_id

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert [
        entity_registry.async_get(entity.entity_id).unique_id for entity in entities
    ] == [f"{DERIVED_ID}{rest}" for rest in rests]
    assert device_registry.async_get(device.id).identifiers == {
        (DOMAIN, str(DERIVED_ID))
    }
    issue = issue_registry.async_get_issue(
        DOMAIN, f"ambiguous_identities_{mock_config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.data == {
        "entry_id": mock_config_entry.entry_id,
        "devices": '[""]',
        "entities": json.dumps([["binary_sensor", rest] for rest in rests]),
        "stream_ids": json.dumps([str(camera_id), str(DERIVED_ID)]),
    }


async def test_an_entity_on_a_disabled_device_asked_about_is_not_moved(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the sole copy of an entity on a disabled device that is asked about.

    The first device is disabled and a later one is not, so the repair asks which
    to keep. Moved to the entry's ID, the entity would go to the device this setup
    registers, and be enabled before the answer: the repair asks about it too. So
    does the next setup, which finds the device the first one registered: the
    camera no longer reports the entity, so nothing else takes its place.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    disabled = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, first)}
    )
    device_registry.async_update_device(
        disabled.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    freezer.tick(60)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, later)}
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Gone_1",
        config_entry=mock_config_entry,
        device_id=disabled.id,
    )
    assert gone.disabled_by is er.RegistryEntryDisabler.DEVICE
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for _ in range(2):
        kept = entity_registry.async_get(gone.entity_id)
        assert kept.unique_id == f"{first}_Gone_1"
        assert kept.device_id == disabled.id
        assert kept.disabled_by is er.RegistryEntryDisabler.DEVICE
        issue = issue_registry.async_get_issue(
            DOMAIN, f"ambiguous_identities_{mock_config_entry.entry_id}"
        )
        assert issue is not None
        assert issue.data["devices"] == '[""]'
        assert issue.data["entities"] == '[["binary_sensor", "_Gone_1"]]'
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()


async def test_an_entity_of_a_disabled_device_stays_disabled_on_the_kept_one(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the sole copy of an entity of a disabled later device stays disabled.

    The first device, which is kept, is enabled: linked to it, the entity would no
    longer be disabled by a device.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    kept = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, first)}
    )
    freezer.tick(60)
    disabled = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, later)}
    )
    device_registry.async_update_device(
        disabled.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Gone_1",
        config_entry=mock_config_entry,
        device_id=disabled.id,
    )
    assert gone.disabled_by is er.RegistryEntryDisabler.DEVICE
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    moved = entity_registry.async_get(gone.entity_id)
    assert moved.unique_id == f"{own}_Gone_1"
    assert moved.device_id == kept.id
    assert moved.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_a_channel_kept_from_an_nvr_gets_nothing_of_a_camera(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device that was an NVR keeps its entities on its own device.

    Its first channel kept its device, whose identifier a camera's entities
    start with too: they are not moved there. Nor one the camera no longer
    reports, on the copy of that channel from an earlier setup.
    """
    own, earlier = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, own)},
        model="NVR",
    )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{own}_1")},
        via_device_id=nvr.id,
    )
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own}_Gone_1",
        config_entry=mock_config_entry,
        device_id=device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{earlier}_1")},
        ).id,
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {entity.domain for entity in entities} >= {
        Platform.BINARY_SENSOR,
        Platform.CAMERA,
    }
    assert {entity.device_id for entity in entities} == {nvr.id}
    assert device_registry.async_get(channel.id) is not None


async def test_earlier_identities_registered_at_the_same_time_are_not_guessed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test earlier identities that share a date of creation are left as they are.

    Entries older than the date of creation were all given the same one, so the
    first cannot be told, and the order of the registry says nothing about it. A
    repair issue asks the user which to keep; the setup goes on meanwhile.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    earlier_entities = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{made_up}_Motion_1",
            config_entry=mock_config_entry,
            suggested_object_id="front_camera_motion",
        )
        for made_up in (first, later)
    ]
    earlier_devices = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, made_up)},
        )
        for made_up in (first, later)
    ]
    freezer.tick(60)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    for entity, made_up in zip(earlier_entities, (first, later), strict=True):
        assert entity_registry.async_get(entity.entity_id).unique_id == (
            f"{made_up}_Motion_1"
        )
    for device, made_up in zip(earlier_devices, (first, later), strict=True):
        assert device_registry.async_get(device.id).identifiers == {(DOMAIN, made_up)}
    # The setup registered new ones under the entry's ID.
    current = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{own}_Motion_1"
    )
    assert current not in {entity.entity_id for entity in earlier_entities}
    issue = issue_registry.async_get_issue(
        DOMAIN, f"ambiguous_identities_{mock_config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_key == "ambiguous_identities"
    assert issue.data == {
        "entry_id": mock_config_entry.entry_id,
        "devices": '[""]',
        "entities": '[["binary_sensor", "_Motion_1"]]',
        # The IDs the device gave, whose copies the repair offers too.
        "stream_ids": json.dumps([str(mock_hikcamera.return_value.get_id)]),
    }


async def test_the_first_of_earlier_identities_is_kept_when_later_ones_tie(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test only a tie for the first is a question: later ties do not matter."""
    first, later, latest, own = (str(uuid.uuid4()) for _ in range(4))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    oldest = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
    )
    freezer.tick(60)
    for made_up in (later, latest):
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{made_up}_Motion_1",
            config_entry=mock_config_entry,
        )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(oldest.entity_id).unique_id == f"{own}_Motion_1"
    assert not issue_registry.issues


async def test_kept_ones_are_linked_to_the_device_this_setup_registers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test what is kept is linked to the device registered when none was kept.

    The earlier NVR devices tie, so none is kept and the setup registers one; the
    first motion sensor and the channels are kept, from a duplicate. The NVR has
    neither any more. One channel lost its link when an earlier device was removed.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    duplicates = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, made_up)},
        )
        for made_up in (first, later)
    ]
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Motion_1",
        config_entry=mock_config_entry,
        device_id=duplicates[1].id,
    )
    linked = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{later}_2")},
        via_device_id=duplicates[1].id,
    )
    unlinked = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{later}_3")},
    )
    freezer.move_to("2024-06-01T00:00:00+00:00")
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 1)]}

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    registered = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    assert registered is not None
    assert registered.id not in {device.id for device in duplicates}
    first_channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_1"), mock_config_entry.entry_id
    )
    assert first_channel is not None
    assert first_channel.via_device_id == registered.id
    assert entity_registry.async_get(motion.entity_id).device_id == first_channel.id
    assert device_registry.async_get(linked.id).via_device_id == registered.id
    assert device_registry.async_get(unlinked.id).via_device_id == registered.id


async def test_kept_entities_and_channels_are_linked_to_the_kept_devices(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test what is kept from one earlier setup is linked to what is kept of another.

    The first device of the camera is from one setup, the first motion sensor
    and the first channel from another. The NVR has neither any more, so no
    setup moves them: they are linked to the kept devices here, and stay when the
    duplicate device they were on is removed.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    kept_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, first)}
    )
    freezer.tick(60)
    duplicate = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, later)}
    )
    freezer.move_to("2023-01-01T00:00:00+00:00")
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Motion_1",
        config_entry=mock_config_entry,
        device_id=duplicate.id,
    )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{later}_2")},
        via_device_id=duplicate.id,
    )
    freezer.move_to("2024-01-01T00:02:00+00:00")
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        device_id=kept_device.id,
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_type = "NVR"
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 1)]}

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(kept_device.id).identifiers == {(DOMAIN, own)}
    kept_motion = entity_registry.async_get(motion.entity_id)
    assert kept_motion.unique_id == f"{own}_Motion_1"
    first_channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_1"), mock_config_entry.entry_id
    )
    assert first_channel is not None
    assert first_channel.via_device_id == kept_device.id
    assert kept_motion.device_id == first_channel.id
    kept_channel = device_registry.async_get(channel.id)
    assert kept_channel.identifiers == {(DOMAIN, f"{own}_2")}
    assert kept_channel.via_device_id == kept_device.id
    device_registry.async_remove_device(duplicate.id)
    assert entity_registry.async_get(motion.entity_id) is not None


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_kept_entity_is_linked_to_a_channel_this_setup_registers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a kept entity goes to the channel device the platforms register.

    The earlier devices of channel 2 tie, so none is kept: the platforms register
    one. The line crossing sensor of that channel has one copy, which is kept,
    but the NVR no longer reports it, so no platform moves it. It is linked to
    the new channel device, and stays when the duplicate it was on is removed.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    duplicates = [
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{made_up}_2")},
        )
        for made_up in (first, later)
    ]
    line = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Line Crossing_2",
        config_entry=mock_config_entry,
        device_id=duplicates[1].id,
    )
    freezer.move_to("2024-06-01T00:00:00+00:00")
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_2"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert channel.id not in {device.id for device in duplicates}
    kept = entity_registry.async_get(line.entity_id)
    assert kept.unique_id == f"{own}_Line Crossing_2"
    assert kept.device_id == channel.id
    device_registry.async_remove_device(duplicates[1].id)
    assert entity_registry.async_get(line.entity_id) is not None


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
@pytest.mark.parametrize(
    ("domain", "rest", "device_rest"),
    [
        pytest.param(Platform.BINARY_SENSOR, "_Line Crossing_2", "_2", id="event"),
        # Ends like the channel, but names no event: a setting of the NVR.
        pytest.param(Platform.SWITCH, "_alarm_output_2", "", id="nvr_setting"),
    ],
)
async def test_a_kept_entity_without_a_device_goes_to_its_channel(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    domain: Platform,
    rest: str,
    device_rest: str,
) -> None:
    """Test a kept entity of a channel ends on that channel's device.

    The NVR no longer reports the line crossing sensor of channel 2, which was kept
    without a device: the pass before the platforms, which register the channel,
    links it to the NVR. The pass after them moves it to the channel. An entity
    whose unique ID names no channel stays on the NVR.
    """
    first, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, first)}
    )
    line = entity_registry.async_get_or_create(
        domain, DOMAIN, f"{first}{rest}", config_entry=mock_config_entry
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    expected = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}{device_rest}"), mock_config_entry.entry_id
    )
    assert expected is not None
    kept = entity_registry.async_get(line.entity_id)
    assert kept.unique_id == f"{own}{rest}"
    assert kept.device_id == expected.id


async def test_a_kept_entity_without_a_device_is_linked_to_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a kept entity that had no device gets the device of its camera.

    The camera no longer reports it, so no platform links it.
    """
    first, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    tamper = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Tamper Detection_1",
        config_entry=mock_config_entry,
    )
    assert tamper.device_id is None
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    camera = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    assert camera is not None
    kept = entity_registry.async_get(tamper.entity_id)
    assert kept.unique_id == f"{own}_Tamper Detection_1"
    assert kept.device_id == camera.id


async def test_a_kept_entity_on_a_device_of_another_identity_is_linked_back(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a camera's entity left on another device of the entry gets its own.

    The camera no longer reports it, so no platform links it: deleting the device
    it is on, kept for another identity, would delete it.
    """
    first, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    # A copy under an earlier made-up ID: the entry's is made up too.
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    other = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "an-earlier-camera")},
    )
    tamper = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{own}_Tamper Detection_1",
        config_entry=mock_config_entry,
        device_id=other.id,
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    camera = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    assert camera is not None
    assert entity_registry.async_get(tamper.entity_id).device_id == camera.id


async def test_a_camera_entity_moved_onto_its_disabled_camera_stays_on_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an entity moved onto a disabled standalone camera is not detached.

    Its "_1" ID is not that of a channel with no device yet: a camera registers
    none. The camera no longer reports it, so nothing would link it back.
    """
    first, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    earlier = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, first)},
    )
    tamper = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Tamper Detection_1",
        config_entry=mock_config_entry,
        device_id=earlier.id,
    )
    camera = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, own)},
        model="Camera",
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    kept = entity_registry.async_get(tamper.entity_id)
    assert kept.unique_id == f"{own}_Tamper Detection_1"
    assert kept.device_id == camera.id
    assert kept.disabled_by is er.RegistryEntryDisabler.DEVICE


async def test_a_disabled_first_copy_is_not_kept_over_an_enabled_one(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a first copy that is disabled, while a later one is not, is asked about.

    The user may have gone on with the later one: keeping the first would leave
    its entities disabled. A first copy is kept when all of them are disabled.
    """
    first, later, own = (str(uuid.uuid4()) for _ in range(3))
    mock_config_entry.add_to_hass(hass)
    freezer.move_to("2024-01-01T00:00:00+00:00")
    disabled_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, first)},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    disabled_motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    old_tamper = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{first}_Tamper Detection_1",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    freezer.tick(60)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, later)}
    )
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Motion_1",
        config_entry=mock_config_entry,
    )
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{later}_Tamper Detection_1",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(disabled_device.id).identifiers == {
        (DOMAIN, first)
    }
    assert entity_registry.async_get(disabled_motion.entity_id).unique_id == (
        f"{first}_Motion_1"
    )
    # Both copies disabled: the first is kept.
    assert entity_registry.async_get(old_tamper.entity_id).unique_id == (
        f"{own}_Tamper Detection_1"
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, f"ambiguous_identities_{mock_config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.data == {
        "entry_id": mock_config_entry.entry_id,
        "devices": '[""]',
        "entities": '[["binary_sensor", "_Motion_1"]]',
        # The IDs the device gave, whose copies the repair offers too.
        "stream_ids": json.dumps([str(mock_hikcamera.return_value.get_id)]),
    }


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_entry_with_a_real_id_adopts_no_made_up_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities under a made-up ID are only moved to an entry's made-up ID."""
    made_up = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    legacy = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{made_up}_Motion_1",
        config_entry=mock_config_entry,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get(legacy.entity_id).unique_id == f"{made_up}_Motion_1"
    )


@pytest.mark.parametrize(
    ("answer", "recorded"),
    [
        # The device gives the entry's ID as its own.
        ("stored", False),
        # Another device, or another ID: nothing is settled.
        ("other", None),
    ],
)
async def test_where_an_older_entrys_id_came_from_is_recorded(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    answer: str,
    recorded: bool | None,
) -> None:
    """Test an entry created before the origin of its ID was recorded gets it.

    Its ID has the form of a random one pyHik makes up, which a device's own ID
    can have too.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=stored)
    assert CONF_RANDOM_ID not in mock_config_entry.data
    mock_hikcamera.return_value.get_id = {
        "stored": stored,
        "other": "DS-OTHER0000000000000",
    }[answer]

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data.get(CONF_RANDOM_ID) is recorded


async def test_earlier_made_up_copies_show_the_entrys_id_was_made_up(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an older entry with copies under other made-up IDs takes a derived one.

    Older versions registered under a new made-up ID at each setup: its ID was one
    too, and nothing needs confirming.
    """
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=stored)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{uuid.uuid4()}_Motion_1",
        config_entry=mock_config_entry,
    )
    mock_hikcamera.return_value.get_id = DERIVED_ID

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_RANDOM_ID] is True
    assert not issue_registry.async_get_issue(
        DOMAIN, f"unconfirmed_id_{mock_config_entry.entry_id}"
    )


async def test_an_id_in_another_form_than_pyhik_writes_is_not_taken_for_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a UUID that pyHik would not write that way is the device's own ID.

    pyHik writes the UUIDs it makes up in lowercase, with dashes.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, unique_id=str(uuid.uuid4()).upper()
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert CONF_RANDOM_ID not in mock_config_entry.data


async def test_a_device_with_its_own_id_uses_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a real device ID is what the entities and the events both use."""
    await setup_integration(hass, mock_config_entry)

    entities, devices = _identities(hass, mock_config_entry)
    device_id = mock_hikcamera.return_value.get_id
    assert entities
    assert all(unique_id.startswith(device_id) for unique_id in entities)
    assert (DOMAIN, device_id) in devices
    callbacks = {
        call.args[1]
        for call in mock_hikcamera.return_value.add_update_callback.call_args_list
    }
    assert callbacks
    assert all(callback.startswith(f"{device_id}.") for callback in callbacks)


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
@pytest.mark.parametrize("unload", [False, True], ids=["loaded", "not_loaded"])
async def test_a_kept_entity_disabled_by_its_nvr_stays_disabled_on_a_new_channel(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    unload: bool,
) -> None:
    """Test an entity the disabled NVR disabled stays disabled on its channel.

    Its channel has no device yet: the platforms register one, enabled, and the
    entity on it. One whose channel the NVR no longer reports stays on the NVR,
    disabled by it. Enabling the NVR enables both again.
    """
    made_up, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, made_up)}
    )
    line = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{made_up}_Line Crossing_2",
        config_entry=mock_config_entry,
        device_id=nvr.id,
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{made_up}_Line Crossing_3",
        config_entry=mock_config_entry,
        device_id=nvr.id,
    )
    device_registry.async_update_device(nvr.id, disabled_by=dr.DeviceEntryDisabler.USER)
    assert entity_registry.async_get(line.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 2)]}
    unloaded = [mock_config_entry] * unload

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    kept = entity_registry.async_get(line.entity_id)
    assert kept.unique_id == f"{own}_Line Crossing_2"
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_2"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert kept.device_id == channel.id
    assert kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    left = entity_registry.async_get(gone.entity_id)
    assert left.device_id == nvr.id
    assert left.disabled_by is er.RegistryEntryDisabler.DEVICE

    # Enabled with the NVR, as the one left on it, also after a reload, and also
    # when the NVR is enabled while the entry is not loaded.
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    for entry in unloaded:
        assert await hass.config_entries.async_unload(entry.entry_id)
    # Its channel disabled meanwhile: it stays disabled with it, then follows it.
    device_registry.async_update_device(
        channel.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    device_registry.async_update_device(nvr.id, disabled_by=None)
    await hass.async_block_till_done()
    for entry in unloaded:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entity_registry.async_get(line.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    assert entity_registry.async_get(gone.entity_id).disabled_by is None
    device_registry.async_update_device(channel.id, disabled_by=None)
    await hass.async_block_till_done()
    assert entity_registry.async_get(line.entity_id).disabled_by is None


@pytest.mark.usefixtures("mock_hikcamera")
async def test_entities_disabled_for_a_move_before_a_restart_are_given_back(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an entity a setup disabled for a move is given back after a restart.

    Home Assistant stopped before the setup gave it back to its disabled device:
    enabling that device would not enable it.
    """
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "DS-OTHER")},
    )
    device_registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    entity = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        "DS-OTHER_Disk Full",
        config_entry=mock_config_entry,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_DISABLED_FOR_A_MOVE: {entity.id: device.id},
        },
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    assert CONF_DISABLED_FOR_A_MOVE not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    ("channel", "on"),
    [(3, "nvr"), (2, "channel")],
    ids=["not_moved", "moved_to_its_channel"],
)
async def test_an_entity_kept_disabled_is_enabled_with_its_nvr_enabled_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    channel: int,
    on: str,
) -> None:
    """Test an entity kept disabled for a move follows its NVR, enabled meanwhile.

    Enabling the NVR enabled what it disabled, not this one, disabled for the move:
    whether the platforms moved it to its channel or not.
    """
    made_up, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, made_up)}
    )
    gone = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{made_up}_Line Crossing_{channel}",
        config_entry=mock_config_entry,
        device_id=nvr.id,
    )
    device_registry.async_update_device(nvr.id, disabled_by=dr.DeviceEntryDisabler.USER)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 2)]}
    forward = hass.config_entries.async_forward_entry_setups

    async def _enable_then_forward(
        entry: MockConfigEntry, platforms: list[Platform]
    ) -> None:
        assert entity_registry.async_get(gone.entity_id).disabled_by is (
            er.RegistryEntryDisabler.INTEGRATION
        )
        device_registry.async_update_device(nvr.id, disabled_by=None)
        await forward(entry, platforms)

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", _enable_then_forward
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    devices = {
        "nvr": nvr.id,
        "channel": getattr(
            device_registry.async_get_device_by_identifier(
                (DOMAIN, f"{own}_2"), mock_config_entry.entry_id
            ),
            "id",
            None,
        ),
    }
    left = entity_registry.async_get(gone.entity_id)
    assert left.device_id == devices[on]
    assert left.disabled_by is None


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_entity_kept_disabled_for_a_failed_setup_goes_back_to_its_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an entity disabled for a move that failed is disabled by its NVR again.

    The platforms did not move it: enabling the NVR must enable it again.
    """
    made_up, own = (str(uuid.uuid4()) for _ in range(2))
    mock_config_entry.add_to_hass(hass)
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, made_up)}
    )
    line = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{made_up}_Line Crossing_2",
        config_entry=mock_config_entry,
        device_id=nvr.id,
    )
    device_registry.async_update_device(nvr.id, disabled_by=dr.DeviceEntryDisabler.USER)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 2)]}

    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=ConfigEntryNotReady("platforms"),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    left = entity_registry.async_get(line.entity_id)
    assert left.unique_id == f"{own}_Line Crossing_2"
    assert left.device_id == nvr.id
    assert left.disabled_by is er.RegistryEntryDisabler.DEVICE


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_device_that_is_both_the_nvr_and_a_channel_is_not_linked_to_itself(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device that holds the NVR's identifier and a channel's stays the NVR.

    Linking it through itself would fail, and stop the setup. Its channel does not
    make it a channel either: the other channels' entities stay on theirs.
    """
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    both = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, own), (DOMAIN, f"{own}_1")},
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=own,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    kept = device_registry.async_get(both.id)
    assert kept.via_device_id is None
    assert kept.model == "NVR"
    assert kept.name == mock_config_entry.title
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    # The entities of its channel are on it.
    assert {
        entity.device_id for entity in entities if entity.unique_id.endswith("_1")
    } == {both.id}
    second = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_2"), mock_config_entry.entry_id
    )
    assert second is not None
    assert second.via_device_id == both.id
    second_entities = [entity for entity in entities if entity.unique_id.endswith("_2")]
    assert second_entities
    assert {entity.device_id for entity in second_entities} == {second.id}


async def test_a_user_disable_during_a_move_is_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity the user disabled while it was moved is not enabled again.

    Moved, enabled, onto a disabled NVR, as a channel with no device yet: neither
    the restore nor a later move to an enabled device undo the user's choice.
    """
    mock_config_entry.add_to_hass(hass)
    device_id = str(mock_config_entry.unique_id)
    nvr = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, device_id)},
        model="NVR",
    )
    device_registry.async_update_device(nvr.id, disabled_by=dr.DeviceEntryDisabler.USER)
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "elsewhere")},
    )
    entity = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{device_id}_Motion_2",
        config_entry=mock_config_entry,
    )
    async_link_entity(hass, mock_config_entry, entity, nvr.id)
    entity_registry.async_update_entity(
        entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )

    async_restore_device_disabled(hass, mock_config_entry)
    restored = entity_registry.async_get(entity.entity_id)
    async_link_entity(hass, mock_config_entry, restored, channel.id)

    moved = entity_registry.async_get(entity.entity_id)
    assert restored.device_id == nvr.id
    assert moved.disabled_by is er.RegistryEntryDisabler.USER


async def test_a_user_disable_between_two_moves_is_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity disabled by the user between two moves stays disabled.

    Enabled before it went onto a disabled device: the move off it gives back that
    state only while the move's own disable is what holds it.
    """
    mock_config_entry.add_to_hass(hass)
    disabled = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, "first")}
    )
    device_registry.async_update_device(
        disabled.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    enabled = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, "second")}
    )
    entity = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        "first_Motion_1",
        config_entry=mock_config_entry,
    )
    async_link_entity(hass, mock_config_entry, entity, disabled.id)
    entity_registry.async_update_entity(
        entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )

    async_link_entity(
        hass, mock_config_entry, entity_registry.async_get(entity.entity_id), enabled.id
    )

    assert entity_registry.async_get(entity.entity_id).disabled_by is (
        er.RegistryEntryDisabler.USER
    )


@pytest.mark.parametrize(
    ("target", "registered"),
    [
        # Its channel.
        ("{device_id}_2", []),
        # Another device of the entry, not the NVR, its channel not registered.
        ("{device_id}_camera", []),
        # The NVR, its channel registered: the next linking pass moves it there.
        ("{device_id}", ["{device_id}_2"]),
    ],
    ids=["its_channel", "another_device", "the_nvr_with_its_channel"],
)
async def test_an_entity_moved_onto_its_disabled_device_stays_on_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    target: str,
    registered: list[str],
) -> None:
    """Test an enabled entity moved onto a disabled device it belongs to stays.

    Only one waiting on the NVR for a channel with no device yet is taken off it:
    this one reached a device, which disables it.
    """
    mock_config_entry.add_to_hass(hass)
    device_id = str(mock_config_entry.unique_id)
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, device_id)},
        model="NVR",
    )
    for identifier in registered:
        device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, identifier.format(device_id=device_id))},
        )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, target.format(device_id=device_id))},
    )
    device_registry.async_update_device(
        channel.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    entity = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{device_id}_Motion_2",
        config_entry=mock_config_entry,
    )
    async_link_entity(hass, mock_config_entry, entity, channel.id)
    assert entity_registry.async_get(entity.entity_id).disabled_by is not None

    async_restore_device_disabled(hass, mock_config_entry)

    restored = entity_registry.async_get(entity.entity_id)
    assert restored.device_id == channel.id
    assert restored.disabled_by is not None


@pytest.mark.parametrize(
    ("failing", "closes", "stops"),
    [
        # A close that failed is tried again by the clean-up of the setup, and
        # as the setup ends...
        ("client_close", 3, 1),
        # ...and so is a stream stop that failed.
        ("stream_stop", 1, 2),
    ],
)
async def test_a_failed_close_after_a_rejected_discovery_still_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    failing: str,
    closes: int,
    stops: int,
) -> None:
    """Test an error while closing after a 401 at discovery does not hide the 401.

    The entry must still ask for new credentials, and the clean-up tries again.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIAuthError("Invalid credentials", 401)
    {
        "client_close": client.close,
        "stream_stop": mock_hikcamera.return_value.disconnect,
    }[failing].side_effect = RuntimeError("close failed")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert "close failed" in caplog.text
    # The failed one is tried by the 401's teardown, then again by the clean-up of
    # the setup; the one that worked is not tried again.
    assert client.close.call_count == closes
    assert mock_hikcamera.return_value.disconnect.call_count == stops


async def test_a_device_registration_that_fails_stops_the_stream(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a setup that fails as it registers the device stops the stream.

    Its thread would keep the process from ending.
    """
    with patch.object(
        dr.DeviceRegistry, "async_get_or_create", side_effect=RuntimeError("boom")
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_hikcamera.return_value.start_stream.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_a_rejected_first_read_of_replaced_credentials_ends_the_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 of the first read, after new credentials were saved, ends it.

    It asks for nothing, as the reload applies them, but the setup does not go on
    without its image settings: the event stream would keep sending the old ones.
    """

    def _read() -> dict[str, str]:
        _replace_password(hass, mock_config_entry)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.get_image_values.side_effect = _read

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()
    mock_hikcamera.return_value.disconnect.assert_called()
    mock_image_settings.close.assert_called_once()


async def test_settings_replaced_while_the_platforms_set_up_skip_the_discovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test no image settings are read with settings saved during the setup."""
    forward = hass.config_entries.async_forward_entry_setups

    async def _forward(*args: object, **kwargs: object) -> None:
        await forward(*args, **kwargs)
        _replace_password(hass, mock_config_entry)

    with patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=_forward
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_isapi_client.assert_not_called()
    mock_hikcamera.return_value.disconnect.assert_called()


@pytest.mark.parametrize("forms", [0, 1])
async def test_a_rejection_after_the_setup_was_cancelled_asks_for_credentials(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
    forms: int,
) -> None:
    """Test a connection the device rejects after the setup was cancelled asks again.

    A cancelled setup raises no error that would ask for new credentials. With a
    form of the entry open, Home Assistant holds the prompt back: it comes once
    the form closes.
    """
    camera = mock_hikcamera.return_value
    camera.get_id = None
    camera.auth_failed = True
    started = threading.Event()
    finish = threading.Event()

    def _connect(*args: object) -> MagicMock:
        started.set()
        finish.wait(5)
        return camera

    mock_hikcamera.side_effect = _connect
    mock_config_entry.add_to_hass(hass)
    opened = [
        await mock_config_entry.start_reconfigure_flow(hass) for _ in range(forms)
    ]
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await hass.async_add_executor_job(started.wait, 5)

    setup.cancel()
    await asyncio.sleep(0)
    finish.set()
    with contextlib.suppress(asyncio.CancelledError):
        await setup
    await hass.async_block_till_done()
    for form in opened:
        hass.config_entries.flow.async_abort(form["flow_id"])
    # The wait for the form to close.
    freezer.tick(REAUTH_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_a_stop_during_the_image_discovery_ends_the_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test Home Assistant stopping while the image settings are found fails the setup.

    The cameras already set up are unloaded, with their video, and the stream is
    stopped: the setup does not go on as if loaded.
    """
    settings = mock_image_settings.get_image_settings.return_value

    def _found_as_it_stops(*args: Any, **kwargs: Any) -> Any:
        hass.loop.call_soon_threadsafe(hass.set_state, CoreState.stopping)
        return settings

    mock_image_settings.get_image_settings.side_effect = _found_as_it_stops
    await setup_integration(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_hikcamera.return_value.disconnect.assert_called()
    mock_image_settings.close.assert_called()
    assert hass.states.get("camera.front_camera").state == STATE_UNAVAILABLE


async def test_a_rejected_discovery_stops_the_stream_before_closing_the_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the stream, which keeps sending the rejected password, is stopped first.

    Closing the client can wait for a request still running.
    """
    order = MagicMock()
    camera = mock_hikcamera.return_value
    client = mock_isapi_client.return_value
    camera.disconnect.side_effect = lambda: order("disconnect")
    client.close.side_effect = lambda: order("close")
    client.get_image_settings.side_effect = ISAPIAuthError("Invalid credentials", 401)

    await setup_integration(hass, mock_config_entry)

    assert [call.args[0] for call in order.mock_calls][:2] == ["disconnect", "close"]


async def test_platforms_a_failed_setup_cannot_unload_need_a_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a setup whose platforms stay is not tried again.

    The next setup would find them still set up.
    """
    with (
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=ConfigEntryNotReady("busy"),
        ),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=False),
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_a_reauthentication_of_a_setup_that_left_platforms_asks_for_a_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the credentials asked for by a setup whose platforms stay wait a restart.

    A reload would find the platforms still set up, and fail.
    """
    mock_isapi_client.return_value.get_image_settings.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_restart_required"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )


async def test_a_stream_a_failed_setup_could_not_stop_is_stopped_before_the_next(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the next setup stops it first, and connects only once it is stopped.

    Its thread still logs in with its credentials, and the retry replaces its data.
    """
    camera = mock_hikcamera.return_value
    failures = [OSError("stuck"), OSError("stuck")]

    def _disconnect() -> None:
        if failures:
            raise failures.pop(0)

    camera.disconnect.side_effect = _disconnect
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=ConfigEntryNotReady("busy"),
    ):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    connections = mock_hikcamera.call_count

    # Its stop fails again: nothing connects.
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_hikcamera.call_count == connections
    assert camera.disconnect.call_count == 2

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert camera.disconnect.call_count == 3
    assert mock_hikcamera.call_count == connections + 1


async def test_a_stream_a_failed_setup_could_not_stop_is_tried_again_meanwhile(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test it is stopped again until it stops, without waiting for another setup.

    A setup the device rejected the credentials of is not retried: the thread would
    keep sending them until the user reauthenticates.
    """
    camera = mock_hikcamera.return_value
    camera.disconnect.side_effect = [OSError("stuck"), OSError("stuck"), None]
    stop_listeners = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=ConfigEntryAuthFailed("rejected"),
    ):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert camera.disconnect.call_count == 1

    for calls in (2, 3, 3):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert camera.disconnect.call_count == calls
    # Nothing is left waiting for Home Assistant to stop, keeping the old setup.
    assert hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0) == stop_listeners

    # Stopped: not stopped again before the next setup connects.
    camera.disconnect.side_effect = None
    connections = mock_hikcamera.call_count
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert camera.disconnect.call_count == 3
    assert mock_hikcamera.call_count == connections + 1


async def test_a_stream_the_unload_could_not_stop_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the stream is stopped again until it stops, once the entry is unloaded.

    Nothing else would stop it before the next setup.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    camera.disconnect.side_effect = [OSError("stuck"), None]

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert camera.disconnect.call_count == 1

    for calls in (2, 2):
        freezer.tick(STOP_RETRY_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert camera.disconnect.call_count == calls


async def test_settings_saved_while_the_stream_starts_set_up_no_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test the platforms are not set up with settings replaced meanwhile.

    The cameras would preload their video with the old credentials.
    """

    def _save_meanwhile() -> None:
        hass.loop.call_soon_threadsafe(
            partial(
                hass.config_entries.async_update_entry,
                mock_config_entry,
                data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
            )
        )

    mock_hikcamera.return_value.start_stream.side_effect = _save_meanwhile
    with patch.object(hass.config_entries, "async_forward_entry_setups") as forward:
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    forward.assert_not_called()


async def test_an_entry_whose_failed_setup_left_platforms_is_not_set_up_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a reload of it connects to nothing until a restart.

    Its platforms' entities still use the data of the failed setup.
    """
    with (
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=ConfigEntryNotReady("busy"),
        ),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=False),
    ):
        await setup_integration(hass, mock_config_entry)
        assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
        connections = mock_hikcamera.call_count

        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_hikcamera.call_count == connections


async def test_platforms_left_by_a_clean_up_cancelled_again_are_recorded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a setup cancelled while it cleans up still records what it left.

    The clean-up ends, then the cancellation is passed on.
    """
    unloading = asyncio.Event()
    release = asyncio.Event()

    async def _unload(*args: Any) -> bool:
        unloading.set()
        await release.wait()
        return False

    mock_config_entry.add_to_hass(hass)
    with (
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=ConfigEntryNotReady("busy"),
        ),
        patch.object(hass.config_entries, "async_unload_platforms", _unload),
    ):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await unloading.wait()
        setup.cancel()
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        with contextlib.suppress(asyncio.CancelledError):
            await setup
        await hass.async_block_till_done()

    assert async_needs_a_restart(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_reauthentication_whose_reload_fails_to_unload_asks_for_a_restart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the restart is asked for, also with the credentials it had.

    The flow said it worked, and nothing else tells the user.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reauth_flow(hass)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError("platforms"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: TEST_USERNAME, CONF_PASSWORD: TEST_PASSWORD},
        )
        await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert issue_registry.async_get_issue(
        DOMAIN, f"restart_required_{mock_config_entry.entry_id}"
    )


async def test_a_rejection_of_credentials_replaced_during_the_clean_up_asks_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a setup rejected before its clean-up asks nothing once they are replaced.

    The reload that applies the new ones waits for the clean-up.
    """
    unload = hass.config_entries.async_unload_platforms

    async def _unload(*args: object, **kwargs: object) -> bool:
        _replace_password(hass, mock_config_entry)
        return await unload(*args, **kwargs)

    with (
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=ConfigEntryAuthFailed("rejected"),
        ),
        patch.object(
            hass.config_entries, "async_unload_platforms", side_effect=_unload
        ),
    ):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


async def test_settings_replaced_during_the_discovery_end_the_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a setup whose settings are saved while it reads the image settings ends.

    Its first read is then refused, not failed: going on without the image
    settings would leave the event stream sending the old ones.
    """
    settings = mock_image_settings.get_image_settings.return_value

    def _discover() -> list[Any]:
        _replace_password(hass, mock_config_entry)
        return settings

    mock_image_settings.get_image_settings.side_effect = _discover

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_image_settings.get_image_values.assert_not_called()
    mock_hikcamera.return_value.disconnect.assert_called()


async def test_no_discovery_request_with_settings_replaced_while_the_client_is_made(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test the discovery is not sent with settings saved before its job ran."""
    client = mock_isapi_client.return_value

    def _make_client(*args: object) -> MagicMock:
        _replace_password(hass, mock_config_entry)
        return client

    mock_isapi_client.side_effect = _make_client

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    client.get_image_settings.assert_not_called()
    client.close.assert_called()


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("error", "retried"),
    [
        (ISAPIError("busy", 503), True),
        (ISAPIConnectionError("timeout"), True),
        # It timed out, or limits its rate: it may answer later.
        (ISAPIError("request timeout", 408), True),
        (ISAPIError("too many requests", 429), True),
        # An answer that could not be read will not read better later.
        (ISAPIError("bad"), False),
        (ISAPIError("bad request", 400), False),
        # Not an error of the camera at all.
        (ValueError("unexpected"), False),
    ],
)
async def test_image_values_are_retried_only_when_they_may_work_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    error: Exception,
    retried: bool,
) -> None:
    """Test the values follow the same rule as the settings: busy or unreachable.

    While they still fail, the entry is not reloaded.
    """
    mock_image_settings.get_image_values.side_effect = error
    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators
    reads = mock_image_settings.get_image_values.call_count

    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (mock_image_settings.get_image_values.call_count > reads) is retried
    schedule_reload.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_image_settings_are_not_retried_while_home_assistant_stops(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry does not reload an entry Home Assistant is shutting down."""
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)

    hass.set_state(CoreState.stopping)
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    hass.set_state(CoreState.running)

    schedule_reload.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_retry_due_while_the_setup_still_runs_waits_for_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a retry due before the setup that asked for it ended is not lost.

    An NVR reads its cameras one after the other, which can take longer than the
    wait.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    forwarding = asyncio.Event()
    finish = asyncio.Event()
    forward = hass.config_entries.async_forward_entry_setups

    async def _slow_forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        # The image platforms: after the retry was armed.
        if Platform.SWITCH in platforms:
            forwarding.set()
            await finish.wait()
        await forward(entry, platforms)

    mock_config_entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_forward_entry_setups", _slow_forward):
        setup = hass.async_create_task(
            hass.config_entries.async_setup(mock_config_entry.entry_id)
        )
        await forwarding.wait()
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await asyncio.sleep(0)
        finish.set()
        assert await setup
    await hass.async_block_till_done()
    assert not mock_config_entry.runtime_data.image_coordinators

    mock_image_settings.get_image_settings.side_effect = None
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.image_coordinators


@pytest.mark.usefixtures("mock_hikcamera")
async def test_no_retry_of_the_image_settings_once_a_worker_saw_a_refusal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry does not reload with a password a request was just refused.

    The worker records the refusal before the event loop marks it: a reload then
    would send it again.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    calls = mock_image_settings.get_image_settings.call_count
    mock_config_entry.runtime_data.rejected_in_a_worker = True

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_image_settings.get_image_settings.call_count == calls


@pytest.mark.usefixtures("mock_hikcamera")
async def test_no_retry_of_the_image_settings_once_the_unload_began(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry does not reload an entry whose unload is under way.

    Its timer only goes once the unload is done: the reload would set it up again.
    """
    mock_image_settings.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)
    unloading = asyncio.Event()
    finish = asyncio.Event()
    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def _slow_unload(*args: object) -> None:
        unloading.set()
        await finish.wait()
        await unload_platforms(*args)

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _slow_unload
    ):
        unload = hass.async_create_task(
            hass.config_entries.async_unload(mock_config_entry.entry_id)
        )
        await unloading.wait()
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await asyncio.sleep(0)
        finish.set()
        assert await unload
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_the_stable_id_recorded_first_is_kept(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a later setup does not replace the stable ID an entry recorded.

    A device that now gives another one is not known to be the same: the checks of
    a reconfiguration or a reauthentication must still find the first.
    """
    first = str(uuid.uuid5(uuid.NAMESPACE_OID, "first"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Front Camera",
        unique_id=str(uuid.uuid4()),
        data={
            CONF_HOST: TEST_HOST,
            CONF_PORT: TEST_PORT,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_RANDOM_ID: True,
            CONF_STABLE_ID: first,
        },
    )
    mock_hikcamera.return_value.get_id = uuid.uuid5(uuid.NAMESPACE_OID, "other")

    await setup_integration(hass, entry)

    assert entry.data[CONF_STABLE_ID] == first
