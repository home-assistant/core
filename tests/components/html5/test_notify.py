"""Test HTML5 notify platform."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from http import HTTPStatus
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch
import warnings

from aiohttp import ClientError
from aiohttp.hdrs import AUTHORIZATION
from aiohttp.test_utils import TestClient
import jwt.warnings
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import ClientSessionGenerator
from pywebpush import WebPushException
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.html5 import DOMAIN, notify as html5
from homeassistant.components.html5.const import (
    ATTR_TAG,
    DATA_REGISTRATIONS,
    REGISTRATIONS_FILE,
    SIGNAL_REGISTRATION_UPDATED,
)
from homeassistant.components.html5.http import ATTR_ACTION
from homeassistant.components.html5.notify import ATTR_DISMISS, DEFAULT_TTL
from homeassistant.components.html5.services import HTML5Service, HTML5ServiceArgument
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component
from homeassistant.util.file import WriteError

CONFIG_FILE = "file.conf"

VAPID_CONF = {
    "platform": "html5",
    "vapid_pub_key": (
        "BJMA2gDZEkHaXRhf1fhY_"
        "QbKbhVIHlSJXI0bFyo0eJXnUPOjdgycCAbj-2bMKMKNKs"
        "_rM8JoSnyKGCXAY2dbONI"
    ),
    "vapid_prv_key": "ZwPgwKpESGuGLMZYU39vKgrekrWzCijo-LsBM3CZ9-c",
    "vapid_email": "someone@example.com",
}

SUBSCRIPTION_1 = {
    "browser": "chrome",
    "subscription": {
        "endpoint": "https://googleapis.com",
        "keys": {"auth": "auth", "p256dh": "p256dh"},
    },
}
SUBSCRIPTION_2 = {
    "browser": "firefox",
    "subscription": {
        "endpoint": "https://example.com",
        "keys": {"auth": "bla", "p256dh": "bla"},
    },
}
SUBSCRIPTION_3 = {
    "browser": "chrome",
    "subscription": {
        "endpoint": "https://example.com/not_exist",
        "keys": {"auth": "bla", "p256dh": "bla"},
    },
}
SUBSCRIPTION_4 = {
    "browser": "chrome",
    "subscription": {
        "endpoint": "https://googleapis.com",
        "expirationTime": None,
        "keys": {"auth": "auth", "p256dh": "p256dh"},
    },
}

SUBSCRIPTION_5 = {
    "browser": "chrome",
    "subscription": {
        "endpoint": "https://fcm.googleapis.com/fcm/send/LONG-RANDOM-KEY",
        "expirationTime": None,
        "keys": {"auth": "auth", "p256dh": "p256dh"},
    },
}

REGISTER_URL = "/api/notify.html5"
PUBLISH_URL = "/api/notify.html5/callback"

VAPID_HEADERS = {
    "Authorization": "vapid t=signed!!!",
    "urgency": "normal",
    "priority": "normal",
}


@pytest.fixture(autouse=True)
def notify_only() -> Generator[None]:
    """Enable only the notify platform."""
    with patch(
        "homeassistant.components.html5.PLATFORMS",
        [Platform.NOTIFY],
    ):
        yield


@pytest.mark.usefixtures("load_config")
async def test_registering_new_device_view(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test that the HTML view works."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    resp = await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_1))

    assert resp.status == HTTPStatus.OK
    assert len(mock_save.mock_calls) == 1
    assert mock_save.mock_calls[0][1][1] == {"unnamed device": SUBSCRIPTION_1}


@pytest.mark.usefixtures("load_config")
async def test_registering_new_device_view_with_name(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test that the HTML view works with name attribute."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    SUB_WITH_NAME = SUBSCRIPTION_1.copy()
    SUB_WITH_NAME["name"] = "test device"

    resp = await client.post(REGISTER_URL, data=json.dumps(SUB_WITH_NAME))

    assert resp.status == HTTPStatus.OK
    assert len(mock_save.mock_calls) == 1
    assert mock_save.mock_calls[0][1][1] == {"test device": SUBSCRIPTION_1}


@pytest.mark.usefixtures("load_config")
async def test_registering_new_device_expiration_view(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test that the HTML view works."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    resp = await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_4))

    assert resp.status == HTTPStatus.OK
    assert mock_save.mock_calls[0][1][1] == {"unnamed device": SUBSCRIPTION_4}


@pytest.mark.usefixtures("load_config")
async def test_registering_new_device_fails_view(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test subs. are not altered when registering a new device fails."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()
    mock_save.side_effect = (WriteError("Disk full"),)

    resp = await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_4))

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "Error saving registration: Disk full" in caplog.text


@pytest.mark.usefixtures("load_config")
async def test_registering_existing_device_view(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test subscription is updated when registering existing device."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_1))
    resp = await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_4))

    assert resp.status == HTTPStatus.OK
    mock_save.assert_called_with(
        hass.config.path(REGISTRATIONS_FILE), {"unnamed device": SUBSCRIPTION_4}
    )


@pytest.mark.usefixtures("load_config")
async def test_registering_existing_device_view_with_name(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test subscription is updated when reg'ing existing device with name."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    SUB_WITH_NAME = SUBSCRIPTION_1.copy()
    SUB_WITH_NAME["name"] = "test device"

    await client.post(REGISTER_URL, data=json.dumps(SUB_WITH_NAME))
    resp = await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_4))

    assert resp.status == HTTPStatus.OK

    mock_save.assert_called_with(
        hass.config.path(REGISTRATIONS_FILE), {"test device": SUBSCRIPTION_4}
    )


@pytest.mark.usefixtures("load_config")
async def test_registering_existing_device_fails_view(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test sub. is not updated when registering existing device fails."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_1))
    mock_save.side_effect = WriteError("Disk full")
    resp = await client.post(REGISTER_URL, data=json.dumps(SUBSCRIPTION_4))

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "Error saving registration: Disk full" in caplog.text


@pytest.mark.usefixtures("load_config")
async def test_registering_new_device_validation(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test various errors when registering a new device."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    resp = await client.post(
        REGISTER_URL,
        data=json.dumps({"browser": "invalid browser", "subscription": "sub info"}),
    )
    assert resp.status == HTTPStatus.BAD_REQUEST

    resp = await client.post(REGISTER_URL, data=json.dumps({"browser": "chrome"}))
    assert resp.status == HTTPStatus.BAD_REQUEST

    mock_save.return_value = False
    resp = await client.post(
        REGISTER_URL,
        data=json.dumps({"browser": "chrome", "subscription": "sub info"}),
    )
    assert resp.status == HTTPStatus.BAD_REQUEST


async def test_unregistering_device_view(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    load_config: MagicMock,
    mock_save: MagicMock,
) -> None:
    """Test that the HTML unregister view works."""
    load_config.return_value = {
        "some device": SUBSCRIPTION_1,
        "other device": SUBSCRIPTION_2,
    }
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    resp = await client.delete(
        REGISTER_URL,
        data=json.dumps({"subscription": SUBSCRIPTION_1["subscription"]}),
    )

    assert resp.status == HTTPStatus.OK
    assert len(mock_save.mock_calls) == 1
    mock_save.assert_called_once_with(
        hass.config.path(REGISTRATIONS_FILE), {"other device": SUBSCRIPTION_2}
    )


@pytest.mark.usefixtures("load_config")
async def test_unregister_device_view_handle_unknown_subscription(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_save: MagicMock,
) -> None:
    """Test that the HTML unregister view handles unknown subscriptions."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    resp = await client.delete(
        REGISTER_URL,
        data=json.dumps({"subscription": SUBSCRIPTION_3["subscription"]}),
    )

    assert resp.status == HTTPStatus.OK, resp.response
    assert len(mock_save.mock_calls) == 0


async def test_unregistering_device_view_handles_save_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    load_config: MagicMock,
    mock_save: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the HTML unregister view handles save errors."""
    load_config.return_value = {
        "some device": SUBSCRIPTION_1,
        "other device": SUBSCRIPTION_2,
    }
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    mock_save.side_effect = WriteError("Disk full")

    resp = await client.delete(
        REGISTER_URL,
        data=json.dumps({"subscription": SUBSCRIPTION_1["subscription"]}),
    )

    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR, resp.response
    assert "Error saving registration: Disk full" in caplog.text


@pytest.mark.usefixtures("load_config")
async def test_callback_view_no_jwt(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
) -> None:
    """Test that the notification callback view works without JWT."""
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()
    resp = await client.post(
        PUBLISH_URL,
        data=json.dumps(
            {"type": "push", "tag": "3bc28d69-0921-41f1-ac6a-7a627ba0aa72"}
        ),
    )

    assert resp.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_callback_view_with_jwt(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    load_config: MagicMock,
) -> None:
    """Test that the notification callback view works with JWT."""
    load_config.return_value = {"device": SUBSCRIPTION_1}
    await async_setup_component(hass, "http", {})

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    client = await hass_client()

    bearer_token = "Bearer JWT"

    resp = await client.post(
        PUBLISH_URL, json={"type": "push"}, headers={AUTHORIZATION: bearer_token}
    )

    assert resp.status == HTTPStatus.OK
    body = await resp.json()
    assert body == {"event": "push", "status": "ok"}


async def test_notify_platform(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    load_config: MagicMock,
) -> None:
    """Test setup of the notify platform."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_send_message(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
) -> None:
    """Test sending a message."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("notify.my_desktop")
    assert state
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.SEND_MESSAGE,
        {
            TargetKey.ENTITY_ID: "notify.my_desktop",
            NotifyServiceArgument.MESSAGE: "World",
            NotifyServiceArgument.TITLE: "Hello",
        },
        blocking=True,
    )

    state = hass.states.get("notify.my_desktop")
    assert state
    assert state.state == "2009-02-13T23:31:30+00:00"

    webpush_async.assert_awaited_once()
    assert webpush_async.await_args
    _, payload, _, _ = webpush_async.await_args.args
    assert json.loads(payload) == {
        "title": "Hello",
        "body": "World",
        "badge": "/static/images/notification-badge.png",
        "icon": "/static/icons/favicon-192x192.png",
        "tag": "12345678-1234-5678-1234-567812345678",
        "timestamp": 1234567890000,
        "data": {"jwt": "JWT"},
    }


@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        (
            WebPushException("", response=Mock(status=HTTPStatus.IM_A_TEAPOT)),
            "request_error",
        ),
        (
            WebPushException("", response=Mock(status=HTTPStatus.GONE)),
            "channel_expired",
        ),
        (
            ClientError,
            "connection_error",
        ),
    ],
)
@pytest.mark.parametrize(
    ("domain", "service", "service_data"),
    [
        pytest.param(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                NotifyServiceArgument.MESSAGE: "World",
                NotifyServiceArgument.TITLE: "Hello",
            },
            id="notify",
        ),
        pytest.param(
            DOMAIN,
            HTML5Service.SEND_MESSAGE,
            {
                HTML5ServiceArgument.MESSAGE: "World",
                HTML5ServiceArgument.TITLE: "Hello",
            },
            id="html5",
        ),
    ],
)
@pytest.mark.usefixtures("mock_jwt", "mock_uuid", "mock_save")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_send_message_exceptions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    exception: Exception,
    translation_key: str,
    domain: str,
    service: str,
    service_data: dict[str, str],
) -> None:
    """Test sending a message with exceptions."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    webpush_async.side_effect = exception

    with pytest.raises(HomeAssistantError) as e:
        await hass.services.async_call(
            domain,
            service,
            {TargetKey.ENTITY_ID: "notify.my_desktop", **service_data},
            blocking=True,
        )
    assert e.value.translation_key == translation_key


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_send_message_save_fails(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    caplog: pytest.LogCaptureFixture,
    mock_save: MagicMock,
) -> None:
    """Test sending a message with channel expired but saving registration fails."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )
    mock_save.side_effect = WriteError("Disk full")
    with pytest.raises(HomeAssistantError) as e:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
                NotifyServiceArgument.TITLE: "Hello",
            },
            blocking=True,
        )
    assert e.value.translation_key == "channel_expired"

    assert "Error saving registration: Disk full" in caplog.text


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_expiry_save_fails_refreshes_state(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
) -> None:
    """Test the state is refreshed when a failed expiry save is rolled back."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    async def fail_save(*args: Any) -> None:
        # While the registration is removed for the save, another update
        # writes the state, so the entity goes unavailable.
        async_dispatcher_send(hass, SIGNAL_REGISTRATION_UPDATED, "my-desktop")
        assert hass.states.get("notify.my_desktop").state == STATE_UNAVAILABLE
        raise WriteError("Disk full")

    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )
    with (
        patch.object(hass, "async_add_executor_job", fail_save),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
            },
            blocking=True,
        )

    assert hass.states.get("notify.my_desktop").state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_jwt", "mock_uuid", "mock_save")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_send_message_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
) -> None:
    """Test sending a message with channel expired and entity goes unavailable."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )
    with pytest.raises(HomeAssistantError) as e:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
                NotifyServiceArgument.TITLE: "Hello",
            },
            blocking=True,
        )
    assert e.value.translation_key == "channel_expired"

    state = hass.states.get("notify.my_desktop")
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("service_data", "expected_payload", "expected_ttl", "expected_headers"),
    [
        ({HTML5ServiceArgument.MESSAGE: "World"}, {"body": "World"}, DEFAULT_TTL, None),
        (
            {HTML5ServiceArgument.ICON: "/static/icons/favicon-192x192.png"},
            {"icon": "/static/icons/favicon-192x192.png"},
            DEFAULT_TTL,
            None,
        ),
        (
            {HTML5ServiceArgument.BADGE: "/static/images/notification-badge.png"},
            {"badge": "/static/images/notification-badge.png"},
            DEFAULT_TTL,
            None,
        ),
        (
            {HTML5ServiceArgument.IMAGE: "/static/images/image.jpg"},
            {"image": "/static/images/image.jpg"},
            DEFAULT_TTL,
            None,
        ),
        (
            {HTML5ServiceArgument.TAG: "message-group-1"},
            {"tag": "message-group-1"},
            DEFAULT_TTL,
            None,
        ),
        ({HTML5ServiceArgument.DIR: "rtl"}, {"dir": "rtl"}, DEFAULT_TTL, None),
        ({HTML5ServiceArgument.RENOTIFY: True}, {"renotify": True}, DEFAULT_TTL, None),
        ({HTML5ServiceArgument.SILENT: True}, {"silent": True}, DEFAULT_TTL, None),
        (
            {HTML5ServiceArgument.REQUIRE_INTERACTION: True},
            {"requireInteraction": True},
            DEFAULT_TTL,
            None,
        ),
        (
            {HTML5ServiceArgument.VIBRATE: [200, 100, 200]},
            {"vibrate": [200, 100, 200]},
            DEFAULT_TTL,
            None,
        ),
        ({HTML5ServiceArgument.LANG: "es-419"}, {"lang": "es-419"}, DEFAULT_TTL, None),
        (
            {HTML5ServiceArgument.TIMESTAMP: "1970-01-01 00:00:00"},
            {"timestamp": 0},
            DEFAULT_TTL,
            None,
        ),
        ({HTML5ServiceArgument.TTL: {"days": 28}}, {}, 2419200, None),
        ({HTML5ServiceArgument.TTL: {"seconds": 0}}, {}, 0, None),
        (
            {HTML5ServiceArgument.URGENCY: "high"},
            {},
            DEFAULT_TTL,
            {"Urgency": "high"},
        ),
        (
            {
                HTML5ServiceArgument.ACTIONS: [
                    {
                        ATTR_ACTION: "callback-event",
                        HTML5ServiceArgument.TITLE: "Callback Event",
                        HTML5ServiceArgument.ICON: "/static/icons/favicon-192x192.png",
                    }
                ]
            },
            {
                "actions": [
                    {
                        "action": "callback-event",
                        "title": "Callback Event",
                        "icon": "/static/icons/favicon-192x192.png",
                    }
                ]
            },
            DEFAULT_TTL,
            None,
        ),
        (
            {HTML5ServiceArgument.DATA: {"customKey": "customValue"}},
            {"data": {"jwt": "JWT", "customKey": "customValue"}},
            DEFAULT_TTL,
            None,
        ),
    ],
)
@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_html5_send_message(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    service_data: dict[str, Any],
    expected_payload: dict[str, Any],
    expected_ttl: int,
    expected_headers: dict[str, Any] | None,
) -> None:
    """Test sending a message via html5.send_message action."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("notify.my_desktop")
    assert state
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        DOMAIN,
        HTML5Service.SEND_MESSAGE,
        {
            TargetKey.ENTITY_ID: "notify.my_desktop",
            HTML5ServiceArgument.TITLE: "Hello",
            **service_data,
        },
        blocking=True,
    )

    state = hass.states.get("notify.my_desktop")
    assert state
    assert state.state == "2009-02-13T23:31:30+00:00"

    webpush_async.assert_awaited_once()
    assert webpush_async.await_args
    _, payload, _, _ = webpush_async.await_args.args
    assert json.loads(payload) == {
        "title": "Hello",
        "tag": "12345678-1234-5678-1234-567812345678",
        "timestamp": 1234567890000,
        "data": {"jwt": "JWT"},
        **expected_payload,
    }

    assert webpush_async.await_args.kwargs["ttl"] == expected_ttl
    assert webpush_async.await_args.kwargs["headers"] == expected_headers


@pytest.mark.parametrize(
    ("service_data", "expected_payload"),
    [
        (
            {HTML5ServiceArgument.TAG: "message-group-1"},
            {ATTR_DISMISS: True, ATTR_TAG: "message-group-1"},
        ),
        (
            {},
            {ATTR_DISMISS: True, ATTR_TAG: ""},
        ),
    ],
)
@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
@pytest.mark.freeze_time("2009-02-13T23:31:30.000Z")
async def test_html5_dismiss_message(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    service_data: dict[str, Any],
    expected_payload: dict[str, Any],
) -> None:
    """Test dismissing a message via html5.dismiss_message action."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        DOMAIN,
        HTML5Service.DISMISS_MESSAGE,
        {
            TargetKey.ENTITY_ID: "notify.my_desktop",
            **service_data,
        },
        blocking=True,
    )

    webpush_async.assert_awaited_once()
    assert webpush_async.await_args
    _, payload, _, _ = webpush_async.await_args.args
    assert json.loads(payload) == {
        "timestamp": 1234567890000,
        "data": {"jwt": "JWT"},
        **expected_payload,
    }


def test_add_jwt_no_insecure_key_warning() -> None:
    """Test that add_jwt does not emit InsecureKeyLengthWarning for short keys."""
    short_key = "c2hvcnRfa2V5X2hlcmU="
    with warnings.catch_warnings():
        warnings.simplefilter("error", jwt.warnings.InsecureKeyLengthWarning)
        html5.add_jwt(1234567890, "device", "tag", short_key)


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
async def test_new_registration_kept_when_other_channel_expires(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    mock_save: MagicMock,
) -> None:
    """Test an expired channel doesn't drop a registration made since setup."""
    load_config.side_effect = lambda _: {"my-desktop": SUBSCRIPTION_1}
    await async_setup_component(hass, "http", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    client = await hass_client()
    resp = await client.post(
        REGISTER_URL, data=json.dumps({**SUBSCRIPTION_2, "name": "my-laptop"})
    )
    assert resp.status == HTTPStatus.OK

    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
            },
            blocking=True,
        )

    assert mock_save.mock_calls[-1][1][1] == {"my-laptop": SUBSCRIPTION_2}


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
async def test_registering_again_after_channel_expired(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    mock_save: MagicMock,
) -> None:
    """Test a browser can register again under its name after its channel expired."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}
    await async_setup_component(hass, "http", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
            },
            blocking=True,
        )

    client = await hass_client()
    resp = await client.post(
        REGISTER_URL, data=json.dumps({**SUBSCRIPTION_2, "name": "my-desktop"})
    )
    assert resp.status == HTTPStatus.OK
    assert mock_save.mock_calls[-1][1][1] == {"my-desktop": SUBSCRIPTION_2}

    webpush_async.side_effect = None
    webpush_async.reset_mock()
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.SEND_MESSAGE,
        {
            TargetKey.ENTITY_ID: "notify.my_desktop",
            NotifyServiceArgument.MESSAGE: "World",
        },
        blocking=True,
    )
    assert webpush_async.call_args[0][0] == SUBSCRIPTION_2["subscription"]


async def _setup_and_expire_during_push(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    during_push: Callable[[TestClient], Awaitable[Any]],
) -> None:
    """Send a push that gets a 410 after `during_push` has run."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}
    await async_setup_component(hass, "http", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()

    async def push(*args: Any, **kwargs: Any) -> None:
        await during_push(client)
        raise WebPushException("", response=Mock(status=HTTPStatus.GONE))

    webpush_async.side_effect = push
    with pytest.raises(HomeAssistantError) as e:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: "notify.my_desktop",
                NotifyServiceArgument.MESSAGE: "World",
            },
            blocking=True,
        )
    assert e.value.translation_key == "channel_expired"


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
async def test_expired_channel_keeps_registration_replaced_during_push(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    mock_save: MagicMock,
) -> None:
    """Test a 410 doesn't remove a registration made while the push was sent."""

    async def register_again(client: TestClient) -> None:
        await client.delete(
            REGISTER_URL,
            data=json.dumps({"subscription": SUBSCRIPTION_1["subscription"]}),
        )
        await client.post(
            REGISTER_URL, data=json.dumps({**SUBSCRIPTION_2, "name": "my-desktop"})
        )

    await _setup_and_expire_during_push(
        hass, hass_client, config_entry, webpush_async, load_config, register_again
    )

    assert hass.data[DATA_REGISTRATIONS] == {"my-desktop": SUBSCRIPTION_2}
    assert mock_save.mock_calls[-1][1][1] == {"my-desktop": SUBSCRIPTION_2}


@pytest.mark.usefixtures("mock_jwt", "mock_uuid", "mock_save")
async def test_expired_channel_after_unregistering_during_push(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
) -> None:
    """Test a 410 after the browser unregistered during the push is handled."""

    async def unregister(client: TestClient) -> None:
        await client.delete(
            REGISTER_URL,
            data=json.dumps({"subscription": SUBSCRIPTION_1["subscription"]}),
        )

    await _setup_and_expire_during_push(
        hass, hass_client, config_entry, webpush_async, load_config, unregister
    )

    assert hass.data[DATA_REGISTRATIONS] == {}


@pytest.mark.usefixtures("mock_jwt", "mock_uuid")
async def test_registration_saves_are_serialized(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    webpush_async: AsyncMock,
    load_config: MagicMock,
    mock_save: MagicMock,
) -> None:
    """Test a slow save can't overwrite a newer one."""
    load_config.return_value = {"my-desktop": SUBSCRIPTION_1}
    await async_setup_component(hass, "http", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()

    # Like save_json, take the data when called and write it when done
    release_first_save = asyncio.Event()
    written: list[dict[str, Any]] = []
    saves_started = 0
    add_executor_job = hass.async_add_executor_job

    def delayed_save(target: Any, *args: Any) -> Any:
        if target is not mock_save:
            return add_executor_job(target, *args)
        nonlocal saves_started
        saves_started += 1
        is_first = saves_started == 1
        snapshot = dict(args[1])

        async def save() -> None:
            if is_first:
                await release_first_save.wait()
            written.append(snapshot)

        return hass.async_create_task(save())

    webpush_async.side_effect = (
        WebPushException("", response=Mock(status=HTTPStatus.GONE)),
    )

    async def expire() -> None:
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                NOTIFY_DOMAIN,
                NotifyService.SEND_MESSAGE,
                {
                    TargetKey.ENTITY_ID: "notify.my_desktop",
                    NotifyServiceArgument.MESSAGE: "World",
                },
                blocking=True,
            )

    with patch.object(hass, "async_add_executor_job", delayed_save):
        expiring = hass.async_create_task(expire())
        await asyncio.sleep(0.05)
        registering = hass.async_create_task(
            client.post(
                REGISTER_URL, data=json.dumps({**SUBSCRIPTION_2, "name": "my-laptop"})
            )
        )
        await asyncio.sleep(0.1)
        release_first_save.set()
        await expiring
        assert (await registering).status == HTTPStatus.OK

    assert written == [{}, {"my-laptop": SUBSCRIPTION_2}]
