"""Test Hikvision integration setup and unload."""

import asyncio
import contextlib
import dataclasses
from datetime import timedelta
import logging
import threading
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
    async_retire_replaced_connection,
)
from homeassistant.components.hikvision.const import (
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_STABLE_ID,
    DOMAIN,
)
from homeassistant.components.hikvision.coordinator import (
    REAUTH_RETRY_INTERVAL,
    SCAN_INTERVAL,
    async_run_to_end,
    async_start_reauth,
)
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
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
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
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


async def test_image_settings_discovered_while_shutting_down_are_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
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


async def test_image_settings_read_while_shutting_down_are_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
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
    """Test the stream is stopped when shutdown begins while setting up."""
    hass.set_state(CoreState.stopping)

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_hikcamera.return_value.disconnect.assert_called_once()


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
@pytest.mark.parametrize("status", [500, 503])
async def test_image_settings_are_tried_again_after_a_server_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    status: int,
) -> None:
    """Test a camera that answered busy gets its image entities when it recovers."""
    mock_image_settings.get_image_settings.side_effect = ISAPIError("busy", status)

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
        ISAPIAuthError("Forbidden", 403),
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

    assert data.stream_rejection_deferred is deferred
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


async def test_the_settings_a_setup_connects_with_are_the_ones_it_read_first(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test settings saved while the setup connects are not taken as its own.

    Otherwise a failed unload would not see that its connection was replaced, and
    leave it running.
    """
    camera = mock_hikcamera.return_value

    def _connect(*args: object) -> MagicMock:
        _replace_password(hass, mock_config_entry)
        return camera

    mock_hikcamera.side_effect = _connect

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    data = mock_config_entry.runtime_data
    assert data.connection[CONF_PASSWORD] == TEST_PASSWORD
    assert await async_retire_replaced_connection(hass, mock_config_entry)
    assert data.login_rejected
    camera.disconnect.assert_called()


@pytest.mark.parametrize("where", ["connect", "discovery", "stopping"])
async def test_a_rejection_of_credentials_replaced_meanwhile_asks_for_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_isapi_client: MagicMock,
    where: str,
) -> None:
    """Test a setup rejected after new credentials were saved starts no reauth.

    The reload that applies them aborts the reauthentication flows before it waits
    for this setup, so a flow started by its failure would stay, asking again. Nor
    once Home Assistant is stopping.
    """
    camera = mock_hikcamera.return_value
    client = mock_isapi_client.return_value
    if where == "connect":
        camera.get_id = None
        camera.auth_failed = True

        def _connect(*args: object) -> MagicMock:
            _replace_password(hass, mock_config_entry)
            return camera

        mock_hikcamera.side_effect = _connect
    else:

        async def _stop() -> None:
            hass.set_state(CoreState.stopping)

        def _discover() -> None:
            if where == "stopping":
                asyncio.run_coroutine_threadsafe(_stop(), hass.loop).result(5)
            else:
                _replace_password(hass, mock_config_entry)
            raise ISAPIAuthError("Invalid credentials", 401)

        client.get_image_settings.side_effect = _discover

    await setup_integration(hass, mock_config_entry)
    stopping = hass.is_stopping
    hass.set_state(CoreState.running)

    assert stopping is (where == "stopping")
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()
    if where != "connect":
        client.close.assert_called_once()
        camera.disconnect.assert_called()


async def test_a_rejection_while_discovering_is_recorded_before_the_clean_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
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
    assert data.stream_rejection_deferred is not unload_failed
    mock_config_entry.mock_state(hass, ConfigEntryState.LOADED)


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
                SERVICE_SET_VALUE,
                {ATTR_ENTITY_ID: "number.front_camera_brightness", ATTR_VALUE: 20},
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
) -> None:
    """Test new credentials are asked for even if the stream could not be stopped.

    Nothing else would ask for them: the refusal is dealt with once.
    """
    await setup_integration(hass, mock_config_entry)
    camera = mock_hikcamera.return_value
    camera.disconnect.side_effect = RuntimeError("thread stuck")
    camera.stream_auth_failed = True

    await hass.async_add_executor_job(_credentials_callback(camera), "")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Error while stopping the event stream of Front Camera" in caplog.text
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    # The unload at the end of the test stops it again.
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


async def test_refusals_heard_together_are_dealt_with_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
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


async def test_reauth_is_asked_once_a_form_closes_after_a_failed_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    mock_hikcamera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a setup refused while a form is open still asks once it is closed.

    Home Assistant cleans up the failed setup as it would unload it: the wait for
    the form must outlive that, as the entry stays stopped.
    """
    await setup_integration(hass, mock_config_entry)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError("No", 401)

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


async def test_failed_setups_behind_a_form_keep_one_wait(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    mock_hikcamera: MagicMock,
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
async def test_a_retry_falls_back_to_the_recorder_on_a_server_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test a recorder that answers 503 on the camera endpoint is not retried forever."""
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    await setup_integration(hass, mock_config_entry)

    # Its recorder endpoints work, the camera's does not.
    client.get_image_settings.side_effect = ISAPIError("unavailable", 503)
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

    assert steps[:2] == [
        ("forward", {p for p in PLATFORMS if p in EVENT_PLATFORMS}),
        ("read", set()),
    ]
    assert steps[2] == (
        "forward",
        {p for p in PLATFORMS if p not in EVENT_PLATFORMS},
    )
    assert len(steps) == 3


async def test_a_setup_that_fails_while_reading_the_image_settings_leaves_nothing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test nothing the setup started stays behind when it fails after the events.

    A setup that fails does not call async_unload_entry.
    """
    mock_image_settings.get_image_settings.side_effect = RuntimeError("boom")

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
        if calls == 2:
            raise RuntimeError("boom")
        await forward(entry, platforms)

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_image_settings.close.assert_called_once()
    mock_hikcamera.return_value.disconnect.assert_called_once()


async def test_image_platforms_set_up_before_a_failure_are_unloaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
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
        if calls == 2:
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
        if calls == 2:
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

    async def _forward(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        await forward(entry, platforms)
        raise RuntimeError("boom")

    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_hikcamera.return_value.disconnect.assert_called_once()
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
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=stored)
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


async def test_an_entry_with_a_made_up_id_does_not_take_a_real_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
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


@pytest.mark.parametrize(
    "stored",
    [TEST_DEVICE_ID, str(uuid.uuid5(uuid.NAMESPACE_URL, "serialNumber:sn1"))],
    ids=["real_id", "derived_id"],
)
async def test_an_entry_with_a_real_id_does_not_lend_it_to_a_made_up_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    stored: str,
) -> None:
    """Test a camera with a made-up ID does not take over a real device's identity.

    A replacement camera at the same address, whose own ID is too short, would
    otherwise be registered under the original device and its entities.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=stored)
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
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=earlier)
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

    # The entry was created with another ID than the one its entities have.
    own = str(uuid.uuid4())
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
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
        "binary_sensor",
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        suggested_object_id="front_camera_motion",
    )
    newer = entity_registry.async_get_or_create(
        "binary_sensor",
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
        "binary_sensor",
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
            "binary_sensor",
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
        "binary_sensor", DOMAIN, f"{own}_Motion_1"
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
        "binary_sensor", DOMAIN, f"{first}_Motion_1", config_entry=mock_config_entry
    )
    freezer.tick(60)
    for made_up in (later, latest):
        entity_registry.async_get_or_create(
            "binary_sensor",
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

    The earlier camera devices tie, so none is kept and the setup registers one;
    the first motion sensor and the channels are kept, from a duplicate. The
    camera has neither any more. One channel lost its link when an earlier device
    was removed.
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
        "binary_sensor",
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
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 1)]}

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    registered = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    assert registered is not None
    assert registered.id not in {device.id for device in duplicates}
    assert entity_registry.async_get(motion.entity_id).device_id == registered.id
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
    and the first channel from another. The camera has neither any more, so no
    setup moves them: they are linked to the kept camera device here, and stay
    when the duplicate device they were on is removed.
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
        "binary_sensor",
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
        "binary_sensor",
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        device_id=kept_device.id,
    )
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=own)
    camera = mock_hikcamera.return_value
    camera.get_id = uuid.uuid4()
    camera.current_event_states = {"Line Crossing": [(False, 1)]}

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(kept_device.id).identifiers == {(DOMAIN, own)}
    kept_motion = entity_registry.async_get(motion.entity_id)
    assert kept_motion.unique_id == f"{own}_Motion_1"
    assert kept_motion.device_id == kept_device.id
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
        "binary_sensor",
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
    ("domain", "rest", "on_channel"),
    [
        pytest.param("binary_sensor", "_Line Crossing_2", True, id="event"),
        # Ends like the channel, but names no event: a setting of the NVR.
        pytest.param("switch", "_alarm_output_2", False, id="nvr_setting"),
    ],
)
async def test_a_kept_entity_without_a_device_goes_to_its_channel(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    domain: str,
    rest: str,
    on_channel: bool,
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

    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_2"), mock_config_entry.entry_id
    )
    nvr = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    assert channel is not None
    assert nvr is not None
    kept = entity_registry.async_get(line.entity_id)
    assert kept.unique_id == f"{own}{rest}"
    assert kept.device_id == (channel.id if on_channel else nvr.id)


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
        "binary_sensor",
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
        "binary_sensor",
        DOMAIN,
        f"{first}_Motion_1",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    old_tamper = entity_registry.async_get_or_create(
        "binary_sensor",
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
        "binary_sensor", DOMAIN, f"{later}_Motion_1", config_entry=mock_config_entry
    )
    entity_registry.async_get_or_create(
        "binary_sensor",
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
    }


async def test_an_entry_with_a_real_id_adopts_no_made_up_entities(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities under a made-up ID are only moved to an entry's made-up ID."""
    made_up = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    legacy = entity_registry.async_get_or_create(
        "binary_sensor", DOMAIN, f"{made_up}_Motion_1", config_entry=mock_config_entry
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
        # pyHik makes up a random ID, as it did when the entry was created.
        ("made_up", True),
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
        "made_up": uuid.uuid4(),
        "other": "DS-OTHER0000000000000",
    }[answer]

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.data.get(CONF_RANDOM_ID) is recorded


async def test_an_entry_without_an_id_is_not_taken_for_a_made_up_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry that has no unique ID records nothing about one."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=None)
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert CONF_RANDOM_ID not in mock_config_entry.data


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


async def test_a_devices_own_random_uuid_is_not_lent_to_a_made_up_one(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an entry whose own ID is a random UUID keeps it for its own device only."""
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=own,
        data={**mock_config_entry.data, CONF_RANDOM_ID: False},
    )
    made_up = uuid.uuid4()
    mock_hikcamera.return_value.get_id = made_up

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entities, devices = _identities(hass, mock_config_entry)
    assert entities
    assert all(unique_id.startswith(str(made_up)) for unique_id in entities)
    assert devices == {(DOMAIN, str(made_up))}


async def test_a_device_with_its_own_id_uses_it(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a real device ID is what the entities and the events both use."""
    await setup_integration(hass, mock_config_entry)

    entities, devices = _identities(hass, mock_config_entry)
    device_id = mock_hikcamera.return_value.get_id
    assert all(unique_id.startswith(device_id) for unique_id in entities)
    assert (DOMAIN, device_id) in devices
    callbacks = {
        call.args[1]
        for call in mock_hikcamera.return_value.add_update_callback.call_args_list
    }
    assert all(callback.startswith(f"{device_id}.") for callback in callbacks)


@pytest.mark.parametrize(
    ("failing", "closes", "stops"),
    [
        # A close that failed is tried again by the clean-up of the setup...
        ("client_close", 2, 1),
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
    # The failed one is tried by the 401's teardown, then once more by the clean-up
    # of the setup; the one that worked is not tried again.
    assert client.close.call_count == closes
    assert mock_hikcamera.return_value.disconnect.call_count == stops


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("error", "retried"),
    [
        (ISAPIError("busy", 503), True),
        (ISAPIConnectionError("timeout"), True),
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
