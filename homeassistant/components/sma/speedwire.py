"""Speedwire multicast telegram support for the SMA Home Manager 2.0."""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import logging
import socket
import struct
from typing import override

from homeassistant.components.network import async_get_enabled_source_ips
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

SPEEDWIRE_MCAST_GROUP = "239.12.255.254"
SPEEDWIRE_PORT = 9522

SPEEDWIRE_MAGIC = b"SMA\x00"
# Offsets of the fixed header fields of an energy meter data telegram.
_OFFSET_LENGTH = 12  # u16 BE: payload length, data ends at this value + 16
_OFFSET_SERIAL = 20  # u32 BE: serial number of the meter / Home Manager
_OFFSET_TIMESTAMP = 24  # u32 BE: milliseconds since device start
_OFFSET_PROTOCOL = 16  # u16 BE: 0x6069 for energy meter / Home Manager data
_OFFSET_RECORDS = 28

_PROTOCOL_EM_DATA = 0x6069  # other SMA devices use e.g. 0x6065 (inverter data)

_TYPE_ACTUAL = 0x04  # record: 4-byte header + u32 value
_TYPE_COUNTER = 0x08  # record: 4-byte header + u64 value (Ws)

# Measurement channel -> (key, divisor). Actual values are scaled by the divisor.
# Power in 0.1 W, voltage/current/frequency in 0.001 units.
_ACTUAL_CHANNELS: dict[int, tuple[str, int]] = {
    1: ("power_import", 10),
    2: ("power_export", 10),
    14: ("frequency", 1000),
}
# Keys are offsets within a phase block (channel = 20 * phase + offset).
_PHASE_CHANNELS: dict[int, tuple[str, int]] = {
    1: ("power_import", 10),
    2: ("power_export", 10),
    11: ("current", 1000),
    12: ("voltage", 1000),
}
# Phase channel blocks are spaced by 20: phase p uses channel 20 * p + offset,
# so L1 = 21/22/31/32, L2 = 41/42/51/52, L3 = 61/62/71/72.
_PHASE_BLOCK_OFFSET = 20
_PHASE_COUNT = 3

_COUNTER_CHANNELS: dict[int, str] = {
    1: "energy_import",
    2: "energy_export",
}
_WS_PER_KWH = 3_600_000


@dataclass(slots=True)
class HomeManagerTelegram:
    """Decoded energy meter / Home Manager data telegram."""

    serial: int
    timestamp: int
    values: dict[str, float] = field(default_factory=dict)


def parse_telegram(data: bytes) -> HomeManagerTelegram | None:
    """Parse a Speedwire energy meter data telegram.

    Returns None if the datagram is not an SMA energy meter telegram.
    Unknown measurement channels are skipped.
    """
    if len(data) < _OFFSET_RECORDS or not data.startswith(SPEEDWIRE_MAGIC):
        return None
    (protocol,) = struct.unpack_from(">H", data, _OFFSET_PROTOCOL)
    if protocol != _PROTOCOL_EM_DATA:
        return None

    (payload_length,) = struct.unpack_from(">H", data, _OFFSET_LENGTH)
    end = min(payload_length + 16, len(data))
    (serial,) = struct.unpack_from(">I", data, _OFFSET_SERIAL)
    (timestamp,) = struct.unpack_from(">I", data, _OFFSET_TIMESTAMP)

    telegram = HomeManagerTelegram(serial=serial, timestamp=timestamp)
    values = telegram.values

    pos = _OFFSET_RECORDS
    while pos + 4 <= end:
        channel, rec_type = struct.unpack_from(">HB", data, pos)
        if rec_type == _TYPE_ACTUAL:
            if pos + 8 > end:
                break
            (raw,) = struct.unpack_from(">I", data, pos + 4)
            _store_actual(values, channel, raw)
            pos += 8
        elif rec_type == _TYPE_COUNTER:
            if pos + 12 > end:
                break
            (raw,) = struct.unpack_from(">Q", data, pos + 4)
            if channel in _COUNTER_CHANNELS:
                values[_COUNTER_CHANNELS[channel]] = raw / _WS_PER_KWH
            pos += 12
        else:
            # Unknown record type: the layout is not known, skip the header block.
            pos += 8

    return telegram


def _store_actual(values: dict[str, float], channel: int, raw: int) -> None:
    """Store an actual-value record in the values dict."""
    if channel in _ACTUAL_CHANNELS:
        key, divisor = _ACTUAL_CHANNELS[channel]
        values[key] = raw / divisor
        return
    for phase in range(1, _PHASE_COUNT + 1):
        base = _PHASE_BLOCK_OFFSET * phase
        for offset, (key, divisor) in _PHASE_CHANNELS.items():
            if channel == base + offset:
                values[f"L{phase}_{key}"] = raw / divisor
                return


class _SpeedwireProtocol(asyncio.DatagramProtocol):
    """Datagram protocol that forwards parsed telegrams to a callback."""

    def __init__(self, callback: Callable[[HomeManagerTelegram], None]) -> None:
        self._callback = callback

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Parse an incoming datagram and forward it."""
        try:
            telegram = parse_telegram(data)
        except struct.error:
            _LOGGER.debug("Malformed Speedwire telegram from %s", addr)
            return
        if telegram is not None:
            self._callback(telegram)


def _create_multicast_socket(source_ips: Iterable[str]) -> socket.socket:
    """Create a UDP socket joined to the Speedwire group on each given IPv4 address.

    Joining with 0.0.0.0 lets the OS pick one interface, so a Home Manager on
    another enabled interface would be missed. Joining on each address covers
    all of them. Raises OSError if no interface accepts the membership.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        _bind_and_join(sock, source_ips)
    except OSError:
        sock.close()
        raise
    sock.setblocking(False)
    return sock


def _bind_and_join(sock: socket.socket, source_ips: Iterable[str]) -> None:
    """Bind the Speedwire port and join the group on each address."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("", SPEEDWIRE_PORT))
    joined = 0
    for ip in source_ips:
        membership = struct.pack(
            "4s4s", socket.inet_aton(SPEEDWIRE_MCAST_GROUP), socket.inet_aton(ip)
        )
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        except OSError:
            _LOGGER.debug("Cannot join Speedwire group on %s", ip)
            continue
        joined += 1
    if joined == 0:
        raise OSError("Cannot join the Speedwire multicast group on any interface")


async def async_listen(
    hass: HomeAssistant,
    callback: Callable[[HomeManagerTelegram], None],
) -> asyncio.DatagramTransport:
    """Start listening for Speedwire telegrams. Caller must close the transport."""
    loop = asyncio.get_running_loop()
    source_ips = await async_get_enabled_source_ips(hass)
    sock = _create_multicast_socket(str(ip) for ip in source_ips if ip.version == 4)
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _SpeedwireProtocol(callback), sock=sock
    )
    return transport


async def async_discover_serials(hass: HomeAssistant, timeout: float) -> set[int]:
    """Listen for energy meter telegrams and return the serials seen."""
    serials: set[int] = set()
    transport = await async_listen(hass, lambda t: serials.add(t.serial))
    try:
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    return serials
