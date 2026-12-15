"""The Nmap Tracker integration."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import Final

import aiooui
from getmac import get_mac_address
from nmap import PortScanner, PortScannerError

from homeassistant.components.device_tracker import (
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EXCLUDE, CONF_HOSTS
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from .const import (
    CONF_HOME_INTERVAL,
    CONF_HOSTS_EXCLUDE,
    CONF_HOSTS_LIST,
    CONF_INTERVAL_SECONDS,
    CONF_MAC_EXCLUDE,
    CONF_OPTIONS,
    DOMAIN,
    NMAP_TRACKER_DATA,
    PLATFORMS,
    TRACKER_SCAN_INTERVAL,
)

type NmapTrackerConfigEntry = ConfigEntry[NmapDeviceScanner]

# Some version of nmap will fail with
# 'Assertion failed: htn.toclock_running == true
# (Target.cc: stopTimeOutClock: 503)\n'
NMAP_TRANSIENT_FAILURE: Final = "Assertion failed: htn.toclock_running == true"
MAX_SCAN_ATTEMPTS: Final = 16


def short_hostname(hostname: str) -> str:
    """Return the first part of the hostname."""
    return hostname.split(".", maxsplit=1)[0]


def human_readable_name(hostname: str, vendor: str, mac_address: str) -> str:
    """Generate a human readable name."""
    if hostname:
        return short_hostname(hostname)
    if vendor:
        return f"{vendor} {mac_address[-8:]}"
    return f"Nmap Tracker {mac_address}"


@dataclass
class NmapDevice:
    """Class for keeping track of an nmap tracked device."""

    mac_address: str
    hostname: str
    name: str
    ipv4: str
    manufacturer: str
    reason: str
    last_update: datetime
    first_offline: datetime | None


class NmapTrackedDevices:
    """Storage class for all nmap trackers."""

    def __init__(self) -> None:
        """Initialize the data."""
        self.tracked: dict[str, NmapDevice] = {}
        self.ipv4_last_mac: dict[str, str] = {}
        self.config_entry_owner: dict[str, str] = {}


_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: NmapTrackerConfigEntry) -> None:
    """Set up Nmap Tracker from a config entry."""
    if (devices := hass.data.get(NMAP_TRACKER_DATA)) is None:
        devices = hass.data[NMAP_TRACKER_DATA] = NmapTrackedDevices()
    scanner = NmapDeviceScanner(hass, entry, devices)
    await scanner.async_setup()
    entry.runtime_data = scanner
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(async_at_started(hass, scanner.async_start))


async def async_unload_entry(
    hass: HomeAssistant, entry: NmapTrackerConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    _async_untrack_devices(hass, entry)


async def async_migrate_entry(
    hass: HomeAssistant, entry: NmapTrackerConfigEntry
) -> None:
    """Migrate config entry."""
    _LOGGER.debug(
        "Migrating configuration from version %s.%s", entry.version, entry.minor_version
    )

    if entry.version == 1:
        new_options = {**entry.options}
        if entry.minor_version < 2:
            new_options[CONF_HOSTS_LIST] = cv.ensure_list_csv(
                new_options.get(CONF_HOSTS, [])
            )
            new_options[CONF_HOSTS_EXCLUDE] = cv.ensure_list_csv(
                new_options.get(CONF_EXCLUDE, [])
            )
            new_options[CONF_MAC_EXCLUDE] = []

    hass.config_entries.async_update_entry(
        entry, options=new_options, minor_version=2, version=1
    )

    _LOGGER.debug(
        "Migration to configuration version %s.%s successful",
        entry.version,
        entry.minor_version,
    )


@callback
def _async_untrack_devices(hass: HomeAssistant, entry: NmapTrackerConfigEntry) -> None:
    """Remove tracking for devices owned by this config entry."""
    devices = hass.data[NMAP_TRACKER_DATA]
    remove_mac_addresses = [
        mac_address
        for mac_address, entry_id in devices.config_entry_owner.items()
        if entry_id == entry.entry_id
    ]
    for mac_address in remove_mac_addresses:
        if device := devices.tracked.pop(mac_address, None):
            devices.ipv4_last_mac.pop(device.ipv4, None)
        del devices.config_entry_owner[mac_address]


def signal_device_update(mac_address) -> str:
    """Signal specific per nmap tracker entry to signal updates in device."""
    return f"{DOMAIN}-device-update-{mac_address}"


class NmapDeviceScanner:
    """Scanner for devices using nmap."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NmapTrackerConfigEntry,
        devices: NmapTrackedDevices,
    ) -> None:
        """Initialize the scanner."""
        self.devices = devices
        self.home_interval = None
        self.consider_home = DEFAULT_CONSIDER_HOME

        self._hass = hass
        self._entry = entry

        self._scan_lock = None
        self._stopping = False
        self._scanner = None

        self._entry_id = entry.entry_id
        self._hosts = None
        self._options = None
        self._exclude = None
        self._mac_exclude = None
        self._scan_interval: timedelta

        self._known_mac_addresses: dict[str, str] = {}
        self._finished_first_scan = False
        self._last_results: list[NmapDevice] = []

    async def async_setup(self):
        """Set up the tracker."""
        config = self._entry.options
        self._scan_interval = timedelta(
            seconds=config.get(CONF_INTERVAL_SECONDS, TRACKER_SCAN_INTERVAL)
        )
        self._hosts = config.get(CONF_HOSTS_LIST, [])
        self._exclude = config.get(CONF_HOSTS_EXCLUDE, [])
        self._mac_exclude = config.get(CONF_MAC_EXCLUDE, [])
        self._options = config[CONF_OPTIONS]
        self.home_interval = timedelta(
            minutes=cv.positive_int(config[CONF_HOME_INTERVAL])
        )
        if config.get(CONF_CONSIDER_HOME):
            self.consider_home = timedelta(
                seconds=cv.positive_float(config[CONF_CONSIDER_HOME])
            )
        self._scan_lock = asyncio.Lock()
        registry = er.async_get(self._hass)
        device_registry = dr.async_get(self._hass)
        for entry in registry.entities.get_entries_for_config_entry_id(self._entry_id):
            if entry.unique_id in self._mac_exclude:
                continue
            # Only set for trackers not added since their device carries the client
            # name, can be removed in HA Core 2027.5
            name = entry.original_name
            if (
                name is None
                and entry.device_id
                and (device := device_registry.async_get(entry.device_id))
            ):
                name = device.name
            self._known_mac_addresses[entry.unique_id] = name

        if not aiooui.is_loaded():
            await aiooui.async_load()

    @property
    def signal_device_new(self) -> str:
        """Signal specific per nmap tracker entry to signal new device."""
        return f"{DOMAIN}-device-new-{self._entry_id}"

    @property
    def signal_device_missing(self) -> str:
        """Signal specific per nmap tracker entry to signal a missing device."""
        return f"{DOMAIN}-device-missing-{self._entry_id}"

    @callback
    def _async_stop(self):
        """Stop the scanner."""
        self._stopping = True

    @callback
    def async_start(self, hass: HomeAssistant) -> None:
        """Start the scanner."""
        self._entry.async_on_unload(self._async_stop)
        self._entry.async_on_unload(
            async_track_time_interval(
                self._hass,
                self._async_scan_devices,
                self._scan_interval,
            )
        )
        hass.async_create_task(self._async_scan_devices())

    def _build_options(self):
        """Build the options and strip out last results that don't need updating."""
        options = self._options
        if self.home_interval:
            boundary = dt_util.now() - self.home_interval
            last_results = [
                device for device in self._last_results if device.last_update > boundary
            ]
            if last_results:
                exclude_hosts = self._exclude + [device.ipv4 for device in last_results]
            else:
                exclude_hosts = self._exclude
        else:
            last_results = []
            exclude_hosts = self._exclude
        if exclude_hosts:
            options += f" --exclude {','.join(exclude_hosts)}"
        # Report reason
        if "--reason" not in options:
            options += " --reason"
        # Report down hosts
        if "-v" not in options:
            options += " -v"
        self._last_results = last_results
        return options

    async def _async_scan_devices(self, *_):
        """Scan devices and dispatch."""
        if self._scan_lock.locked():
            _LOGGER.debug(
                "Nmap scanning is taking longer than the scheduled interval: %s",
                TRACKER_SCAN_INTERVAL,
            )
            return

        async with self._scan_lock:
            try:
                await self._async_run_nmap_scan()
            except PortScannerError as ex:
                _LOGGER.error("Nmap scanning failed: %s", ex)
                if not self._stopping and not self._finished_first_scan:
                    for mac_address in self._known_mac_addresses:
                        self.devices.config_entry_owner.setdefault(
                            mac_address, self._entry_id
                        )
                return

        if not self._stopping and not self._finished_first_scan:
            self._finished_first_scan = True
            await self._async_mark_missing_devices_as_not_home()

    async def _async_mark_missing_devices_as_not_home(self):
        # After all config entries have finished their first
        # scan we mark devices that were not found as not_home
        # from unavailable
        now = dt_util.now()
        for mac_address, original_name in self._known_mac_addresses.items():
            if (
                mac_address in self.devices.tracked
                or self.devices.config_entry_owner.setdefault(
                    mac_address, self._entry_id
                )
                != self._entry_id
            ):
                continue
            self.devices.tracked[mac_address] = NmapDevice(
                mac_address,
                None,
                original_name,
                None,
                aiooui.get_vendor(mac_address),
                "Device not found in initial scan",
                now,
                1,
            )
            async_dispatcher_send(self._hass, self.signal_device_missing, mac_address)

    def _run_nmap_scan(self):
        """Run nmap and return the result."""
        options = self._build_options()
        if not self._scanner:
            self._scanner = PortScanner()
        _LOGGER.debug("Scanning %s with args: %s", self._hosts, options)
        for attempt in range(MAX_SCAN_ATTEMPTS):
            try:
                result = self._scanner.scan(
                    hosts=" ".join(self._hosts),
                    arguments=options,
                    timeout=TRACKER_SCAN_INTERVAL * 10,
                )
                break
            except PortScannerError as ex:
                if attempt < (MAX_SCAN_ATTEMPTS - 1) and NMAP_TRANSIENT_FAILURE in str(
                    ex
                ):
                    _LOGGER.debug("Nmap saw transient error %s", NMAP_TRANSIENT_FAILURE)
                    continue
                raise
        _LOGGER.debug(
            "Finished scanning %s with args: %s",
            self._hosts,
            options,
        )
        return result

    @callback
    def _async_device_offline(self, ipv4: str, reason: str, now: datetime) -> None:
        """Mark an IP offline."""
        if not (formatted_mac := self.devices.ipv4_last_mac.get(ipv4)):
            return
        if not (device := self.devices.tracked.get(formatted_mac)):
            # Device was unloaded
            return
        if not device.first_offline:
            _LOGGER.debug(
                "Setting first_offline for %s (%s) to: %s", ipv4, formatted_mac, now
            )
            device.first_offline = now
            return
        if device.first_offline + self.consider_home > now:
            _LOGGER.debug(
                (
                    "Device %s (%s) has NOT been offline (first offline at: %s) long"
                    " enough to be considered not home: %s"
                ),
                ipv4,
                formatted_mac,
                device.first_offline,
                self.consider_home,
            )
            return
        _LOGGER.debug(
            (
                "Device %s (%s) has been offline (first offline at: %s) long enough to"
                " be considered not home: %s"
            ),
            ipv4,
            formatted_mac,
            device.first_offline,
            self.consider_home,
        )
        device.reason = reason
        async_dispatcher_send(self._hass, signal_device_update(formatted_mac), False)
        del self.devices.ipv4_last_mac[ipv4]

    async def _async_run_nmap_scan(self):
        """Scan the network for devices and dispatch events."""
        result = await self._hass.async_add_executor_job(self._run_nmap_scan)
        if self._stopping:
            return

        devices = self.devices
        entry_id = self._entry_id
        now = dt_util.now()
        for ipv4, info in result["scan"].items():
            status = info["status"]
            reason = status["reason"]
            if status["state"] != "up":
                self._async_device_offline(ipv4, reason, now)
                continue
            # Mac address only returned if nmap ran as root
            mac = info["addresses"].get(
                "mac"
            ) or await self._hass.async_add_executor_job(
                partial(get_mac_address, ip=ipv4)
            )
            if self._stopping:
                return
            if mac is None:
                self._async_device_offline(ipv4, "No MAC address found", now)
                _LOGGER.warning("No MAC address found for %s", ipv4)
                continue

            formatted_mac = format_mac(mac)

            if formatted_mac in self._mac_exclude:
                _LOGGER.debug("MAC address %s is excluded from tracking", formatted_mac)
                continue

            if (
                devices.config_entry_owner.setdefault(formatted_mac, entry_id)
                != entry_id
            ):
                continue

            hostname = info["hostnames"][0]["name"] if info["hostnames"] else ipv4
            vendor = info.get("vendor", {}).get(mac) or aiooui.get_vendor(mac)
            name = human_readable_name(hostname, vendor, mac)
            device = NmapDevice(
                formatted_mac, hostname, name, ipv4, vendor, reason, now, None
            )

            new = formatted_mac not in devices.tracked
            devices.tracked[formatted_mac] = device
            devices.ipv4_last_mac[ipv4] = formatted_mac
            self._last_results.append(device)

            if new:
                async_dispatcher_send(self._hass, self.signal_device_new, formatted_mac)
            else:
                async_dispatcher_send(
                    self._hass, signal_device_update(formatted_mac), True
                )
