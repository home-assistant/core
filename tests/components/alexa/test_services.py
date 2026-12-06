"""Tests for Alexa Smart Home actions."""

import asyncio
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockUser, async_capture_events
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.alexa.auth import LWA_TOKEN_URI, STORAGE_KEY
from homeassistant.components.alexa.const import DOMAIN, EVENT_ALEXA_SMART_HOME
from homeassistant.components.alexa.services import AlexaService
from homeassistant.components.alexa.smart_home import (
    DATA_SMART_HOME_VIEW,
    SMART_HOME_HTTP_ENDPOINT,
)
from homeassistant.config import async_hass_config_yaml
from homeassistant.core import Context, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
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


@pytest.mark.parametrize(
    ("invalid_packages", "error"),
    [
        pytest.param(
            "alexa_filter: {alexa: []}\n", "expected a dict", id="invalid-integration"
        ),
        pytest.param(
            "alexa_filter: []\n", "Invalid package definition", id="invalid-package"
        ),
        pytest.param("[]\n", "Invalid package configuration", id="invalid-packages"),
    ],
)
async def test_reload_rejects_package_merge_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    invalid_packages: str,
    error: str,
) -> None:
    """Keep the active exposure filter when an Alexa package cannot be merged."""
    Path(hass.config.path("configuration.yaml")).write_text(
        "homeassistant:\n  packages: !include packages.yaml\nalexa: {smart_home: {}}\n",
        encoding="utf-8",
    )
    packages = Path(hass.config.path("packages.yaml"))
    packages.write_text(
        "alexa_filter:\n"
        f"  alexa:\n    smart_home:\n      filter:\n        include_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(BEDROOM, "on")
    client = await hass_client()
    request = get_new_request("Alexa.Discovery", "Discover")

    async def discover() -> set[str]:
        response = await client.post(SMART_HOME_HTTP_ENDPOINT, json=request)
        endpoints = (await response.json())["event"]["payload"]["endpoints"]
        return {endpoint["endpointId"] for endpoint in endpoints}

    assert await discover() == {"light#kitchen"}

    packages.write_text(invalid_packages, encoding="utf-8")
    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)

    assert await discover() == {"light#kitchen"}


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
            "smart_home:\n  client_id: test\n  client_secret: test\n"
            "  endpoint: https://api.eu.amazonalexa.com/v3/events\n",
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="Cannot subscribe"):
            await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
        unsubscribe.assert_not_called()
        assert old_config.is_reporting_states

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


@pytest.mark.parametrize(
    ("credentials", "option"),
    [
        pytest.param(
            "  client_id: replacement\n  client_secret: test\n",
            "client_id",
            id="change-client-id",
        ),
        pytest.param(
            "  client_id: test\n  client_secret: replacement\n",
            "client_secret",
            id="change-client-secret",
        ),
        pytest.param("  client_id: test\n", "client_secret", id="remove-client-secret"),
    ],
)
async def test_reload_rejects_credential_changes(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    aioclient_mock: AiohttpClientMocker,
    alexa_yaml: Path,
    credentials: str,
    option: str,
) -> None:
    """Reject credential changes while leaving the original skill running."""
    alexa_yaml.write_text(
        "smart_home:\n  client_id: test\n  client_secret: test\n"
        f"  endpoint: {REPORT_ENDPOINT}\n",
        encoding="utf-8",
    )
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    view = hass.data[DATA_SMART_HOME_VIEW]
    original = view.smart_home_config
    aioclient_mock.post(
        LWA_TOKEN_URI,
        json={
            "access_token": "original-access",
            "refresh_token": "original-refresh",
            "expires_in": 3600,
        },
    )
    aioclient_mock.post(REPORT_ENDPOINT, status=HTTPStatus.ACCEPTED)
    await original.async_accept_grant("test-grant")
    await original.set_authorized(True)
    preferences = hass_storage[STORAGE_KEY]["data"].copy()
    hass.states.async_set(KITCHEN, "off")
    await hass.async_block_till_done()
    calls_before = aioclient_mock.call_count

    alexa_yaml.write_text(
        f"smart_home:\n{credentials}  endpoint: {REPLACEMENT_ENDPOINT}\n"
        f"  filter:\n    exclude_entities: [{KITCHEN}]\n",
        encoding="utf-8",
    )
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert exc.value.translation_key == "restart_required"
    assert exc.value.translation_placeholders == {"option": option}
    assert view.smart_home_config is original
    assert original.is_reporting_states
    assert original.authorized
    assert await original.async_get_access_token() == "original-access"
    assert hass_storage[STORAGE_KEY]["data"] == preferences
    assert aioclient_mock.call_count == calls_before

    hass.states.async_set(KITCHEN, "on")
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == calls_before + 1
    _, url, message, headers = aioclient_mock.mock_calls[-1]
    assert str(url) == REPORT_ENDPOINT
    assert message["event"]["endpoint"]["endpointId"] == "light#kitchen"
    assert headers["Authorization"] == "Bearer original-access"


@pytest.mark.parametrize(
    "original_credentials",
    [
        pytest.param("", id="add-credentials"),
        pytest.param(
            "  client_id: test\n  client_secret: test\n", id="change-credentials"
        ),
    ],
)
async def test_reload_disabling_does_not_reset_startup_credentials(
    hass: HomeAssistant, alexa_yaml: Path, original_credentials: str
) -> None:
    """Require the startup credentials even after disabling the skill."""
    alexa_yaml.write_text(f"smart_home:\n{original_credentials}", encoding="utf-8")
    assert await async_setup_component(hass, DOMAIN, await async_hass_config_yaml(hass))
    view = hass.data[DATA_SMART_HOME_VIEW]
    original = view.smart_home_config
    replacement_yaml = (
        "smart_home:\n  client_id: replacement\n  client_secret: replacement\n"
    )

    alexa_yaml.write_text(replacement_yaml, encoding="utf-8")
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert exc.value.translation_key == "restart_required"
    assert view.smart_home_config is original
    assert original.is_active()

    alexa_yaml.write_text("{}\n", encoding="utf-8")
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    disabled = view.smart_home_config
    assert not disabled.is_active()

    alexa_yaml.write_text(replacement_yaml, encoding="utf-8")
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert exc.value.translation_key == "restart_required"
    assert view.smart_home_config is disabled
    assert not disabled.is_active()

    alexa_yaml.write_text(f"smart_home:\n{original_credentials}", encoding="utf-8")
    await hass.services.async_call(DOMAIN, AlexaService.RELOAD, blocking=True)
    assert view.smart_home_config.is_active()
    assert view.smart_home_config._auth is original._auth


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
