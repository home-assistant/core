"""Ping classes shared between platforms."""

import asyncio
from contextlib import suppress
import logging
import os
import re
import socket
from typing import TYPE_CHECKING, Any, cast

from icmplib import NameLookupError, async_ping

from homeassistant.core import HomeAssistant
from homeassistant.util.network import is_ip_address

from .const import ICMP_TIMEOUT, PING_TIMEOUT

_LOGGER = logging.getLogger(__name__)

PING_MATCHER = re.compile(
    r"(?P<min>\d+.\d+)\/(?P<avg>\d+.\d+)\/(?P<max>\d+.\d+)\/(?P<mdev>\d+.\d+)"
)

PING_MATCHER_BUSYBOX = re.compile(
    r"(?P<min>\d+.\d+)\/(?P<avg>\d+.\d+)\/(?P<max>\d+.\d+)"
)

PING_LOSS_MATCHER = re.compile(r"(?P<loss>\d+(?:\.\d+)?)% packet loss")

WIN32_PING_MATCHER = re.compile(r"(?P<min>\d+)ms.+(?P<max>\d+)ms.+(?P<avg>\d+)ms")


class PingData:
    """The base class for handling the data retrieval."""

    data: dict[str, Any] | None = None
    is_alive: bool = False

    def __init__(self, hass: HomeAssistant, host: str, count: int) -> None:
        """Initialize the data object."""
        self.hass = hass
        self.ip_address = host
        self._count = count


class PingDataICMPLib(PingData):
    """The Class for handling the data retrieval using icmplib."""

    def __init__(
        self, hass: HomeAssistant, host: str, count: int, privileged: bool | None
    ) -> None:
        """Initialize the data object."""
        super().__init__(hass, host, count)
        self._privileged = privileged

    async def _async_resolve(self) -> str:
        """Resolve the host to an IP address without blocking the event loop.

        icmplib only resolves hostnames matching a narrow pattern asynchronously;
        other valid names (for example a trailing-dot FQDN) fall back to a
        blocking getaddrinfo for every packet. Resolving here in the executor
        lets icmplib always work with a plain IP address.
        """
        if is_ip_address(self.ip_address):
            return self.ip_address
        try:
            infos = await self.hass.async_add_executor_job(
                socket.getaddrinfo,
                self.ip_address,
                None,
                socket.AF_UNSPEC,
                socket.SOCK_DGRAM,
            )
        except socket.gaierror as err:
            raise NameLookupError(self.ip_address) from err
        if not infos:
            raise NameLookupError(self.ip_address)
        # Prefer IPv4, matching icmplib's default address family selection.
        for family, _, _, _, sockaddr in infos:
            if family == socket.AF_INET:
                return cast(str, sockaddr[0])
        family, _, _, _, sockaddr = infos[0]
        address = cast(str, sockaddr[0])
        # Link-local IPv6 addresses need their interface zone to be routable.
        if family == socket.AF_INET6 and len(sockaddr) > 3 and sockaddr[3]:
            return f"{address}%{sockaddr[3]}"
        return address

    async def async_update(self) -> None:
        """Retrieve the latest details from the host."""
        _LOGGER.debug("ping address: %s", self.ip_address)
        try:
            address = await self._async_resolve()
            data = await async_ping(
                address,
                count=self._count,
                timeout=ICMP_TIMEOUT,
                privileged=self._privileged,
            )
        except NameLookupError:
            _LOGGER.debug("Error resolving host: %s", self.ip_address)
            self.is_alive = False
            self.data = None
            return

        _LOGGER.debug(
            "async_ping returned: reachable=%s sent=%i received=%s loss=%s",
            data.is_alive,
            data.packets_sent,
            data.packets_received,
            data.packet_loss * 100,
        )

        self.is_alive = data.is_alive
        if not self.is_alive:
            # No replies is still a measurement: report 100% packet loss
            self.data = {"loss": data.packet_loss * 100}
            return

        self.data = {
            "min": data.min_rtt,
            "max": data.max_rtt,
            "avg": data.avg_rtt,
            "jitter": data.jitter,
            "loss": data.packet_loss * 100,
        }


class PingDataSubProcess(PingData):
    """The Class for handling the data retrieval using the ping binary."""

    def __init__(
        self, hass: HomeAssistant, host: str, count: int, privileged: bool | None
    ) -> None:
        """Initialize the data object."""
        super().__init__(hass, host, count)
        self._ping_cmd = [
            "ping",
            "-n",
            "-q",
            "-c",
            str(self._count),
            "-W1",
            self.ip_address,
        ]

    async def async_ping(self) -> dict[str, Any] | None:
        """Send ICMP echo request and return details if success."""
        _LOGGER.debug(
            "Pinging %s with: `%s`", self.ip_address, " ".join(self._ping_cmd)
        )

        pinger = await asyncio.create_subprocess_exec(
            *self._ping_cmd,
            stdin=None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            close_fds=False,  # required for posix_spawn
            # The output is parsed, so force the untranslated C locale
            env={**os.environ, "LC_ALL": "C"},
        )
        try:
            async with asyncio.timeout(self._count + PING_TIMEOUT):
                out_data, out_error = await pinger.communicate()

            if out_data:
                _LOGGER.debug(
                    "Output of command: `%s`, return code: %s:\n%s",
                    " ".join(self._ping_cmd),
                    pinger.returncode,
                    out_data,
                )
            if out_error:
                _LOGGER.debug(
                    "Error of command: `%s`, return code: %s:\n%s",
                    " ".join(self._ping_cmd),
                    pinger.returncode,
                    out_error,
                )

            if pinger.returncode and pinger.returncode > 1:
                # returncode of 1 means the host is unreachable
                _LOGGER.exception(
                    "Error running command: `%s`, return code: %s",
                    " ".join(self._ping_cmd),
                    pinger.returncode,
                )

            # The statistics line is only printed when the host name resolved
            # and the ping ran, so a missing line means no measurement
            loss_match = PING_LOSS_MATCHER.search(str(out_data))
            if loss_match is None:
                _LOGGER.debug("No packet statistics in output of: %s", self.ip_address)
                return None
            loss = float(loss_match["loss"])
            if loss == 100:
                # No replies is still a measurement: report 100% packet loss
                return {"loss": loss}

            if "max/" not in str(out_data):
                match = PING_MATCHER_BUSYBOX.search(
                    str(out_data).rsplit("\n", maxsplit=1)[-1]
                )
                if TYPE_CHECKING:
                    assert match is not None
                rtt_min, rtt_avg, rtt_max = match.groups()
                return {"min": rtt_min, "avg": rtt_avg, "max": rtt_max, "loss": loss}
            match = PING_MATCHER.search(str(out_data).rsplit("\n", maxsplit=1)[-1])
            if TYPE_CHECKING:
                assert match is not None
            rtt_min, rtt_avg, rtt_max, rtt_mdev = match.groups()
        except TimeoutError:
            _LOGGER.debug(
                "Timed out running command: `%s`, after: %s",
                " ".join(self._ping_cmd),
                self._count + PING_TIMEOUT,
            )

            with suppress(TypeError, ProcessLookupError):
                pinger.kill()
            del pinger

            return None
        except AttributeError as err:
            _LOGGER.debug("Error matching ping output: %s", err)
            return None
        return {
            "min": rtt_min,
            "avg": rtt_avg,
            "max": rtt_max,
            "mdev": rtt_mdev,
            "loss": loss,
        }

    async def async_update(self) -> None:
        """Retrieve the latest details from the host."""
        self.data = await self.async_ping()
        self.is_alive = self.data is not None and "avg" in self.data
