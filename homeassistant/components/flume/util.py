"""Utilities for Flume."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from aiohttp import ClientError
from pyflumeng import AsyncPersonalAuth, FlumeError
from pyflumeng.types import FlumeToken

from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

FLUME_ERRORS = (FlumeError, ClientError, OSError)


def create_auth(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    *,
    on_token_change: Callable[[FlumeToken], Awaitable[None]] | None = None,
) -> AsyncPersonalAuth:
    """Create a Flume login, ignoring cached tokens during credential validation."""
    return AsyncPersonalAuth(
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        data[CONF_CLIENT_ID],
        data[CONF_CLIENT_SECRET],
        flume_token=data.get(CONF_TOKEN) if on_token_change else None,
        on_token_change=on_token_change,
        http_session=async_get_clientsession(hass),
        recover_invalid_grant=True,
    )
