"""Live bus state shared by the entities of one TIS Control config entry."""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
import logging
import math
from typing import TYPE_CHECKING, Any

from tis_smartbus import Telegram, TISGateway, commands as cmd

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .const import MAX_PARALLEL_READS, POLL_INTERVAL

if TYPE_CHECKING:
    from . import TISConfigEntry

_LOGGER = logging.getLogger(__name__)

type Address = tuple[int, int]


class TISHub:
    """Keep the last known level of every channel and tell entities when it changes.

    Modules announce most changes on the bus themselves (wall switches, panels, other apps), so state is
    pushed. Each module is also read every POLL_INTERVAL so a missed announcement heals itself, and a
    module that stops answering is reported unavailable.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TISConfigEntry,
        gateway: TISGateway,
        devices: list[dict[str, Any]],
    ) -> None:
        """Initialize the hub."""
        self.hass = hass
        self.entry = entry
        self.gateway = gateway
        self.devices = devices
        self.channels: dict[tuple[int, int, int], int] = {}
        # Last non-zero level per channel, whoever set it, so "turn on" restores it.
        self.last_on: dict[tuple[int, int, int], int] = {}
        self.online: dict[Address, bool] = {}
        self._subscribers: dict[Address, list[Callable[[], None]]] = defaultdict(list)
        self._unsubs: list[CALLBACK_TYPE] = []
        self._modules: set[Address] = {(d["subnet"], d["device"]) for d in devices}
        self._read_slots = asyncio.Semaphore(MAX_PARALLEL_READS)
        # Loop time of the last level telegram heard from each module.
        self._heard: dict[Address, float] = {}
        self._scan: asyncio.Task[None] | None = None

    async def async_start(self) -> None:
        """Start listening to the bus, read every module once, then keep reading them."""
        self._unsubs.append(self.gateway.add_listener(self._on_telegram))
        await self._async_scan()
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._start_scan, POLL_INTERVAL, name="TIS Control poll"
            )
        )

    async def async_stop(self) -> None:
        """Stop listening, stop a scan in progress, then close the connection."""
        while self._unsubs:
            self._unsubs.pop()()
        if self._scan is not None:
            self._scan.cancel()
            await asyncio.wait([self._scan])
        await self.gateway.close()

    @callback
    def subscribe(self, address: Address, update: Callable[[], None]) -> CALLBACK_TYPE:
        """Call update whenever the module at address changes."""
        self._subscribers[address].append(update)

        @callback
        def remove() -> None:
            self._subscribers[address].remove(update)

        return remove

    def is_online(self, address: Address) -> bool:
        """Return whether the module answered its last read."""
        return self.online.get(address, False)

    @callback
    def _start_scan(self, _now: datetime | None = None) -> None:
        """Start a scan, unless the previous one is still running.

        A scan of many silent modules can outlast POLL_INTERVAL, and the timer does not wait for it,
        so a running scan makes this tick skip instead of queueing another batch of reads. The scan
        is a task so that async_stop can stop it before the connection closes.
        """
        if self._scan is not None and not self._scan.done():
            _LOGGER.debug("Previous TIS scan still running, skipping this one")
            return
        self._scan = self.entry.async_create_background_task(
            self.hass, self._async_scan(), "TIS Control scan"
        )

    async def _async_scan(self) -> None:
        """Read every module to learn which ones answer."""
        await asyncio.gather(
            *(self._async_check(address) for address in sorted(self._modules))
        )

    async def _async_check(self, address: Address) -> None:
        """Read one module and record whether it answers.

        The library hands each status reply to the bus listeners as it arrives, so _on_telegram has
        already stored the levels, in bus order; this only decides availability, as soon as this
        module's own read ends. A module heard on the bus while its read was pending is online,
        even if the read itself timed out.
        """
        async with self._read_slots:  # a few at a time: each timeout runs from its send
            sent = self.hass.loop.time()
            levels = await self.gateway.read_channels(*address)
        if levels is None and self._heard.get(address, -math.inf) >= sent:
            return
        was_online = self.online.get(address)
        self.online[address] = levels is not None
        if levels is None:
            if was_online is not False:
                _LOGGER.info("TIS module %s.%s is not answering", *address)
                self._notify(address)
            return
        if was_online is False:
            _LOGGER.info("TIS module %s.%s is answering again", *address)
        self._notify(address)

    @callback
    def _on_telegram(self, telegram: Telegram) -> None:
        address = telegram.source
        if address not in self._modules:
            return
        levels = cmd.decode_channel_levels(telegram.opcode, telegram.content)
        if not levels:
            return
        for item in levels:
            self.set_level((*address, item.channel), item.level)
        self._heard[address] = self.hass.loop.time()
        if self.online.get(address) is False:
            _LOGGER.info("TIS module %s.%s is answering again", *address)
        self.online[address] = True
        self._notify(address)

    @callback
    def set_level(self, key: tuple[int, int, int], level: int) -> None:
        """Store a channel level, remembering it when the channel is on."""
        self.channels[key] = level
        if level > 0:
            self.last_on[key] = level

    @callback
    def _notify(self, address: Address) -> None:
        for update in list(self._subscribers.get(address, ())):
            update()
