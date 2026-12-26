"""Utilities for Flume."""

from collections.abc import Mapping
from typing import Any

from aiohttp import ClientError
from pyflumeng import AsyncFlumeClient, AsyncPersonalAuth, Device, FlumeError

from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import BASE_TOKEN_FILENAME

FLUME_ERRORS = (FlumeError, ClientError, OSError)


class InvalidUsername(ConfigEntryError):
    """The username cannot be used in a Flume token filename."""


async def async_create_client(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    *,
    validate: bool = False,
) -> tuple[AsyncFlumeClient, list[Device]]:
    """Authenticate and discover devices."""
    username = data[CONF_USERNAME]
    if any(char in username for char in ("/", "\\", "\0")):
        raise InvalidUsername("Invalid Flume username")
    token_path = hass.config.path(f"{BASE_TOKEN_FILENAME}-{username}")

    auth = AsyncPersonalAuth(
        username,
        data[CONF_PASSWORD],
        data[CONF_CLIENT_ID],
        data[CONF_CLIENT_SECRET],
        flume_token_file=None if validate else token_path,
        http_session=async_get_clientsession(hass),
        recover_invalid_grant=True,
    )
    client = AsyncFlumeClient(auth)
    devices = await client.list_devices()
    if validate and devices:
        await auth.save_token_file(token_path)
    return client, devices
