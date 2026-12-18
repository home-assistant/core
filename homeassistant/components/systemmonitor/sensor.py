"""Support for monitoring the local system."""

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
import ipaddress
import logging
import socket
import sys
import time
from typing import Any, Literal, override

from psutil._common import POWER_TIME_UNKNOWN, POWER_TIME_UNLIMITED

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util, slugify

from . import SystemMonitorConfigEntry
from .const import CONF_PROCESS, DOMAIN, NET_IO_TYPES
from .coordinator import SystemMonitorCoordinator
from .util import get_all_disk_mounts, get_all_network_interfaces, read_cpu_temperature

_LOGGER = logging.getLogger(__name__)

CONF_ARG = "arg"


SENSOR_TYPE_NAME = 0
SENSOR_TYPE_UOM = 1
SENSOR_TYPE_ICON = 2
SENSOR_TYPE_DEVICE_CLASS = 3
SENSOR_TYPE_MANDATORY_ARG = 4

SIGNAL_SYSTEMMONITOR_UPDATE = "systemmonitor_update"

BATTERY_REMAIN_UNKNOWNS = (POWER_TIME_UNKNOWN, POWER_TIME_UNLIMITED)

SENSORS_NO_ARG = (
    "battery_empty",
    "battery",
    "last_boot",
    "load_",
    "memory_",
    "processor_use",
    "swap_",
    "memory_pressure_",
    "io_pressure_",
    "cpu_pressure_",
)

SENSORS_WITH_ARG = {
    "disk_": "disk_arguments",
    "fan_speed": "fan_speed_arguments",
    "ipv": "network_arguments",
    "process_num_fds": "processes",
    **dict.fromkeys(NET_IO_TYPES, "network_arguments"),
}

NETWORK_SENSOR_TYPES = (*NET_IO_TYPES, "ipv4_address", "ipv6_address")


@lru_cache
def get_cpu_icon() -> Literal["mdi:cpu-64-bit", "mdi:cpu-32-bit"]:
    """Return cpu icon."""
    if sys.maxsize > 2**32:
        return "mdi:cpu-64-bit"
    return "mdi:cpu-32-bit"


def get_network(entity: SystemMonitorSensor) -> float | None:
    """Return network in and out."""
    counters = entity.coordinator.data.io_counters
    if entity.argument in counters:
        counter = counters[entity.argument][IO_COUNTER[entity.entity_description.key]]
        return round(counter / 1024**2, 1)
    return None


def get_packets(entity: SystemMonitorSensor) -> float | None:
    """Return packets in and out."""
    counters = entity.coordinator.data.io_counters
    if entity.argument in counters:
        return counters[entity.argument][IO_COUNTER[entity.entity_description.key]]
    return None


def get_throughput(entity: SystemMonitorSensor) -> float | None:
    """Return network throughput in and out."""
    counters = entity.coordinator.data.io_counters
    state = None
    if entity.argument in counters:
        counter = counters[entity.argument][IO_COUNTER[entity.entity_description.key]]
        now = time.monotonic()
        if (
            (value := entity.value)
            and (update_time := entity.update_time)
            and value < counter
        ):
            state = round(
                (counter - value) / 1000**2 / (now - update_time),
                3,
            )
        entity.update_time = now
        entity.value = counter
    return state


def get_ip_address(
    entity: SystemMonitorSensor,
) -> str | None:
    """Return network ip address."""
    addresses = entity.coordinator.data.addresses
    if addresses is None:
        return None
    if entity.argument in addresses:
        for addr in addresses[entity.argument]:
            if addr.family == IF_ADDRS_FAMILY[entity.entity_description.key]:
                address = ipaddress.ip_address(addr.address)
                if address.version == 6 and (
                    address.is_link_local or address.is_loopback
                ):
                    continue
                return addr.address
    return None


def get_process_num_fds(entity: SystemMonitorSensor) -> int | None:
    """Return the number of file descriptors opened by the process."""
    process_fds = entity.coordinator.data.process_fds
    return process_fds.get(entity.argument)


def battery_time_ends(entity: SystemMonitorSensor) -> datetime | None:
    """Return when battery runs out, rounded to minute."""
    battery = entity.coordinator.data.battery
    if not battery or battery.secsleft in BATTERY_REMAIN_UNKNOWNS:
        return None

    return (dt_util.utcnow() + timedelta(seconds=battery.secsleft)).replace(
        second=0, microsecond=0
    )


@dataclass(frozen=True, kw_only=True)
class SysMonitorSensorEntityDescription(SensorEntityDescription):
    """Describes System Monitor sensor entities."""

    value_fn: Callable[[SystemMonitorSensor], StateType | datetime]
    add_to_update: Callable[[SystemMonitorSensor], tuple[str, str]]
    none_is_unavailable: bool = False
    mandatory_arg: bool = False
    placeholder: str | None = None


SENSOR_TYPES: dict[str, SysMonitorSensorEntityDescription] = {
    "battery": SysMonitorSensorEntityDescription(
        key="battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: (
                entity.coordinator.data.battery.percent
                if entity.coordinator.data.battery
                else None
            )
        ),
        none_is_unavailable=True,
        add_to_update=lambda entity: ("battery", ""),
    ),
    "battery_empty": SysMonitorSensorEntityDescription(
        key="battery_empty",
        translation_key="battery_empty",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=battery_time_ends,
        none_is_unavailable=True,
        add_to_update=lambda entity: ("battery", ""),
    ),
    "disk_free": SysMonitorSensorEntityDescription(
        key="disk_free",
        translation_key="disk_free",
        placeholder="mount_point",
        native_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: (
                round(
                    entity.coordinator.data.disk_usage[entity.argument].free / 1024**3,
                    1,
                )
                if entity.argument in entity.coordinator.data.disk_usage
                else None
            )
        ),
        none_is_unavailable=True,
        add_to_update=lambda entity: ("disks", entity.argument),
    ),
    "disk_use": SysMonitorSensorEntityDescription(
        key="disk_use",
        translation_key="disk_use",
        placeholder="mount_point",
        native_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: (
                round(
                    entity.coordinator.data.disk_usage[entity.argument].used / 1024**3,
                    1,
                )
                if entity.argument in entity.coordinator.data.disk_usage
                else None
            )
        ),
        none_is_unavailable=True,
        add_to_update=lambda entity: ("disks", entity.argument),
    ),
    "disk_use_percent": SysMonitorSensorEntityDescription(
        key="disk_use_percent",
        translation_key="disk_use_percent",
        placeholder="mount_point",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: (
                entity.coordinator.data.disk_usage[entity.argument].percent
                if entity.argument in entity.coordinator.data.disk_usage
                else None
            )
        ),
        none_is_unavailable=True,
        add_to_update=lambda entity: ("disks", entity.argument),
    ),
    "fan_speed": SysMonitorSensorEntityDescription(
        key="fan_speed",
        translation_key="fan_speed",
        placeholder="fan_name",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: entity.coordinator.data.fan_speed[entity.argument],
        none_is_unavailable=True,
        add_to_update=lambda entity: ("fan_speed", ""),
    ),
    "ipv4_address": SysMonitorSensorEntityDescription(
        key="ipv4_address",
        translation_key="ipv4_address",
        placeholder="ip_address",
        mandatory_arg=True,
        value_fn=get_ip_address,
        add_to_update=lambda entity: ("addresses", ""),
    ),
    "ipv6_address": SysMonitorSensorEntityDescription(
        key="ipv6_address",
        translation_key="ipv6_address",
        placeholder="ip_address",
        mandatory_arg=True,
        value_fn=get_ip_address,
        add_to_update=lambda entity: ("addresses", ""),
    ),
    "last_boot": SysMonitorSensorEntityDescription(
        key="last_boot",
        device_class=SensorDeviceClass.UPTIME,
        value_fn=lambda entity: entity.coordinator.data.boot_time,
        add_to_update=lambda entity: ("boot", ""),
    ),
    "load_1m": SysMonitorSensorEntityDescription(
        key="load_1m",
        translation_key="load_1m",
        icon=get_cpu_icon(),
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: round(entity.coordinator.data.load[0], 2),
        add_to_update=lambda entity: ("load", ""),
    ),
    "load_5m": SysMonitorSensorEntityDescription(
        key="load_5m",
        translation_key="load_5m",
        icon=get_cpu_icon(),
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: round(entity.coordinator.data.load[1], 2),
        add_to_update=lambda entity: ("load", ""),
    ),
    "load_15m": SysMonitorSensorEntityDescription(
        key="load_15m",
        translation_key="load_15m",
        icon=get_cpu_icon(),
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: round(entity.coordinator.data.load[2], 2),
        add_to_update=lambda entity: ("load", ""),
    ),
    "memory_free": SysMonitorSensorEntityDescription(
        key="memory_free",
        translation_key="memory_free",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: round(entity.coordinator.data.memory.available / 1024**2, 1)
        ),
        add_to_update=lambda entity: ("memory", ""),
    ),
    "memory_use": SysMonitorSensorEntityDescription(
        key="memory_use",
        translation_key="memory_use",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: round(
                (
                    entity.coordinator.data.memory.total
                    - entity.coordinator.data.memory.available
                )
                / 1024**2,
                1,
            )
        ),
        add_to_update=lambda entity: ("memory", ""),
    ),
    "memory_use_percent": SysMonitorSensorEntityDescription(
        key="memory_use_percent",
        translation_key="memory_use_percent",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: entity.coordinator.data.memory.percent,
        add_to_update=lambda entity: ("memory", ""),
    ),
    "network_in": SysMonitorSensorEntityDescription(
        key="network_in",
        translation_key="network_in",
        placeholder="interface",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        mandatory_arg=True,
        value_fn=get_network,
        add_to_update=lambda entity: ("io_counters", ""),
    ),
    "network_out": SysMonitorSensorEntityDescription(
        key="network_out",
        translation_key="network_out",
        placeholder="interface",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        mandatory_arg=True,
        value_fn=get_network,
        add_to_update=lambda entity: ("io_counters", ""),
    ),
    "packets_in": SysMonitorSensorEntityDescription(
        key="packets_in",
        translation_key="packets_in",
        placeholder="interface",
        state_class=SensorStateClass.TOTAL_INCREASING,
        mandatory_arg=True,
        value_fn=get_packets,
        add_to_update=lambda entity: ("io_counters", ""),
    ),
    "packets_out": SysMonitorSensorEntityDescription(
        key="packets_out",
        translation_key="packets_out",
        placeholder="interface",
        state_class=SensorStateClass.TOTAL_INCREASING,
        mandatory_arg=True,
        value_fn=get_packets,
        add_to_update=lambda entity: ("io_counters", ""),
    ),
    "process_num_fds": SysMonitorSensorEntityDescription(
        key="process_num_fds",
        translation_key="process_num_fds",
        placeholder="process",
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        mandatory_arg=True,
        value_fn=get_process_num_fds,
        add_to_update=lambda entity: ("processes", ""),
    ),
    "processor_use": SysMonitorSensorEntityDescription(
        key="processor_use",
        translation_key="processor_use",
        native_unit_of_measurement=PERCENTAGE,
        icon=get_cpu_icon(),
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: (
                round(entity.coordinator.data.cpu_percent)
                if entity.coordinator.data.cpu_percent
                else None
            )
        ),
        add_to_update=lambda entity: ("cpu_percent", ""),
    ),
    "processor_temperature": SysMonitorSensorEntityDescription(
        key="processor_temperature",
        translation_key="processor_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=(
            lambda entity: read_cpu_temperature(entity.coordinator.data.temperatures)
        ),
        none_is_unavailable=True,
        add_to_update=lambda entity: ("temperatures", ""),
    ),
    "swap_free": SysMonitorSensorEntityDescription(
        key="swap_free",
        translation_key="swap_free",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: round(entity.coordinator.data.swap.free / 1024**2, 1),
        add_to_update=lambda entity: ("swap", ""),
    ),
    "swap_use": SysMonitorSensorEntityDescription(
        key="swap_use",
        translation_key="swap_use",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: round(entity.coordinator.data.swap.used / 1024**2, 1),
        add_to_update=lambda entity: ("swap", ""),
    ),
    "swap_use_percent": SysMonitorSensorEntityDescription(
        key="swap_use_percent",
        translation_key="swap_use_percent",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: entity.coordinator.data.swap.percent,
        add_to_update=lambda entity: ("swap", ""),
    ),
    "throughput_network_in": SysMonitorSensorEntityDescription(
        key="throughput_network_in",
        translation_key="throughput_network_in",
        placeholder="interface",
        native_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        mandatory_arg=True,
        value_fn=get_throughput,
        add_to_update=lambda entity: ("io_counters", ""),
    ),
    "throughput_network_out": SysMonitorSensorEntityDescription(
        key="throughput_network_out",
        translation_key="throughput_network_out",
        placeholder="interface",
        native_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        mandatory_arg=True,
        value_fn=get_throughput,
        add_to_update=lambda entity: ("io_counters", ""),
    ),
    "memory_pressure_some_avg10": SysMonitorSensorEntityDescription(
        key="memory_pressure_some_avg10",
        translation_key="memory_pressure_some_avg10",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("some", {})
            .get("avg10")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_some_avg60": SysMonitorSensorEntityDescription(
        key="memory_pressure_some_avg60",
        translation_key="memory_pressure_some_avg60",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("some", {})
            .get("avg60")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_some_avg300": SysMonitorSensorEntityDescription(
        key="memory_pressure_some_avg300",
        translation_key="memory_pressure_some_avg300",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("some", {})
            .get("avg300")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_some_total": SysMonitorSensorEntityDescription(
        key="memory_pressure_some_total",
        translation_key="memory_pressure_some_total",
        native_unit_of_measurement=UnitOfTime.MICROSECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("some", {})
            .get("total")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_full_avg10": SysMonitorSensorEntityDescription(
        key="memory_pressure_full_avg10",
        translation_key="memory_pressure_full_avg10",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("full", {})
            .get("avg10")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_full_avg60": SysMonitorSensorEntityDescription(
        key="memory_pressure_full_avg60",
        translation_key="memory_pressure_full_avg60",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("full", {})
            .get("avg60")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_full_avg300": SysMonitorSensorEntityDescription(
        key="memory_pressure_full_avg300",
        translation_key="memory_pressure_full_avg300",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("full", {})
            .get("avg300")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "memory_pressure_full_total": SysMonitorSensorEntityDescription(
        key="memory_pressure_full_total",
        translation_key="memory_pressure_full_total",
        native_unit_of_measurement=UnitOfTime.MICROSECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("memory", {})
            .get("full", {})
            .get("total")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_some_avg10": SysMonitorSensorEntityDescription(
        key="io_pressure_some_avg10",
        translation_key="io_pressure_some_avg10",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("some", {}).get("avg10")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_some_avg60": SysMonitorSensorEntityDescription(
        key="io_pressure_some_avg60",
        translation_key="io_pressure_some_avg60",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("some", {}).get("avg60")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_some_avg300": SysMonitorSensorEntityDescription(
        key="io_pressure_some_avg300",
        translation_key="io_pressure_some_avg300",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("some", {}).get("avg300")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_some_total": SysMonitorSensorEntityDescription(
        key="io_pressure_some_total",
        translation_key="io_pressure_some_total",
        native_unit_of_measurement=UnitOfTime.MICROSECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("some", {}).get("total")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_full_avg10": SysMonitorSensorEntityDescription(
        key="io_pressure_full_avg10",
        translation_key="io_pressure_full_avg10",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("full", {}).get("avg10")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_full_avg60": SysMonitorSensorEntityDescription(
        key="io_pressure_full_avg60",
        translation_key="io_pressure_full_avg60",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("full", {}).get("avg60")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_full_avg300": SysMonitorSensorEntityDescription(
        key="io_pressure_full_avg300",
        translation_key="io_pressure_full_avg300",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("full", {}).get("avg300")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "io_pressure_full_total": SysMonitorSensorEntityDescription(
        key="io_pressure_full_total",
        translation_key="io_pressure_full_total",
        native_unit_of_measurement=UnitOfTime.MICROSECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("io", {}).get("full", {}).get("total")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "cpu_pressure_some_avg10": SysMonitorSensorEntityDescription(
        key="cpu_pressure_some_avg10",
        translation_key="cpu_pressure_some_avg10",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("cpu", {}).get("some", {}).get("avg10")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "cpu_pressure_some_avg60": SysMonitorSensorEntityDescription(
        key="cpu_pressure_some_avg60",
        translation_key="cpu_pressure_some_avg60",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("cpu", {}).get("some", {}).get("avg60")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "cpu_pressure_some_avg300": SysMonitorSensorEntityDescription(
        key="cpu_pressure_some_avg300",
        translation_key="cpu_pressure_some_avg300",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("cpu", {})
            .get("some", {})
            .get("avg300")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
    "cpu_pressure_some_total": SysMonitorSensorEntityDescription(
        key="cpu_pressure_some_total",
        translation_key="cpu_pressure_some_total",
        native_unit_of_measurement=UnitOfTime.MICROSECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda entity: (
            entity.coordinator.data.pressure.get("cpu", {}).get("some", {}).get("total")
        ),
        add_to_update=lambda entity: ("pressure", ""),
    ),
}


def check_legacy_resource(resource: str, resources: set[str]) -> bool:
    """Return True if legacy resource was configured."""
    # This function to check legacy resources can be removed
    # once we are removing the import from YAML
    if resource in resources:
        _LOGGER.debug("Checking %s in %s returns True", resource, ", ".join(resources))
        return True
    _LOGGER.debug("Checking %s in %s returns False", resource, ", ".join(resources))
    return False


IO_COUNTER = {
    "network_in": 1,
    "network_out": 0,
    "packets_in": 3,
    "packets_out": 2,
    "throughput_network_in": 1,
    "throughput_network_out": 0,
}
IF_ADDRS_FAMILY = {
    "ipv4_address": socket.AF_INET,
    "ipv6_address": socket.AF_INET6,
}


def _restore_network_entities(
    coordinator: SystemMonitorCoordinator,
    pending_network: set[str],
    add_entity: Callable[[str, str, list[SystemMonitorSensor]], None],
) -> list[SystemMonitorSensor]:
    """Build sensor entities for newly appeared interfaces that have pending IDs."""
    discovered = (coordinator.data.io_counters or {}).keys() | (
        coordinator.data.addresses or {}
    ).keys()
    new_entities: list[SystemMonitorSensor] = []

    for interface in discovered:
        if interface.startswith("veth"):
            continue
        if not any(
            slugify(f"{_type}_{interface}") in pending_network
            for _type in NETWORK_SENSOR_TYPES
        ):
            continue
        for _type in NETWORK_SENSOR_TYPES:
            add_entity(_type, interface, new_entities)

    # Remove pending networks for entities that we just added.
    pending_network.difference_update({e.unique_id for e in new_entities})
    coordinator.has_pending_network = bool(pending_network)

    return new_entities


async def async_setup_entry(  # noqa: C901
    hass: HomeAssistant,
    entry: SystemMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up System Monitor sensors based on a config entry."""
    entities: list[SystemMonitorSensor] = []
    legacy_resources: set[str] = set(entry.options.get("resources", []))
    loaded_resources: set[str] = set()
    coordinator = entry.runtime_data.coordinator
    psutil_wrapper = entry.runtime_data.psutil_wrapper
    sensor_data = coordinator.data

    def get_arguments() -> dict[str, Any]:
        """Return startup information."""
        return {
            "disk_arguments": get_all_disk_mounts(hass, psutil_wrapper),
            "network_arguments": get_all_network_interfaces(hass, psutil_wrapper),
            "fan_speed_arguments": list(sensor_data.fan_speed),
        }

    cpu_temperature: float | None = None
    with contextlib.suppress(AttributeError):
        cpu_temperature = read_cpu_temperature(sensor_data.temperatures)

    startup_arguments = await hass.async_add_executor_job(get_arguments)
    startup_arguments["cpu_temperature"] = cpu_temperature
    startup_arguments["processes"] = entry.options.get(BINARY_SENSOR_DOMAIN, {}).get(
        CONF_PROCESS, []
    )

    def add_sensor_entity(
        _type: str,
        argument: str,
        target: list[SystemMonitorSensor],
    ) -> None:
        is_enabled = check_legacy_resource(f"{_type}_{argument}", legacy_resources)
        if (_add := slugify(f"{_type}_{argument}")) not in loaded_resources:
            loaded_resources.add(_add)
            target.append(
                SystemMonitorSensor(
                    coordinator,
                    SENSOR_TYPES[_type],
                    entry.entry_id,
                    argument,
                    is_enabled,
                )
            )

    _LOGGER.debug("Setup from options %s", entry.options)
    for _type, sensor_description in SENSOR_TYPES.items():
        for sensor_type, sensor_argument in SENSORS_WITH_ARG.items():
            if _type.startswith(sensor_type):
                for argument in startup_arguments[sensor_argument]:
                    add_sensor_entity(_type, argument, entities)
                continue

        if _type.startswith(SENSORS_NO_ARG):
            if _type.startswith("battery") and coordinator.battery_missing:
                continue
            argument = ""
            is_enabled = check_legacy_resource(f"{_type}_{argument}", legacy_resources)
            loaded_resources.add(slugify(f"{_type}_{argument}"))
            entities.append(
                SystemMonitorSensor(
                    coordinator,
                    sensor_description,
                    entry.entry_id,
                    argument,
                    is_enabled,
                )
            )
            continue

        if _type == "processor_temperature":
            if not startup_arguments["cpu_temperature"]:
                # Don't load processor temperature sensor if we can't read it.
                continue
            argument = ""
            is_enabled = check_legacy_resource(f"{_type}_{argument}", legacy_resources)
            loaded_resources.add(slugify(f"{_type}_{argument}"))
            entities.append(
                SystemMonitorSensor(
                    coordinator,
                    sensor_description,
                    entry.entry_id,
                    argument,
                    is_enabled,
                )
            )
            continue

    # Ensure legacy imported disk_* resources are loaded if they are not part
    # of mount points automatically discovered
    for resource in legacy_resources:
        if resource.startswith("disk_"):
            check_resource = slugify(resource)
            _LOGGER.debug(
                "Check resource %s already loaded in %s",
                check_resource,
                loaded_resources,
            )
            if check_resource not in loaded_resources:
                loaded_resources.add(check_resource)
                split_index = resource.rfind("_")
                _type = resource[:split_index]
                argument = resource[split_index + 1 :]
                _LOGGER.debug("Loading legacy %s with argument %s", _type, argument)
                entities.append(
                    SystemMonitorSensor(
                        coordinator,
                        SENSOR_TYPES[_type],
                        entry.entry_id,
                        argument,
                        True,
                    )
                )

    pending_network: set[str] = set()
    net_prefixes = tuple(f"{_type}_" for _type in NETWORK_SENSOR_TYPES)

    @callback
    def clean_obsolete_entities() -> None:
        """Remove entities which are disabled and not supported from setup."""
        entity_registry = er.async_get(hass)
        entities = entity_registry.entities.get_entries_for_config_entry_id(
            entry.entry_id
        )
        for entity in entities:
            if entity.unique_id not in loaded_resources:
                # We ignore entities that are disabled AND not present on the system
                if entity.disabled is True and (
                    entity_id := entity_registry.async_get_entity_id(
                        SENSOR_DOMAIN, DOMAIN, entity.unique_id
                    )
                ):
                    entity_registry.async_remove(entity_id)
                # Missing enabled entities may appear later, so we monitor them.
                elif (
                    not entity.disabled
                    and entity.domain == SENSOR_DOMAIN
                    and entity.unique_id.startswith(net_prefixes)
                    and not any(
                        entity.unique_id.startswith(f"{_type}_veth")
                        for _type in NETWORK_SENSOR_TYPES
                    )
                ):
                    pending_network.add(entity.unique_id)
                    coordinator.has_pending_network = True

    clean_obsolete_entities()

    async_add_entities(entities)

    remove_network_listener: Callable[[], None] | None = None

    @callback
    def _async_remove_network_listener() -> None:
        nonlocal remove_network_listener
        if remove_network_listener is not None:
            remove_network_listener()
            remove_network_listener = None

    @callback
    def _async_check_new_network_interfaces() -> None:
        """Restore enabled network entities when their interface appears."""
        if new_entities := _restore_network_entities(
            coordinator,
            pending_network,
            add_sensor_entity,
        ):
            async_add_entities(new_entities)
        if not pending_network:
            _async_remove_network_listener()

    if pending_network:
        remove_network_listener = coordinator.async_add_listener(
            _async_check_new_network_interfaces
        )
        entry.async_on_unload(_async_remove_network_listener)


class SystemMonitorSensor(CoordinatorEntity[SystemMonitorCoordinator], SensorEntity):
    """Implementation of a system monitor sensor."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    entity_description: SysMonitorSensorEntityDescription
    argument: str

    def __init__(
        self,
        coordinator: SystemMonitorCoordinator,
        sensor_description: SysMonitorSensorEntityDescription,
        entry_id: str,
        argument: str,
        legacy_enabled: bool = False,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = sensor_description
        if self.entity_description.placeholder:
            self._attr_translation_placeholders = {
                self.entity_description.placeholder: argument
            }
        self._attr_unique_id: str = slugify(f"{sensor_description.key}_{argument}")
        self._attr_entity_registry_enabled_default = legacy_enabled
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, entry_id)},
            manufacturer="System Monitor",
            name="System Monitor",
        )
        self.argument = argument
        self.value: int | None = None
        self.update_time: float | None = None
        self._attr_native_value = self.entity_description.value_fn(self)

    @override
    async def async_added_to_hass(self) -> None:
        """When added to hass."""
        self.coordinator.update_subscribers[
            self.entity_description.add_to_update(self)
        ].add(self._attr_unique_id)
        return await super().async_added_to_hass()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """When removed from hass."""
        self.coordinator.update_subscribers[
            self.entity_description.add_to_update(self)
        ].remove(self._attr_unique_id)
        return await super().async_will_remove_from_hass()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        # Set the native value here so we can use it in available property
        # without having to recalculate it
        self._attr_native_value = self.entity_description.value_fn(self)
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        if self.entity_description.none_is_unavailable:
            return (
                self.coordinator.last_update_success is True
                and self.native_value is not None
            )
        return super().available
