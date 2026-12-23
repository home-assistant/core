"""Application credentials platform for the GitHub integration."""

from homeassistant.components.application_credentials import (
    DeviceFlowAuthorizationServer,
    DeviceFlowClientCredential,
)
from homeassistant.core import HomeAssistant

from .const import CLIENT_ID


async def async_get_device_flow_authorization_server(
    hass: HomeAssistant,
) -> DeviceFlowAuthorizationServer:
    """Return the GitHub device flow authorization server."""
    return DeviceFlowAuthorizationServer(
        device_authorization_url="https://github.com/login/device/code",
        token_url="https://github.com/login/oauth/access_token",
    )


async def async_get_device_flow_client_credential(
    hass: HomeAssistant,
) -> DeviceFlowClientCredential:
    """Return the public GitHub OAuth app client."""
    return DeviceFlowClientCredential(client_id=CLIENT_ID)
