"""Constants for Pironman 5 tests."""

from homeassistant.const import CONF_HOST, CONF_PORT

HOST = "192.0.2.10"
MAC = "2c:cf:67:00:00:10"

USER_INPUT = {
    CONF_HOST: HOST,
    CONF_PORT: 34001,
}

SENSOR_DATA = {
    "cpu_temperature": 45.5,
    "cpu_percent": 12.0,
    "memory_percent": 35.0,
}
