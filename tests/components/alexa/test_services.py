"""Tests for Alexa Smart Home actions."""

import asyncio
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockUser, async_capture_events
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from yarl import URL

from homeassistant.components.alexa.auth import LWA_TOKEN_URI, STORAGE_KEY
from homeassistant.components.alexa.const import (
    DOMAIN,
    EVENT_ALEXA_SMART_HOME,
    STORAGE_ACCESS_TOKEN,
    STORAGE_REFRESH_TOKEN,
)
from homeassistant.components.alexa.services import AlexaService
from homeassistant.components.alexa.smart_home import (
    DATA_SMART_HOME_VIEW,
    SMART_HOME_HTTP_ENDPOINT,
)
from homeassistant.config import async_hass_config_yaml
from homeassistant.core import Context, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.setup import async_setup_component

from .test_common import get_new_request

KITCHEN = "light.kitchen"
BEDROOM = "light.bedroom"
REPORT_ENDPOINT = "https://api.amazonalexa.com/v3/events"
REPLACEMENT_ENDPOINT = "https://api.eu.amazonalexa.com/v3/events"


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Use a separate configuration directory for each test."""
    return hass_tmp_config_dir


@pytest.fixture
def alexa_yaml(hass: HomeAssistant) -> Path:
    """Configure Alexa using an included YAML file."""
    Path(hass.config.path("configuration.yaml")).write_text(
        "alexa: !include alexa.yaml\n", encoding="utf-8"
    )
    return Path(hass.config.path("alexa.yaml"))


async def test_reload_included_yaml(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, alexa_yaml: Path
) -> None:
    """Reload discovery settings, disable the skill, and enable it again."""
    alexa_yaml.write_text(
        f"smart_home:\n  filter:\n    include_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(BEDROOM, "on")
    client = await hass_client()
    request = get_new_request("Alexa.Discovery", "Discover")

    async def discover() -> dict:
        response = await client.post(SMART_HOME_HTTP_ENDPOINT, json=request)
        return (await response.json())["event"]["payload"]

    assert [e["endpointId"] for e in (await discover())["endpoints"]] == [
        "light#kitchen"
    ]

    alexa_yaml.write_text(
        f"smart_home:\n  filter:\n    include_entities: [{BEDROOM}]\n"
        f"  entity_config:\n    {BEDROOM}:\n      name: Reading Light\n",
        encoding="utf-8",
    )
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert [
        (e["endpointId"], e["friendlyName"]) for e in (await discover())["endpoints"]
    ] == [("light#bedroom", "Reading Light")]

    alexa_yaml.write_text("{}\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert (await discover())["type"] == "BRIDGE_UNREACHABLE"

    alexa_yaml.write_text("smart_home:\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert {e["endpointId"] for e in (await discover())["endpoints"]} == {
        "light#kitchen",
        "light#bedroom",
    }


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        pytest.param("smart_home: [\n", id="invalid-yaml"),
        pytest.param("smart_home:\n  locale: invalid\n", id="invalid-config"),
    ],
)
async def test_reload_rejects_invalid_yaml(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    alexa_yaml: Path,
    invalid_yaml: str,
) -> None:
    """Reject invalid input without widening the active exposure filter."""
    alexa_yaml.write_text(
        f"smart_home:\n  filter:\n    include_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(BEDROOM, "on")
    client = await hass_client()

    alexa_yaml.write_text(invalid_yaml, encoding="utf-8")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)

    response = await client.post(
        SMART_HOME_HTTP_ENDPOINT, json=get_new_request("Alexa.Discovery", "Discover")
    )
    endpoints = (await response.json())["event"]["payload"]["endpoints"]
    assert [endpoint["endpointId"] for endpoint in endpoints] == ["light#kitchen"]


async def test_reload_proactive_reporting(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, alexa_yaml: Path
) -> None:
    """Preserve reporting on failure and replace or remove the subscription."""
    alexa_yaml.write_text(
        "smart_home:\n  client_id: test\n  client_secret: test\n"
        "  endpoint: https://api.amazonalexa.com/v3/events\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    client = await hass_client()
    unsubscribe = MagicMock()
    unsubscribe_replacement = MagicMock()
    with patch(
        "homeassistant.components.alexa.config.async_enable_proactive_mode",
        side_effect=[
            unsubscribe,
            RuntimeError("Cannot subscribe"),
            unsubscribe_replacement,
        ],
    ) as enable:
        await client.post(
            SMART_HOME_HTTP_ENDPOINT,
            json=get_new_request("Alexa.Discovery", "Discover"),
        )
        old_config = enable.await_args.args[1]
        assert old_config.is_reporting_states

        alexa_yaml.write_text(
            "smart_home:\n  client_id: replacement\n  client_secret: test\n"
            "  endpoint: https://api.eu.amazonalexa.com/v3/events\n",
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="Cannot subscribe"):
            await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
        unsubscribe.assert_not_called()
        assert old_config.is_reporting_states
        assert old_config._auth is not None
        assert not old_config._auth._retired

        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
        unsubscribe.assert_called_once_with()
        assert not old_config.is_reporting_states
        replacement = enable.await_args.args[1]
        assert replacement.endpoint == "https://api.eu.amazonalexa.com/v3/events"
        assert replacement.is_reporting_states

        await old_config.set_authorized(False)
        assert replacement.authorized

        alexa_yaml.write_text(
            "smart_home:\n  client_id: test\n  client_secret: test\n",
            encoding="utf-8",
        )
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
        unsubscribe_replacement.assert_called_once_with()
        assert not replacement.is_reporting_states
        assert enable.await_count == 3


async def test_reload_requires_admin(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Require an administrator to reload Alexa."""
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"smart_home": None}})
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            AlexaService.RELOAD,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )


async def test_reload_reporting_after_accept_grant(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    alexa_yaml: Path,
) -> None:
    """Keep one reporting listener after linking and remove it on disable."""
    credentials = "smart_home:\n  client_id: test\n  client_secret: test\n"
    alexa_yaml.write_text(
        f"{credentials}  endpoint: {REPORT_ENDPOINT}\n"
        f"  filter:\n    include_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "off")
    hass.states.async_set(BEDROOM, "off")
    client = await hass_client()
    aioclient_mock.post(
        LWA_TOKEN_URI,
        json={
            "access_token": "test-access-token",
            "refresh_token": "test-refresh-token",
            "expires_in": 3600,
        },
    )
    aioclient_mock.post(REPORT_ENDPOINT, status=HTTPStatus.ACCEPTED)
    aioclient_mock.post(REPLACEMENT_ENDPOINT, status=HTTPStatus.ACCEPTED)
    request = get_new_request("Alexa.Authorization", "AcceptGrant")
    request["directive"]["payload"] = {
        "grant": {"type": "OAuth2.AuthorizationCode", "code": "test-grant"},
        "grantee": {"type": "BearerToken", "token": "test-skill-token"},
    }
    response = await client.post(SMART_HOME_HTTP_ENDPOINT, json=request)
    assert response.status == HTTPStatus.OK
    assert (await response.json())["event"]["header"]["name"] == "AcceptGrant.Response"

    def reports() -> list[tuple[str, str]]:
        return [
            (str(url), data["event"]["endpoint"]["endpointId"])
            for _, url, data, _ in aioclient_mock.mock_calls
            if str(url) != LWA_TOKEN_URI
        ]

    hass.states.async_set(KITCHEN, "on")
    await hass.async_block_till_done()
    linked_reports = reports()

    alexa_yaml.write_text(
        f"{credentials}  endpoint: {REPLACEMENT_ENDPOINT}\n"
        f"  filter:\n    include_entities: [{BEDROOM}]\n",
        encoding="utf-8",
    )
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    hass.states.async_set(KITCHEN, "off")
    hass.states.async_set(BEDROOM, "on")
    await hass.async_block_till_done()
    reloaded_reports = reports()[len(linked_reports) :]

    alexa_yaml.write_text("{}\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(BEDROOM, "off")
    await hass.async_block_till_done()
    assert reports()[len(linked_reports) + len(reloaded_reports) :] == []
    assert linked_reports == [(REPORT_ENDPOINT, "light#kitchen")]
    assert reloaded_reports == [(REPLACEMENT_ENDPOINT, "light#bedroom")]


@pytest.mark.parametrize(
    ("namespace", "name"),
    [("Alexa.PowerController", "TurnOn"), ("Alexa", "ReportState")],
)
async def test_disabled_smart_home_http_directive(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    alexa_yaml: Path,
    namespace: str,
    name: str,
) -> None:
    """Return a protocol error for endpoint directives after disabling Alexa."""
    alexa_yaml.write_text("smart_home:\n", encoding="utf-8")
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "off")
    client = await hass_client()

    alexa_yaml.write_text("{}\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    events = async_capture_events(hass, EVENT_ALEXA_SMART_HOME)
    response = await client.post(
        SMART_HOME_HTTP_ENDPOINT, json=get_new_request(namespace, name, "light#kitchen")
    )
    assert response.status == HTTPStatus.OK
    event = (await response.json())["event"]
    assert event["header"]["name"] == "ErrorResponse"
    assert event["payload"]["type"] == "BRIDGE_UNREACHABLE"
    assert events[0].data["request"] == {"namespace": namespace, "name": name}
    assert hass.states.is_state(KITCHEN, "off")


@pytest.mark.parametrize(
    "new_yaml",
    [
        pytest.param(
            f"smart_home:\n  filter:\n    exclude_entities: [{KITCHEN}]\n",
            id="exclude-entity",
        ),
        pytest.param("{}\n", id="disable-smart-home"),
    ],
)
async def test_reload_rejects_directive_waiting_on_retired_config(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    alexa_yaml: Path,
    new_yaml: str,
) -> None:
    """Prevent a queued directive from controlling an entity after reload."""
    alexa_yaml.write_text("smart_home:\n", encoding="utf-8")
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "off")

    @callback
    def turn_on(_call: ServiceCall) -> None:
        hass.states.async_set(KITCHEN, "on")

    hass.services.async_register("light", "turn_on", turn_on)
    client = await hass_client()
    lock = hass.data[DATA_SMART_HOME_VIEW].smart_home_config._authorization_lock
    reload_waiting = asyncio.Event()
    directive_waiting = asyncio.Event()
    waiters = iter((reload_waiting, directive_waiting))
    acquire = lock.acquire

    async def track_acquire() -> bool:
        next(waiters).set()
        return await acquire()

    alexa_yaml.write_text(new_yaml, encoding="utf-8")
    request = get_new_request("Alexa.PowerController", "TurnOn", "light#kitchen")
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks, lock:
        with patch.object(lock, "acquire", side_effect=track_acquire):
            tasks.create_task(
                hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
            )
            await reload_waiting.wait()
            directive = tasks.create_task(
                client.post(SMART_HOME_HTTP_ENDPOINT, json=request)
            )
            await directive_waiting.wait()

    response = directive.result()
    assert response.status == HTTPStatus.OK
    event = (await response.json())["event"]
    assert event["header"]["name"] == "ErrorResponse"
    assert event["payload"]["type"] == "BRIDGE_UNREACHABLE"
    assert hass.states.is_state(KITCHEN, "off")


async def test_reload_drops_report_waiting_for_token(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    alexa_yaml: Path,
) -> None:
    """Do not send to the old endpoint after a token request resumes."""
    alexa_yaml.write_text(
        "smart_home:\n  client_id: test\n  client_secret: test\n"
        f"  endpoint: {REPORT_ENDPOINT}\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "off")
    config = hass.data[DATA_SMART_HOME_VIEW].smart_home_config
    await config.set_authorized(True)
    aioclient_mock.post(REPORT_ENDPOINT, status=HTTPStatus.ACCEPTED)
    token_requested = asyncio.Event()
    resume_report = asyncio.Event()

    async def get_token() -> str:
        token_requested.set()
        await resume_report.wait()
        return "test-token"

    with patch.object(config, "async_get_access_token", side_effect=get_token):
        hass.states.async_set(KITCHEN, "on")
        async with asyncio.timeout(10):
            try:
                await token_requested.wait()
                alexa_yaml.write_text("{}\n", encoding="utf-8")
                await hass.services.async_call(
                    DOMAIN, AlexaService.RELOAD, blocking=True
                )
            finally:
                resume_report.set()
            await hass.async_block_till_done()

    assert not aioclient_mock.mock_calls


async def test_reload_changed_credentials_discards_late_refresh(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
    aioclient_mock: AiohttpClientMocker,
    alexa_yaml: Path,
) -> None:
    """Keep the replacement grant's tokens when the old refresh finishes last."""
    alexa_yaml.write_text(
        "smart_home:\n  client_id: old\n  client_secret: old-secret\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    view = hass.data[DATA_SMART_HOME_VIEW]
    old_config = view.smart_home_config
    old_auth = old_config._auth
    assert old_auth is not None
    client = await hass_client()
    refreshing = asyncio.Event()
    finish_refresh = asyncio.Event()

    async def token_response(
        method: str, url: URL, data: dict[str, str]
    ) -> AiohttpClientMockResponse:
        if data["grant_type"] == "refresh_token":
            assert data["client_id"] == "old"
            assert data["refresh_token"] == "initial-refresh"
            refreshing.set()
            await finish_refresh.wait()
            prefix, expires_in = "late", 3600
        elif data["client_id"] == "old":
            prefix, expires_in = "initial", -1
        else:
            assert data["client_id"] == "new"
            prefix, expires_in = "replacement", 3600
        return AiohttpClientMockResponse(
            method,
            url,
            json={
                "access_token": f"{prefix}-access",
                "refresh_token": f"{prefix}-refresh",
                "expires_in": expires_in,
            },
        )

    aioclient_mock.post(LWA_TOKEN_URI, side_effect=token_response)
    assert await old_config.async_accept_grant("initial-grant") == "initial-access"
    old_preferences = hass_storage[STORAGE_KEY]["data"].copy()

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        old_refresh = tasks.create_task(old_config.async_get_access_token())
        await refreshing.wait()
        alexa_yaml.write_text(
            "smart_home:\n  client_id: new\n  client_secret: new-secret\n",
            encoding="utf-8",
        )
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
        request = get_new_request("Alexa.Authorization", "AcceptGrant")
        request["directive"]["payload"] = {"grant": {"code": "replacement-grant"}}
        response = await client.post(SMART_HOME_HTTP_ENDPOINT, json=request)
        assert response.status == HTTPStatus.OK
        assert (await response.json())["event"]["header"]["name"] == (
            "AcceptGrant.Response"
        )
        replacement_preferences = hass_storage[STORAGE_KEY]["data"].copy()
        finish_refresh.set()

    replacement = view.smart_home_config
    assert replacement._auth is not None
    assert replacement._auth is not old_auth
    assert replacement_preferences[STORAGE_ACCESS_TOKEN] == "replacement-access"
    assert replacement_preferences[STORAGE_REFRESH_TOKEN] == "replacement-refresh"
    assert hass_storage[STORAGE_KEY]["data"] == replacement_preferences
    assert replacement._auth._prefs == replacement_preferences
    assert await replacement.async_get_access_token() == "replacement-access"
    assert old_auth._prefs == old_preferences
    assert old_refresh.result() is None


async def test_reload_unchanged_credentials_preserves_tokens(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    aioclient_mock: AiohttpClientMocker,
    alexa_yaml: Path,
) -> None:
    """Reuse the Auth cache and ignore invalidation from the retired config."""
    credentials = "smart_home:\n  client_id: test\n  client_secret: test\n"
    alexa_yaml.write_text(credentials, encoding="utf-8")
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    view = hass.data[DATA_SMART_HOME_VIEW]
    original = view.smart_home_config
    aioclient_mock.post(
        LWA_TOKEN_URI,
        json={
            "access_token": "preserved-access",
            "refresh_token": "preserved-refresh",
            "expires_in": 3600,
        },
    )
    assert await original.async_accept_grant("test-grant") == "preserved-access"
    preferences = hass_storage[STORAGE_KEY]["data"].copy()

    alexa_yaml.write_text(
        f"{credentials}  filter:\n    exclude_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    replacement = view.smart_home_config
    assert replacement._auth is original._auth

    original.async_invalidate_access_token()
    assert await replacement.async_get_access_token() == "preserved-access"
    assert aioclient_mock.call_count == 1
    assert hass_storage[STORAGE_KEY]["data"] == preferences
