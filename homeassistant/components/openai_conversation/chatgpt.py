"""Sign in with ChatGPT for OpenAI Conversation."""

from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid5

from chatgpt_plan_auth import (
    CLIENT_ID_PREFIX,
    PLAN_SCOPE,
    RESOURCE,
    AuthorizationRequest,
    ChatGPTAuth,
    ChatGPTCredentials,
    ChatGPTPlanAuthError,
    ChatGPTPlanAuthFatalError,
    async_exchange_code,
    create_authorization_request,
)
from chatgpt_plan_auth.const import (
    AUTH_METHOD_CHATGPT,
    CONF_AUTH_METHOD,
    CONF_EXT_AGENT_HOST_ID,
    ISSUER,
)
import httpx2
import jwt
import openai

from homeassistant.const import CONF_CLIENT_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import instance_id
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.selector import SelectOptionDict

from .const import DOMAIN, UNSUPPORTED_MODELS

if TYPE_CHECKING:
    from . import OpenAIConfigEntry


def uses_chatgpt(entry: OpenAIConfigEntry) -> bool:
    """Return whether the entry uses a ChatGPT plan."""
    return entry.data.get(CONF_AUTH_METHOD) == AUTH_METHOD_CHATGPT


def is_auth_error(err: openai.OpenAIError | ChatGPTPlanAuthError) -> bool:
    """Distinguish invalid credentials from temporary failures and plan limits."""
    return isinstance(err, (openai.AuthenticationError, ChatGPTPlanAuthFatalError)) or (
        isinstance(err, openai.APIError)
        and err.code == "subscription_sharing_invalid_user"
    )


def _has_plan_access(credentials: ChatGPTCredentials) -> bool:
    """Check the grant before storing or using it."""
    return PLAN_SCOPE in credentials.scopes and all(
        isinstance(value, str) and value
        for value in (
            credentials.access_token,
            credentials.refresh_token,
            credentials.id_token,
        )
    )


async def async_authorization_request(
    hass: HomeAssistant, entry: OpenAIConfigEntry | None
) -> AuthorizationRequest:
    """Bind the browser sign-in to this installation and registration."""
    if entry is not None:
        return create_authorization_request(
            client_id=entry.data[CONF_CLIENT_ID],
            ext_agent_host_id=entry.data[CONF_EXT_AGENT_HOST_ID],
        )
    host_id = uuid5(UUID(await instance_id.async_get(hass)), DOMAIN)
    return create_authorization_request(
        client_id=None, ext_agent_host_id=host_id.urn, agent_name_hint="Home Assistant"
    )


def _check_identity(
    credentials: ChatGPTCredentials, nonce: str, keys: dict[str, object]
) -> None:
    """Verify the ID token with the issuer's signing key before accepting it."""
    token = credentials.id_token
    try:
        kid = jwt.get_unverified_header(token)["kid"]
        key = jwt.PyJWKSet.from_dict(keys)[kid]
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=ISSUER,
            audience=credentials.client_id,
            options={"require": ["exp", "sub", "nonce"]},
        )
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as err:
        raise ChatGPTPlanAuthFatalError from err
    if (
        claims["nonce"] != nonce
        or not claims["sub"]
        or claims["sub"] != credentials.sub
    ):
        raise ChatGPTPlanAuthFatalError


def _parse_callback(
    request: AuthorizationRequest, callback_url: str
) -> tuple[str, str]:
    """Require a single code and client ID bound to this authorization."""
    try:
        url = urlsplit(callback_url.strip())
        params = parse_qs(url.query, keep_blank_values=True)
    except ValueError as err:
        raise ChatGPTPlanAuthFatalError from err
    if (
        url._replace(query="").geturl() != request.redirect_uri
        or params.get("state") != [request.state]
        or "error" in params
        or not params.get("code", [""])[0]
        or any(len(values) != 1 for values in params.values())
    ):
        raise ChatGPTPlanAuthFatalError
    client_id = params.get("client_id", [request.client_id])[0]
    if not client_id.startswith(CLIENT_ID_PREFIX) or (
        not request.registration and client_id != request.client_id
    ):
        raise ChatGPTPlanAuthFatalError

    return params["code"][0], client_id


async def async_sign_in(
    hass: HomeAssistant, request: AuthorizationRequest, callback_url: str
) -> ChatGPTCredentials:
    """Complete PKCE sign-in from the browser's loopback redirect."""
    code, client_id = _parse_callback(request, callback_url)
    client = get_async_client(hass)
    try:
        credentials = await async_exchange_code(
            client,
            code,
            request=request,
            callback_client_id=client_id,
        )
    except (KeyError, TypeError, ValueError) as err:
        raise ChatGPTPlanAuthError from err
    if not _has_plan_access(credentials):
        raise ChatGPTPlanAuthFatalError
    try:
        response = await client.get(f"{ISSUER}/.well-known/jwks.json", timeout=10)
        response.raise_for_status()
        keys = response.json()
    except (httpx2.HTTPError, ValueError) as err:
        raise ChatGPTPlanAuthError from err
    if not isinstance(keys, dict):
        raise ChatGPTPlanAuthError
    await hass.async_add_executor_job(_check_identity, credentials, request.nonce, keys)
    return credentials


async def async_chatgpt_client(
    hass: HomeAssistant,
    credentials: ChatGPTCredentials,
    entry: OpenAIConfigEntry | None = None,
) -> tuple[openai.AsyncOpenAI, ChatGPTAuth]:
    """Share one rotating token provider across inference and the model picker."""
    client = get_async_client(hass)
    previous = entry.data if entry else None

    @callback
    def save(updated: ChatGPTCredentials) -> None:
        nonlocal previous
        if entry is None or entry.data is not previous or not _has_plan_access(updated):
            return
        hass.config_entries.async_update_entry(entry, data=updated.as_entry_data())
        previous = entry.data

    auth = ChatGPTAuth(credentials, client=client, on_update=save)

    async def access_token() -> str:
        try:
            token = await auth.async_get_access_token()
        except (KeyError, TypeError, ValueError) as err:
            raise ChatGPTPlanAuthError from err
        if not _has_plan_access(auth.credentials):
            raise ChatGPTPlanAuthFatalError
        return token

    sdk = openai.AsyncOpenAI(
        api_key=access_token, http_client=client, base_url=RESOURCE, max_retries=0
    )
    await hass.async_add_executor_job(sdk.platform_headers)
    return sdk, auth


async def async_chatgpt_models(client: openai.AsyncOpenAI) -> list[SelectOptionDict]:
    """Read the plan catalog, which uses models/slug instead of data/id."""
    response = await client.models.with_raw_response.list(timeout=10.0)
    try:
        data = response.http_response.json()
    except ValueError as err:
        raise ChatGPTPlanAuthError from err
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        raise ChatGPTPlanAuthError
    options: dict[str, SelectOptionDict] = {}
    for model in models:
        if not isinstance(model, dict) or model.get("visibility") != "list":
            continue
        slug = model.get("slug")
        if (
            not isinstance(slug, str)
            or not slug
            or slug in UNSUPPORTED_MODELS
            or slug in options
        ):
            continue
        options[slug] = SelectOptionDict(
            value=slug, label=model.get("display_name") or slug
        )
    if not options:
        raise ChatGPTPlanAuthError
    return list(options.values())
