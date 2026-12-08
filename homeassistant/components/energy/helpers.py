"""Helpers for the Energy integration."""

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import BATTERY_DIRECTIONS

if TYPE_CHECKING:
    from .data import PowerConfig


def _direction_sensors(config: PowerConfig) -> list[str | None]:
    """Return the battery direction power sensors in a fixed order."""
    return [config.get(power_key) for _, power_key in BATTERY_DIRECTIONS]


def power_transform_sensors(config: PowerConfig) -> list[str]:
    """Return the source sensors of a power transform config, if complete."""
    if "stat_rate_inverted" in config:
        return [config["stat_rate_inverted"]]
    if "stat_rate_from" in config and "stat_rate_to" in config:
        return [config["stat_rate_from"], config["stat_rate_to"]]
    return [sensor for sensor in _direction_sensors(config) if sensor]


def generate_power_sensor_unique_id(source_type: str, config: PowerConfig) -> str:
    """Generate a unique ID for a power transform sensor."""
    if "stat_rate_inverted" in config:
        sensor_id = config["stat_rate_inverted"].replace(".", "_")
        return f"energy_power_{source_type}_inverted_{sensor_id}"
    if "stat_rate_from" in config and "stat_rate_to" in config:
        from_id = config["stat_rate_from"].replace(".", "_")
        to_id = config["stat_rate_to"].replace(".", "_")
        return f"energy_power_{source_type}_combined_{from_id}_{to_id}"
    if directions := [
        f"{power_key.removeprefix('stat_rate_')}={sensor}"
        for _, power_key in BATTERY_DIRECTIONS
        if (sensor := config.get(power_key))
    ]:
        # Entity IDs never contain "," or "=", so each config gets its own ID
        return f"energy_power_{source_type}_directions_{','.join(directions)}"
    # Unreachable: schema validation ensures one of the methods above is used
    raise RuntimeError("Invalid power config: missing required keys")


def _sensor_object_id(sensor: str) -> str:
    """Return a sensor identifier safe for use in a generated entity ID."""
    return sensor.lower().removeprefix("sensor.").replace(".", "_")


def generate_power_sensor_entity_id(source_type: str, config: PowerConfig) -> str:
    """Generate an entity ID for a power transform sensor."""
    if "stat_rate_inverted" in config:
        # Use source sensor name with _inverted suffix
        return f"sensor.{_sensor_object_id(config['stat_rate_inverted'])}_inverted"
    if "stat_rate_from" in config and "stat_rate_to" in config:
        # Use both sensors in entity ID to ensure uniqueness when multiple
        # combined configs exist. The entity represents net power (from - to),
        # e.g., discharge - charge for battery.
        from_sensor = _sensor_object_id(config["stat_rate_from"])
        to_sensor = _sensor_object_id(config["stat_rate_to"])
        return f"sensor.energy_{source_type}_{from_sensor}_{to_sensor}_net_power"
    if sensors := [sensor for sensor in _direction_sensors(config) if sensor]:
        sensor_ids = "_".join(_sensor_object_id(sensor) for sensor in sensors)
        return f"sensor.energy_{source_type}_{sensor_ids}_net_power"
    # Unreachable: schema validation ensures one of the methods above is used
    raise RuntimeError("Invalid power config: missing required keys")


def cost_sensor_unique_id(
    hass: HomeAssistant, stat_energy: str, source_type: str, suffix: str = "cost"
) -> str:
    """Return the unique ID of the cost sensor generated for an energy statistic."""
    if registry_entry := er.async_get(hass).async_get(stat_energy):
        prefix = registry_entry.id
    else:
        prefix = stat_energy
    return f"{prefix}_{source_type}_{suffix}"
