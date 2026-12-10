"""Axis network device abstraction."""

from asyncio import timeout
from collections.abc import Mapping
from typing import Any

import axis
from axis.models.basic_device_info import GetAllPropertiesRequest
from axis.models.configuration import Configuration

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import CONF_COMPANION, LOGGER
from ..errors import AuthenticationRequired, CannotConnect


async def get_axis_api(
    hass: HomeAssistant,
    config: Mapping[str, Any],
) -> axis.AxisDevice:
    """Create a Axis device API."""
    session = async_get_clientsession(hass, verify_ssl=False)

    api = axis.AxisDevice(
        Configuration(
            session,
            config[CONF_HOST],
            port=config[CONF_PORT],
            username=config[CONF_USERNAME],
            password=config[CONF_PASSWORD],
            web_proto=config.get(CONF_PROTOCOL, "http"),
            websocket_enabled=True,
        )
    )

    try:
        async with timeout(30):
            await api.vapix.initialize()
            if not has_serial_number(api):
                await verify_credentials(api)

    except axis.Unauthorized as err:
        LOGGER.warning(
            "Connected to device at %s but not registered", config[CONF_HOST]
        )
        raise AuthenticationRequired from err

    except (TimeoutError, axis.RequestError) as err:
        LOGGER.error("Error connecting to the Axis device at %s", config[CONF_HOST])
        raise CannotConnect from err

    except axis.AxisException as err:
        LOGGER.exception("Unknown Axis communication error occurred")
        raise AuthenticationRequired from err

    # Companion devices reject initialization requests with Axis-Orig-Sw
    if CONF_COMPANION in config:
        api.config.is_companion = config[CONF_COMPANION]

    return api


def has_serial_number(api: axis.AxisDevice) -> bool:
    """Return if the device information holding the serial number could be read."""
    vapix = api.vapix
    return bool(
        vapix.basic_device_info.initialized or vapix.params.property_handler.initialized
    )


async def _request_device_information(api: axis.AxisDevice) -> None:
    """Request the device information that needs authentication."""
    try:
        await api.vapix.request(
            "post",
            "/axis-cgi/param.cgi",
            data={"action": "list", "group": "root.Brand"},
        )
    except axis.PathNotFound:
        await api.vapix.api_request(GetAllPropertiesRequest())


async def verify_credentials(api: axis.AxisDevice) -> None:
    """Raise Unauthorized if the device rejects the credentials.

    Some devices answer API discovery without authentication, and the
    library ignores rejected requests to the APIs read after it. Newer
    devices answer with 403 once failed logins trigger brute force protection.
    """
    try:
        await _request_device_information(api)
    except axis.PathNotFound:
        return
    except axis.Forbidden as err:
        raise axis.Unauthorized from err


def is_companion_device(api: axis.AxisDevice) -> bool:
    """Return if device belongs to the AXIS Companion product line."""
    vapix = api.vapix
    handler = (
        vapix.basic_device_info
        if vapix.basic_device_info.initialized
        else vapix.params.brand_handler
    )
    return (item := handler.get("0")) is not None and (
        "Companion" in item.product_full_name
    )
