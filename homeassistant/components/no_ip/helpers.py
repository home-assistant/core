"""Helpers for the No-IP.com integration."""

import asyncio
import base64

from aiohttp import ClientSession
from aiohttp.hdrs import AUTHORIZATION, USER_AGENT

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import SERVER_SOFTWARE

# We should set a dedicated address for the user agent.
EMAIL = "hello@home-assistant.io"
HA_USER_AGENT = f"{SERVER_SOFTWARE} {EMAIL}"

UPDATE_URL = "https://dynupdate.no-ip.com/nic/update"


class NoIpError(HomeAssistantError):
    """No-IP could not process the update."""


class NoIpRejectedError(NoIpError):
    """No-IP rejected the update and requires user intervention."""


class NoIpAuthError(NoIpRejectedError):
    """No-IP rejected the credentials."""


class NoIpHostError(NoIpRejectedError):
    """The hostname does not exist under the account."""


NO_IP_ERRORS: dict[str, tuple[type[NoIpError], str]] = {
    "nohost": (
        NoIpHostError,
        "Hostname supplied does not exist under specified account",
    ),
    "badauth": (NoIpAuthError, "Invalid username password combination"),
    "badagent": (NoIpRejectedError, "Client disabled"),
    "!donator": (
        NoIpRejectedError,
        "An update request was sent with a feature that is not available",
    ),
    "abuse": (NoIpRejectedError, "Username is blocked due to abuse"),
    "911": (NoIpError, "A fatal error on NO-IP's side such as a database outage"),
}


async def update_no_ip(
    session: ClientSession, domain: str, username: str, password: str, timeout: int
) -> None:
    """Update the No-IP hostname with the current public IP address."""
    auth_str = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {
        AUTHORIZATION: f"Basic {auth_str}",
        USER_AGENT: HA_USER_AGENT,
    }

    async with asyncio.timeout(timeout):
        resp = await session.get(
            UPDATE_URL, params={"hostname": domain}, headers=headers
        )
        body = await resp.text()

    if body.startswith(("good", "nochg")):
        return

    error, message = NO_IP_ERRORS.get(
        body.strip(), (NoIpError, "Unexpected response from NO-IP")
    )
    raise error(message)
