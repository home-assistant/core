"""Test ChatGPT plan authentication through Home Assistant and the OpenAI SDK."""

import asyncio
from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager
from datetime import timedelta
import json
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.hazmat.primitives.asymmetric import rsa
from freezegun.api import FrozenDateTimeFactory
import httpx2
import jwt
import pytest
from pytest_homeassistant.common import MockConfigEntry, start_reauth_flow

from homeassistant import config_entries
from homeassistant.components import ai_task, conversation
from homeassistant.components.openai_conversation.const import CONF_CHAT_MODEL, DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlowResult
from homeassistant.const import ATTR_SUPPORTED_FEATURES, CONF_LLM_HASS_API, CONF_URL
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import intent, llm
from homeassistant.util import dt as dt_util

from . import (
    async_start_flow,
    create_function_tool_call_item,
    create_message_item,
    create_reasoning_item,
)

from tests.components.conversation import MockChatLog, mock_chat_log  # noqa: F401

CLIENT_ID = "oaiapp_test"
MODEL = "gpt-6-luna"
CATALOG = {
    "models": [
        {"slug": "hidden", "visibility": "hide"},
        {"slug": "o1-mini", "visibility": "list"},
        {"slug": MODEL, "visibility": "list", "display_name": "Luna"},
        {"slug": MODEL, "visibility": "list"},
        {"slug": "gpt-6.3-astra", "visibility": "list"},
        {"slug": "gpt-5.4-pro", "visibility": "list"},
        {"slug": "gpt-5-pro", "visibility": "list"},
    ]
}


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    """Provide a local issuer for signed test identity tokens."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def transport() -> Generator[AsyncMock]:
    """Intercept HTTP at the transport, leaving both clients intact."""
    with patch(
        "httpx2.AsyncHTTPTransport.handle_async_request", new_callable=AsyncMock
    ) as send:
        yield send


def _params(step: ConfigFlowResult) -> dict[str, str]:
    url = step["description_placeholders"]["authorization_url"]
    assert url.startswith("https://auth.openai.com/api/accounts/authorize?")
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def _callback(step: ConfigFlowResult, **changes: str) -> dict[str, str]:
    params = _params(step)
    query = {
        "code": "authorization-code",
        "state": params["state"],
        "client_id": CLIENT_ID,
        **changes,
    }
    return {CONF_URL: params["redirect_uri"] + "?" + urlencode(query)}


def _login_responses(
    step: ConfigFlowResult, key: rsa.RSAPrivateKey, *, subject: str = "test-user"
) -> list[httpx2.Response]:
    token = jwt.encode(
        {
            "sub": subject,
            "iss": "https://auth.openai.com",
            "aud": CLIENT_ID,
            "exp": dt_util.utcnow() + timedelta(hours=1),
            "nonce": _params(step)["nonce"],
        },
        key,
        algorithm="RS256",
        headers={"kid": "signing-key"},
    )
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return [
        httpx2.Response(
            200,
            json={
                "id_token": token,
                "access_token": "access-1",
                "refresh_token": "refresh-1",
                "expires_in": 3600,
                "scope": "openid offline_access resource.invoke chatgpt.tokens.use.direct",
            },
        ),
        httpx2.Response(200, json={"keys": [{**jwk, "kid": "signing-key"}]}),
    ]


@pytest.fixture
def plan_model(request: pytest.FixtureRequest) -> str:
    """Select the initial plan model."""
    return getattr(request, "param", MODEL)


@pytest.fixture
async def plan_entry(
    hass: HomeAssistant,
    signing_key: rsa.RSAPrivateKey,
    transport: AsyncMock,
    plan_model: str,
) -> ConfigEntry:
    """Set up a plan through the UI and the regular platform setup."""
    step = await async_start_flow(hass, "chatgpt")
    transport.side_effect = [
        *_login_responses(step, signing_key),
        httpx2.Response(200, json=CATALOG),
        httpx2.Response(200, json=CATALOG),
    ]
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["step_id"] == "chatgpt_model"
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], {CONF_CHAT_MODEL: plan_model}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def test_plan_setup(
    hass: HomeAssistant, plan_entry: ConfigEntry, transport: AsyncMock
) -> None:
    """Plan entries only expose supported services and never store an API key."""
    assert plan_entry.unique_id == f"test-user:{CLIENT_ID}"
    assert "api_key" not in plan_entry.data
    assert set(plan_entry.supported_subentry_types) == {"conversation", "ai_task_data"}
    assert {
        s.subentry_type: s.data[CONF_CHAT_MODEL] for s in plan_entry.subentries.values()
    } == {"conversation": MODEL, "ai_task_data": MODEL}
    state = hass.states.get("ai_task.openai_ai_task")
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == (
        ai_task.AITaskEntityFeature.GENERATE_DATA
        | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
    )
    assert not hass.states.async_entity_ids("stt")
    assert not hass.states.async_entity_ids("tts")
    exchange, keys, catalog, setup = [
        call.args[0] for call in transport.await_args_list
    ]
    assert str(exchange.url) == "https://auth.openai.com/api/accounts/oauth/token"
    assert parse_qs(exchange.content.decode())["client_id"] == [CLIENT_ID]
    assert "code_verifier" in parse_qs(exchange.content.decode())
    assert str(keys.url) == "https://auth.openai.com/.well-known/jwks.json"
    assert str(catalog.url) == str(setup.url) == "https://api.openai.com/v1/models"
    assert (
        catalog.headers["authorization"]
        == setup.headers["authorization"]
        == "Bearer access-1"
    )


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"state": "wrong"}, id="state"),
        pytest.param({"code": ""}, id="empty-code"),
        pytest.param({"client_id": "dynamic_agent_client"}, id="unissued-client"),
        pytest.param({"error": "access_denied"}, id="consent-denied"),
    ],
)
async def test_invalid_redirect(
    hass: HomeAssistant, transport: AsyncMock, changes: dict[str, str]
) -> None:
    """Do not exchange a rejected or unrelated callback."""
    step = await async_start_flow(hass, "chatgpt")
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step, **changes)
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert _params(result)["state"] != _params(step)["state"]
    assert _params(result)["ext_agent_host_id"] == _params(step)["ext_agent_host_id"]
    transport.assert_not_awaited()


@pytest.mark.parametrize(
    ("subject", "wrong_key"),
    [
        pytest.param("test-user", True, id="bad-signature"),
        pytest.param("", False, id="empty-subject"),
    ],
)
async def test_invalid_identity(
    hass: HomeAssistant,
    transport: AsyncMock,
    signing_key: rsa.RSAPrivateKey,
    subject: str,
    wrong_key: bool,
) -> None:
    """Reject a token with an invalid signature or without an account identity."""
    step = await async_start_flow(hass, "chatgpt")
    key = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if wrong_key
        else signing_key
    )
    transport.side_effect = [
        _login_responses(step, key, subject=subject)[0],
        _login_responses(step, signing_key)[1],
    ]
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("summary", [None, "summary"])
async def test_plan_assist(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    mock_create_stream: AsyncMock,
    mock_chat_log: MockChatLog,  # noqa: F811
    summary: str | None,
) -> None:
    """Replay a namespaced tool call and its output without server-side storage."""
    mock_chat_log.mock_tool_results({"call_1": "ok"})
    mock_create_stream.return_value = [
        create_reasoning_item("rs_1", 0, summary)
        + create_function_tool_call_item(
            id="fc_1",
            arguments="{}",
            call_id="call_1",
            name="test_tool",
            output_index=1,
        ),
        create_message_item(id="msg_A", text="Done", output_index=0),
    ]
    result = await conversation.async_converse(
        hass,
        "Turn on the light",
        mock_chat_log.conversation_id,
        Context(),
        agent_id="conversation.openai_conversation",
    )
    assert result.response.speech["plain"]["speech"] == "Done"
    assert mock_create_stream.call_count == 2
    args = mock_create_stream.call_args.kwargs
    assert args["model"] == MODEL
    assert not args["store"]
    assert args["stream"]
    assert not args.keys() & {
        "service_tier",
        "safety_identifier",
        "max_output_tokens",
        "temperature",
        "top_p",
        "prompt_cache_options",
    }
    assert args["tools"][0]["type"] == "namespace"
    assert args["tools"][0]["tools"]
    call = next(item for item in args["input"] if item["type"] == "function_call")
    assert call["namespace"] == args["tools"][0]["name"]
    assert call["call_id"] == "call_1"
    reasoning = next(item for item in args["input"] if item["type"] == "reasoning")
    assert reasoning["encrypted_content"] == "AAABBB"


def _refresh_response(version: int) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "access_token": f"access-{version}",
            "refresh_token": f"refresh-{version}",
            "expires_in": 3600,
        },
    )


async def test_rotate(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Concurrent catalog requests share one refresh and keep entities loaded."""
    client = plan_entry.runtime_data
    transport.reset_mock()
    transport.side_effect = [
        _refresh_response(2),
        httpx2.Response(200, json=CATALOG),
        httpx2.Response(200, json=CATALOG),
    ]
    freezer.tick(timedelta(hours=1))
    await asyncio.gather(
        *(
            hass.config_entries.subentries.async_init(
                (plan_entry.entry_id, sub.subentry_type),
                context={"source": config_entries.SOURCE_USER},
            )
            for sub in plan_entry.subentries.values()
        )
    )
    await hass.async_block_till_done()
    assert plan_entry.runtime_data is client
    assert plan_entry.data["refresh_token"] == "refresh-2"
    refresh, first, second = [call.args[0] for call in transport.await_args_list]
    assert parse_qs(refresh.content.decode())["refresh_token"] == ["refresh-1"]
    assert (
        first.headers["authorization"]
        == second.headers["authorization"]
        == "Bearer access-2"
    )


@asynccontextmanager
async def _pending_refresh(
    hass: HomeAssistant,
    entry: ConfigEntry,
    transport: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> AsyncIterator[None]:
    """Pause a real SDK request until the entry has started reloading."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def refresh(request: httpx2.Request) -> httpx2.Response:
        started.set()
        await release.wait()
        return _refresh_response(2)

    freezer.tick(timedelta(hours=1))
    transport.reset_mock()
    transport.side_effect = refresh
    pending = hass.async_create_task(entry.runtime_data.models.with_raw_response.list())
    try:
        await started.wait()
        yield
    finally:
        release.set()
        await pending


async def test_reload_during_refresh(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refresh spanning an entry reload must also own the next rotation."""
    async with _pending_refresh(hass, plan_entry, transport, freezer):
        transport.side_effect = [
            httpx2.Response(200, json=CATALOG),
            httpx2.Response(200, json=CATALOG),
            _refresh_response(3),
            httpx2.Response(200, json=CATALOG),
        ]
        await hass.config_entries.async_unload(plan_entry.entry_id)
        setup = hass.async_create_task(
            hass.config_entries.async_setup(plan_entry.entry_id), eager_start=True
        )
    assert await setup
    assert plan_entry.data["refresh_token"] == "refresh-2"

    freezer.tick(timedelta(hours=1))
    await plan_entry.runtime_data.models.with_raw_response.list()
    await hass.async_block_till_done()
    first, original, reloaded, second, latest = [
        call.args[0] for call in transport.await_args_list
    ]
    assert parse_qs(first.content.decode())["refresh_token"] == ["refresh-1"]
    assert (
        original.headers["authorization"]
        == reloaded.headers["authorization"]
        == "Bearer access-2"
    )
    assert parse_qs(second.content.decode())["refresh_token"] == ["refresh-2"]
    assert latest.headers["authorization"] == "Bearer access-3"
    assert plan_entry.data["refresh_token"] == "refresh-3"


async def test_reauth_during_refresh(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    freezer: FrozenDateTimeFactory,
    signing_key: rsa.RSAPrivateKey,
) -> None:
    """An old client's late response cannot replace a new sign-in."""
    original = plan_entry.runtime_data
    async with _pending_refresh(hass, plan_entry, transport, freezer):
        step = await start_reauth_flow(hass, plan_entry)
        transport.side_effect = [
            *_login_responses(step, signing_key),
            httpx2.Response(200, json=CATALOG),
            httpx2.Response(200, json=CATALOG),
        ]
        result = await hass.config_entries.flow.async_configure(
            step["flow_id"], _callback(step)
        )
        assert result["reason"] == "reauth_successful"
        signed_in = plan_entry.data

    await hass.async_block_till_done()
    assert plan_entry.state is ConfigEntryState.LOADED
    assert plan_entry.runtime_data is not original
    assert plan_entry.data is signed_in


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        pytest.param(httpx2.Response(401), "invalid_auth", id="unauthorized"),
        pytest.param(
            httpx2.Response(
                403, json={"error": {"code": "subscription_sharing_invalid_user"}}
            ),
            "invalid_auth",
            id="invalid-user",
        ),
        pytest.param(httpx2.Response(503), "catalog_unavailable", id="outage"),
        pytest.param(
            httpx2.Response(200, json={"models": []}), "catalog_unavailable", id="empty"
        ),
        pytest.param(
            httpx2.Response(200, json={}), "catalog_unavailable", id="invalid"
        ),
        pytest.param(
            httpx2.Response(200, text="broken"), "catalog_unavailable", id="bad-json"
        ),
    ],
)
async def test_catalog_failure(
    hass: HomeAssistant,
    signing_key: rsa.RSAPrivateKey,
    transport: AsyncMock,
    response: httpx2.Response,
    reason: str,
) -> None:
    """Do not create entries using an arbitrary model or an API fallback."""
    step = await async_start_flow(hass, "chatgpt")
    transport.side_effect = [*_login_responses(step, signing_key), response]
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_change_plan_model(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
) -> None:
    """Changing a model must preserve selected Assist tools and reload subentries."""
    sub = next(iter(plan_entry.subentries.values()))
    transport.side_effect = [
        httpx2.Response(200, json=CATALOG),
        httpx2.Response(200, json=CATALOG),
    ]
    client = plan_entry.runtime_data
    step = await hass.config_entries.subentries.async_init(
        (plan_entry.entry_id, sub.subentry_type),
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "subentry_id": sub.subentry_id,
        },
    )
    schema = step["data_schema"].schema
    assert schema[CONF_CHAT_MODEL].config["options"] == [
        {"label": "Luna", "value": MODEL},
        {"label": "gpt-6.3-astra", "value": "gpt-6.3-astra"},
        {"label": "gpt-5.4-pro", "value": "gpt-5.4-pro"},
        {"label": "gpt-5-pro", "value": "gpt-5-pro"},
    ]
    assert "temperature" not in schema
    assert "store_responses" not in schema
    result = await hass.config_entries.subentries.async_configure(
        step["flow_id"],
        {CONF_CHAT_MODEL: "gpt-6.3-astra", CONF_LLM_HASS_API: [llm.LLM_API_ASSIST]},
    )
    assert result["step_id"] == "model"
    assert (
        not {"service_tier", "code_interpreter", "image_model", "user_location"}
        & result["data_schema"].schema.keys()
    )
    result = await hass.config_entries.subentries.async_configure(step["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert plan_entry.runtime_data is client
    assert sub.data[CONF_CHAT_MODEL] == "gpt-6.3-astra"
    assert sub.data[CONF_LLM_HASS_API] == [llm.LLM_API_ASSIST]


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        pytest.param(401, "invalid_token", "invalid_auth", id="revoked"),
        pytest.param(
            403, "subscription_sharing_invalid_user", "invalid_auth", id="invalid-user"
        ),
        pytest.param(
            403,
            "subscription_sharing_usage_limit_exceeded",
            "catalog_unavailable",
            id="plan-limit",
        ),
        pytest.param(503, "unavailable", "catalog_unavailable", id="offline"),
    ],
)
async def test_model_picker_errors(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    status: int,
    code: str,
    reason: str,
) -> None:
    """Handle catalog errors when adding another agent."""
    transport.side_effect = [httpx2.Response(status, json={"error": {"code": code}})]
    result = await hass.config_entries.subentries.async_init(
        (plan_entry.entry_id, "conversation"),
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["reason"] == reason
    await hass.async_block_till_done()
    assert bool(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == (
        reason == "invalid_auth"
    )


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(httpx2.Response(503), id="outage"),
        pytest.param(httpx2.Response(200, json={"models": []}), id="empty"),
    ],
)
async def test_reload_without_catalog(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    response: httpx2.Response,
    mock_create_stream: AsyncMock,
) -> None:
    """Keep saved models usable while the plan catalog is unavailable."""
    transport.side_effect = [response]
    assert await hass.config_entries.async_reload(plan_entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert hass.states.get("ai_task.openai_ai_task") is not None
    mock_create_stream.return_value = [
        create_message_item(id="msg_A", text="Done", output_index=0)
    ]
    result = await conversation.async_converse(
        hass, "Hello", None, Context(), agent_id="conversation.openai_conversation"
    )
    assert result.response.speech["plain"]["speech"] == "Done"
    assert mock_create_stream.call_args.kwargs["model"] == MODEL


async def test_refresh_unavailable_on_reload(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed refresh of an expired grant still needs a retry."""
    freezer.tick(timedelta(hours=1))
    transport.reset_mock()
    transport.side_effect = [httpx2.Response(503)]
    assert not await hass.config_entries.async_reload(plan_entry.entry_id)
    await hass.async_block_till_done()
    assert plan_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    transport.assert_awaited_once()


async def test_invalid_account_on_reload(
    hass: HomeAssistant, plan_entry: ConfigEntry, transport: AsyncMock
) -> None:
    """Request sign-in when the plan is revoked between restarts."""
    transport.side_effect = [
        httpx2.Response(
            403, json={"error": {"code": "subscription_sharing_invalid_user"}}
        ),
    ]
    await hass.config_entries.async_reload(plan_entry.entry_id)
    await hass.async_block_till_done()
    assert plan_entry.state is ConfigEntryState.SETUP_ERROR
    assert (
        hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]["context"][
            "source"
        ]
        == config_entries.SOURCE_REAUTH
    )


@pytest.mark.parametrize(
    ("subject", "reason"),
    [
        pytest.param("test-user", "reauth_successful", id="same-account"),
        pytest.param("different-user", "unique_id_mismatch", id="different-account"),
    ],
)
async def test_reauth(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    signing_key: rsa.RSAPrivateKey,
    subject: str,
    reason: str,
) -> None:
    """Keep an existing registration bound to its account and workspace."""
    step = await start_reauth_flow(hass, plan_entry)
    assert step["step_id"] == "chatgpt"
    params = _params(step)
    assert params["client_id"] == CLIENT_ID
    assert "agent_name_hint" not in params
    assert params["ext_agent_host_id"] == plan_entry.data["ext_agent_host_id"]
    transport.side_effect = [
        *_login_responses(step, signing_key, subject=subject),
        httpx2.Response(200, json=CATALOG),
    ]
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["reason"] == reason
    await hass.async_block_till_done()
    assert plan_entry.state is ConfigEntryState.LOADED
    assert plan_entry.data["sub"] == "test-user"


async def test_reconfigure_rejects_other_registration(
    hass: HomeAssistant, transport: AsyncMock
) -> None:
    """A returning OAuth callback may not replace the issued client ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=8,
        data={
            "auth_method": "chatgpt",
            "client_id": CLIENT_ID,
            "ext_agent_host_id": "urn:uuid:test",
        },
    )
    entry.add_to_hass(hass)
    step = await entry.start_reconfigure_flow(hass)
    transport.reset_mock()
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step, client_id="oaiapp_other")
    )
    assert result["errors"] == {"base": "invalid_auth"}
    transport.assert_not_awaited()


async def _assert_conversation_error(
    hass: HomeAssistant, transport: AsyncMock, *, reauth: bool
) -> str:
    """Check that a failed conversation never retries with other credentials."""
    result = await conversation.async_converse(
        hass, "Hello", None, Context(), agent_id="conversation.openai_conversation"
    )
    await hass.async_block_till_done()
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert bool(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) is reauth
    transport.assert_awaited_once()
    return result.response.speech["plain"]["speech"]


@pytest.mark.parametrize(
    ("status", "body", "reauth"),
    [
        pytest.param(400, {"error": "invalid_grant"}, True, id="revoked"),
        pytest.param(503, {"error": "unavailable"}, False, id="transient"),
        pytest.param(
            200,
            {"access_token": "changed", "scope": "openid", "refresh_token": "another"},
            True,
            id="missing-scope",
        ),
        pytest.param(200, {}, False, id="incomplete"),
    ],
)
async def test_refresh_failure(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    transport: AsyncMock,
    freezer: FrozenDateTimeFactory,
    status: int,
    body: dict[str, str],
    reauth: bool,
) -> None:
    """Never store or use a failed refresh. Only lost access needs sign-in."""
    original_data = plan_entry.data
    freezer.tick(timedelta(hours=1))
    transport.reset_mock()
    transport.side_effect = [httpx2.Response(status, json=body)]
    await _assert_conversation_error(hass, transport, reauth=reauth)
    assert plan_entry.data == original_data


@pytest.mark.parametrize(
    ("status", "code", "reauth"),
    [
        pytest.param(401, "invalid_token", True, id="revoked"),
        pytest.param(403, "subscription_sharing_invalid_user", True, id="invalid-user"),
        pytest.param(429, "rate_limit_exceeded", False, id="rate-limit"),
        pytest.param(503, "subscription_sharing_usage_unavailable", False, id="outage"),
        pytest.param(
            403, "subscription_sharing_usage_limit_exceeded", False, id="plan-limit"
        ),
    ],
)
@pytest.mark.usefixtures("plan_entry")
async def test_inference_error(
    hass: HomeAssistant, transport: AsyncMock, status: int, code: str, reauth: bool
) -> None:
    """Send a real SDK request and distinguish loss of access from usage limits."""
    transport.reset_mock()
    transport.side_effect = [
        httpx2.Response(
            status, json={"error": {"code": code, "message": "Unavailable"}}
        )
    ]
    await _assert_conversation_error(hass, transport, reauth=reauth)
    request = transport.await_args.args[0]
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == "Bearer access-1"
    payload = json.loads(request.content)
    assert payload["model"] == MODEL
    assert payload["stream"] is True
    assert payload["store"] is False
    assert payload["input"][0]["role"] == "developer"
    assert "max_output_tokens" not in payload


@pytest.mark.usefixtures("plan_entry")
@pytest.mark.parametrize(
    ("plan_model", "effort"),
    [
        pytest.param(MODEL, "low", id="recommended"),
        pytest.param("gpt-5.4-pro", "medium", id="minimum-supported"),
        pytest.param("gpt-5-pro", "high", id="fixed"),
    ],
    indirect=["plan_model"],
)
async def test_plan_data_task(
    hass: HomeAssistant, mock_create_stream: AsyncMock, plan_model: str, effort: str
) -> None:
    """Generate data through the same stateless plan request as conversations."""
    mock_create_stream.return_value = [
        create_message_item(id="msg_data", text="OK", output_index=0)
    ]
    result = await ai_task.async_generate_data(
        hass,
        task_name="State",
        entity_id="ai_task.openai_ai_task",
        instructions="Report status",
    )
    assert result.data == "OK"
    args = mock_create_stream.call_args.kwargs
    assert args["model"] == plan_model
    assert args["reasoning"]["effort"] == effort
    assert not args["store"]


async def test_separate_api_key(
    hass: HomeAssistant, plan_entry: ConfigEntry, transport: AsyncMock
) -> None:
    """A separately billed entry can provide speech alongside a ChatGPT agent."""
    transport.side_effect = [
        httpx2.Response(200, json={"data": []}),
        httpx2.Response(200, json={"data": []}),
    ]
    step = await async_start_flow(hass, "api_key")
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], {"api_key": "api-key-test"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].state is ConfigEntryState.LOADED
    assert set(result["result"].supported_subentry_types) == {
        "conversation",
        "ai_task_data",
        "ai_task_evaluate",
        "stt",
        "tts",
    }
    assert set(plan_entry.supported_subentry_types) == {"conversation", "ai_task_data"}
    assert len(hass.states.async_entity_ids("stt")) == 1
    assert len(hass.states.async_entity_ids("tts")) == 1
    assert (
        transport.await_args.args[0].headers["authorization"] == "Bearer api-key-test"
    )


async def test_duplicate_plan(
    hass: HomeAssistant,
    plan_entry: ConfigEntry,
    signing_key: rsa.RSAPrivateKey,
    transport: AsyncMock,
) -> None:
    """Sign-in with an existing registration must not create a duplicate."""
    step = await async_start_flow(hass, "chatgpt")
    transport.side_effect = _login_responses(step, signing_key)
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [plan_entry]


@pytest.mark.parametrize(
    ("response", "error"),
    [
        pytest.param(
            httpx2.Response(
                200, json={"access_token": "a", "refresh_token": "b", "scope": "openid"}
            ),
            "invalid_auth",
            id="missing-plan-permission",
        ),
        pytest.param(
            httpx2.Response(400, json={"error": "invalid_grant"}),
            "invalid_auth",
            id="invalid-code",
        ),
        pytest.param(httpx2.Response(503), "cannot_connect", id="unavailable"),
        pytest.param(
            httpx2.Response(200, json={}), "cannot_connect", id="malformed-token"
        ),
    ],
)
async def test_token_error(
    hass: HomeAssistant, transport: AsyncMock, response: httpx2.Response, error: str
) -> None:
    """A failed code exchange never reaches the catalog or stores tokens."""
    step = await async_start_flow(hass, "chatgpt")
    transport.side_effect = [response]
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["errors"] == {"base": error}
    transport.assert_awaited_once()
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize(
    "address",
    [
        "http://[",
        "https://example.org/auth/callback",
        "http://localhost:1455/auth/callback",
    ],
)
async def test_wrong_redirect_uri(
    hass: HomeAssistant, transport: AsyncMock, address: str
) -> None:
    """Reject unexpected callback origins even when the code and state are present."""
    step = await async_start_flow(hass, "chatgpt")
    callback = _callback(step)
    callback[CONF_URL] = callback[CONF_URL].replace(
        _params(step)["redirect_uri"], address
    )
    result = await hass.config_entries.flow.async_configure(step["flow_id"], callback)
    assert result["errors"] == {"base": "invalid_auth"}
    transport.assert_not_awaited()


@pytest.mark.parametrize(
    "keys",
    [
        pytest.param(httpx2.Response(503), id="outage"),
        pytest.param(httpx2.Response(200, json=[]), id="bad-jwks"),
        pytest.param(httpx2.Response(200, json={"keys": []}), id="empty-jwks"),
    ],
)
async def test_issuer_unavailable(
    hass: HomeAssistant,
    signing_key: rsa.RSAPrivateKey,
    transport: AsyncMock,
    keys: httpx2.Response,
) -> None:
    """Do not trust the token if its signature cannot be checked."""
    step = await async_start_flow(hass, "chatgpt")
    transport.side_effect = [_login_responses(step, signing_key)[0], keys]
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], _callback(step)
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize(
    ("event_type", "code", "message", "reauth"),
    [
        (
            "response.failed",
            "rate_limit_exceeded",
            "usage is temporarily limited",
            False,
        ),
        (
            "response.failed",
            "subscription_sharing_usage_limit_exceeded",
            "usage is temporarily limited",
            False,
        ),
        (
            "response.failed",
            "subscription_sharing_usage_unavailable",
            "Try again later",
            False,
        ),
        (
            "response.failed",
            "subscription_sharing_invalid_user",
            "Sign in with ChatGPT",
            True,
        ),
        ("error", "rate_limit_exceeded", "usage is temporarily limited", False),
    ],
)
@pytest.mark.usefixtures("plan_entry")
async def test_stream_failure(
    hass: HomeAssistant,
    transport: AsyncMock,
    event_type: str,
    code: str,
    message: str,
    reauth: bool,
) -> None:
    """Apply plan-specific recovery when an HTTP 200 stream ends in an error."""
    error = {"code": code, "message": "Private error detail"}
    event = (
        {"type": event_type, "sequence_number": 0, **error}
        if event_type == "error"
        else {
            "type": event_type,
            "sequence_number": 0,
            "response": {
                "id": "resp_test",
                "object": "response",
                "created_at": 1760000000,
                "output": [],
                "model": MODEL,
                "status": "failed",
                "error": error,
            },
        }
    )
    transport.reset_mock()
    transport.side_effect = [
        httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"event: {event_type}\ndata: {json.dumps(event)}\n\n".encode(),
        )
    ]
    speech = await _assert_conversation_error(hass, transport, reauth=reauth)
    assert message in speech


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (
            400,
            "subscription_sharing_unsupported_capability",
            "Check the selected model",
        ),
        (403, "subscription_sharing_user_not_eligible", "account or workspace"),
        (400, "invalid_request_error", "Check the selected model"),
    ],
)
@pytest.mark.usefixtures("plan_entry")
async def test_plan_request_rejected(
    hass: HomeAssistant,
    transport: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    status: int,
    code: str,
    message: str,
) -> None:
    """Log actionable provider codes without the private response body."""
    caplog.clear()
    transport.reset_mock()
    transport.side_effect = [
        httpx2.Response(
            status, json={"error": {"code": code, "message": "Private error detail"}}
        )
    ]
    speech = await _assert_conversation_error(hass, transport, reauth=False)
    assert message in speech
    assert code in caplog.text
    assert "Private error detail" not in caplog.text
