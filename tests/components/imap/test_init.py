"""Test the imap entry initialization."""

import asyncio
from base64 import b64decode
from datetime import datetime, timedelta, timezone
import socket
import ssl
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

from aioimaplib import AUTH, NONAUTH, SELECTED, AioImapException, Response
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from homeassistant.components.imap import DOMAIN
from homeassistant.components.imap.const import CONF_CHARSET, MAX_ERRORS
from homeassistant.components.imap.errors import InvalidAuth, InvalidFolder
from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PASSWORD,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .const import (
    BAD_RESPONSE,
    EMPTY_SEARCH_RESPONSE,
    EMPTY_SEARCH_RESPONSE_ALT,
    TEST_BADLY_ENCODED_CONTENT,
    TEST_FETCH_RESPONSE_BINARY,
    TEST_FETCH_RESPONSE_HTML,
    TEST_FETCH_RESPONSE_INVALID_DATE1,
    TEST_FETCH_RESPONSE_INVALID_DATE2,
    TEST_FETCH_RESPONSE_INVALID_DATE3,
    TEST_FETCH_RESPONSE_MISSING_DATE,
    TEST_FETCH_RESPONSE_MULTIPART,
    TEST_FETCH_RESPONSE_MULTIPART_BASE64,
    TEST_FETCH_RESPONSE_MULTIPART_BASE64_INVALID,
    TEST_FETCH_RESPONSE_MULTIPART_EMPTY_PLAIN,
    TEST_FETCH_RESPONSE_MULTIPART_WITH_ATTACHMENT,
    TEST_FETCH_RESPONSE_NO_SUBJECT_TO_FROM,
    TEST_FETCH_RESPONSE_NOT_FOUND,
    TEST_FETCH_RESPONSE_OTHER_MESSAGE,
    TEST_FETCH_RESPONSE_TEXT_BARE,
    TEST_FETCH_RESPONSE_TEXT_OTHER,
    TEST_FETCH_RESPONSE_TEXT_PLAIN,
    TEST_FETCH_RESPONSE_TEXT_PLAIN_ALT,
    TEST_SEARCH_RESPONSE,
)
from .test_config_flow import MOCK_CONFIG


@pytest.mark.parametrize(
    ("cipher_list", "verify_ssl", "enable_push"),
    [
        (None, None, None),
        ("python_default", True, None),
        ("python_default", False, None),
        ("modern", True, None),
        ("intermediate", True, None),
        (None, None, False),
        (None, None, True),
        ("python_default", True, False),
        ("python_default", False, True),
    ],
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_entry_startup_and_unload(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    cipher_list: str | None,
    verify_ssl: bool | None,
    enable_push: bool | None,
) -> None:
    """Test imap entry startup/unload with push/polling and ciphers."""
    config = MOCK_CONFIG.copy()
    if cipher_list is not None:
        config["ssl_cipher_list"] = cipher_list
    if verify_ssl is not None:
        config["verify_ssl"] = verify_ssl
    if enable_push is not None:
        config["enable_push"] = enable_push

    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    "effect",
    [
        InvalidAuth,
        InvalidFolder,
        TimeoutError,
    ],
)
async def test_entry_startup_fails(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    effect: Exception,
) -> None:
    """Test imap entry startup fails on invalid auth or folder."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.imap.connect_to_server",
        side_effect=effect,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id) is False


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError,
        AioImapException("Something went wrong"),
        ConnectionRefusedError,
        socket.gaierror,
        ssl.SSLError,
    ],
    ids=[
        "TimeoutError",
        "AioImapException",
        "ConnectionRefusedError",
        "gaierror",
        "SSLError",
    ],
)
async def test_entry_startup_connection_error(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    exc: Exception,
) -> None:
    """Test setup is retried when the imap server can not be reached."""
    mock_imap_protocol.wait_hello_from_server.side_effect = exc
    mock_imap_protocol.protocol.transport = None
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id) is False
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize(
    ("imap_fetch", "valid_date", "parts"),
    [
        (TEST_FETCH_RESPONSE_TEXT_BARE, True, {}),
        (TEST_FETCH_RESPONSE_TEXT_PLAIN, True, {}),
        (TEST_FETCH_RESPONSE_TEXT_PLAIN_ALT, True, {}),
        (TEST_FETCH_RESPONSE_INVALID_DATE1, False, {}),
        (TEST_FETCH_RESPONSE_INVALID_DATE2, False, {}),
        (TEST_FETCH_RESPONSE_INVALID_DATE3, False, {}),
        (TEST_FETCH_RESPONSE_TEXT_OTHER, True, {}),
        (TEST_FETCH_RESPONSE_HTML, True, {}),
        (
            TEST_FETCH_RESPONSE_MULTIPART,
            True,
            {
                "0": {
                    "content_type": "text/plain",
                    "content_transfer_encoding": "7bit",
                },
                "1": {"content_type": "text/html", "content_transfer_encoding": "7bit"},
            },
        ),
        (
            TEST_FETCH_RESPONSE_MULTIPART_EMPTY_PLAIN,
            True,
            {
                "0": {
                    "content_type": "text/plain",
                    "content_transfer_encoding": "7bit",
                },
                "1": {"content_type": "text/html", "content_transfer_encoding": "7bit"},
            },
        ),
        (
            TEST_FETCH_RESPONSE_MULTIPART_BASE64,
            True,
            {
                "0": {
                    "content_type": "text/plain",
                    "content_transfer_encoding": "base64",
                },
                "1": {
                    "content_type": "text/html",
                    "content_transfer_encoding": "base64",
                },
            },
        ),
        (
            TEST_FETCH_RESPONSE_MULTIPART_WITH_ATTACHMENT,
            True,
            {
                "0,0": {
                    "content_type": "text/plain",
                    "content_transfer_encoding": "7bit",
                },
                "0,1": {
                    "content_type": "text/html",
                    "content_transfer_encoding": "7bit",
                },
                "1": {
                    "content_type": "text/plain",
                    "filename": "Text attachment content.txt",
                    "content_transfer_encoding": "base64",
                },
            },
        ),
        (TEST_FETCH_RESPONSE_BINARY, True, {}),
    ],
    ids=[
        "bare",
        "plain",
        "plain_alt",
        "invalid_date1",
        "invalid_date2",
        "invalid_date3",
        "other",
        "html",
        "multipart",
        "multipart_empty_plain",
        "multipart_base64",
        "multipart_attachment",
        "binary",
    ],
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize("charset", ["utf-8", "us-ascii"], ids=["utf-8", "us-ascii"])
async def test_receiving_message_successfully(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    valid_date: bool,
    charset: str,
    parts: dict[str, Any],
) -> None:
    """Test receiving a message successfully."""
    event_called = async_capture_events(hass, "imap_content")

    config = MOCK_CONFIG.copy()
    config[CONF_CHARSET] = charset
    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have received one message
    assert state is not None
    assert state.state == "1"
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT

    # we should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == "john.doe@example.com"
    assert data["subject"] == "Test subject"
    assert data["uid"] == "1"
    assert data["parts"] == parts
    assert "Test body" in data["text"]
    assert (valid_date and isinstance(data["date"], datetime)) or (
        not valid_date and data["date"] is None
    )


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize(
    ("imap_fetch"),
    [
        TEST_FETCH_RESPONSE_MULTIPART_BASE64_INVALID,
    ],
    ids=[
        "multipart_base64_invalid",
    ],
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_receiving_message_with_invalid_encoding(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test receiving a message successfully."""
    event_called = async_capture_events(hass, "imap_content")

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have received one message
    assert state is not None
    assert state.state == "1"
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT

    # we should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == "john.doe@example.com"
    assert data["subject"] == "Test subject"
    assert data["text"] == TEST_BADLY_ENCODED_CONTENT
    assert data["uid"] == "1"


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_fetch", [TEST_FETCH_RESPONSE_NO_SUBJECT_TO_FROM])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_receiving_message_no_subject_to_from(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test receiving a message successfully without subject, to and from in body."""
    event_called = async_capture_events(hass, "imap_content")

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have received one message
    assert state is not None
    assert state.state == "1"

    # we should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == ""
    assert data["subject"] == ""
    assert data["date"] == datetime(
        2023, 3, 24, 13, 52, tzinfo=timezone(timedelta(seconds=3600))
    )
    assert data["text"] == "Test body\r\n"
    assert data["headers"]["Return-Path"] == ("<john.doe@example.com>",)
    assert data["headers"]["Delivered-To"] == ("notify@example.com",)
    assert data["uid"] == "1"


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize(
    ("imap_login_state", "success"), [(AUTH, True), (NONAUTH, False)]
)
async def test_initial_authentication_error(
    hass: HomeAssistant, mock_imap_protocol: MagicMock, success: bool
) -> None:
    """Test authentication error when starting the entry."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id) == success
    await hass.async_block_till_done()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert (state is not None) == success


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize(
    ("imap_select_state", "success"), [(AUTH, False), (SELECTED, True)]
)
async def test_initial_invalid_folder_error(
    hass: HomeAssistant, mock_imap_protocol: MagicMock, success: bool
) -> None:
    """Test invalid folder error when starting the entry."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id) == success
    await hass.async_block_till_done()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert (state is not None) == success


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_recover_from_rejected_logins(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test we recover if the server temporarily rejects the login."""
    mock_imap_protocol.wait_server_push.side_effect = AioImapException("lost")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    login_ok = mock_imap_protocol.login.side_effect
    login_rejected = AsyncMock(return_value=Response("NO", []))
    rejected = [login_rejected] * (MAX_ERRORS - 1)
    logins = iter([*rejected, login_ok, *rejected])

    async def login(user: str, password: str) -> Response:
        return await next(logins, login_ok)(user, password)

    mock_imap_protocol.login.reset_mock()
    mock_imap_protocol.login.side_effect = login
    # The connection is lost again after the first successful login
    mock_imap_protocol.noop.side_effect = [
        *[AioImapException("lost")] * 2,
        *[None] * 20,
    ]

    for _ in range(10):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()

    assert mock_imap_protocol.login.await_count >= 2 * MAX_ERRORS
    assert hass.states.get("sensor.imap_email_email_com_messages").state == "0"
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_rejected_login_starts_reauth(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test repeated rejected logins stop logging in until reauthentication."""
    entity_id = "sensor.imap_email_email_com_messages"
    assert await async_setup_component(hass, "homeassistant", {})
    mock_imap_protocol.wait_server_push.side_effect = AioImapException("lost")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    login_ok = mock_imap_protocol.login.side_effect
    mock_imap_protocol.login.reset_mock()
    mock_imap_protocol.login.side_effect = None
    mock_imap_protocol.login.return_value = Response("NO", [])
    mock_imap_protocol.noop.side_effect = [AioImapException("lost"), *[None] * 20]

    for _ in range(5):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()

    assert mock_imap_protocol.login.await_count == MAX_ERRORS
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH

    # A manual update must not try to log in again
    await hass.services.async_call(
        "homeassistant", "update_entity", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    for _ in range(5):
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()

    assert mock_imap_protocol.login.await_count == MAX_ERRORS
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # Actions must not try to log in either
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "seen",
            {"entry": config_entry.entry_id, "uid": "1"},
            blocking=True,
        )
    assert mock_imap_protocol.login.await_count == MAX_ERRORS

    # The reloaded entry logs in again with the new password
    mock_imap_protocol.login.side_effect = login_ok
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert hass.states.get(entity_id).state == "0"


@pytest.mark.parametrize("imap_has_capability", [False], ids=["poll"])
async def test_rejected_login_with_polling_disabled(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test reauthentication starts at once without scheduled retries."""
    entity_id = "sensor.imap_email_email_com_messages"
    assert await async_setup_component(hass, "homeassistant", {})
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, pref_disable_polling=True
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_imap_protocol.login.reset_mock()
    mock_imap_protocol.login.side_effect = None
    mock_imap_protocol.login.return_value = Response("NO", [])
    mock_imap_protocol.noop.side_effect = [AioImapException("lost"), None]

    # The first update loses the connection, the second one has to log in again
    for _ in range(2):
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()

    assert mock_imap_protocol.login.await_count == 1
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize("imap_has_capability", [True], ids=["push"])
async def test_update_entity_during_login_backoff(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test a manual update does not start a second push loop."""
    assert await async_setup_component(hass, "homeassistant", {})
    mock_imap_protocol.wait_server_push.side_effect = AioImapException("lost")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_imap_protocol.login.reset_mock()
    mock_imap_protocol.login.side_effect = None
    mock_imap_protocol.login.return_value = Response("NO", [])
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert mock_imap_protocol.login.await_count == 1

    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {ATTR_ENTITY_ID: "sensor.imap_email_email_com_messages"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert mock_imap_protocol.login.await_count == 1
    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_late_folder_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_imap_protocol: MagicMock,
) -> None:
    """Test invalid folder error handling after a search was failed.

    Asserting the IMAP push coordinator.
    """
    # Mock an error in waiting for a pushed update
    mock_imap_protocol.wait_server_push.side_effect = AioImapException(
        "Something went wrong"
    )

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Make sure we have had at least one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()

    # Mock that the search fails, this will trigger
    # that the connection will be restarted
    # Then fail selecting the folder
    mock_imap_protocol.uid_search.return_value = Response(*BAD_RESPONSE)
    mock_imap_protocol.select.side_effect = Response(*BAD_RESPONSE)

    # Make sure we have had at least one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()
    assert "Selected mailbox folder is invalid" in caplog.text

    # we still should have an entity with an unavailable state
    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize(
    "mock_config",
    [
        {"close.side_effect": AioImapException("Something went wrong")},
        {"close.side_effect": TimeoutError},
        {"logout.side_effect": TimeoutError},
    ],
    ids=["close_AioImapException", "close_TimeoutError", "logout_TimeoutError"],
)
async def test_handle_cleanup_exception(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_imap_protocol: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """Test handling an excepton during cleaning up."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have an entity
    assert state is not None
    assert state.state == "0"

    # Fail cleaning up
    mock_imap_protocol.configure_mock(**mock_config)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert "Error while cleaning up imap connection" in caplog.text
    mock_imap_protocol.protocol.transport.close.assert_called_once()

    state = hass.states.get("sensor.imap_email_email_com_messages")

    # we should have an entity with an unavailable state
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("imap_has_capability", [True], ids=["push"])
@pytest.mark.parametrize(
    "imap_wait_server_push_exception",
    [
        AioImapException("Something went wrong"),
        TimeoutError,
    ],
    ids=["AioImapException", "TimeoutError"],
)
async def test_lost_connection_with_imap_push(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_imap_protocol: MagicMock,
    imap_wait_server_push_exception: AioImapException | TimeoutError,
) -> None:
    """Test error handling when the connection is lost."""
    # Mock an error in waiting for a pushed update
    mock_imap_protocol.idle_start.return_value = asyncio.Future()
    mock_imap_protocol.wait_server_push.side_effect = imap_wait_server_push_exception
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert "Lost imap.server.com (will attempt to reconnect after 10 s)" in caplog.text

    state = hass.states.get("sensor.imap_email_email_com_messages")
    # Our entity should keep its current state as this
    assert state is not None
    assert state.state == "0"

    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert "Canceling IDLE wait for imap.server.com" in caplog.text


@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize(
    "exc",
    [ConnectionRefusedError, socket.gaierror, ssl.SSLError],
    ids=["ConnectionRefusedError", "gaierror", "SSLError"],
)
async def test_reconnect_after_connection_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_imap_protocol: MagicMock,
    exc: Exception,
) -> None:
    """Test we keep reconnecting after a connection error."""
    mock_imap_protocol.idle_start.return_value = asyncio.Future()
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    now = utcnow()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert state is not None
    assert state.state == "0"

    # Lose the connection and fail to reconnect
    mock_imap_protocol.noop.side_effect = AioImapException("Connection lost")
    mock_imap_protocol.wait_server_push.side_effect = AioImapException(
        "Connection lost"
    )
    mock_imap_protocol.wait_hello_from_server.side_effect = exc
    for _ in range(4):
        now += timedelta(seconds=15)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    assert mock_imap_protocol.wait_hello_from_server.call_count >= 2
    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    # The server is reachable again
    mock_imap_protocol.noop.side_effect = None
    mock_imap_protocol.wait_server_push.side_effect = None
    mock_imap_protocol.wait_hello_from_server.side_effect = None
    mock_imap_protocol.protocol.state = NONAUTH
    for _ in range(2):
        now += timedelta(seconds=15)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    assert state is not None
    assert state.state == "0"
    assert "Unexpected error" not in caplog.text
    assert "Error doing job" not in caplog.text


@pytest.mark.parametrize("imap_has_capability", [True], ids=["push"])
async def test_fetch_number_of_messages(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_imap_protocol: MagicMock,
) -> None:
    """Test _async_fetch_number_of_messages fails with push coordinator."""
    # Mock an error in waiting for a pushed update
    mock_imap_protocol.uid_search.return_value = Response(*BAD_RESPONSE)
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we wait for the backoff time
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert "Invalid response for search" in caplog.text

    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have an entity with an unavailable state
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "empty_search_reponse",
    [EMPTY_SEARCH_RESPONSE, EMPTY_SEARCH_RESPONSE_ALT],
    ids=["regular_empty_search_response", "alt_empty_search_response"],
)
@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize(
    ("imap_fetch", "valid_date"),
    [(TEST_FETCH_RESPONSE_TEXT_PLAIN, True)],
    ids=["plain"],
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_reset_last_message(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    valid_date: bool,
    empty_search_reponse: tuple[str, list[bytes]],
) -> None:
    """Test receiving a message successfully."""
    event = asyncio.Event()  # needed for pushed coordinator to make a new loop
    idle_start_future = asyncio.Future()
    idle_start_future.set_result(None)

    async def _sleep_till_event() -> None:
        """Simulate imap server waiting for pushes message and keep the push loop going.

        Needed for pushed coordinator only.
        """
        nonlocal event
        await event.wait()
        event.clear()
        mock_imap_protocol.idle_start = AsyncMock(return_value=idle_start_future)

    # Make sure we make another cycle (needed for pushed coordinator)
    mock_imap_protocol.idle_start = AsyncMock(return_value=idle_start_future)
    # Mock we wait till we push an update (needed for pushed coordinator)
    mock_imap_protocol.wait_server_push.side_effect = _sleep_till_event

    event_called = async_capture_events(hass, "imap_content")

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # We should have received one message
    assert state is not None
    assert state.state == "1"

    # We should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == "john.doe@example.com"
    assert data["subject"] == "Test subject"
    assert data["text"]
    assert data["initial"]
    assert (valid_date and isinstance(data["date"], datetime)) or (
        not valid_date and data["date"] is None
    )

    # Simulate an update where no messages are found (needed for pushed coordinator)
    mock_imap_protocol.uid_search.return_value = Response(*empty_search_reponse)

    # Make sure we have an update
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))

    # Awake loop (needed for pushed coordinator)
    event.set()

    await hass.async_block_till_done()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    # We should have message
    assert state is not None
    assert state.state == "0"
    # No new events should be called
    assert len(event_called) == 1

    # Simulate an update where with the original message
    mock_imap_protocol.uid_search.return_value = Response(*TEST_SEARCH_RESPONSE)
    # Make sure we have an update again with the same UID
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))

    # Awake loop (needed for pushed coordinator)
    event.set()

    await hass.async_block_till_done()

    state = hass.states.get("sensor.imap_email_email_com_messages")
    # We should have received one message
    assert state is not None
    assert state.state == "1"
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    # One new event
    assert len(event_called) == 2


@pytest.mark.parametrize(
    ("fetch_response", "initial"),
    [
        pytest.param(TEST_FETCH_RESPONSE_TEXT_PLAIN, False, id="same_message"),
        pytest.param(TEST_FETCH_RESPONSE_OTHER_MESSAGE, True, id="new_message"),
    ],
)
@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.usefixtures("hass_storage")
async def test_initial_after_reload(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    fetch_response: tuple[str, list[bytes | bytearray]],
    initial: bool,
) -> None:
    """Test a message is only initial after a reload if it was not processed before."""
    events = async_capture_events(hass, "imap_content")

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["initial"] for event in events] == [True]

    mock_imap_protocol.fetch.return_value = Response(*fetch_response)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["initial"] for event in events] == [True, initial]

    # Nothing is remembered after the entry is removed
    await hass.config_entries.async_remove(config_entry.entry_id)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["initial"] for event in events] == [True, initial, True]


@pytest.mark.parametrize(
    ("state", "message_id"),
    [
        pytest.param(
            CoreState.running,
            "<N753P9hLvLw3lYGan11ji9WggPjxtLSpKvFOYgdnE@example.com>",
            id="event_sent",
        ),
        pytest.param(CoreState.starting, None, id="event_waiting"),
    ],
)
@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.usefixtures("mock_imap_protocol")
async def test_last_message_stored_on_stop(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    state: CoreState,
    message_id: str | None,
) -> None:
    """Test the last message with an event is stored when Home Assistant stops."""
    hass.set_state(state)
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    storage_key = f"imap.{config_entry.entry_id}"
    assert storage_key not in hass_storage

    await hass.async_stop()
    assert hass_storage[storage_key]["data"] == {"message_id": message_id}


@pytest.mark.parametrize("method", ["close", "logout"])
@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.usefixtures("hass_storage")
async def test_unload_with_connection_error(
    hass: HomeAssistant, mock_imap_protocol: MagicMock, method: str
) -> None:
    """Test the last message is remembered if closing the connection fails."""
    events = async_capture_events(hass, "imap_content")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    getattr(mock_imap_protocol, method).side_effect = OSError
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["initial"] for event in events] == [True, False]


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.usefixtures("mock_imap_protocol", "hass_storage")
async def test_event_waits_for_startup(hass: HomeAssistant) -> None:
    """Test the event is sent once Home Assistant has started."""
    hass.set_state(CoreState.not_running)
    events = async_capture_events(hass, "imap_content")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.imap_email_email_com_messages").state == "1"
    assert not events

    # A reload replaces the waiting event
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not events

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert [event.data["initial"] for event in events] == [True]


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.usefixtures("mock_imap_protocol", "hass_storage")
async def test_initial_after_event_skipped(hass: HomeAssistant) -> None:
    """Test a message stays initial if its event was skipped."""
    events = async_capture_events(hass, "imap_content")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.imap.coordinator.MAX_EVENT_DATA_BYTES", 500):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert not events

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert [event.data["initial"] for event in events] == [True]


# The positions stay 1 and 2, only the UIDs change
@pytest.mark.parametrize("imap_search", [("OK", [b"1 2", b"Search completed"])])
@pytest.mark.parametrize("imap_fetch", [TEST_FETCH_RESPONSE_TEXT_PLAIN])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_event_uses_uid(
    hass: HomeAssistant, mock_imap_protocol: MagicMock
) -> None:
    """Test a new message on a reused position in the folder is not missed."""
    pushed = asyncio.Event()

    async def _wait_server_push() -> None:
        """Wait for a pushed update (needed for pushed coordinator)."""
        await pushed.wait()
        pushed.clear()

    idle_future = hass.loop.create_future()
    idle_future.set_result(None)
    mock_imap_protocol.idle_start = AsyncMock(return_value=idle_future)
    mock_imap_protocol.wait_server_push.side_effect = _wait_server_push
    mock_imap_protocol.uid_search.return_value = Response(
        "OK", [b"7 9", b"Search completed"]
    )

    events = async_capture_events(hass, "imap_content")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.imap_email_email_com_messages").state == "2"

    # The oldest message is removed and a new message is received
    mock_imap_protocol.uid_search.return_value = Response(
        "OK", [b"9 12", b"Search completed"]
    )
    mock_imap_protocol.fetch.return_value = Response(*TEST_FETCH_RESPONSE_OTHER_MESSAGE)
    pushed.set()
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    # The push loop is a background task and needs an extra cycle
    await hass.async_block_till_done()

    assert hass.states.get("sensor.imap_email_email_com_messages").state == "2"
    assert [(event.data["uid"], event.data["initial"]) for event in events] == [
        ("9", True),
        ("12", True),
    ]
    assert mock_imap_protocol.uid.call_args_list == [
        call("FETCH", "9", "BODY.PEEK[]"),
        call("FETCH", "12", "BODY.PEEK[]"),
    ]


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_fetch", [TEST_FETCH_RESPONSE_TEXT_PLAIN])
@pytest.mark.parametrize("imap_has_capability", [False], ids=["poll"])
async def test_uid_validity_changed_after_reconnect(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    imap_select_lines: list[bytes],
) -> None:
    """Test a new message with a UID that was used before is not missed."""
    events = async_capture_events(hass, "imap_content")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(events) == 1

    imap_select_lines[:] = [b"OK [UIDVALIDITY 2] UIDs valid"]
    mock_imap_protocol.fetch.return_value = Response(*TEST_FETCH_RESPONSE_OTHER_MESSAGE)
    mock_imap_protocol.uid_search.side_effect = AioImapException("Connection lost")
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    mock_imap_protocol.uid_search.side_effect = None
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()

    assert [(event.data["uid"], event.data["initial"]) for event in events] == [
        ("1", True),
        ("1", True),
    ]


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize("imap_fetch", [TEST_FETCH_RESPONSE_NOT_FOUND])
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.usefixtures("mock_imap_protocol")
async def test_message_removed_before_fetch(hass: HomeAssistant) -> None:
    """Test no event is fired if the message is gone when it is fetched."""
    events = async_capture_events(hass, "imap_content")
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.imap_email_email_com_messages").state == "1"
    assert not events


@pytest.mark.parametrize(
    ("service", "data", "response"),
    [
        pytest.param("seen", {}, False, id="seen"),
        pytest.param("move", {"target_folder": "Trash"}, False, id="move"),
        pytest.param("delete", {}, False, id="delete"),
        pytest.param("fetch", {}, True, id="fetch"),
        pytest.param("fetch_part", {"part": "0"}, True, id="fetch_part"),
    ],
)
async def test_services_uid_validity_changed(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    imap_select_lines: list[bytes],
    service: str,
    data: dict[str, str],
    response: bool,
) -> None:
    """Test no message is touched if the UIDs are no longer valid."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    imap_select_lines[:] = [b"OK [UIDVALIDITY 2] UIDs valid"]
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"entry": config_entry.entry_id, "uid": "1", **data},
            blocking=True,
            return_response=response,
        )
    assert exc.value.translation_key == "uid_validity_changed"
    mock_imap_protocol.uid.assert_not_called()
    mock_imap_protocol.protocol.transport.close.assert_called_once()


@pytest.mark.parametrize("imap_fetch", [TEST_FETCH_RESPONSE_NOT_FOUND])
@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param("fetch", {}, id="fetch"),
        pytest.param("fetch_part", {"part": "0"}, id="fetch_part"),
    ],
)
@pytest.mark.usefixtures("mock_imap_protocol")
async def test_service_fetch_message_not_found(
    hass: HomeAssistant, service: str, data: dict[str, str]
) -> None:
    """Test fetching a message that no longer exists."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            service,
            {"entry": config_entry.entry_id, "uid": "7", **data},
            blocking=True,
            return_response=True,
        )
    assert exc.value.translation_key == "message_not_found"
    assert exc.value.translation_placeholders == {"uid": "7"}


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize(
    "imap_fetch", [(TEST_FETCH_RESPONSE_TEXT_PLAIN)], ids=["plain"]
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@patch("homeassistant.components.imap.coordinator.MAX_EVENT_DATA_BYTES", 500)
async def test_event_skipped_message_too_large(
    hass: HomeAssistant, mock_imap_protocol: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test skipping event when message is to large."""
    event_called = async_capture_events(hass, "imap_content")

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # We should have received one message
    assert state is not None
    assert state.state == "1"
    assert len(event_called) == 0
    assert "Custom imap_content event skipped" in caplog.text


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize(
    "imap_fetch", [(TEST_FETCH_RESPONSE_TEXT_PLAIN)], ids=["plain"]
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_message_is_truncated(
    hass: HomeAssistant, mock_imap_protocol: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test truncating message text in event data."""
    event_called = async_capture_events(hass, "imap_content")

    config = MOCK_CONFIG.copy()

    # Mock the max message size to test it is truncated
    config["max_message_size"] = 3
    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # We should have received one message
    assert state is not None
    assert state.state == "1"
    assert len(event_called) == 1

    event_data = event_called[0].data
    assert len(event_data["text"]) == 3


@pytest.mark.parametrize("imap_search", [TEST_SEARCH_RESPONSE])
@pytest.mark.parametrize(
    "imap_fetch", [(TEST_FETCH_RESPONSE_TEXT_PLAIN)], ids=["plain"]
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize("event_message_data", [[], ["text"], ["text", "headers"]])
async def test_message_data(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    caplog: pytest.LogCaptureFixture,
    event_message_data: list,
) -> None:
    """Test with different message data."""
    event_called = async_capture_events(hass, "imap_content")

    config = MOCK_CONFIG.copy()
    # Mock different message data
    config["event_message_data"] = event_message_data
    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # We should have received one message
    assert state is not None
    assert state.state == "1"
    assert len(event_called) == 1

    event_data = event_called[0].data
    assert set(event_message_data).issubset(set(event_data))


@pytest.mark.parametrize(
    ("imap_search", "imap_fetch"),
    [(TEST_SEARCH_RESPONSE, TEST_FETCH_RESPONSE_TEXT_PLAIN)],
    ids=["plain"],
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
@pytest.mark.parametrize(
    ("custom_template", "result", "error"),
    [
        ("{{ subject }}", "Test subject", None),
        ('{{ "@example.com" in sender }}', True, None),
        ('{{ "body" in text }}', True, None),
        ("{% bad template }}", None, "Error rendering IMAP custom template"),
    ],
    ids=["subject_test", "sender_filter", "body_filter", "template_error"],
)
async def test_custom_template(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    caplog: pytest.LogCaptureFixture,
    custom_template: str,
    result: str | bool | None,
    error: str | None,
) -> None:
    """Test the custom template event data."""
    event_called = async_capture_events(hass, "imap_content")

    config = MOCK_CONFIG.copy()
    config["custom_event_data_template"] = custom_template
    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have received one message
    assert state is not None
    assert state.state == "1"

    # we should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == "john.doe@example.com"
    assert data["subject"] == "Test subject"
    assert data["text"]
    assert data["custom"] == result
    assert error in caplog.text if error is not None else True


@pytest.mark.parametrize(
    ("imap_search", "imap_fetch"),
    [(TEST_SEARCH_RESPONSE, TEST_FETCH_RESPONSE_TEXT_PLAIN)],
)
@pytest.mark.parametrize(
    ("imap_has_capability", "enable_push", "should_poll"),
    [
        (True, False, True),
        (False, False, True),
        (True, True, False),
        (False, True, True),
    ],
    ids=["enforce_poll", "poll", "auto_push", "auto_poll"],
)
async def test_enforce_polling(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    enable_push: bool,
    should_poll: True,
) -> None:
    """Test enforce polling."""
    event_called = async_capture_events(hass, "imap_content")
    config = MOCK_CONFIG.copy()
    config["enable_push"] = enable_push

    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have received one message
    assert state is not None
    assert state.state == "1"
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT

    # we should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == "john.doe@example.com"
    assert data["subject"] == "Test subject"
    assert data["text"]

    if should_poll:
        mock_imap_protocol.wait_server_push.assert_not_called()
    else:
        mock_imap_protocol.assert_has_calls([call.wait_server_push])


@pytest.mark.parametrize(
    ("imap_search", "imap_fetch", "message_parts"),
    [
        (
            TEST_SEARCH_RESPONSE,
            TEST_FETCH_RESPONSE_MULTIPART_WITH_ATTACHMENT,
            {
                "0,0": {
                    "content_type": "text/plain",
                    "content_transfer_encoding": "7bit",
                },
                "0,1": {
                    "content_type": "text/html",
                    "content_transfer_encoding": "7bit",
                },
                "1": {
                    "content_type": "text/plain",
                    "filename": "Text attachment content.txt",
                    "content_transfer_encoding": "base64",
                },
            },
        )
    ],
)
@pytest.mark.parametrize("imap_has_capability", [True, False], ids=["push", "poll"])
async def test_services(
    hass: HomeAssistant, mock_imap_protocol: MagicMock, message_parts: dict[str, Any]
) -> None:
    """Test receiving a message successfully."""
    event_called = async_capture_events(hass, "imap_content")

    config = MOCK_CONFIG.copy()
    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    state = hass.states.get("sensor.imap_email_email_com_messages")
    # we should have received one message
    assert state is not None
    assert state.state == "1"
    assert state.attributes["state_class"] == SensorStateClass.MEASUREMENT

    # we should have received one event
    assert len(event_called) == 1
    data: dict[str, Any] = event_called[0].data
    assert data["server"] == "imap.server.com"
    assert data["username"] == "email@email.com"
    assert data["search"] == "UnSeen UnDeleted"
    assert data["folder"] == "INBOX"
    assert data["sender"] == "john.doe@example.com"
    assert data["subject"] == "Test subject"
    assert data["uid"] == "1"
    assert data["entry_id"] == config_entry.entry_id
    assert data["parts"] == message_parts

    # Test seen service
    data = {"entry": config_entry.entry_id, "uid": "1"}
    await hass.services.async_call(DOMAIN, "seen", data, blocking=True)
    mock_imap_protocol.uid.assert_called_with("STORE", "1", "+FLAGS (\\Seen)")
    mock_imap_protocol.uid.reset_mock()

    # Test move service
    data = {
        "entry": config_entry.entry_id,
        "uid": "1",
        "seen": True,
        "target_folder": "Trash",
    }
    await hass.services.async_call(DOMAIN, "move", data, blocking=True)
    assert mock_imap_protocol.uid.call_args_list == [
        call("STORE", "1", "+FLAGS (\\Seen)"),
        call("COPY", "1", "Trash"),
        call("STORE", "1", "+FLAGS (\\Deleted)"),
    ]
    mock_imap_protocol.protocol.expunge.assert_called_once_with("1", by_uid=True)
    mock_imap_protocol.protocol.expunge.reset_mock()

    # Test delete service
    data = {"entry": config_entry.entry_id, "uid": "1"}
    await hass.services.async_call(DOMAIN, "delete", data, blocking=True)
    mock_imap_protocol.uid.assert_called_with("STORE", "1", "+FLAGS (\\Deleted)")
    mock_imap_protocol.protocol.expunge.assert_called_once_with("1", by_uid=True)

    # Test fetch service with text response
    mock_imap_protocol.reset_mock()
    data = {"entry": config_entry.entry_id, "uid": "1"}
    response = await hass.services.async_call(
        DOMAIN, "fetch", data, blocking=True, return_response=True
    )
    mock_imap_protocol.uid.assert_called_with("FETCH", "1", "BODY.PEEK[]")
    assert response["text"] == "*Multi* part Test body\n"
    assert response["sender"] == "john.doe@example.com"
    assert response["subject"] == "Test subject"
    assert response["date"] == "2023-03-24T13:52:00+01:00"
    assert response["uid"] == "1"
    assert response["parts"] == message_parts

    # Test fetch part service with attachment response
    mock_imap_protocol.reset_mock()
    data = {"entry": config_entry.entry_id, "uid": "1", "part": "1"}
    response = await hass.services.async_call(
        DOMAIN, "fetch_part", data, blocking=True, return_response=True
    )
    mock_imap_protocol.uid.assert_called_with("FETCH", "1", "BODY.PEEK[]")
    assert response["part_data"] == "VGV4dCBhdHRhY2htZW50IGNvbnRlbnQ=\n"
    assert response["content_type"] == "text/plain"
    assert response["content_transfer_encoding"] == "base64"
    assert response["filename"] == "Text attachment content.txt"
    assert response["part"] == "1"
    assert response["uid"] == "1"
    assert b64decode(response["part_data"]) == b"Text attachment content"

    # Test fetch part service with invalid part index
    for part in ("A", "2", "0"):
        data = {"entry": config_entry.entry_id, "uid": "1", "part": part}
        with pytest.raises(ServiceValidationError) as exc:
            await hass.services.async_call(
                DOMAIN, "fetch_part", data, blocking=True, return_response=True
            )
        assert exc.value.translation_key == "invalid_part_index"

    # Test with invalid entry_id
    data = {"entry": "invalid", "uid": "1"}
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(DOMAIN, "seen", data, blocking=True)
    assert exc.value.translation_domain == DOMAIN
    assert exc.value.translation_key == "invalid_entry"

    # Test processing imap client failures
    exceptions = [
        ("invalid_auth", {"exc": InvalidAuth(), "translation_placeholders": None}),
        ("invalid_folder", {"exc": InvalidFolder(), "translation_placeholders": None}),
        (
            "imap_server_fail",
            {
                "exc": AioImapException("Bla"),
                "translation_placeholders": {"error": "Bla"},
            },
        ),
        (
            "imap_server_fail",
            {
                "exc": ConnectionRefusedError("Bla"),
                "translation_placeholders": {"error": "Bla"},
            },
        ),
    ]
    for translation_key, attrs in exceptions:
        with patch(
            "homeassistant.components.imap.services.connect_to_server",
            side_effect=attrs["exc"],
        ):
            data = {"entry": config_entry.entry_id, "uid": "1"}
            with pytest.raises(ServiceValidationError) as exc:
                await hass.services.async_call(DOMAIN, "seen", data, blocking=True)
            assert exc.value.translation_domain == DOMAIN
            assert exc.value.translation_key == translation_key
            assert (
                exc.value.translation_placeholders == attrs["translation_placeholders"]
            )

    # Test unexpected errors with storing a flag during a service call
    service_calls_response = {
        "seen": ({"entry": config_entry.entry_id, "uid": "1"}, False),
        "move": (
            {
                "entry": config_entry.entry_id,
                "uid": "1",
                "seen": False,
                "target_folder": "Trash",
            },
            False,
        ),
        "delete": ({"entry": config_entry.entry_id, "uid": "1"}, False),
        "fetch": ({"entry": config_entry.entry_id, "uid": "1"}, True),
        "fetch_part": ({"entry": config_entry.entry_id, "uid": "1", "part": "1"}, True),
    }
    patch_error_translation_key = {
        "seen": ("store", "seen_failed"),
        "move": ("copy", "copy_failed"),
        "delete": ("store", "delete_failed"),
        "fetch": ("fetch", "fetch_failed"),
        "fetch_part": ("fetch", "fetch_failed"),
    }
    for service, (data, response) in service_calls_response.items():
        with (
            pytest.raises(ServiceValidationError) as exc,
            patch.object(
                mock_imap_protocol,
                patch_error_translation_key[service][0],
                side_effect=AioImapException("Bla"),
            ),
        ):
            await hass.services.async_call(
                DOMAIN, service, data, blocking=True, return_response=response
            )
        assert exc.value.translation_domain == DOMAIN
        assert exc.value.translation_key == "imap_server_fail"
        assert exc.value.translation_placeholders == {"error": "Bla"}
        # Test with bad responses
        with (
            pytest.raises(ServiceValidationError) as exc,
            patch.object(
                mock_imap_protocol,
                patch_error_translation_key[service][0],
                return_value=Response("BAD", [b"Bla"]),
            ),
        ):
            await hass.services.async_call(
                DOMAIN, service, data, blocking=True, return_response=response
            )
        assert exc.value.translation_domain == DOMAIN
        assert exc.value.translation_key == patch_error_translation_key[service][1]
        assert exc.value.translation_placeholders == {"error": "Bla"}


@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param("seen", {"uid": "1\r\nA001 LOGOUT"}, id="seen_uid"),
        pytest.param("delete", {"uid": "1\x00"}, id="delete_uid"),
        pytest.param(
            "move",
            {"uid": "1", "target_folder": "Trash\nA001 LOGOUT"},
            id="move_target_folder",
        ),
    ],
)
async def test_services_invalid_characters(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    service: str,
    data: dict[str, str],
) -> None:
    """Test service arguments that aioimaplib refuses to send are rejected."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN, service, {"entry": config_entry.entry_id, **data}, blocking=True
        )
    mock_imap_protocol.store.assert_not_called()
    mock_imap_protocol.copy.assert_not_called()


@pytest.mark.parametrize(
    "imap_fetch",
    [
        TEST_FETCH_RESPONSE_MISSING_DATE,
        TEST_FETCH_RESPONSE_INVALID_DATE1,
        TEST_FETCH_RESPONSE_INVALID_DATE2,
        TEST_FETCH_RESPONSE_INVALID_DATE3,
    ],
)
async def test_service_fetch_missing_date(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
) -> None:
    """Test fetching a message that has no or an invalid date successfully."""

    config = MOCK_CONFIG.copy()
    config_entry = MockConfigEntry(domain=DOMAIN, data=config)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(True)
    # Make sure we have had one update (when polling)
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done(True)

    # Test fetch service with text response
    mock_imap_protocol.reset_mock()
    data = {"entry": config_entry.entry_id, "uid": "1"}
    response = await hass.services.async_call(
        DOMAIN, "fetch", data, blocking=True, return_response=True
    )
    mock_imap_protocol.uid.assert_called_with("FETCH", "1", "BODY.PEEK[]")
    assert response["text"] == "Test body\r\n"
    assert response["sender"] == "john.doe@example.com"
    assert response["subject"] == "Test subject"
    assert response["date"] is None
    assert response["uid"] == "1"
    assert response["parts"] == {}


@pytest.mark.parametrize(
    "mock_config",
    [
        {"wait_hello_from_server.side_effect": TimeoutError},
        {"login.side_effect": TimeoutError},
        {"login.side_effect": None, "login.return_value": Response("NO", [])},
        {"select.side_effect": TimeoutError},
        {"select.side_effect": None, "select.return_value": Response("NO", [])},
    ],
    ids=[
        "hello_timeout",
        "login_timeout",
        "invalid_auth",
        "select_timeout",
        "invalid_folder",
    ],
)
async def test_failed_connection_is_closed(
    hass: HomeAssistant,
    mock_imap_protocol: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """Test the connection is closed when we fail to log in or select a folder."""
    mock_imap_protocol.configure_mock(**mock_config)
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG)
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id) is False
    mock_imap_protocol.protocol.transport.close.assert_called_once()
