"""Helpers for AsusWRT integration."""

from collections.abc import Mapping
from typing import Any

from asusrouter.modules.clock import ARClockField
from asusrouter.modules.common.metrics import ARMetricType
from asusrouter.modules.system_status import ARSystemType
from asusrouter.modules.temperature import ARTemperatureType

from .const import (
    SENSORS_BYTES,
    SENSORS_CPU,
    SENSORS_LOAD_AVG,
    SENSORS_MEMORY,
    SENSORS_RATES,
    SENSORS_TEMPERATURES,
    SENSORS_UPTIME,
)

# Library data keys to the sensor keys
CPU: dict[ARSystemType, str] = {
    ARSystemType.CPU: SENSORS_CPU[0],
    ARSystemType.CORE_1: SENSORS_CPU[1],
    ARSystemType.CORE_2: SENSORS_CPU[2],
    ARSystemType.CORE_3: SENSORS_CPU[3],
    ARSystemType.CORE_4: SENSORS_CPU[4],
    ARSystemType.CORE_5: SENSORS_CPU[5],
    ARSystemType.CORE_6: SENSORS_CPU[6],
    ARSystemType.CORE_7: SENSORS_CPU[7],
    ARSystemType.CORE_8: SENSORS_CPU[8],
}
LOAD_AVG: dict[int, str] = {
    1: SENSORS_LOAD_AVG[0],
    5: SENSORS_LOAD_AVG[1],
    15: SENSORS_LOAD_AVG[2],
}
MEMORY: dict[ARMetricType, str] = {
    ARMetricType.USAGE: SENSORS_MEMORY[0],
    ARMetricType.FREE: SENSORS_MEMORY[1],
    ARMetricType.USED: SENSORS_MEMORY[2],
}
# Memory metrics reported as sizes
MEMORY_SIZES = (ARMetricType.FREE, ARMetricType.USED)
TEMPERATURES: dict[ARTemperatureType, str] = {
    ARTemperatureType.RADIO_2G1: SENSORS_TEMPERATURES[0],
    ARTemperatureType.RADIO_5G1: SENSORS_TEMPERATURES[1],
    ARTemperatureType.CPU: SENSORS_TEMPERATURES[2],
    ARTemperatureType.RADIO_5G2: SENSORS_TEMPERATURES[3],
    ARTemperatureType.RADIO_6G1: SENSORS_TEMPERATURES[4],
    ARTemperatureType.RADIO_6G2: SENSORS_TEMPERATURES[5],
}
UPTIME: dict[ARClockField, str] = {
    ARClockField.BOOTTIME: SENSORS_UPTIME[0],
    ARClockField.UPTIME: SENSORS_UPTIME[1],
}
WAN_BYTES: dict[ARMetricType, str] = {
    ARMetricType.DOWNLOAD: SENSORS_BYTES[0],
    ARMetricType.UPLOAD: SENSORS_BYTES[1],
}
WAN_RATES: dict[ARMetricType, str] = {
    ARMetricType.DOWNLOAD_SPEED: SENSORS_RATES[0],
    ARMetricType.UPLOAD_SPEED: SENSORS_RATES[1],
}


def rename[K](data: Mapping[K, Any], keys: Mapping[K, str]) -> dict[str, Any]:
    """Rename library data keys to sensor keys, dropping missing values."""

    return {
        key: value
        for source, key in keys.items()
        if (value := data.get(source)) is not None
    }
