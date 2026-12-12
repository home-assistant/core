"""Services for the Iperf3 integration."""

from enum import StrEnum
from typing import TYPE_CHECKING

import probatio

from homeassistant.config_entries import ConfigEntryState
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


def _update(call: ServiceCall) -> None:
    """Service call to manually update the data."""
    hass = call.hass
    called_host = call.data.get(Iperf3ServiceArgument.HOST)
    entries: list[Iperf3ConfigEntry] = hass.config_entries.async_entries(
        DOMAIN, include_ignore=False, include_disabled=False
    )
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED and (
            not called_host or called_host == entry.data[CONF_HOST]
        ):
            entry.runtime_data.update()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the services for the Iperf3 integration."""

    hass.services.async_register(
        DOMAIN, Iperf3Service.SPEEDTEST, _update, schema=SERVICE_SCHEMA
    )
