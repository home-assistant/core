"""Services for the Iperf3 integration."""

import asyncio
from enum import StrEnum
from typing import TYPE_CHECKING

import probatio

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

if TYPE_CHECKING:
    from . import Iperf3ConfigEntry


class Iperf3Service(StrEnum):
    """Store keys for Iperf3 services."""

    SPEEDTEST = "speedtest"


class Iperf3ServiceArgument(StrEnum):
    """Store keys for Iperf3 service arguments."""

    HOST = "host"


SERVICE_SCHEMA = probatio.Schema(
    {probatio.Optional(Iperf3ServiceArgument.HOST): cv.string}
)


async def _update(call: ServiceCall) -> None:
    """Service call to manually update the data."""
    hass = call.hass
    called_host = call.data.get(Iperf3ServiceArgument.HOST)
    entries: list[Iperf3ConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)

    updates = [
        entry.runtime_data.async_queue_update()
        for entry in entries
        if called_host is None or called_host == entry.data[CONF_HOST]
    ]
    if not updates:
        return
    # Queued before waiting, and a cancelled caller must not cancel a test
    # that is running in libiperf
    done, _ = await asyncio.wait(updates, return_when=asyncio.FIRST_EXCEPTION)
    # An update is cancelled when its entry unloads, which doesn't fail the call
    for update in done:
        if not update.cancelled():
            update.result()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the services for the Iperf3 integration."""

    hass.services.async_register(
        DOMAIN, Iperf3Service.SPEEDTEST, _update, schema=SERVICE_SCHEMA
    )
