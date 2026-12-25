"""Test the cloud.iot module."""

from collections.abc import Callable, Coroutine, Generator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, call, patch

import aiohttp
from aiohttp import web
from hass_nabucasa.client import RemoteActivationNotAllowed
from hass_nabucasa.const import RepairSeverity
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components import webhook
from homeassistant.components.backup import IdleEvent
from homeassistant.components.cloud import DOMAIN
from homeassistant.components.cloud.client import (
    VALID_REPAIR_TRANSLATION_KEYS,
    CloudClient,
)
from homeassistant.components.cloud.const import (
    DATA_CLOUD,
    PREF_ALEXA_REPORT_STATE,
    PREF_ENABLE_ALEXA,
    PREF_ENABLE_GOOGLE,
)
from homeassistant.components.cloud.prefs import CloudPreferences
from homeassistant.components.homeassistant.exposed_entities import (
    DATA_EXPOSED_ENTITIES,
    async_expose_entity,
)
from homeassistant.const import CONTENT_TYPE_JSON, __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import mock_cloud, mock_cloud_prefs

from tests.components.alexa import test_smart_home as test_alexa


@pytest.fixture
def mock_cloud_inst() -> MagicMock:
    """Mock cloud class."""
    return MagicMock(subscription_expired=False)


async def test_handler_alexa(hass: HomeAssistant) -> None:
    """Test handler Alexa."""
    hass.states.async_set("switch.test", "on", {"friendly_name": "Test switch"})
    hass.states.async_set("switch.test2", "on", {"friendly_name": "Test switch 2"})

    await mock_cloud(
        hass,
        {
            "alexa": {
                "filter": {"exclude_entities": "switch.test2"},
                "entity_config": {
                    "switch.test": {
                        "name": "Config name",
                        "description": "Config description",
                        "display_categories": "LIGHT",
                    }
                },
            }
        },
    )

    mock_cloud_prefs(hass, {PREF_ALEXA_REPORT_STATE: False})
    cloud = hass.data[DATA_CLOUD]

    resp = await cloud.client.async_alexa_message(
        test_alexa.get_new_request("Alexa.Discovery", "Discover")
    )

    endpoints = resp["event"]["payload"]["endpoints"]

    assert len(endpoints) == 1
    device = endpoints[0]

    assert device["description"] == "Config description via Home Assistant"
    assert device["friendlyName"] == "Config name"
    assert device["displayCategories"] == ["LIGHT"]
    assert device["manufacturerName"] == "Home Assistant"


async def test_handler_alexa_disabled(
    hass: HomeAssistant, mock_cloud_fixture: CloudPreferences
) -> None:
    """Test handler Alexa when user has disabled it."""
    mock_cloud_fixture._prefs[PREF_ENABLE_ALEXA] = False
    cloud = hass.data[DATA_CLOUD]

    resp = await cloud.client.async_alexa_message(
        test_alexa.get_new_request("Alexa.Discovery", "Discover")
    )

    assert resp["event"]["header"]["namespace"] == "Alexa"
    assert resp["event"]["header"]["name"] == "ErrorResponse"
    assert resp["event"]["payload"]["type"] == "BRIDGE_UNREACHABLE"


async def test_handler_google_actions(hass: HomeAssistant) -> None:
    """Test handler Google Actions."""
    hass.states.async_set("switch.test", "on", {"friendly_name": "Test switch"})
    hass.states.async_set("switch.test2", "on", {"friendly_name": "Test switch 2"})

    await mock_cloud(
        hass,
        {
            "google_actions": {
                "filter": {"exclude_entities": "switch.test2"},
                "entity_config": {
                    "switch.test": {
                        "name": "Config name",
                        "aliases": "Config alias",
                        "room": "living room",
                    }
                },
            }
        },
    )

    mock_cloud_prefs(hass, {})
    cloud = hass.data[DATA_CLOUD]

    reqid = "5711642932632160983"
    data = {"requestId": reqid, "inputs": [{"intent": "action.devices.SYNC"}]}

    with patch(
        "hass_nabucasa.Cloud._decode_claims",
        return_value={"cognito:username": "myUserName"},
    ):
        await cloud.client.get_google_config()
        resp = await cloud.client.async_google_message(data)

    assert resp["requestId"] == reqid
    payload = resp["payload"]

    assert payload["agentUserId"] == "myUserName"

    devices = payload["devices"]
    assert len(devices) == 1

    device = devices[0]
    assert device["id"] == "switch.test"
    assert device["name"]["name"] == "Config name"
    assert device["name"]["nicknames"] == ["Config name", "Config alias"]
    assert device["type"] == "action.devices.types.SWITCH"
    assert device["roomHint"] == "living room"


@pytest.mark.parametrize(
    ("intent", "response_payload"),
    [
        ("action.devices.SYNC", {"agentUserId": "myUserName", "devices": []}),
        ("action.devices.QUERY", {"errorCode": "deviceTurnedOff"}),
    ],
)
async def test_handler_google_actions_disabled(
    hass: HomeAssistant,
    mock_cloud_fixture: CloudPreferences,
    intent: str,
    response_payload: dict[str, Any],
) -> None:
    """Test handler Google Actions when user has disabled it."""
    mock_cloud_fixture._prefs[PREF_ENABLE_GOOGLE] = False

    with patch("hass_nabucasa.Cloud.initialize"):
        assert await async_setup_component(hass, DOMAIN, {})

    reqid = "5711642932632160983"
    data = {"requestId": reqid, "inputs": [{"intent": intent}]}

    cloud = hass.data[DATA_CLOUD]
    with patch(
        "hass_nabucasa.Cloud._decode_claims",
        return_value={"cognito:username": "myUserName"},
    ):
        resp = await cloud.client.async_google_message(data)

    assert resp["requestId"] == reqid
    assert resp["payload"] == response_payload


async def test_handler_ice_servers(
    hass: HomeAssistant,
    cloud: MagicMock,
    set_cloud_prefs: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
) -> None:
    """Test handler ICE servers."""
    assert await async_setup_component(hass, DOMAIN, {"cloud": {}})
    await hass.async_block_till_done()
    # make sure that preferences will not be reset
    await cloud.client.prefs.async_set_username(cloud.username)
    await set_cloud_prefs(
        {
            "alexa_enabled": False,
            "google_enabled": False,
        }
    )

    await cloud.login("test-user", "test-pass")
    await cloud.client.cloud_connected()

    assert cloud.client._cloud_ice_servers_listener is not None
    assert cloud.client._cloud_ice_servers_listener() == "mock-unregister"


async def test_handler_ice_servers_disabled(
    hass: HomeAssistant,
    cloud: MagicMock,
    set_cloud_prefs: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
) -> None:
    """Test handler ICE servers when user has disabled it."""
    assert await async_setup_component(hass, DOMAIN, {"cloud": {}})
    await hass.async_block_till_done()
    # make sure that preferences will not be reset
    await cloud.client.prefs.async_set_username(cloud.username)
    await set_cloud_prefs(
        {
            "alexa_enabled": False,
            "google_enabled": False,
        }
    )

    await cloud.login("test-user", "test-pass")
    await cloud.client.cloud_connected()

    await set_cloud_prefs(
        {
            "cloud_ice_servers_enabled": False,
        }
    )

    assert cloud.client._cloud_ice_servers_listener is None


async def test_webhook_msg(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test webhook msg."""
    with patch("hass_nabucasa.Cloud.initialize"):
        setup = await async_setup_component(hass, DOMAIN, {"cloud": {}})
        assert setup
    cloud = hass.data[DATA_CLOUD]

    await cloud.client.prefs.async_initialize()
    await cloud.client.prefs.async_update(
        cloudhooks={
            "mock-webhook-id": {
                "webhook_id": "mock-webhook-id",
                "cloudhook_id": "mock-cloud-id",
            },
            "no-longere-existing": {
                "webhook_id": "no-longere-existing",
                "cloudhook_id": "mock-nonexisting-id",
            },
        }
    )

    received = []

    async def handler(
        hass: HomeAssistant, webhook_id: str, request: web.Request
    ) -> web.Response:
        """Handle a webhook."""
        received.append(request)
        return web.json_response({"from": "handler"})

    webhook.async_register(hass, "test", "Test", "mock-webhook-id", handler)

    response = await cloud.client.async_webhook_message(
        {
            "cloudhook_id": "mock-cloud-id",
            "body": '{"hello": "world"}',
            "headers": {"content-type": CONTENT_TYPE_JSON},
            "method": "POST",
            "query": None,
        }
    )

    assert response == {
        "status": 200,
        "body": '{"from": "handler"}',
        "headers": {"Content-Type": CONTENT_TYPE_JSON},
    }

    assert len(received) == 1
    assert await received[0].json() == {"hello": "world"}

    # Non existing webhook
    caplog.clear()

    response = await cloud.client.async_webhook_message(
        {
            "cloudhook_id": "mock-nonexisting-id",
            "body": '{"nonexisting": "payload"}',
            "headers": {"content-type": CONTENT_TYPE_JSON},
            "method": "POST",
            "query": None,
        }
    )

    assert response == {
        "status": 200,
        "body": None,
        "headers": {"Content-Type": "application/octet-stream"},
    }

    assert (
        "Received message for unregistered webhook no-longere-existing from cloud"
        in caplog.text
    )
    assert '{"nonexisting": "payload"}' in caplog.text


async def test_webhook_msg_local_only(hass: HomeAssistant) -> None:
    """Test a cloudhook for a local_only webhook does not fire the handler."""
    with patch("hass_nabucasa.Cloud.initialize"):
        setup = await async_setup_component(hass, DOMAIN, {"cloud": {}})
        assert setup
    cloud = hass.data[DATA_CLOUD]

    await cloud.client.prefs.async_initialize()
    await cloud.client.prefs.async_update(
        cloudhooks={
            "mock-webhook-id": {
                "webhook_id": "mock-webhook-id",
                "cloudhook_id": "mock-cloud-id",
            },
        }
    )

    received = []

    async def handler(
        hass: HomeAssistant, webhook_id: str, request: web.Request
    ) -> web.Response:
        """Handle a webhook."""
        received.append(request)
        return web.json_response({"from": "handler"})

    webhook.async_register(
        hass, "test", "Test", "mock-webhook-id", handler, local_only=True
    )

    response = await cloud.client.async_webhook_message(
        {
            "cloudhook_id": "mock-cloud-id",
            "body": '{"hello": "world"}',
            "headers": {"content-type": CONTENT_TYPE_JSON},
            "method": "POST",
            "query": None,
        }
    )

    assert response["status"] == 200
    # Handler not called because cloudhooks are not considered local
    assert len(received) == 0


@pytest.mark.usefixtures("mock_cloud_setup", "mock_cloud_login")
async def test_google_config_expose_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Google config exposing entity method uses latest config."""

    # Enable exposing new entities to Google
    exposed_entities = hass.data[DATA_EXPOSED_ENTITIES]
    exposed_entities.async_set_expose_new_entities("cloud.google_assistant", True)

    # Register a light entity
    entity_entry = entity_registry.async_get_or_create(
        "light", "test", "unique", suggested_object_id="kitchen"
    )

    cloud_client = hass.data[DATA_CLOUD].client
    gconf = await cloud_client.get_google_config()

    assert gconf.should_expose(entity_entry.entity_id)

    async_expose_entity(hass, "cloud.google_assistant", entity_entry.entity_id, False)

    assert not gconf.should_expose(entity_entry.entity_id)


@pytest.mark.usefixtures("mock_cloud_setup", "mock_cloud_login")
async def test_google_config_should_2fa(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Google config disabling 2FA method uses latest config."""

    # Register a light entity
    entity_entry = entity_registry.async_get_or_create(
        "light", "test", "unique", suggested_object_id="kitchen"
    )

    cloud_client = hass.data[DATA_CLOUD].client
    gconf = await cloud_client.get_google_config()
    state = State(entity_entry.entity_id, "on")

    assert gconf.should_2fa(state)

    entity_registry.async_update_entity_options(
        entity_entry.entity_id, "cloud.google_assistant", {"disable_2fa": True}
    )

    assert not gconf.should_2fa(state)


async def test_set_username(hass: HomeAssistant) -> None:
    """Test we set username during login."""
    prefs = MagicMock(
        alexa_enabled=False,
        google_enabled=False,
        async_set_username=AsyncMock(return_value=None),
    )
    client = CloudClient(hass, prefs, None, {}, {})
    client.cloud = MagicMock(is_logged_in=True, username="mock-username")
    await client.cloud_connected()

    assert len(prefs.async_set_username.mock_calls) == 1
    assert prefs.async_set_username.mock_calls[0][1][0] == "mock-username"


async def test_login_recovers_bad_internet(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test Alexa can recover bad auth."""
    prefs = Mock(
        alexa_enabled=True,
        google_enabled=False,
        async_set_username=AsyncMock(return_value=None),
    )
    client = CloudClient(hass, prefs, None, {}, {})
    client.cloud = Mock()
    client._alexa_config = Mock(
        async_enable_proactive_mode=Mock(side_effect=aiohttp.ClientError)
    )
    await client.cloud_connected()
    assert len(client._alexa_config.async_enable_proactive_mode.mock_calls) == 1
    assert "Unable to activate Alexa Report State" in caplog.text

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()

    assert len(client._alexa_config.async_enable_proactive_mode.mock_calls) == 2


async def test_system_msg(hass: HomeAssistant) -> None:
    """Test system msg."""
    with patch("hass_nabucasa.Cloud.initialize"):
        setup = await async_setup_component(hass, DOMAIN, {"cloud": {}})
        assert setup
    cloud = hass.data[DATA_CLOUD]

    assert cloud.client.relayer_region is None

    response = await cloud.client.async_system_message(
        {
            "region": "xx-earth-616",
        }
    )

    assert response is None
    assert cloud.client.relayer_region == "xx-earth-616"


@pytest.mark.parametrize("ssl_peer_certificate", [None, "/ssl/client_ca.pem"])
async def test_remote_ssl_peer_certificate(
    hass: HomeAssistant, ssl_peer_certificate: str | None
) -> None:
    """Test the remote connection requires the certificate the HTTP config sets."""
    hass.http = Mock(remote_ssl_peer_certificate=ssl_peer_certificate)
    client = CloudClient(hass, MagicMock(), None, {}, {})

    assert client.remote_ssl_peer_certificate == ssl_peer_certificate


async def test_cloud_connection_info(hass: HomeAssistant) -> None:
    """Test connection info msg."""
    with (
        patch("hass_nabucasa.Cloud.initialize"),
        patch("uuid.UUID.hex", new_callable=PropertyMock) as hexmock,
    ):
        hexmock.return_value = "12345678901234567890"
        setup = await async_setup_component(hass, DOMAIN, {"cloud": {}})
        assert setup
    cloud = hass.data[DATA_CLOUD]

    with patch(
        "homeassistant.components.cloud.client.async_get_system_info",
        return_value={"installation_type": "Home Assistant OS"},
    ):
        response = await cloud.client.async_cloud_connection_info({})

    assert response == {
        "installation_type": "Home Assistant OS",
        "instance_id": "12345678901234567890",
        "language": "en",
        "name": "test home",
        "remote": {
            "alias": None,
            "can_enable": True,
            "connected": False,
            "enabled": False,
            "instance_domain": None,
        },
        "version": HA_VERSION,
    }


@pytest.mark.parametrize(
    "translation_key",
    sorted(VALID_REPAIR_TRANSLATION_KEYS),
)
async def test_async_create_repair_issue_known(
    cloud: MagicMock,
    mock_cloud_setup: None,
    issue_registry: ir.IssueRegistry,
    translation_key: str,
) -> None:
    """Test create repair issue for known repairs."""
    identifier = f"test_identifier_{translation_key}"
    await cloud.client.async_create_repair_issue(
        identifier=identifier,
        translation_key=translation_key,
        placeholders={
            "account_url": "http://example.org",
            "body": "This version is insecure.",
            "ca_file": "/ssl/client_ca.pem",
            "custom_domains": "example.com",
            "title": "Update Home Assistant",
        },
        severity=RepairSeverity.WARNING,
    )
    issue = issue_registry.async_get_issue(domain=DOMAIN, issue_id=identifier)
    assert issue is not None


@pytest.mark.parametrize(
    ("severity", "expected_severity"),
    [
        (RepairSeverity.CRITICAL, ir.IssueSeverity.CRITICAL),
        (RepairSeverity.ERROR, ir.IssueSeverity.ERROR),
        (RepairSeverity.WARNING, ir.IssueSeverity.WARNING),
    ],
)
async def test_async_create_repair_issue_severity(
    cloud: MagicMock,
    mock_cloud_setup: None,
    issue_registry: ir.IssueRegistry,
    severity: RepairSeverity,
    expected_severity: ir.IssueSeverity,
) -> None:
    """Test the repair issue gets the severity from the cloud."""
    await cloud.client.async_create_repair_issue(
        identifier="insecure_version",
        translation_key="cloud_message",
        placeholders={
            "title": "Update Home Assistant",
            "body": "This version is insecure.",
        },
        severity=severity,
    )
    issue = issue_registry.async_get_issue(domain=DOMAIN, issue_id="insecure_version")
    assert issue is not None
    assert issue.severity is expected_severity


async def test_async_create_repair_issue_unknown(
    cloud: MagicMock,
    mock_cloud_setup: None,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test not creating repair issue for unknown repairs."""
    identifier = "abc123"
    await cloud.client.async_create_repair_issue(
        identifier=identifier,
        translation_key="unknown_translation_key",
        placeholders={"custom_domains": "example.com"},
        severity=RepairSeverity.ERROR,
    )
    assert (
        "Invalid translation key unknown_translation_key for repair issue abc123"
        in caplog.text
    )
    issue = issue_registry.async_get_issue(domain=DOMAIN, issue_id=identifier)
    assert issue is None


async def test_async_delete_repair_issue(
    cloud: MagicMock,
    mock_cloud_setup: None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test delete repair issue."""
    identifier = "test_identifier"
    issue_registry.issues[(DOMAIN, identifier)] = ir.IssueEntry(
        active=True,
        breaks_in_ha_version=None,
        config_entry_id=None,
        config_subentry_id=None,
        created=dt_util.utcnow(),
        data={},
        dismissed_version=None,
        domain=DOMAIN,
        is_fixable=False,
        is_persistent=True,
        issue_domain=None,
        issue_id=identifier,
        learn_more_url=None,
        severity="warning",
        translation_key="test_translation_key",
        translation_placeholders=None,
    )

    issue = issue_registry.async_get_issue(domain=DOMAIN, issue_id=identifier)
    assert issue is not None

    await cloud.client.async_delete_repair_issue(identifier=identifier)

    issue = issue_registry.async_get_issue(domain=DOMAIN, issue_id=identifier)
    assert issue is None


async def test_disconnected(hass: HomeAssistant) -> None:
    """Test cleanup when disconnected from the cloud."""
    prefs = MagicMock(
        alexa_enabled=False,
        google_enabled=True,
        async_set_username=AsyncMock(return_value=None),
    )
    client = CloudClient(hass, prefs, None, {}, {})
    client.cloud = MagicMock(is_logged_in=True, username="mock-username")
    client._google_config = Mock()
    client._google_config.async_disable_local_sdk.assert_not_called()

    await client.cloud_disconnected()
    client._google_config.async_disable_local_sdk.assert_called_once_with()


async def test_logged_out(
    hass: HomeAssistant,
    cloud: MagicMock,
) -> None:
    """Test cleanup when logged out from the cloud."""

    assert await async_setup_component(hass, DOMAIN, {"cloud": {}})
    await hass.async_block_till_done()
    await cloud.login("test-user", "test-pass")

    alexa_config_mock = Mock(async_enable_proactive_mode=AsyncMock())
    google_config_mock = Mock(async_sync_entities=AsyncMock())
    cloud.client._alexa_config = alexa_config_mock
    cloud.client._google_config = google_config_mock

    await cloud.client.cloud_connected()
    await hass.async_block_till_done()

    assert cloud.client._cloud_ice_servers_listener is not None

    # Simulate logged out
    await cloud.logout()
    await hass.async_block_till_done()

    # Check we clean up Alexa, Google and ICE servers
    assert cloud.client._alexa_config is None
    assert cloud.client._google_config is None
    assert cloud.client._cloud_ice_servers_listener is None
    google_config_mock.async_deinitialize.assert_called_once_with()
    alexa_config_mock.async_deinitialize.assert_called_once_with()


async def test_remote_enable(hass: HomeAssistant) -> None:
    """Test enabling remote UI."""
    prefs = MagicMock(async_update=AsyncMock(return_value=None))
    client = CloudClient(hass, prefs, None, {}, {})
    client.cloud = MagicMock(is_logged_in=True, username="mock-username")

    await client.async_cloud_connect_update(True)
    prefs.async_update.assert_called_once_with(remote_enabled=True)


@pytest.mark.parametrize(
    ("stored_domain", "expected_calls"),
    [
        pytest.param(None, 1, id="changed"),
        pytest.param("example.ui.nabu.casa", 0, id="unchanged"),
    ],
)
async def test_remote_backend_up_updates_remote_domain(
    hass: HomeAssistant, stored_domain: str | None, expected_calls: int
) -> None:
    """Test the remote domain preference is synced when the backend is up."""
    prefs = MagicMock(
        async_update=AsyncMock(return_value=None), remote_domain=stored_domain
    )
    client = CloudClient(hass, prefs, None, {}, {})
    client.cloud = MagicMock()
    client.cloud.remote.instance_domain = "example.ui.nabu.casa"

    client.dispatcher_message("remote_backend_up")
    await hass.async_block_till_done()

    assert (
        prefs.async_update.call_args_list
        == [call(remote_domain="example.ui.nabu.casa")] * expected_calls
    )


async def test_remote_enable_not_allowed(hass: HomeAssistant) -> None:
    """Test enabling remote UI."""
    prefs = MagicMock(
        async_update=AsyncMock(return_value=None),
        remote_allow_remote_enable=False,
    )
    client = CloudClient(hass, prefs, None, {}, {})
    client.cloud = MagicMock(is_logged_in=True, username="mock-username")

    with pytest.raises(RemoteActivationNotAllowed):
        await client.async_cloud_connect_update(True)
    prefs.async_update.assert_not_called()


@pytest.fixture
def mock_supervisor_client() -> Generator[AsyncMock]:
    """Mock a Supervisor that has a Core update available."""
    supervisor_client = AsyncMock()
    supervisor_client.homeassistant.info.return_value = Mock(
        update_available=True, version_latest="2099.1.0"
    )
    with (
        patch("homeassistant.components.cloud.client.is_hassio", return_value=True),
        patch(
            "homeassistant.components.cloud.client.get_supervisor_client",
            return_value=supervisor_client,
        ),
    ):
        yield supervisor_client


@pytest.fixture
def mock_backup_manager() -> Generator[Mock]:
    """Mock an idle backup manager that has a backup from before the test."""
    backup_manager = Mock(last_event=IdleEvent())
    backup_manager.async_get_backups = AsyncMock(
        return_value=({"old": Mock(date="2020-01-01T10:00:00+00:00")}, {})
    )
    with patch(
        "homeassistant.components.backup.async_get_manager",
        return_value=backup_manager,
    ):
        yield backup_manager


@pytest.mark.parametrize(
    ("agents", "stored_in_cloud"),
    [({"hassio.local": Mock()}, False), ({"cloud.cloud": Mock()}, True)],
)
async def test_async_update_core(
    hass: HomeAssistant,
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
    mock_backup_manager: Mock,
    agents: dict[str, Mock],
    stored_in_cloud: bool,
) -> None:
    """Test updating Core backs up, reports the outcome and starts the update."""
    new_backup = Mock(backup_id="new", date="2099-01-01T10:00:00+00:00", agents=agents)
    new_backup.name = "Automatic backup"
    mock_backup_manager.async_get_backups.return_value[0]["new"] = new_backup

    with (
        patch(
            "homeassistant.components.hassio.backup.backup_core_before_update"
        ) as mock_backup,
        patch("homeassistant.components.cloud.client.update_core") as mock_update_core,
    ):
        response = await cloud.client.async_update_core(backup=True)
        mock_update_core.assert_not_awaited()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert response == {
        "result": "updating",
        "version": HA_VERSION,
        "version_latest": "2099.1.0",
        "backup": {
            "backup_id": "new",
            "name": "Automatic backup",
            "stored_in_cloud": stored_in_cloud,
        },
    }
    mock_supervisor_client.reload_updates.assert_awaited_once_with()
    mock_backup.assert_awaited_once_with(hass)
    mock_update_core.assert_awaited_once_with(hass, "2099.1.0", False)


@pytest.mark.parametrize(
    "backups", [{}, {"old": Mock(date="2020-01-01T10:00:00+00:00")}]
)
async def test_async_update_core_backup_not_found(
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
    mock_backup_manager: Mock,
    backups: dict[str, Mock],
) -> None:
    """Test updating Core does not update when the new backup is not listed."""
    mock_backup_manager.async_get_backups.return_value = (backups, {})

    with (
        patch("homeassistant.components.hassio.backup.backup_core_before_update"),
        patch("homeassistant.components.cloud.client.update_core") as mock_update_core,
    ):
        response = await cloud.client.async_update_core(backup=True)

    assert response == {
        "result": "backup_failed",
        "version": HA_VERSION,
        "version_latest": "2099.1.0",
        "error": "The new backup was not found",
    }
    mock_update_core.assert_not_called()


@pytest.mark.parametrize("backup", [True, False])
async def test_async_update_core_backup_manager_busy(
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
    mock_backup_manager: Mock,
    backup: bool,
) -> None:
    """Test updating Core does not update during backup or restore work."""
    mock_backup_manager.last_event = Mock()

    with (
        patch(
            "homeassistant.components.hassio.backup.backup_core_before_update"
        ) as mock_backup,
        patch("homeassistant.components.cloud.client.update_core") as mock_update_core,
    ):
        response = await cloud.client.async_update_core(backup=backup)

    assert response == {
        "result": "busy",
        "version": HA_VERSION,
        "version_latest": "2099.1.0",
    }
    mock_backup.assert_not_called()
    mock_update_core.assert_not_called()


async def test_async_reboot_host(
    hass: HomeAssistant,
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
) -> None:
    """Test rebooting the host reports the outcome and starts the reboot."""
    assert await cloud.client.async_reboot_host() == {"result": "requested"}
    mock_supervisor_client.host.reboot.assert_not_awaited()
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_supervisor_client.host.reboot.assert_awaited_once_with()


async def test_async_reboot_host_without_supervisor(
    cloud: MagicMock,
    mock_cloud_setup: None,
) -> None:
    """Test rebooting the host is not supported without the Supervisor."""
    assert await cloud.client.async_reboot_host() == {"result": "not_supported"}


async def test_async_update_core_without_backup(
    hass: HomeAssistant,
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
) -> None:
    """Test updating Core without a backup."""
    with (
        patch(
            "homeassistant.components.hassio.backup.backup_core_before_update"
        ) as mock_backup,
        patch("homeassistant.components.cloud.client.update_core") as mock_update_core,
    ):
        response = await cloud.client.async_update_core(backup=False)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert response == {
        "result": "updating",
        "version": HA_VERSION,
        "version_latest": "2099.1.0",
    }
    mock_backup.assert_not_called()
    mock_update_core.assert_awaited_once_with(hass, "2099.1.0", False)


async def test_async_update_core_up_to_date(
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
) -> None:
    """Test updating Core does nothing when Core is up to date."""
    mock_supervisor_client.homeassistant.info.return_value.update_available = False

    with patch("homeassistant.components.cloud.client.update_core") as mock_update_core:
        response = await cloud.client.async_update_core(backup=True)

    assert response == {"result": "up_to_date", "version": HA_VERSION}
    mock_supervisor_client.reload_updates.assert_awaited_once_with()
    mock_update_core.assert_not_called()


async def test_async_update_core_backup_failed(
    cloud: MagicMock,
    mock_cloud_setup: None,
    mock_supervisor_client: AsyncMock,
) -> None:
    """Test updating Core does not update when the backup fails."""
    with (
        patch(
            "homeassistant.components.hassio.backup.backup_core_before_update",
            side_effect=HomeAssistantError("Error creating backup: boom"),
        ),
        patch("homeassistant.components.cloud.client.update_core") as mock_update_core,
    ):
        response = await cloud.client.async_update_core(backup=True)

    assert response == {
        "result": "backup_failed",
        "version": HA_VERSION,
        "version_latest": "2099.1.0",
        "error": "Error creating backup: boom",
    }
    mock_update_core.assert_not_called()


async def test_async_update_core_without_supervisor(
    cloud: MagicMock,
    mock_cloud_setup: None,
) -> None:
    """Test updating Core is not supported without the Supervisor."""
    assert await cloud.client.async_update_core(backup=True) == {
        "result": "not_supported",
        "version": HA_VERSION,
    }
