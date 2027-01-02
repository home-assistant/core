"""Coordinator for Govee light local."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import override

from govee_local_api import GoveeController, GoveeDevice

from homeassistant.components import network
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_IP_ADDRESS
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    CLEANUP_TIMEOUT,
    CLEANUP_WAIT_TIMEOUT,
    CONF_DISCOVERY_INTERVAL_DEFAULT,
    CONF_LISTENING_PORT_DEFAULT,
    CONF_MULTICAST_ADDRESS_DEFAULT,
    CONF_TARGET_PORT_DEFAULT,
    DISCOVERY_TIMEOUT,
    DOMAIN,
    REBIND_INTERVAL,
    SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

# A scan ends once no lamp has answered for this long after the first reply.
SCAN_SETTLE_TIME = 1


class NoListeningAddressesError(HomeAssistantError):
    """No enabled network adapter has an IPv4 address to listen on."""


@dataclass
class GoveeLocalData:
    """Coordinator shared by every config entry."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    coordinator: GoveeLocalApiCoordinator | None = None


# Every lamp answers on the same UDP port, so one controller serves every
# config entry rather than being owned by any one of them.
GOVEE_LOCAL_DATA: HassKey[GoveeLocalData] = HassKey(DOMAIN)


@dataclass
class GoveeLocalRuntimeData:
    """Runtime data of a Govee light local config entry."""

    coordinator: GoveeLocalApiCoordinator
    device: GoveeDevice


type GoveeLocalConfigEntry = ConfigEntry[GoveeLocalRuntimeData]


async def async_get_listening_addresses(hass: HomeAssistant) -> list[str]:
    """Get the enabled IPv4 source addresses, with network mask, for Govee local."""
    adapters = await network.async_get_adapters(hass)
    for adapter in adapters:
        _LOGGER.debug(
            "Adapter %s (%s): %s",
            adapter["name"],
            "enabled" if adapter["enabled"] else "disabled",
            [f"{ipv4['address']}/{ipv4['network_prefix']}" for ipv4 in adapter["ipv4"]],
        )
    return sorted(
        {
            f"{ipv4['address']}/{ipv4['network_prefix']}"
            for adapter in adapters
            if adapter["enabled"]
            for ipv4 in adapter["ipv4"]
        }
    )


def log_bound_addresses(controller: GoveeController) -> None:
    """Log the addresses and networks the controller is bound to."""

    _LOGGER.debug(
        "Listening on port %d: %s",
        CONF_LISTENING_PORT_DEFAULT,
        ", ".join(
            f"{address} ({network})" if network else f"{address} (no network mask)"
            for address, network in zip(
                controller.listening_addresses, controller.networks, strict=True
            )
        ),
    )

    # The library already warns per failed bind; keep this at debug for the full picture.
    for address, error in controller.bind_failures:
        _LOGGER.debug("Not listening on %s: %s", address, error.strerror or error)


async def async_cleanup_controller(controller: GoveeController) -> None:
    """Close the controller's sockets and wait for the listening port to be released."""

    cleanup_complete = controller.cleanup(timeout=CLEANUP_TIMEOUT)
    try:
        async with asyncio.timeout(CLEANUP_WAIT_TIMEOUT):
            await cleanup_complete.wait()
    except TimeoutError:
        _LOGGER.warning(
            "Timed out waiting for port %d to be released", CONF_LISTENING_PORT_DEFAULT
        )


async def async_acquire_coordinator(hass: HomeAssistant) -> GoveeLocalApiCoordinator:
    """Return the shared coordinator, starting it for its first user.

    Raises NoListeningAddressesError or OSError if it cannot be started.
    """
    # No await between the lookup and the store, so concurrent callers share it.
    data = hass.data.setdefault(GOVEE_LOCAL_DATA, GoveeLocalData())
    async with data.lock:
        if (coordinator := data.coordinator) is None:
            listening_addresses = await async_get_listening_addresses(hass)
            _LOGGER.debug("Enabled listening addresses: %s", listening_addresses)
            if not listening_addresses:
                raise NoListeningAddressesError
            coordinator = GoveeLocalApiCoordinator(hass, listening_addresses)
            await coordinator.async_start()
            data.coordinator = coordinator
        coordinator.ref_count += 1
        return coordinator


async def async_release_coordinator(
    hass: HomeAssistant, coordinator: GoveeLocalApiCoordinator
) -> None:
    """Release the shared coordinator, stopping it after its last user."""
    data = hass.data[GOVEE_LOCAL_DATA]
    async with data.lock:
        coordinator.ref_count -= 1
        if coordinator.ref_count:
            return
        if data.coordinator is coordinator:
            data.coordinator = None
        await coordinator.async_stop()


class GoveeLocalApiCoordinator(DataUpdateCoordinator[list[GoveeDevice]]):
    """Govee light local coordinator."""

    config_entry: None

    def __init__(self, hass: HomeAssistant, listening_addresses: list[str]) -> None:
        """Initialize my coordinator."""
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=None,  # It is shared between every config entry
            name="GoveeLightLocalApi",
            update_interval=None,  # Set by the entries' polling preference
        )

        self._controller = GoveeController(
            loop=hass.loop,
            logger=_LOGGER,
            listening_addresses=listening_addresses,
            broadcast_address=CONF_MULTICAST_ADDRESS_DEFAULT,
            broadcast_port=CONF_TARGET_PORT_DEFAULT,
            listening_port=CONF_LISTENING_PORT_DEFAULT,
            discovery_enabled=True,
            discovery_interval=CONF_DISCOVERY_INTERVAL_DEFAULT,
            update_enabled=False,
        )
        self._controller.set_device_discovered_callback(self._async_device_discovered)
        self._rebind_lock = asyncio.Lock()
        self._unsub_rebind: CALLBACK_TYPE | None = None
        self._waiters: dict[str, asyncio.Future[GoveeDevice | None]] = {}
        self._scans: set[asyncio.Event] = set()
        self._entries: dict[str, GoveeLocalConfigEntry] = {}
        self.ref_count = 0
        # Set once it lost every endpoint and its entries were sent to reload.
        self._detached = False

    async def async_start(self) -> None:
        """Start the Govee coordinator."""

        try:
            # Home Assistant enumerates adapters once at startup, so an address
            # can be stale by the time we bind it. Keep the adapters that do bind.
            await self._controller.start(require_all=False)
            self._controller.send_update_message()
        except OSError, asyncio.CancelledError:
            await async_cleanup_controller(self._controller)
            raise
        log_bound_addresses(self._controller)
        self._unsub_rebind = async_track_time_interval(
            self.hass,
            self.async_rebind_failed_addresses,
            REBIND_INTERVAL,
            name="Govee light local rebind",
        )
        await self.async_register_shutdown()

    async def async_stop(self) -> None:
        """Stop the controller and wait for its sockets to close."""

        if self._unsub_rebind is not None:
            self._unsub_rebind()
            self._unsub_rebind = None
        await self.async_shutdown()
        # Wait for a running rebind, so cleanup() does not race a bind in flight.
        await self.async_wait_rebind()
        await async_cleanup_controller(self._controller)

    @callback
    def _async_device_discovered(self, device: GoveeDevice, is_new: bool) -> bool:
        """Handle a scan reply; return whether the lamp is to be tracked."""
        for heard in self._scans:
            heard.set()

        fingerprint = device.fingerprint
        probed = False
        for key in (fingerprint, device.ip):
            if (waiter := self._waiters.get(key)) is None:
                continue
            # Resolved by an earlier reply its owner has yet to pick up.
            if not waiter.done():
                waiter.set_result(device)
            probed = probed or key == device.ip

        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, fingerprint
        )
        owner = entry or self._async_get_registry_owner(fingerprint)
        if owner is not None and (owner.source == SOURCE_IGNORE or owner.disabled_by):
            # Left untracked, so it counts as new once that entry is removed.
            self._controller.remove_device(device)
            return False
        if is_new and probed and entry is None:
            # Left untracked, so the address is dequeued once the probe ends.
            return False
        if entry is None or entry.state not in (
            ConfigEntryState.LOADED,
            ConfigEntryState.SETUP_RETRY,
        ):
            return True
        if entry.data[CONF_IP_ADDRESS] != device.ip:
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_IP_ADDRESS: device.ip}
            )
        if is_new and entry.state is ConfigEntryState.SETUP_RETRY:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return True

    @callback
    def _async_get_registry_owner(
        self, fingerprint: str
    ) -> GoveeLocalConfigEntry | None:
        """Return the entry that has the lamp in the device registry, if any."""
        device_registry = dr.async_get(self.hass)
        return next(
            (
                entry
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if device_registry.async_get_device_by_identifier(
                    (DOMAIN, fingerprint), entry.entry_id
                )
            ),
            None,
        )

    async def async_wait_for_device(
        self, fingerprint: str, ip: str | None
    ) -> GoveeDevice | None:
        """Return the lamp once it answers a scan, probing its last known address."""
        if (
            device := self._controller.get_device_by_fingerprint(fingerprint)
        ) is not None:
            return device
        return await self._async_wait_for_reply(fingerprint, ip)

    async def async_probe(self, ip: str) -> GoveeDevice | None:
        """Return the lamp that answers a scan sent to the address."""
        return await self._async_wait_for_reply(ip, ip)

    async def _async_wait_for_reply(
        self, key: str, ip: str | None
    ) -> GoveeDevice | None:
        """Scan, also at the address, and wait for the reply of a lamp or an address."""
        if (pending := self._waiters.get(key)) is not None:
            # Its owner resolves it, with None once it gives up.
            return await asyncio.shield(pending)
        waiter = self._waiters[key] = self.hass.loop.create_future()
        try:
            # The library already scans the address of a lamp it found through the queue.
            if ip is not None and not self._is_manual_address(ip):
                self._controller.add_device_to_discovery_queue(ip)
            # Queueing alone waits for the next discovery interval.
            self._controller.send_discovery_message()
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                # Shielded, so the timeout does not cancel it for those who joined.
                return await asyncio.shield(waiter)
        except TimeoutError:
            # The reply can arrive in the same loop pass as the timeout.
            return waiter.result() if waiter.done() else None
        except OSError:
            return None
        finally:
            del self._waiters[key]
            if not waiter.done():
                waiter.set_result(None)
            # Dequeueing an address also makes the library forget a lamp it
            # found there through the queue, which could be another entry's.
            if ip is not None and not self._is_manual_address(ip):
                self._controller.remove_device_from_discovery_queue(ip)

    def _is_manual_address(self, ip: str) -> bool:
        """Return if the lamp tracked at the address was found through the queue."""
        return (
            device := self._controller.get_device_by_ip(ip)
        ) is not None and device.is_manual

    async def async_scan(self) -> list[GoveeDevice]:
        """Scan and return the answering lamps that have no config entry."""
        started = dt_util.utcnow()
        heard = asyncio.Event()
        self._scans.add(heard)
        try:
            self._controller.send_discovery_message()
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                await heard.wait()
                while heard.is_set():
                    heard.clear()
                    await asyncio.sleep(SCAN_SETTLE_TIME)
        except TimeoutError:
            pass
        finally:
            self._scans.discard(heard)
        configured = {
            entry.unique_id for entry in self.hass.config_entries.async_entries(DOMAIN)
        }
        # A lamp stays tracked after it stops answering, so check it was heard.
        return [
            device
            for device in self._controller.devices
            if device.fingerprint not in configured and device.lastseen >= started
        ]

    @callback
    def remove_device(self, device: GoveeDevice) -> None:
        """Stop tracking a lamp, so its next scan reply is handled as a new one."""
        self._controller.remove_device(device)

    async def turn_on(self, device: GoveeDevice) -> None:
        """Turn on the light."""
        await device.turn_on()

    async def turn_off(self, device: GoveeDevice) -> None:
        """Turn off the light."""
        await device.turn_off()

    async def set_brightness(self, device: GoveeDevice, brightness: int) -> None:
        """Set light brightness."""
        await device.set_brightness(brightness)

    async def set_rgb_color(
        self, device: GoveeDevice, red: int, green: int, blue: int
    ) -> None:
        """Set light RGB color."""
        await device.set_rgb_color(red, green, blue)

    async def set_temperature(self, device: GoveeDevice, temperature: int) -> None:
        """Set light color in kelvin."""
        await device.set_temperature(temperature)

    async def set_scene(self, device: GoveeDevice, scene: str) -> None:
        """Set light scene."""
        await device.set_scene(scene)

    @property
    def devices(self) -> list[GoveeDevice]:
        """Return a list of discovered Govee devices."""

        return self._controller.devices

    async def async_rebind_failed_addresses(self, _now: datetime) -> None:
        """Retry the addresses that did not bind."""
        async with self._rebind_lock:
            # Losing every endpoint is handled by the update, which reloads the entries.
            if not self._controller.bind_failures or not self._controller.protocols:
                return
            if await self._controller.rebind_failed():
                log_bound_addresses(self._controller)

    async def async_wait_rebind(self) -> None:
        """Wait for an in-flight rebind to finish."""
        async with self._rebind_lock:
            pass

    @callback
    def async_add_entry(self, entry: GoveeLocalConfigEntry) -> CALLBACK_TYPE:
        """Take the polling preference of a set up entry into account."""
        self._entries[entry.entry_id] = entry
        self._async_update_polling()
        if self._detached:
            # It finished setting up after the other entries were sent to reload.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)

        @callback
        def remove_entry() -> None:
            del self._entries[entry.entry_id]
            self._async_update_polling()

        return remove_entry

    @callback
    def async_device_updated(self) -> bool:
        """Handle a lamp's status reply; return if every light was updated."""
        if self.last_update_success:
            return False
        # A reply shows the lamps are reachable, also when nothing polls anymore.
        self.async_set_updated_data(self.devices)
        return True

    @callback
    def _async_update_polling(self) -> None:
        """Poll only while a set up lamp's entry has polling enabled."""
        if self._detached:
            return
        polling = not all(
            entry.pref_disable_polling for entry in self._entries.values()
        )
        resume = polling and self.update_interval is None
        self.update_interval = SCAN_INTERVAL if polling else None
        if resume:
            # The base class only schedules for its first listener or after a refresh.
            self.hass.async_create_task(self.async_request_refresh())

    @override
    async def _async_update_data(self) -> list[GoveeDevice]:
        # A controller that lost every endpoint stays inoperative until restarted.
        if not self._controller.protocols:
            # Its entries are already reloading after the first failure.
            if not self._detached:
                self._detached = True
                self.update_interval = None
                # Detached, so the reloading entries start a new coordinator
                # instead of sharing this one again.
                data = self.hass.data[GOVEE_LOCAL_DATA]
                if data.coordinator is self:
                    data.coordinator = None
                for entry_id in list(self._entries):
                    self.hass.config_entries.async_schedule_reload(entry_id)
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="no_live_endpoints"
            )
        self._controller.send_update_message()
        return self.devices
