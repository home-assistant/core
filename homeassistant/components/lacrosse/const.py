"""Constants for the LaCrosse integration."""

DOMAIN = "lacrosse"

CONF_BAUD = "baud"
CONF_DATARATE = "datarate"
CONF_EXPIRE_AFTER = "expire_after"
CONF_FREQUENCY = "frequency"
CONF_JEELINK_LED = "led"
CONF_LEGACY_CONFIGURED_TYPES = "_legacy_configured_types"
CONF_LEGACY_ENTITY_KEYS = "_legacy_entity_keys"
CONF_TOGGLE_INTERVAL = "toggle_interval"
CONF_TOGGLE_MASK = "toggle_mask"

DEFAULT_BAUD = 57600
DEFAULT_DEVICE = "/dev/ttyUSB0"

SIGNAL_READING = "lacrosse_reading_{}_{}"


def sensor_entity_key(
    sensor_key: str,
    sensor_type: str,
) -> str:
    """Return the entity key for a sensor type."""
    return f"{sensor_key}_{sensor_type}"


def sensor_device_key(entry_id: str, sensor_key: str) -> str:
    """Return a receiver-scoped identifier for a sensor device."""
    return f"{entry_id}_{sensor_key}"


TYPES = ["battery", "humidity", "temperature"]
