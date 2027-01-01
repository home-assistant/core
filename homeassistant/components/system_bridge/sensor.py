"""Support for System Bridge sensors."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Final, cast, override

from systembridgeconnector.models.modules.battery import (
    BatteryInfo,
    BatteryScope,
    BatteryState,
)
from systembridgeconnector.models.modules.cpu import PerCPU
from systembridgeconnector.models.modules.disks import Disk
from systembridgeconnector.models.modules.displays import Display
from systembridgeconnector.models.modules.gpus import GPU
from systembridgeconnector.models.modules.networks import Network, NetworkIO
from systembridgeconnector.models.modules.services import (
    ServiceHealth,
    ServiceItem,
    Services,
)

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CONF_PORT,
    REVOLUTIONS_PER_MINUTE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfDataRate,
    UnitOfElectricPotential,
    UnitOfFrequency,
    UnitOfInformation,
    UnitOfPower,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_platform, entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import SystemBridgeConfigEntry, SystemBridgeDataUpdateCoordinator
from .data import SystemBridgeData
from .entity import SystemBridgeEntity, async_remove_gone_entities

ATTR_AVAILABLE: Final = "available"
ATTR_FILESYSTEM: Final = "filesystem"
ATTR_MOUNT: Final = "mount"
ATTR_SIZE: Final = "size"
ATTR_TYPE: Final = "type"
ATTR_USED: Final = "used"

PIXELS: Final = "px"

PARALLEL_UPDATES = 0

BATTERY_STATE_OPTIONS: Final = [
    state.value for state in BatteryState if state is not BatteryState.UNKNOWN
]
SERVICE_HEALTH_OPTIONS: Final = [health.value for health in ServiceHealth]


@dataclass(frozen=True, kw_only=True)
class SystemBridgeSensorEntityDescription(SensorEntityDescription):
    """Class describing System Bridge sensor entities."""

    value: Callable[[SystemBridgeData], StateType | datetime]


def battery_time_remaining(data: SystemBridgeData) -> datetime | None:
    """Return the battery time remaining."""
    if data.battery and (battery_time := data.battery.time_remaining) is not None:
        return dt_util.utcnow() + timedelta(seconds=battery_time)
    return None


def battery_state(state: BatteryState | None) -> str | None:
    """Return the battery state, or None when it is unknown."""
    if state is None or state == BatteryState.UNKNOWN:
        return None
    return state


def battery_id(battery: BatteryInfo) -> str:
    """Return the ID of a battery that stays the same when it reconnects."""
    # On Linux the name is the kernel's, which can change when a device reconnects
    return battery.serial or battery.name


def with_battery(
    func: Callable[[BatteryInfo], StateType],
) -> Callable[[str, SystemBridgeData], StateType]:
    """Wrap a function to ensure a battery is available."""

    def wrapper(id_: str, data: SystemBridgeData) -> StateType:
        """Wrap a function to ensure a battery is available."""
        if not data.battery:
            return None
        for battery in data.battery.batteries:
            if battery_id(battery) == id_:
                return func(battery)
        return None

    return wrapper


@with_battery
def battery_info_percentage(battery: BatteryInfo) -> float | None:
    """Return the battery level."""
    return battery.percentage


@with_battery
def battery_info_state(battery: BatteryInfo) -> str | None:
    """Return the battery state."""
    return battery_state(battery.state)


def battery_info_sensor_types(
    battery: BatteryInfo,
) -> list[SystemBridgeSensorEntityDescription]:
    """Return the sensor descriptions for a battery."""
    id_ = battery_id(battery)
    placeholders = {"battery": battery.model or battery.name}
    # The main battery sensors already cover the system's own battery
    enabled_default = battery.scope == BatteryScope.DEVICE
    return [
        SystemBridgeSensorEntityDescription(
            key=f"battery_{id_}",
            translation_key="battery_info",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=enabled_default,
            device_class=SensorDeviceClass.BATTERY,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=0,
            value=partial(battery_info_percentage, id_),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"battery_{id_}_state",
            translation_key="battery_info_state",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=enabled_default,
            device_class=SensorDeviceClass.ENUM,
            options=BATTERY_STATE_OPTIONS,
            value=partial(battery_info_state, id_),
        ),
    ]


def cpu_speed(data: SystemBridgeData) -> float | None:
    """Return the CPU speed."""
    if (cpu_frequency := data.cpu.frequency) is not None and (
        cpu_frequency.current
    ) is not None:
        return round(cpu_frequency.current / 1000, 2)
    return None


def with_per_cpu(
    func: Callable[[PerCPU], float | None],
) -> Callable[[int, SystemBridgeData], float | None]:
    """Wrap a function to ensure per CPU data is available."""

    def wrapper(index: int, data: SystemBridgeData) -> float | None:
        """Wrap a function to ensure per CPU data is available."""
        if data.cpu.per_cpu is not None and index < len(data.cpu.per_cpu):
            return func(data.cpu.per_cpu[index])
        return None

    return wrapper


@with_per_cpu
def cpu_power_per_cpu(per_cpu: PerCPU) -> float | None:
    """Return CPU power per CPU."""
    return per_cpu.power


@with_per_cpu
def cpu_usage_per_cpu(per_cpu: PerCPU) -> float | None:
    """Return CPU usage per CPU."""
    return per_cpu.usage


def with_display(
    func: Callable[[Display], StateType],
) -> Callable[[str, SystemBridgeData], StateType]:
    """Wrap a function to ensure a Display is available."""

    def wrapper(display_id: str, data: SystemBridgeData) -> StateType:
        """Wrap a function to ensure a Display is available."""
        for display in data.displays:
            if display.id == display_id:
                return func(display)
        return None

    return wrapper


@with_display
def display_resolution_horizontal(display: Display) -> int | None:
    """Return the Display resolution horizontal."""
    return display.resolution_horizontal


@with_display
def display_resolution_vertical(display: Display) -> int | None:
    """Return the Display resolution vertical."""
    return display.resolution_vertical


@with_display
def display_refresh_rate(display: Display) -> float | None:
    """Return the Display refresh rate."""
    return display.refresh_rate


def display_sensor_types(
    display: Display,
) -> list[SystemBridgeSensorEntityDescription]:
    """Return the sensor descriptions for a display."""
    display_id = display.id
    return [
        SystemBridgeSensorEntityDescription(
            key=f"display_{display_id}_resolution_x",
            translation_key="display_resolution_x",
            translation_placeholders={"display_id": display_id},
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PIXELS,
            value=partial(display_resolution_horizontal, display_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"display_{display_id}_resolution_y",
            translation_key="display_resolution_y",
            translation_placeholders={"display_id": display_id},
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PIXELS,
            value=partial(display_resolution_vertical, display_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"display_{display_id}_refresh_rate",
            translation_key="display_refresh_rate",
            translation_placeholders={"display_id": display_id},
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.HERTZ,
            device_class=SensorDeviceClass.FREQUENCY,
            suggested_display_precision=0,
            value=partial(display_refresh_rate, display_id),
        ),
    ]


def with_gpu(
    func: Callable[[GPU], StateType],
) -> Callable[[str, SystemBridgeData], StateType]:
    """Wrap a function to ensure a GPU is available."""

    def wrapper(gpu_id: str, data: SystemBridgeData) -> StateType:
        """Wrap a function to ensure a GPU is available."""
        for gpu in data.gpus:
            if gpu.id == gpu_id:
                return func(gpu)
        return None

    return wrapper


@with_gpu
def gpu_core_clock_speed(gpu: GPU) -> float | None:
    """Return the GPU core clock speed."""
    return gpu.core_clock


@with_gpu
def gpu_decoder_usage_percentage(gpu: GPU) -> float | None:
    """Return the GPU decoder usage percentage."""
    return gpu.decoder_load


@with_gpu
def gpu_encoder_usage_percentage(gpu: GPU) -> float | None:
    """Return the GPU encoder usage percentage."""
    return gpu.encoder_load


@with_gpu
def gpu_fan_speed(gpu: GPU) -> float | None:
    """Return the GPU fan speed."""
    return gpu.fan_speed


@with_gpu
def gpu_fan_speed_percentage(gpu: GPU) -> float | None:
    """Return the GPU fan speed percentage."""
    return gpu.fan_speed_percent


@with_gpu
def gpu_memory_clock_speed(gpu: GPU) -> float | None:
    """Return the GPU memory clock speed."""
    return gpu.memory_clock


@with_gpu
def gpu_memory_free(gpu: GPU) -> float | None:
    """Return the free GPU memory."""
    return gpu.memory_free


@with_gpu
def gpu_memory_total(gpu: GPU) -> float | None:
    """Return the total GPU memory."""
    return gpu.memory_total


@with_gpu
def gpu_memory_used(gpu: GPU) -> float | None:
    """Return the used GPU memory."""
    return gpu.memory_used


@with_gpu
def gpu_memory_used_percentage(gpu: GPU) -> float | None:
    """Return the used GPU memory percentage."""
    if (gpu.memory_used) is not None and (gpu.memory_total) is not None:
        return round(gpu.memory_used / gpu.memory_total * 100, 2)
    return None


@with_gpu
def gpu_performance_state(gpu: GPU) -> str | None:
    """Return the GPU performance state."""
    return gpu.performance_state


@with_gpu
def gpu_power_limit(gpu: GPU) -> float | None:
    """Return the GPU power limit."""
    return gpu.power_limit


@with_gpu
def gpu_power_usage(gpu: GPU) -> float | None:
    """Return the GPU power usage."""
    return gpu.power_usage


@with_gpu
def gpu_temperature(gpu: GPU) -> float | None:
    """Return the GPU temperature."""
    return gpu.temperature


@with_gpu
def gpu_usage_percentage(gpu: GPU) -> float | None:
    """Return the GPU usage percentage."""
    return gpu.core_load


def gpu_sensor_types(gpu: GPU) -> list[SystemBridgeSensorEntityDescription]:
    """Return the sensor descriptions for a GPU."""
    gpu_id = gpu.id
    placeholders = {"gpu_name": gpu.name}
    return [
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_core_clock_speed",
            translation_key="gpu_core_clock_speed",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
            device_class=SensorDeviceClass.FREQUENCY,
            suggested_display_precision=0,
            value=partial(gpu_core_clock_speed, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_memory_clock_speed",
            translation_key="gpu_memory_clock_speed",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
            device_class=SensorDeviceClass.FREQUENCY,
            suggested_display_precision=0,
            value=partial(gpu_memory_clock_speed, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_memory_free",
            translation_key="gpu_memory_free",
            translation_placeholders=placeholders,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfInformation.MEGABYTES,
            device_class=SensorDeviceClass.DATA_SIZE,
            suggested_display_precision=0,
            value=partial(gpu_memory_free, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_memory_used_percentage",
            translation_key="gpu_memory_used_percentage",
            translation_placeholders=placeholders,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=2,
            value=partial(gpu_memory_used_percentage, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_memory_used",
            translation_key="gpu_memory_used",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfInformation.MEGABYTES,
            device_class=SensorDeviceClass.DATA_SIZE,
            suggested_display_precision=0,
            value=partial(gpu_memory_used, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_memory_total",
            translation_key="gpu_memory_total",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfInformation.MEGABYTES,
            device_class=SensorDeviceClass.DATA_SIZE,
            suggested_display_precision=0,
            value=partial(gpu_memory_total, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_fan_speed",
            translation_key="gpu_fan_speed",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
            value=partial(gpu_fan_speed, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_fan_speed_percentage",
            translation_key="gpu_fan_speed_percentage",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=0,
            value=partial(gpu_fan_speed_percentage, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_power_limit",
            translation_key="gpu_power_limit",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=0,
            value=partial(gpu_power_limit, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_performance_state",
            translation_key="gpu_performance_state",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            value=partial(gpu_performance_state, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_power_usage",
            translation_key="gpu_power_usage",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPower.WATT,
            value=partial(gpu_power_usage, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_temperature",
            translation_key="gpu_temperature",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            suggested_display_precision=2,
            value=partial(gpu_temperature, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_usage_percentage",
            translation_key="gpu_usage_percentage",
            translation_placeholders=placeholders,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=2,
            value=partial(gpu_usage_percentage, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_encoder_usage_percentage",
            translation_key="gpu_encoder_usage_percentage",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=0,
            value=partial(gpu_encoder_usage_percentage, gpu_id),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"gpu_{gpu_id}_decoder_usage_percentage",
            translation_key="gpu_decoder_usage_percentage",
            translation_placeholders=placeholders,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=0,
            value=partial(gpu_decoder_usage_percentage, gpu_id),
        ),
    ]


def memory_free(data: SystemBridgeData) -> int | None:
    """Return the free memory, counting reclaimable cache as free."""
    if data.memory is not None and (virtual := data.memory.virtual) is not None:
        return virtual.available
    return None


def memory_used(data: SystemBridgeData) -> int | None:
    """Return the used memory."""
    if data.memory is not None and (virtual := data.memory.virtual) is not None:
        return virtual.used
    return None


def memory_used_percentage(data: SystemBridgeData) -> float | None:
    """Return the used memory percentage."""
    if data.memory is not None and (virtual := data.memory.virtual) is not None:
        return virtual.percent
    return None


def swap_used(data: SystemBridgeData) -> int | None:
    """Return the used swap."""
    if data.memory is not None and (swap := data.memory.swap) is not None:
        return swap.used
    return None


def swap_used_percentage(data: SystemBridgeData) -> float | None:
    """Return the used swap percentage."""
    if data.memory is not None and (swap := data.memory.swap) is not None:
        return swap.percent
    return None


def partition_usage(mount_point: str, data: SystemBridgeData) -> float | None:
    """Return the used space of the partition mounted at the mount point."""
    for device in disk_devices(data):
        for partition in device.partitions or []:
            if partition.mount_point == mount_point and partition.usage is not None:
                return partition.usage.percent
    return None


def partition_sensor_types(disk: Disk) -> list[SystemBridgeSensorEntityDescription]:
    """Return the space used sensor descriptions for a disk's partitions."""
    return [
        SystemBridgeSensorEntityDescription(
            key=f"filesystem_{partition.mount_point.replace(':', '')}",
            translation_key="space_used",
            translation_placeholders={"partition": partition.mount_point},
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=2,
            value=partial(partition_usage, partition.mount_point),
        )
        for partition in disk.partitions or []
    ]


def disk_read_rate(data: SystemBridgeData) -> float | None:
    """Return the read rate for all disks combined."""
    if data.disks is not None and (io := data.disks.io_counters) is not None:
        return io.read_bytes_rate
    return None


def disk_write_rate(data: SystemBridgeData) -> float | None:
    """Return the write rate for all disks combined."""
    if data.disks is not None and (io := data.disks.io_counters) is not None:
        return io.write_bytes_rate
    return None


def disk_devices(data: SystemBridgeData) -> list[Disk]:
    """Return the disk devices."""
    if data.disks is None:
        return []
    return data.disks.devices


def with_disk(
    func: Callable[[Disk], StateType],
) -> Callable[[str, SystemBridgeData], StateType]:
    """Wrap a function to ensure a disk is available."""

    def wrapper(name: str, data: SystemBridgeData) -> StateType:
        """Wrap a function to ensure a disk is available."""
        for disk in disk_devices(data):
            if disk.name == name:
                return func(disk)
        return None

    return wrapper


@with_disk
def disk_device_read_rate(disk: Disk) -> float | None:
    """Return the disk read rate."""
    if disk.io_counters is not None:
        return disk.io_counters.read_bytes_rate
    return None


@with_disk
def disk_device_write_rate(disk: Disk) -> float | None:
    """Return the disk write rate."""
    if disk.io_counters is not None:
        return disk.io_counters.write_bytes_rate
    return None


def disk_sensor_types(disk: Disk) -> list[SystemBridgeSensorEntityDescription]:
    """Return the sensor descriptions for a disk."""
    if disk.io_counters is None:
        return []
    name = disk.name
    return [
        SystemBridgeSensorEntityDescription(
            key=f"disk_{name}_read_rate",
            translation_key="disk_device_read_rate",
            translation_placeholders={"disk": name},
            entity_registry_enabled_default=False,
            device_class=SensorDeviceClass.DATA_RATE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
            suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
            suggested_display_precision=2,
            value=partial(disk_device_read_rate, name),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"disk_{name}_write_rate",
            translation_key="disk_device_write_rate",
            translation_placeholders={"disk": name},
            entity_registry_enabled_default=False,
            device_class=SensorDeviceClass.DATA_RATE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
            suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
            suggested_display_precision=2,
            value=partial(disk_device_write_rate, name),
        ),
    ]


def network_io(data: SystemBridgeData) -> NetworkIO | None:
    """Return the I/O for all network interfaces combined."""
    if data.networks is not None:
        return data.networks.io
    return None


def network_download_rate(data: SystemBridgeData) -> float | None:
    """Return the download rate for all network interfaces combined."""
    if (io := network_io(data)) is not None:
        return io.bytes_recv_rate
    return None


def network_upload_rate(data: SystemBridgeData) -> float | None:
    """Return the upload rate for all network interfaces combined."""
    if (io := network_io(data)) is not None:
        return io.bytes_sent_rate
    return None


def network_interfaces(data: SystemBridgeData) -> list[Network]:
    """Return the network interfaces, leaving out loopback interfaces."""
    if data.networks is None or data.networks.networks is None:
        return []
    return [
        interface
        for interface in data.networks.networks
        if interface.name is not None
        and not (
            interface.stats is not None
            and interface.stats.flags is not None
            and "loopback" in interface.stats.flags
        )
    ]


def with_network_interface(
    func: Callable[[Network], StateType],
) -> Callable[[str, SystemBridgeData], StateType]:
    """Wrap a function to ensure a network interface is available."""

    def wrapper(name: str, data: SystemBridgeData) -> StateType:
        """Wrap a function to ensure a network interface is available."""
        for interface in network_interfaces(data):
            if interface.name == name:
                return func(interface)
        return None

    return wrapper


@with_network_interface
def network_interface_download_rate(interface: Network) -> float | None:
    """Return the network interface download rate."""
    if interface.io is not None:
        return interface.io.bytes_recv_rate
    return None


@with_network_interface
def network_interface_upload_rate(interface: Network) -> float | None:
    """Return the network interface upload rate."""
    if interface.io is not None:
        return interface.io.bytes_sent_rate
    return None


@with_network_interface
def network_interface_ssid(interface: Network) -> str | None:
    """Return the SSID the network interface is connected to."""
    if interface.wifi is not None:
        return interface.wifi.ssid
    return None


@with_network_interface
def network_interface_signal_strength(interface: Network) -> int | None:
    """Return the network interface Wi-Fi signal strength."""
    if interface.wifi is not None:
        return interface.wifi.signal
    return None


@with_network_interface
def network_interface_link_rate(interface: Network) -> float | None:
    """Return the network interface Wi-Fi link rate."""
    if interface.wifi is not None:
        return interface.wifi.link_rate
    return None


def network_interface_sensor_types(
    interface: Network,
) -> list[SystemBridgeSensorEntityDescription]:
    """Return the sensor descriptions for a network interface."""
    name = cast(str, interface.name)
    descriptions = [
        SystemBridgeSensorEntityDescription(
            key=f"network_{name}_download_rate",
            translation_key="network_interface_download_rate",
            translation_placeholders={"interface": name},
            entity_registry_enabled_default=False,
            device_class=SensorDeviceClass.DATA_RATE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
            suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            suggested_display_precision=2,
            value=partial(network_interface_download_rate, name),
        ),
        SystemBridgeSensorEntityDescription(
            key=f"network_{name}_upload_rate",
            translation_key="network_interface_upload_rate",
            translation_placeholders={"interface": name},
            entity_registry_enabled_default=False,
            device_class=SensorDeviceClass.DATA_RATE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
            suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            suggested_display_precision=2,
            value=partial(network_interface_upload_rate, name),
        ),
    ]
    if interface.wifi is not None:
        descriptions.extend(
            [
                SystemBridgeSensorEntityDescription(
                    key=f"network_{name}_ssid",
                    translation_key="network_interface_ssid",
                    translation_placeholders={"interface": name},
                    value=partial(network_interface_ssid, name),
                ),
                SystemBridgeSensorEntityDescription(
                    key=f"network_{name}_signal_strength",
                    translation_key="network_interface_signal_strength",
                    translation_placeholders={"interface": name},
                    entity_category=EntityCategory.DIAGNOSTIC,
                    device_class=SensorDeviceClass.SIGNAL_STRENGTH,
                    state_class=SensorStateClass.MEASUREMENT,
                    native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                    value=partial(network_interface_signal_strength, name),
                ),
                SystemBridgeSensorEntityDescription(
                    key=f"network_{name}_link_rate",
                    translation_key="network_interface_link_rate",
                    translation_placeholders={"interface": name},
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                    device_class=SensorDeviceClass.DATA_RATE,
                    state_class=SensorStateClass.MEASUREMENT,
                    native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
                    suggested_display_precision=0,
                    value=partial(network_interface_link_rate, name),
                ),
            ]
        )
    return descriptions


BASE_SENSOR_TYPES: tuple[SystemBridgeSensorEntityDescription, ...] = (
    SystemBridgeSensorEntityDescription(
        key="boot_time",
        translation_key="boot_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda data: (
            datetime.fromtimestamp(data.system.boot_time, tz=UTC)
            if data.system
            else None
        ),
    ),
    SystemBridgeSensorEntityDescription(
        key="cpu_power_package",
        translation_key="cpu_power_package",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda data: data.cpu.power,
    ),
    SystemBridgeSensorEntityDescription(
        key="cpu_speed",
        translation_key="cpu_speed",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfFrequency.GIGAHERTZ,
        device_class=SensorDeviceClass.FREQUENCY,
        suggested_display_precision=2,
        value=cpu_speed,
    ),
    SystemBridgeSensorEntityDescription(
        key="cpu_temperature",
        translation_key="cpu_temperature",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=2,
        value=lambda data: data.cpu.temperature,
    ),
    SystemBridgeSensorEntityDescription(
        key="cpu_voltage",
        translation_key="cpu_voltage",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=2,
        value=lambda data: data.cpu.voltage,
    ),
    SystemBridgeSensorEntityDescription(
        key="disk_read_rate",
        translation_key="disk_read_rate",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        value=disk_read_rate,
    ),
    SystemBridgeSensorEntityDescription(
        key="disk_write_rate",
        translation_key="disk_write_rate",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        value=disk_write_rate,
    ),
    SystemBridgeSensorEntityDescription(
        key="idle_time",
        translation_key="idle_time",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value=lambda data: data.system.idle_time if data.system else None,
    ),
    SystemBridgeSensorEntityDescription(
        key="kernel",
        translation_key="kernel",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda data: data.system.platform if data.system else None,
    ),
    SystemBridgeSensorEntityDescription(
        key="memory_free",
        translation_key="memory_free",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        suggested_display_precision=2,
        value=memory_free,
    ),
    SystemBridgeSensorEntityDescription(
        key="memory_used_percentage",
        translation_key="memory_used_percentage",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=2,
        value=memory_used_percentage,
    ),
    SystemBridgeSensorEntityDescription(
        key="memory_used",
        translation_key="memory_used",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        suggested_display_precision=2,
        value=memory_used,
    ),
    SystemBridgeSensorEntityDescription(
        key="swap_used_percentage",
        translation_key="swap_used_percentage",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=2,
        value=swap_used_percentage,
    ),
    SystemBridgeSensorEntityDescription(
        key="swap_used",
        translation_key="swap_used",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        suggested_display_precision=2,
        value=swap_used,
    ),
    SystemBridgeSensorEntityDescription(
        key="network_download_rate",
        translation_key="network_download_rate",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        value=network_download_rate,
    ),
    SystemBridgeSensorEntityDescription(
        key="network_upload_rate",
        translation_key="network_upload_rate",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        value=network_upload_rate,
    ),
    SystemBridgeSensorEntityDescription(
        key="os",
        translation_key="os",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda data: (
            f"{data.system.platform} {data.system.platform_version}"
            if data.system
            else None
        ),
    ),
    SystemBridgeSensorEntityDescription(
        key="processes_count",
        translation_key="processes",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda data: len(data.processes),
    ),
    SystemBridgeSensorEntityDescription(
        key="processes_load",
        translation_key="load",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=1,
        value=lambda data: data.cpu.usage,
    ),
    SystemBridgeSensorEntityDescription(
        key="power_usage",
        translation_key="power_usage",
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=2,
        value=lambda data: data.system.power_usage if data.system else None,
    ),
    SystemBridgeSensorEntityDescription(
        key="version",
        translation_key="version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda data: data.system.version if data.system else None,
    ),
    SystemBridgeSensorEntityDescription(
        key="version_latest",
        translation_key="version_latest",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda data: data.system.version_latest if data.system else None,
    ),
)

LOAD_AVERAGE_SENSOR_TYPES: tuple[SystemBridgeSensorEntityDescription, ...] = (
    SystemBridgeSensorEntityDescription(
        key="load_average",
        translation_key="load_average",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda data: data.cpu.load_average,
    ),
    SystemBridgeSensorEntityDescription(
        key="load_average_5",
        translation_key="load_average_5",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda data: data.cpu.load_average_5,
    ),
    SystemBridgeSensorEntityDescription(
        key="load_average_15",
        translation_key="load_average_15",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda data: data.cpu.load_average_15,
    ),
)

BATTERY_SENSOR_TYPES: tuple[SystemBridgeSensorEntityDescription, ...] = (
    SystemBridgeSensorEntityDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=2,
        value=lambda data: data.battery.percentage if data.battery else None,
    ),
    SystemBridgeSensorEntityDescription(
        key="battery_time_remaining",
        translation_key="battery_time_remaining",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=battery_time_remaining,
    ),
    SystemBridgeSensorEntityDescription(
        key="battery_state",
        translation_key="battery_state",
        device_class=SensorDeviceClass.ENUM,
        options=BATTERY_STATE_OPTIONS,
        value=lambda data: battery_state(data.battery.state if data.battery else None),
    ),
    SystemBridgeSensorEntityDescription(
        key="battery_power",
        translation_key="battery_power",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=2,
        value=lambda data: data.battery.power if data.battery else None,
    ),
    SystemBridgeSensorEntityDescription(
        key="battery_voltage",
        translation_key="battery_voltage",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=2,
        value=lambda data: data.battery.voltage if data.battery else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SystemBridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up System Bridge sensor based on a config entry."""
    coordinator = entry.runtime_data

    entities = [
        SystemBridgeSensor(coordinator, description, entry.data[CONF_PORT])
        for description in BASE_SENSOR_TYPES
    ]

    if (
        coordinator.data.battery
        and coordinator.data.battery.percentage is not None
        and coordinator.data.battery.percentage > -1
    ):
        entities.extend(
            SystemBridgeSensor(coordinator, description, entry.data[CONF_PORT])
            for description in BATTERY_SENSOR_TYPES
        )

    if coordinator.data.cpu.load_average is not None:
        entities.extend(
            SystemBridgeSensor(coordinator, description, entry.data[CONF_PORT])
            for description in LOAD_AVERAGE_SENSOR_TYPES
        )

    entities.append(
        SystemBridgeSensor(
            coordinator,
            SystemBridgeSensorEntityDescription(
                key="displays_connected",
                translation_key="displays_connected",
                state_class=SensorStateClass.MEASUREMENT,
                value=lambda data: len(data.displays) if data.displays else None,
            ),
            entry.data[CONF_PORT],
        )
    )

    if coordinator.data.cpu.per_cpu is not None:
        for cpu in coordinator.data.cpu.per_cpu:
            entities.extend(
                [
                    SystemBridgeSensor(
                        coordinator,
                        SystemBridgeSensorEntityDescription(
                            key=f"processes_load_cpu_{cpu.id}",
                            translation_key="processes_load_cpu",
                            translation_placeholders={"cpu_id": str(cpu.id)},
                            entity_registry_enabled_default=False,
                            state_class=SensorStateClass.MEASUREMENT,
                            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
                            suggested_display_precision=2,
                            value=partial(cpu_usage_per_cpu, cpu.id),
                        ),
                        entry.data[CONF_PORT],
                    ),
                    SystemBridgeSensor(
                        coordinator,
                        SystemBridgeSensorEntityDescription(
                            key=f"cpu_power_core_{cpu.id}",
                            translation_key="cpu_power_core",
                            translation_placeholders={"cpu_id": str(cpu.id)},
                            entity_registry_enabled_default=False,
                            device_class=SensorDeviceClass.POWER,
                            native_unit_of_measurement=UnitOfPower.WATT,
                            state_class=SensorStateClass.MEASUREMENT,
                            suggested_display_precision=2,
                            value=partial(cpu_power_per_cpu, cpu.id),
                        ),
                        entry.data[CONF_PORT],
                    ),
                ]
            )

    async_add_entities(entities)

    known_dynamic_sensors: set[str] = set()
    checked_displays: int | None = None

    @callback
    def _async_update_dynamic_sensors() -> None:
        """Add sensors for disks, displays, GPUs and interfaces, removing gone ones."""
        nonlocal checked_displays
        data = coordinator.data
        disk_descriptions = [
            description
            for disk in disk_devices(data)
            for description in (
                *disk_sensor_types(disk),
                *partition_sensor_types(disk),
            )
        ]
        display_descriptions = [
            description
            for display in data.displays
            for description in display_sensor_types(display)
        ]
        gpu_descriptions = [
            description for gpu in data.gpus for description in gpu_sensor_types(gpu)
        ]

        # GPUs, disks and partitions are removed as soon as they go, including
        # those that went while Home Assistant wasn't running
        known_dynamic_sensors.difference_update(
            async_remove_gone_entities(
                entry,
                SENSOR_DOMAIN,
                # Without disk data, the disks can't be told apart from gone ones
                ("gpu_", "disk_device_", "space_used")
                if data.disks is not None
                else ("gpu_",),
                {
                    # A disk without I/O data has no sensors to add, but hasn't gone
                    *(
                        f"disk_{disk.name}_{rate}"
                        for disk in disk_devices(data)
                        for rate in ("read_rate", "write_rate")
                    ),
                    *(
                        description.key
                        for description in (*disk_descriptions, *gpu_descriptions)
                    ),
                },
            )
        )
        # Displays come and go, so one is only removed once the first display
        # list after a connection doesn't have it
        if checked_displays != coordinator.display_connections:
            checked_displays = coordinator.display_connections
            known_dynamic_sensors.difference_update(
                async_remove_gone_entities(
                    entry,
                    SENSOR_DOMAIN,
                    ("display_",),
                    {description.key for description in display_descriptions},
                )
            )

        # Entities are named after the system, so new ones wait for its data
        if data.system is None:
            return
        new_descriptions = [
            description
            for description in (
                *disk_descriptions,
                *display_descriptions,
                *gpu_descriptions,
                *(
                    description
                    for interface in network_interfaces(data)
                    for description in network_interface_sensor_types(interface)
                ),
            )
            if description.key not in known_dynamic_sensors
        ]
        if not new_descriptions:
            return
        known_dynamic_sensors.update(
            description.key for description in new_descriptions
        )
        async_add_entities(
            SystemBridgeSensor(coordinator, description, entry.data[CONF_PORT])
            for description in new_descriptions
        )

    _async_update_dynamic_sensors()
    entry.async_on_unload(coordinator.async_add_listener(_async_update_dynamic_sensors))

    platform = entity_platform.async_get_current_platform()
    known_battery_sensors: set[str] = set()
    pending_battery_sensors: dict[str, SystemBridgeSensor] = {}

    @callback
    def _async_update_battery_sensors() -> None:
        """Add sensors for new batteries, removing those of gone ones."""
        if not (battery_data := coordinator.data.battery):
            return
        entity_registry = er.async_get(hass)
        replaced: list[Entity] = []
        # Batteries with a serial were keyed on their name before. Live sensors
        # look their battery up by name, so they're replaced once moved
        for battery in battery_data.batteries:
            if not battery.serial:
                continue
            for suffix in ("", "_state"):
                old_unique_id = f"{entry.unique_id}_battery_{battery.name}{suffix}"
                new_unique_id = f"{entry.unique_id}_battery_{battery.serial}{suffix}"
                if (
                    entity_id := entity_registry.async_get_entity_id(
                        SENSOR_DOMAIN, DOMAIN, old_unique_id
                    )
                ) and not entity_registry.async_get_entity_id(
                    SENSOR_DOMAIN, DOMAIN, new_unique_id
                ):
                    entity_registry.async_update_entity(
                        entity_id, new_unique_id=new_unique_id
                    )
                    known_battery_sensors.discard(f"battery_{battery.name}{suffix}")
                    if live_entity := platform.entities.get(entity_id):
                        replaced.append(live_entity)

        descriptions = [
            description
            for battery in battery_data.batteries
            for description in battery_info_sensor_types(battery)
        ]
        removed_keys = async_remove_gone_entities(
            entry,
            SENSOR_DOMAIN,
            ("battery_info",),
            {description.key for description in descriptions},
        )
        known_battery_sensors.difference_update(removed_keys)
        for key in removed_keys:
            pending_battery_sensors.pop(key, None)
        new_descriptions = [
            description
            for description in descriptions
            if description.key not in known_battery_sensors
        ]
        if not new_descriptions:
            return
        known_battery_sensors.update(
            description.key for description in new_descriptions
        )
        new_entities = [
            SystemBridgeSensor(coordinator, description, entry.data[CONF_PORT])
            for description in new_descriptions
        ]
        if not replaced:
            async_add_entities(new_entities)
            return
        pending_battery_sensors.update(
            (entity.entity_description.key, entity) for entity in new_entities
        )

        async def _async_replace_battery_sensors() -> None:
            # The replacements take the moved registry entries, which a live
            # entity would still hold
            await asyncio.gather(
                *(entity.async_remove(force_remove=True) for entity in replaced)
            )
            # Skip those whose battery went while the live ones were removed
            async_add_entities(
                [
                    entity
                    for entity in new_entities
                    if pending_battery_sensors.pop(entity.entity_description.key, None)
                    is entity
                ]
            )

        entry.async_create_task(hass, _async_replace_battery_sensors())

    _async_update_battery_sensors()
    entry.async_on_unload(coordinator.async_add_listener(_async_update_battery_sensors))

    service_items = ServiceItems(coordinator)
    known_service_sensors: set[str] = set()
    checked_services: Services | None = None

    @callback
    def _async_update_service_sensors() -> None:
        """Add sensors for new service items, removing those of gone ones."""
        nonlocal checked_services
        # Without services data there's no telling which items have gone
        if (services := coordinator.data.services) is None:
            return
        items = service_items.current
        if services is not checked_services:
            checked_services = services
            # These can leave out items that are still there
            unreadable = tuple(
                f"service_{provider_id}:"
                for provider_id in (
                    *(
                        provider.id
                        for provider in services.providers
                        if provider.error is not None
                    ),
                    *(error.provider for error in services.errors),
                )
            )
            # Read from the registry, as sensors from before a restart count too
            kept_keys = {
                key
                for registry_entry in er.async_entries_for_config_entry(
                    er.async_get(hass), entry.entry_id
                )
                if (
                    key := registry_entry.unique_id.removeprefix(f"{entry.unique_id}_")
                ).startswith(unreadable)
            }
            known_service_sensors.difference_update(
                async_remove_gone_entities(
                    entry, SENSOR_DOMAIN, ("service_health",), items.keys() | kept_keys
                )
            )

        # Entities are named after the system, so new ones wait for its data
        if coordinator.data.system is None:
            return
        if new_keys := [key for key in items if key not in known_service_sensors]:
            known_service_sensors.update(new_keys)
            async_add_entities(
                SystemBridgeServiceHealthSensor(
                    coordinator, entry.data[CONF_PORT], key, service_items
                )
                for key in new_keys
            )

    _async_update_service_sensors()
    entry.async_on_unload(coordinator.async_add_listener(_async_update_service_sensors))


class SystemBridgeSensor(SystemBridgeEntity, SensorEntity):
    """Define a System Bridge sensor."""

    entity_description: SystemBridgeSensorEntityDescription

    def __init__(
        self,
        coordinator: SystemBridgeDataUpdateCoordinator,
        description: SystemBridgeSensorEntityDescription,
        api_port: int,
    ) -> None:
        """Initialize."""
        super().__init__(
            coordinator,
            api_port,
            description.key,
        )
        self.entity_description = description

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the state."""
        try:
            return self.entity_description.value(self.coordinator.data)
        except TypeError:
            return None


class ServiceItems:
    """The reported service items by sensor key, indexed once per report."""

    def __init__(self, coordinator: SystemBridgeDataUpdateCoordinator) -> None:
        """Initialize."""
        self._coordinator = coordinator
        self._services: Services | None = None
        self._items: dict[str, ServiceItem] = {}

    @property
    def current(self) -> dict[str, ServiceItem]:
        """Return the items in the current report."""
        services = self._coordinator.data.services
        if services is not self._services:
            self._services = services
            # A provider ID can't contain a colon, so keys can't collide
            self._items = {
                f"service_{item.provider}:{item.id}_health": item
                for item in (services.items if services else ())
            }
        return self._items


class SystemBridgeServiceHealthSensor(SystemBridgeEntity, SensorEntity):
    """Define a sensor for the health of a service."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = SERVICE_HEALTH_OPTIONS
    _attr_translation_key = "service_health"

    def __init__(
        self,
        coordinator: SystemBridgeDataUpdateCoordinator,
        api_port: int,
        key: str,
        items: ServiceItems,
    ) -> None:
        """Initialize."""
        super().__init__(coordinator, api_port, key)
        self._key = key
        self._items = items
        # Kept so the sensor still has a name once the item is gone
        self._label = items.current[key].label

    @property
    def _item(self) -> ServiceItem | None:
        """Return the item, if it is in the current report."""
        return self._items.current.get(self._key)

    @property
    @override
    def name(self) -> str:
        """Return the service's own name, which can change."""
        if item := self._item:
            self._label = item.label
        return self._label

    @property
    @override
    def available(self) -> bool:
        """Return if the item is in the current report."""
        return super().available and self._item is not None

    @property
    @override
    def native_value(self) -> str | None:
        """Return the health. Only valid while the sensor is available."""
        item = self._item
        if TYPE_CHECKING:
            assert item is not None
        # The connector passes on values that newer versions may add
        return item.health if item.health in SERVICE_HEALTH_OPTIONS else None
