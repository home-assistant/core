"""ViCare helpers functions."""

from collections.abc import Callable, Mapping
from datetime import UTC, timedelta
import logging
import re
from typing import Any

from PyViCare.PyViCare import PyViCare
from PyViCare.PyViCareDevice import Device as PyViCareDevice
from PyViCare.PyViCareDeviceConfig import PyViCareDeviceConfig
from PyViCare.PyViCareHeatingDevice import (
    HeatingDeviceWithComponent as PyViCareHeatingDeviceComponent,
)
from PyViCare.PyViCareUtils import (
    PyViCareDeviceCommunicationError,
    PyViCareInternalServerError,
    PyViCareInvalidDataError,
    PyViCareNotSupportedFeatureError,
    PyViCareRateLimitError,
)
import requests
from yarl import URL

from homeassistant.const import CONF_CLIENT_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.util import dt as dt_util

from .const import DEFAULT_CACHE_DURATION, VICARE_TOKEN_FILENAME

MAX_RATE_LIMIT_BACKOFF = 86400  # the quota window is a day

VICARE_API_ERRORS = (
    PyViCareDeviceCommunicationError,
    PyViCareInternalServerError,
    PyViCareInvalidDataError,
    PyViCareRateLimitError,
)

_LOGGER = logging.getLogger(__name__)


def login(
    hass: HomeAssistant,
    entry_data: Mapping[str, Any],
    cache_duration=DEFAULT_CACHE_DURATION,
) -> PyViCare:
    """Login via PyVicare API."""
    vicare_api = PyViCare()
    vicare_api.setCacheDuration(cache_duration)
    vicare_api.initWithCredentials(
        entry_data[CONF_USERNAME],
        entry_data[CONF_PASSWORD],
        entry_data[CONF_CLIENT_ID],
        hass.config.path(STORAGE_DIR, VICARE_TOKEN_FILENAME),
    )
    return vicare_api


def get_device_identifier(
    device_config: PyViCareDeviceConfig, device_serial: str | None
) -> str:
    """Return the device registry identifier of a device."""
    gateway_serial = device_config.getConfig().serial
    if device_serial is not None:
        return f"{gateway_serial}_{device_serial.replace('-', '_')}"
    return f"{gateway_serial}_{device_config.getId()}"


def _read_optional(
    getter: Callable[[PyViCareDevice], str],
    device: PyViCareDevice,
    data_point: str,
) -> str | None:
    """Read an optional string data point, or None when it cannot be read.

    Every reason is logged at debug, so an absent value stays traceable.
    """
    try:
        return getter(device)
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("Device does not offer a '%s' data point", data_point)
    except PyViCareRateLimitError as limit_exception:
        _LOGGER.debug("Vicare API rate limit exceeded: %s", limit_exception)
    except PyViCareInvalidDataError as invalid_data_exception:
        _LOGGER.debug("Invalid data from Vicare server: %s", invalid_data_exception)
    except PyViCareDeviceCommunicationError as comm_exception:
        _LOGGER.debug("Device communication error: %s", comm_exception)
    except PyViCareInternalServerError as server_exception:
        _LOGGER.debug("Vicare server error: %s", server_exception)
    except requests.exceptions.ConnectionError:
        _LOGGER.debug("Unable to retrieve data from ViCare server")
    except ValueError:
        _LOGGER.debug("Unable to decode data from ViCare server")
    return None


def get_device_serial(device: PyViCareDevice) -> str | None:
    """Get device serial for device if supported."""
    return _read_optional(lambda api: api.getSerial(), device, "device.serial")


def get_device_name(device: PyViCareDevice) -> str | None:
    """Get the name a device was given in the ViCare app, if supported.

    For room devices this is the only thing that tells them apart, since every
    radiator actuator in an installation reports the same model. At device
    level only zigbee devices, room sensors and floor heating offer the data
    point, so callers fall back to the model.
    """
    try:
        name = _read_optional(lambda api: api.getName(), device, "device.name")
    except AttributeError:
        # Only some device classes offer the getter at all.
        _LOGGER.debug("Device class does not offer 'device.name'")
        return None
    return name.strip() or None if name is not None else None


def is_supported(
    name: str,
    getter: Callable[[PyViCareDevice], Any],
    vicare_device,
) -> bool:
    """Check if the PyViCare device supports the requested sensor."""
    try:
        getter(vicare_device)
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("Feature not supported %s", name)
        return False
    except AttributeError as error:
        _LOGGER.debug("Feature not supported %s: %s", name, error)
        return False
    _LOGGER.debug("Found entity %s", name)
    return True


def get_burners(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of burners."""
    try:
        return device.burners
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No burners found")
    except AttributeError as error:
        _LOGGER.debug("No burners found: %s", error)
    return []


def get_circuits(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of circuits."""
    try:
        return device.circuits
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No circuits found")
    except AttributeError as error:
        _LOGGER.debug("No circuits found: %s", error)
    return []


def get_compressors(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of compressors."""
    try:
        return device.compressors
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No compressors found")
    except AttributeError as error:
        _LOGGER.debug("No compressors found: %s", error)
    return []


def has_domestic_hot_water(device: PyViCareDevice) -> bool:
    """Return whether the device has domestic hot water entities."""
    # Every heating circuit gets a water heater entity.
    return bool(get_circuits(device)) or is_supported(
        "domestic_hot_water", lambda api: api.getDomesticHotWaterActive(), device
    )


def get_rooms(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of rooms."""
    try:
        return device.rooms
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No rooms found")
    except AttributeError as error:
        _LOGGER.debug("No rooms found: %s", error)
    return []


def get_condensers(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of condensers."""
    try:
        return device.condensors
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No condensers found")
    except AttributeError as error:
        _LOGGER.debug("No condensers found: %s", error)
    return []


def get_evaporators(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of evaporators."""
    try:
        return device.evaporators
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No evaporators found")
    except AttributeError as error:
        _LOGGER.debug("No evaporators found: %s", error)
    return []


def get_inverters(device: PyViCareDevice) -> list[PyViCareHeatingDeviceComponent]:
    """Return the list of inverters."""
    try:
        return device.inverters
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No inverters found")
    except AttributeError as error:
        _LOGGER.debug("No inverters found: %s", error)
    return []


def get_photovoltaic_strings(device: PyViCareDevice) -> list[int]:
    """Return the indexes of the enabled photovoltaic strings."""
    try:
        return device.getPhotovoltaicStrings()
    except PyViCareNotSupportedFeatureError:
        _LOGGER.debug("No photovoltaic strings found")
    except AttributeError as error:
        _LOGGER.debug("No photovoltaic strings found: %s", error)
    return []


def filter_state(state: str) -> str | None:
    """Return the state if not 'nothing' or 'unknown'."""
    return None if state in ("nothing", "unknown") else state


def normalize_state(state: str) -> str:
    """Return the state with underscores instead of hyphens."""
    return state.replace("-", "_")


def to_snake_case(state: str) -> str:
    """Return a camelCase state in snake_case."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", state).lower()


def retry_after_from(error: PyViCareRateLimitError, floor: timedelta) -> float:
    """Return seconds to wait after a rate limit, clamped to [floor, one day].

    limitResetDate is naive UTC and can be in the past.
    """
    reset = error.limitResetDate.replace(tzinfo=UTC)
    delay = (reset - dt_util.utcnow()).total_seconds()
    return min(max(delay, floor.total_seconds()), MAX_RATE_LIMIT_BACKOFF)


def get_redirect_url(hass: HomeAssistant) -> str:
    """Return the redirect URI the OAuth flow sends to Viessmann."""
    if "my" in hass.config.components:
        return config_entry_oauth2_flow.MY_AUTH_CALLBACK_PATH
    base = URL(hass.config.external_url or "https://your_domain")
    return str(base.with_path(config_entry_oauth2_flow.AUTH_CALLBACK_PATH))
