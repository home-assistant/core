"""Connect ChatGPT accounts to Home Assistant config entries."""

from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from chatgpt_connect import (
    AuthorizationRequest,
    ChatGPTClient,
    ChatGPTError,
    Credentials,
    create_authorization_request,
    list_models,
)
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
    """Return whether this entry uses a ChatGPT plan."""
    return entry.data.get("auth_method") == "chatgpt"


async def async_authorization_request(
    hass: HomeAssistant, entry: OpenAIConfigEntry | None
) -> AuthorizationRequest:
    """Bind sign-in to this installation and reuse the existing registration."""
    if entry is not None:
        return create_authorization_request(
            client_id=entry.data[CONF_CLIENT_ID],
            host_id=entry.data["ext_agent_host_id"],
        )
    host_id = uuid5(UUID(await instance_id.async_get(hass)), DOMAIN)
    return create_authorization_request(host_id=host_id.urn, app_name="Home Assistant")


async def async_chatgpt_client(
    hass: HomeAssistant,
    credentials: Credentials,
    entry: OpenAIConfigEntry | None = None,
) -> ChatGPTClient:
    """Persist rotations only while this client still owns the entry."""
    previous = entry.data if entry else None

    @callback
    def save(updated: Credentials) -> None:
        nonlocal previous
        if entry is None or entry.data is not previous:
            return
        hass.config_entries.async_update_entry(entry, data=updated.to_dict())
        previous = entry.data

    client = ChatGPTClient(
        credentials, http_client=get_async_client(hass), on_update=save
    )
    await hass.async_add_executor_job(client.sdk.platform_headers)
    return client


async def async_chatgpt_models(client: openai.AsyncOpenAI) -> list[SelectOptionDict]:
    """Offer plan models supported by the integration."""
    options = [
        SelectOptionDict(value=model.slug, label=model.display_name)
        for model in await list_models(client)
        if model.slug not in UNSUPPORTED_MODELS
    ]
    if not options:
        raise ChatGPTError
    return options
