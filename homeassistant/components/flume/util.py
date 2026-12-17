"""Utilities for Flume."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pyflumeng import Device, FlumeAuthError, FlumeClient, FlumeError, PersonalAuth
from requests import Session
from requests.exceptions import RequestException

from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.json import save_json
from homeassistant.util import raise_if_invalid_filename
from homeassistant.util.json import JsonObjectType, json_loads_object

from .const import BASE_TOKEN_FILENAME

FLUME_ERRORS = (FlumeError, RequestException, HomeAssistantError)


def _load_token(path: str) -> JsonObjectType | None:
    """Load the cached JSON object for PyFlumeNG to validate."""
    try:
        return json_loads_object(Path(path).read_bytes())
    except FileNotFoundError, ValueError:
        return None
    except OSError as err:
        raise HomeAssistantError("Unable to read Flume token") from err


def create_client(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    session: Session,
    *,
    use_saved_token: bool,
) -> tuple[FlumeClient, list[Device]]:
    """Authenticate and discover devices in the executor."""
    username = data[CONF_USERNAME]
    filename = f"{BASE_TOKEN_FILENAME}-{username}"
    try:
        raise_if_invalid_filename(filename)
    except ValueError as err:
        raise FlumeAuthError("Invalid Flume username") from err
    token_path = hass.config.path(filename)
    auth = PersonalAuth(
        username,
        data[CONF_PASSWORD],
        data[CONF_CLIENT_ID],
        data[CONF_CLIENT_SECRET],
        flume_token=_load_token(token_path) if use_saved_token else None,
        http_session=session,
        recover_invalid_grant=True,
        on_token_change=lambda updated: save_json(
            token_path, dict(updated), private=True, atomic_writes=True
        ),
    )
    client = FlumeClient(auth)
    return client, client.list_devices()
