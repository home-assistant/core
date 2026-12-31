"""Support for the Dynalite networks."""

from enum import StrEnum
from typing import Any

from dynalite_devices_lib import DynetPacket
from dynalite_devices_lib.opcodes import SyncType
import probatio

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .bridge import DynaliteBridge
from .const import DOMAIN, LOGGER


class DynaliteService(StrEnum):
    """Store keys for Dynalite services."""

    REQUEST_AREA_PRESET = "request_area_preset"
    REQUEST_CHANNEL_LEVEL = "request_channel_level"
    SEND_PACKET = "send_packet"


class DynaliteServiceArgument(StrEnum):
    """Store keys for Dynalite service arguments."""

    HOST = "host"
    AREA = "area"
    CHANNEL = "channel"
    PACKET = "packet"


@callback
def _get_bridges(service_call: ServiceCall) -> list[DynaliteBridge]:
    """Return the bridges to send to: that of the host, or all of them."""
    host = service_call.data.get(DynaliteServiceArgument.HOST, "")
    bridges = [
        entry.runtime_data
        for entry in service_call.hass.config_entries.async_loaded_entries(DOMAIN)
        if not host or entry.runtime_data.host == host
    ]
    if not bridges:
        if host:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="gateway_not_found",
                translation_placeholders={"host": host},
            )
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_gateway_loaded"
        )
    LOGGER.debug("Selected bridges for service call: %s", bridges)
    return bridges


async def _request_area_preset(service_call: ServiceCall) -> None:
    bridges = _get_bridges(service_call)
    data = service_call.data
    for bridge in bridges:
        bridge.dynalite_devices.request_area_preset(
            data[DynaliteServiceArgument.AREA],
            data.get(DynaliteServiceArgument.CHANNEL),
        )


async def _request_channel_level(service_call: ServiceCall) -> None:
    bridges = _get_bridges(service_call)
    data = service_call.data
    for bridge in bridges:
        bridge.dynalite_devices.request_channel_level(
            data[DynaliteServiceArgument.AREA], data[DynaliteServiceArgument.CHANNEL]
        )


def _byte(value: Any) -> int:
    """Validate a byte, rejecting fractions and booleans instead of converting them."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise probatio.Invalid("expected an integer")
    return probatio.Byte()(value)


def _build_packet(raw: list[int]) -> DynetPacket:
    """Check the sync byte and checksum of a packet, adding the checksum if missing."""
    if raw[0] not in (SyncType.LOGICAL.value, SyncType.DEVICE.value):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_packet_sync",
            translation_placeholders={"sync": str(raw[0])},
        )
    checksum = DynetPacket.calc_sum(raw)
    if len(raw) == 8 and raw[7] != checksum:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_packet_checksum",
            translation_placeholders={
                "checksum": str(raw[7]),
                "expected": str(checksum),
            },
        )
    return DynetPacket(msg=[*raw[:7], checksum])


async def _send_packet(service_call: ServiceCall) -> None:
    packet = _build_packet(service_call.data[DynaliteServiceArgument.PACKET])
    for bridge in _get_bridges(service_call):
        bridge.dynalite_devices.write_packet(packet)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the Dynalite platform."""
    hass.services.async_register(
        DOMAIN,
        DynaliteService.REQUEST_AREA_PRESET,
        _request_area_preset,
        probatio.Schema(
            {
                probatio.Optional(DynaliteServiceArgument.HOST): cv.string,
                probatio.Required(DynaliteServiceArgument.AREA): int,
                probatio.Optional(DynaliteServiceArgument.CHANNEL): int,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        DynaliteService.REQUEST_CHANNEL_LEVEL,
        _request_channel_level,
        probatio.Schema(
            {
                probatio.Optional(DynaliteServiceArgument.HOST): cv.string,
                probatio.Required(DynaliteServiceArgument.AREA): int,
                probatio.Required(DynaliteServiceArgument.CHANNEL): int,
            }
        ),
    )

    # Admin only: a raw packet can also carry programming opcodes
    async_register_admin_service(
        hass,
        DOMAIN,
        DynaliteService.SEND_PACKET,
        _send_packet,
        probatio.Schema(
            {
                probatio.Optional(DynaliteServiceArgument.HOST): cv.string,
                probatio.Required(DynaliteServiceArgument.PACKET): probatio.All(
                    [_byte], probatio.Length(min=7, max=8)
                ),
            }
        ),
    )
