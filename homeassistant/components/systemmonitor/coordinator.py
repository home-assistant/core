"""DataUpdateCoordinators for the System monitor integration."""

from dataclasses import dataclass
from datetime import datetime
import logging
import os
import re
from typing import TYPE_CHECKING, Any, NamedTuple, override

from psutil import Process
from psutil._ntuples import (
    sbattery,
    sdiskpart,
    sdiskusage,
    shwtemp,
    snetio,
    snicaddr,
    sswap,
)
import psutil_home_assistant as ha_psutil

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import DEFAULT_SCAN_INTERVAL
from homeassistant.helpers.update_coordinator import TimestampDataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import CONF_PROCESS, PROCESS_ERRORS
from .util import get_all_pressure_info, is_disk_mount, read_fan_speed

if TYPE_CHECKING:
    from . import SystemMonitorConfigEntry

_LOGGER = logging.getLogger(__name__)

# Docker names the bridge of each network after the network ID
DOCKER_BRIDGE = re.compile(r"br-[0-9a-f]{12}")


@dataclass(frozen=True, kw_only=True, slots=True)
class SensorData:
    """Sensor data."""

    addresses: dict[str, list[snicaddr]] | None
    battery: sbattery | None
    boot_time: datetime
    cpu_percent: float | None
    disk_mounts: set[str]
    disk_usage: dict[str, sdiskusage]
    fan_speed: dict[str, int]
    io_counters: dict[str, snetio]
    load: tuple[float, float, float]
    memory: VirtualMemory
    network_interfaces: set[str]
    pressure: dict[str, Any]
    process_fds: dict[str, int]
    processes: list[Process]
    swap: sswap
    temperatures: dict[str, list[shwtemp]]

    def as_dict(self) -> dict[str, Any]:
        """Return as dict."""
        addresses = None
        if self.addresses:
            addresses = {k: str(v) for k, v in self.addresses.items()}
        disk_usage = None
        if self.disk_usage:
            disk_usage = {k: str(v) for k, v in self.disk_usage.items()}
        fan_speed = None
        if self.fan_speed:
            fan_speed = {k: str(v) for k, v in self.fan_speed.items()}
        io_counters = None
        if self.io_counters:
            io_counters = {k: str(v) for k, v in self.io_counters.items()}
        temperatures = None
        if self.temperatures:
            temperatures = {k: str(v) for k, v in self.temperatures.items()}

        return {
            "addresses": addresses,
            "battery": str(self.battery),
            "boot_time": str(self.boot_time),
            "cpu_percent": str(self.cpu_percent),
            "disk_mounts": sorted(self.disk_mounts),
            "disk_usage": disk_usage,
            "fan_speed": fan_speed,
            "io_counters": io_counters,
            "load": str(self.load),
            "memory": str(self.memory),
            "network_interfaces": sorted(self.network_interfaces),
            "pressure": self.pressure,
            "process_fds": self.process_fds,
            "processes": str(self.processes),
            "swap": str(self.swap),
            "temperatures": temperatures,
        }


class VirtualMemory(NamedTuple):
    """Represents virtual memory.

    psutil defines virtual memory by platform.
    Create our own definition here to be platform independent.
    """

    total: float
    available: float
    percent: float
    used: float
    free: float


class SystemMonitorCoordinator(TimestampDataUpdateCoordinator[SensorData]):
    """A System monitor Data Update Coordinator."""

    config_entry: SystemMonitorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SystemMonitorConfigEntry,
        psutil_wrapper: ha_psutil.PsutilWrapper,
        arguments: list[str],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="System Monitor update coordinator",
            update_interval=DEFAULT_SCAN_INTERVAL,
            always_update=False,
        )
        self._psutil = psutil_wrapper.psutil
        self._arguments = arguments
        self.boot_time: datetime | None = None
        self.battery_missing = False

        self._disk_partitions: set[sdiskpart] = set()
        self._disk_mounts: set[sdiskpart] = set()
        self._unavailable_disks: set[str] = set()
        self._battery_unavailable = False

        self._initial_update: bool = True
        self.update_subscribers: dict[tuple[str, str], set[str]] = (
            self.set_subscribers_tuples(arguments)
        )

    def set_subscribers_tuples(
        self, arguments: list[str]
    ) -> dict[tuple[str, str], set[str]]:
        """Set tuples in subscribers dictionary."""
        _disk_defaults: dict[tuple[str, str], set[str]] = {}
        for argument in arguments:
            _disk_defaults[("disks", argument)] = set()
        return {
            **_disk_defaults,
            ("addresses", ""): set(),
            ("battery", ""): set(),
            ("boot", ""): set(),
            ("cpu_percent", ""): set(),
            ("fan_speed", ""): set(),
            ("io_counters", ""): set(),
            ("load", ""): set(),
            ("memory", ""): set(),
            ("pressure", ""): set(),
            ("processes", ""): set(),
            ("swap", ""): set(),
            ("temperatures", ""): set(),
        }

    @override
    async def _async_update_data(self) -> SensorData:
        """Fetch data."""
        _LOGGER.debug("Update list is: %s", self.update_subscribers)

        _data = await self.hass.async_add_executor_job(self.update_data)

        load: tuple = (None, None, None)
        if self.update_subscribers[("load", "")] or self._initial_update:
            load = os.getloadavg()
            _LOGGER.debug("Load: %s", load)

        cpu_percent: float | None = None
        if self.update_subscribers[("cpu_percent", "")] or self._initial_update:
            cpu_percent = self._psutil.cpu_percent(interval=None)
            _LOGGER.debug("cpu_percent: %s", cpu_percent)

        self._initial_update = False
        # Throughput is a rate over time: when the network counters did not
        # change, the listeners still have to run so the rate drops to 0
        self.always_update = bool(self.update_subscribers[("io_counters", "")])
        return SensorData(
            addresses=_data["addresses"],
            battery=_data["battery"],
            boot_time=_data["boot_time"],
            cpu_percent=cpu_percent,
            disk_mounts=_data["disk_mounts"],
            disk_usage=_data["disks"],
            fan_speed=_data["fan_speed"],
            io_counters=_data["io_counters"],
            load=load,
            memory=_data["memory"],
            network_interfaces=_data["network_interfaces"],
            pressure=_data["pressure"],
            process_fds=_data["process_fds"],
            processes=_data["processes"],
            swap=_data["swap"],
            temperatures=_data["temperatures"],
        )

    def _update_disk_mounts(self) -> set[str]:
        """Update disk mounts and return the mount points.

        Only new partitions are checked, so a mount that does not respond
        is not accessed on every update. A partition that is mounted again
        with another device or file system type counts as new.
        """
        partitions = set(self._psutil.disk_partitions(all=True))
        for part in partitions - self._disk_partitions:
            if is_disk_mount(self._psutil, part):
                self._disk_mounts.add(part)
        self._disk_partitions = partitions
        self._disk_mounts &= partitions
        _LOGGER.debug("disk mounts: %s", self._disk_mounts)
        return {part.mountpoint for part in self._disk_mounts}

    def _update_disks(self, disk_mounts: set[str]) -> dict[str, sdiskusage]:
        """Read the usage of the disks.

        A disk error is logged once, until the disk is available again.
        """
        disks: dict[str, sdiskusage] = {}
        for argument in {*self._arguments, *disk_mounts}:
            if self.update_subscribers.get(("disks", argument)) or self._initial_update:
                try:
                    usage: sdiskusage = self._psutil.disk_usage(argument)
                    _LOGGER.debug("sdiskusagefor %s: %s", argument, usage)
                except PermissionError as err:
                    if argument not in self._unavailable_disks:
                        _LOGGER.info(
                            "No permission to access %s, error %s", argument, err
                        )
                    self._unavailable_disks.add(argument)
                except OSError as err:
                    if argument not in self._unavailable_disks:
                        _LOGGER.info("OS error for %s, error %s", argument, err)
                    self._unavailable_disks.add(argument)
                else:
                    disks[argument] = usage
                    if argument in self._unavailable_disks:
                        _LOGGER.info("Disk %s is available again", argument)
                        self._unavailable_disks.discard(argument)
        return disks

    def update_data(self) -> dict[str, Any]:
        """To be extended by data update coordinators."""
        disk_mounts = self._update_disk_mounts()
        disks = self._update_disks(disk_mounts)

        swap: sswap | None = None
        if self.update_subscribers[("swap", "")] or self._initial_update:
            swap = self._psutil.swap_memory()
            _LOGGER.debug("sswap: %s", swap)

        memory = None
        if self.update_subscribers[("memory", "")] or self._initial_update:
            memory = self._psutil.virtual_memory()
            _LOGGER.debug("memory: %s", memory)
            memory = VirtualMemory(
                memory.total, memory.available, memory.percent, memory.used, memory.free
            )

        # Always read, to find network interfaces that come and go
        addresses: dict[str, list[snicaddr]] = self._psutil.net_if_addrs()
        _LOGGER.debug("ip_addresses: %s", addresses)
        # Don't load docker virtual network interfaces and bridges
        network_interfaces = {
            interface
            for interface in addresses
            if not interface.startswith("veth")
            and not DOCKER_BRIDGE.fullmatch(interface)
        }

        io_counters: dict[str, snetio] = {}
        # Entities of a new network interface are created from this update
        if (
            self.update_subscribers[("io_counters", "")]
            or self._initial_update
            or network_interfaces - self.data.network_interfaces
        ):
            io_counters = self._psutil.net_io_counters(pernic=True) or {}
            _LOGGER.debug("io_counters: %s", io_counters)

        if self._initial_update:
            # Boot time only needs to refresh on first pass
            self.boot_time = dt_util.utc_from_timestamp(
                self._psutil.boot_time(), tz=dt_util.get_default_time_zone()
            )
            _LOGGER.debug("boot time: %s", self.boot_time)

        selected_processes: list[Process] = []
        process_fds: dict[str, int] = {}
        if self.update_subscribers[("processes", "")] or self._initial_update:
            processes = self._psutil.process_iter()
            _LOGGER.debug("processes: %s", processes)
            user_options: list[str] = self.config_entry.options.get(
                BINARY_SENSOR_DOMAIN, {}
            ).get(CONF_PROCESS, [])
            for process in processes:
                try:
                    if (process_name := process.name()) in user_options:
                        selected_processes.append(process)
                        process_fds[process_name] = (
                            process_fds.get(process_name, 0) + process.num_fds()
                        )

                except PROCESS_ERRORS as err:
                    if not hasattr(err, "pid") or not hasattr(err, "name"):
                        _LOGGER.warning(
                            "Failed to load process: %s",
                            str(err),
                        )
                    else:
                        _LOGGER.warning(
                            "Failed to load process with ID: %s, old name: %s",
                            err.pid,
                            err.name,
                        )
                    continue
                except OSError as err:
                    _LOGGER.warning(
                        "OS error getting file descriptor count for process %s: %s",
                        process.pid if hasattr(process, "pid") else "unknown",
                        err,
                    )

        temps: dict[str, list[shwtemp]] = {}
        if self.update_subscribers[("temperatures", "")] or self._initial_update:
            try:
                temps = self._psutil.sensors_temperatures()
                _LOGGER.debug("temps: %s", temps)
            except AttributeError:
                _LOGGER.debug("OS does not provide temperature sensors")

        fan_speed: dict[str, int] = {}
        if self.update_subscribers[("fan_speed", "")] or self._initial_update:
            try:
                fan_sensors = self._psutil.sensors_fans()
                fan_speed = read_fan_speed(fan_sensors)
                _LOGGER.debug("fan_speed: %s", fan_speed)
            except AttributeError:
                _LOGGER.debug("OS does not provide fan sensors")

        battery: sbattery | None = None
        if self.update_subscribers[("battery", "")] or self._initial_update:
            try:
                battery = self._psutil.sensors_battery()
                _LOGGER.debug("battery: %s", battery)
                self.battery_missing = battery is None
            except PermissionError as err:
                if not self._battery_unavailable:
                    _LOGGER.info("OS error when accessing battery sensors: %s", err)
                self._battery_unavailable = True
            except (FileNotFoundError, AttributeError) as err:
                # Without the power supply class in the kernel, or without battery
                # support in psutil, no battery can appear
                _LOGGER.debug("OS does not provide battery sensors: %s", err)
                self.battery_missing = True
            else:
                if self._battery_unavailable and battery is not None:
                    _LOGGER.info("Battery sensors are available again")
                    self._battery_unavailable = False

        pressure: dict[str, Any] = {}
        if self.update_subscribers[("pressure", "")] or self._initial_update:
            pressure = get_all_pressure_info()
            _LOGGER.debug("pressure: %s", pressure)

        return {
            "addresses": addresses,
            "battery": battery,
            "boot_time": self.boot_time,
            "disk_mounts": disk_mounts,
            "disks": disks,
            "fan_speed": fan_speed,
            "io_counters": io_counters,
            "memory": memory,
            "network_interfaces": network_interfaces,
            "pressure": pressure,
            "process_fds": process_fds,
            "processes": selected_processes,
            "swap": swap,
            "temperatures": temps,
        }
