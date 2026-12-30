"""Collection of useful functions for the HomeKit component."""

from decimal import ROUND_HALF_UP, Decimal
import io
import ipaddress
import logging
import os
import re
import secrets
import socket
from typing import TYPE_CHECKING, Any, cast

import probatio
from pyhap.accessory import Accessory
import pyqrcode

from homeassistant.components import persistent_notification
from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_CONTROL_PANEL_DOMAIN,
)
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.humidifier import DOMAIN as HUMIDIFIER_DOMAIN
from homeassistant.components.input_number import DOMAIN as INPUT_NUMBER_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN, RemoteEntityFeature
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.valve import DOMAIN as VALVE_DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_CODE,
    CONF_NAME,
    CONF_PORT,
    CONF_TYPE,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    split_entity_id,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    AUDIO_CODEC_COPY,
    AUDIO_CODEC_OPUS,
    BRIDGE_NAME,
    CONF_AUDIO_CODEC,
    CONF_AUDIO_MAP,
    CONF_AUDIO_PACKET_SIZE,
    CONF_ENTRY_INDEX,
    CONF_FEATURE,
    CONF_FEATURE_LIST,
    CONF_LINKED_BATTERY_CHARGING_SENSOR,
    CONF_LINKED_BATTERY_SENSOR,
    CONF_LINKED_DOORBELL_SENSOR,
    CONF_LINKED_FILTER_CHANGE_INDICATION,
    CONF_LINKED_FILTER_LIFE_LEVEL,
    CONF_LINKED_HUMIDITY_SENSOR,
    CONF_LINKED_MOTION_SENSOR,
    CONF_LINKED_OBSTRUCTION_SENSOR,
    CONF_LINKED_PM25_SENSOR,
    CONF_LINKED_TEMPERATURE_SENSOR,
    CONF_LINKED_VALVE_DURATION,
    CONF_LINKED_VALVE_END_TIME,
    CONF_LOW_BATTERY_THRESHOLD,
    CONF_MAX_FPS,
    CONF_MAX_HEIGHT,
    CONF_MAX_WIDTH,
    CONF_STREAM_ADDRESS,
    CONF_STREAM_COUNT,
    CONF_STREAM_SOURCE,
    CONF_SUPPORT_AUDIO,
    CONF_THRESHOLD_CO,
    CONF_THRESHOLD_CO2,
    CONF_VIDEO_CODEC,
    CONF_VIDEO_MAP,
    CONF_VIDEO_PACKET_SIZE,
    CONF_VIDEO_PROFILE_NAMES,
    CONFIG_OPTIONS,
    DEFAULT_AUDIO_CODEC,
    DEFAULT_AUDIO_MAP,
    DEFAULT_AUDIO_PACKET_SIZE,
    DEFAULT_LOW_BATTERY_THRESHOLD,
    DEFAULT_MAX_FPS,
    DEFAULT_MAX_HEIGHT,
    DEFAULT_MAX_WIDTH,
    DEFAULT_PORT,
    DEFAULT_STREAM_COUNT,
    DEFAULT_SUPPORT_AUDIO,
    DEFAULT_VIDEO_CODEC,
    DEFAULT_VIDEO_MAP,
    DEFAULT_VIDEO_PACKET_SIZE,
    DEFAULT_VIDEO_PROFILE_NAMES,
    DOMAIN,
    FEATURE_ON_OFF,
    FEATURE_PLAY_PAUSE,
    FEATURE_PLAY_STOP,
    FEATURE_TOGGLE_MUTE,
    MAX_FPSPROBESIZE,
    MAX_NAME_LENGTH,
    TYPE_AIR_PURIFIER,
    TYPE_FAN,
    TYPE_FAUCET,
    TYPE_HEATER_COOLER,
    TYPE_OUTLET,
    TYPE_SET_TOP_BOX,
    TYPE_SHOWER,
    TYPE_SPRINKLER,
    TYPE_STREAMING_STICK,
    TYPE_SWITCH,
    TYPE_TELEVISION,
    TYPE_THERMOSTAT,
    TYPE_VALVE,
    VIDEO_CODEC_COPY,
    VIDEO_CODEC_H264_OMX,
    VIDEO_CODEC_H264_QSV,
    VIDEO_CODEC_H264_V4L2M2M,
    VIDEO_CODEC_LIBX264,
)
from .models import HomeKitConfigEntry, HomeKitEntryData

if TYPE_CHECKING:
    from . import HomeKit

_LOGGER = logging.getLogger(__name__)


NUMBERS_ONLY_RE = re.compile(r"[^\d.]+")
VERSION_RE = re.compile(r"([0-9]+)(\.[0-9]+)?(\.[0-9]+)?")
INVALID_END_CHARS = "-_ "
MAX_VERSION_PART = 2**32 - 1


MAX_PORT = 65535
VALID_VIDEO_CODECS = [
    VIDEO_CODEC_LIBX264,
    VIDEO_CODEC_H264_OMX,
    VIDEO_CODEC_H264_QSV,
    VIDEO_CODEC_H264_V4L2M2M,
    AUDIO_CODEC_COPY,
]
VALID_AUDIO_CODECS = [AUDIO_CODEC_OPUS, VIDEO_CODEC_COPY]

BASIC_INFO_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_NAME): cv.string,
        probatio.Optional(CONF_LINKED_BATTERY_SENSOR): cv.entity_domain(SENSOR_DOMAIN),
        probatio.Optional(CONF_LINKED_BATTERY_CHARGING_SENSOR): cv.entity_domain(
            BINARY_SENSOR_DOMAIN
        ),
        probatio.Optional(
            CONF_LOW_BATTERY_THRESHOLD, default=DEFAULT_LOW_BATTERY_THRESHOLD
        ): cv.positive_int,
    }
)

FEATURE_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {probatio.Optional(CONF_FEATURE_LIST, default=None): probatio.EnsureList()}
)

# No default so an unset type keeps the automatic routing on the device class.
MEDIA_PLAYER_ENTITY_SCHEMA = FEATURE_SCHEMA.extend(
    {
        probatio.Optional(CONF_TYPE): probatio.All(
            cv.string,
            probatio.In(
                (
                    TYPE_SET_TOP_BOX,
                    TYPE_STREAMING_STICK,
                    TYPE_TELEVISION,
                )
            ),
        ),
    }
)

CAMERA_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_STREAM_ADDRESS): probatio.All(
            ipaddress.ip_address, cv.string
        ),
        probatio.Optional(CONF_STREAM_SOURCE): cv.string,
        probatio.Optional(CONF_AUDIO_CODEC, default=DEFAULT_AUDIO_CODEC): probatio.In(
            VALID_AUDIO_CODECS
        ),
        probatio.Optional(
            CONF_SUPPORT_AUDIO, default=DEFAULT_SUPPORT_AUDIO
        ): cv.boolean,
        probatio.Optional(CONF_MAX_WIDTH, default=DEFAULT_MAX_WIDTH): cv.positive_int,
        probatio.Optional(CONF_MAX_HEIGHT, default=DEFAULT_MAX_HEIGHT): cv.positive_int,
        probatio.Optional(CONF_MAX_FPS, default=DEFAULT_MAX_FPS): cv.positive_int,
        probatio.Optional(CONF_AUDIO_MAP, default=DEFAULT_AUDIO_MAP): cv.string,
        probatio.Optional(CONF_VIDEO_MAP, default=DEFAULT_VIDEO_MAP): cv.string,
        probatio.Optional(
            CONF_STREAM_COUNT, default=DEFAULT_STREAM_COUNT
        ): probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=10)),
        probatio.Optional(CONF_VIDEO_CODEC, default=DEFAULT_VIDEO_CODEC): probatio.In(
            VALID_VIDEO_CODECS
        ),
        probatio.Optional(
            CONF_VIDEO_PROFILE_NAMES, default=DEFAULT_VIDEO_PROFILE_NAMES
        ): [cv.string],
        probatio.Optional(
            CONF_AUDIO_PACKET_SIZE, default=DEFAULT_AUDIO_PACKET_SIZE
        ): cv.positive_int,
        probatio.Optional(
            CONF_VIDEO_PACKET_SIZE, default=DEFAULT_VIDEO_PACKET_SIZE
        ): cv.positive_int,
        probatio.Optional(CONF_LINKED_MOTION_SENSOR): cv.entity_domain(
            [BINARY_SENSOR_DOMAIN, EVENT_DOMAIN]
        ),
        probatio.Optional(CONF_LINKED_DOORBELL_SENSOR): cv.entity_domain(
            [BINARY_SENSOR_DOMAIN, EVENT_DOMAIN]
        ),
    }
)

HUMIDIFIER_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {probatio.Optional(CONF_LINKED_HUMIDITY_SENSOR): cv.entity_domain(SENSOR_DOMAIN)}
)

FAN_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_TYPE, default=TYPE_FAN): probatio.All(
            cv.string,
            probatio.In(
                (
                    TYPE_FAN,
                    TYPE_AIR_PURIFIER,
                )
            ),
        ),
        probatio.Optional(CONF_LINKED_HUMIDITY_SENSOR): cv.entity_domain(SENSOR_DOMAIN),
        probatio.Optional(CONF_LINKED_PM25_SENSOR): cv.entity_domain(SENSOR_DOMAIN),
        probatio.Optional(CONF_LINKED_TEMPERATURE_SENSOR): cv.entity_domain(
            SENSOR_DOMAIN
        ),
        probatio.Optional(CONF_LINKED_FILTER_CHANGE_INDICATION): cv.entity_domain(
            BINARY_SENSOR_DOMAIN
        ),
        probatio.Optional(CONF_LINKED_FILTER_LIFE_LEVEL): cv.entity_domain(
            SENSOR_DOMAIN
        ),
    }
)

COVER_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_LINKED_OBSTRUCTION_SENSOR): cv.entity_domain(
            BINARY_SENSOR_DOMAIN
        )
    }
)

# No default so an unset type keeps the automatic Thermostat/HeaterCooler routing.
CLIMATE_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_TYPE): probatio.All(
            cv.string,
            probatio.In(
                (
                    TYPE_HEATER_COOLER,
                    TYPE_THERMOSTAT,
                )
            ),
        ),
    }
)

CODE_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {probatio.Optional(CONF_CODE, default=None): probatio.Any(None, cv.string)}
)

LOCK_SCHEMA = CODE_SCHEMA.extend(
    {
        probatio.Optional(CONF_LINKED_DOORBELL_SENSOR): cv.entity_domain(
            [BINARY_SENSOR_DOMAIN, EVENT_DOMAIN]
        ),
    }
)

MEDIA_PLAYER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_FEATURE): probatio.All(
            cv.string,
            probatio.In(
                (
                    FEATURE_ON_OFF,
                    FEATURE_PLAY_PAUSE,
                    FEATURE_PLAY_STOP,
                    FEATURE_TOGGLE_MUTE,
                )
            ),
        )
    }
)

SWITCH_TYPE_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_TYPE, default=TYPE_SWITCH): probatio.All(
            cv.string,
            probatio.In(
                (
                    TYPE_FAUCET,
                    TYPE_OUTLET,
                    TYPE_SHOWER,
                    TYPE_SPRINKLER,
                    TYPE_SWITCH,
                    TYPE_VALVE,
                )
            ),
        ),
        probatio.Optional(CONF_LINKED_VALVE_DURATION): cv.entity_domain(
            [INPUT_NUMBER_DOMAIN, NUMBER_DOMAIN]
        ),
        probatio.Optional(CONF_LINKED_VALVE_END_TIME): cv.entity_domain(SENSOR_DOMAIN),
    }
)

SENSOR_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_THRESHOLD_CO): probatio.Any(None, cv.positive_int),
        probatio.Optional(CONF_THRESHOLD_CO2): probatio.Any(None, cv.positive_int),
    }
)

VALVE_SCHEMA = BASIC_INFO_SCHEMA.extend(
    {
        probatio.Optional(CONF_TYPE): probatio.All(
            cv.string,
            probatio.In((TYPE_FAUCET, TYPE_SHOWER, TYPE_SPRINKLER, TYPE_VALVE)),
        ),
        probatio.Optional(CONF_LINKED_VALVE_DURATION): cv.entity_domain(
            [INPUT_NUMBER_DOMAIN, NUMBER_DOMAIN]
        ),
        probatio.Optional(CONF_LINKED_VALVE_END_TIME): cv.entity_domain(SENSOR_DOMAIN),
    }
)

HOMEKIT_CHAR_TRANSLATIONS = {
    0: " ",  # nul
    10: " ",  # nl
    13: " ",  # cr
    33: "-",  # !
    34: " ",  # "
    36: "-",  # $
    37: "-",  # %
    40: "-",  # (
    41: "-",  # )
    42: "-",  # *
    43: "-",  # +
    47: "-",  # /
    58: "-",  # :
    59: "-",  # ;
    60: "-",  # <
    61: "-",  # =
    62: "-",  # >
    63: "-",  # ?
    64: "-",  # @
    91: "-",  # [
    92: "-",  # \
    93: "-",  # ]
    94: "-",  # ^
    95: " ",  # _
    96: "-",  # `
    123: "-",  # {
    124: "-",  # |
    125: "-",  # }
    126: "-",  # ~
    127: "-",  # del
}


def validate_entity_config(values: dict) -> dict[str, dict]:
    """Validate config entry for CONF_ENTITY."""
    if not isinstance(values, dict):
        raise probatio.Invalid("expected a dictionary")

    entities = {}
    for entity_id, config in values.items():
        entity = cv.entity_id(entity_id)
        domain, _ = split_entity_id(entity)

        if not isinstance(config, dict):
            raise probatio.Invalid(
                f"The configuration for {entity} must be a dictionary."
            )

        if domain == ALARM_CONTROL_PANEL_DOMAIN:
            config = CODE_SCHEMA(config)

        elif domain == MEDIA_PLAYER_DOMAIN:
            config = MEDIA_PLAYER_ENTITY_SCHEMA(config)
            feature_list = {}
            for feature in config[CONF_FEATURE_LIST]:
                params = MEDIA_PLAYER_SCHEMA(feature)
                key = params.pop(CONF_FEATURE)
                if key in feature_list:
                    raise probatio.Invalid(
                        f"A feature can be added only once for {entity}"
                    )
                feature_list[key] = params
            config[CONF_FEATURE_LIST] = feature_list

        elif domain == CAMERA_DOMAIN:
            config = CAMERA_SCHEMA(config)

        elif domain == LOCK_DOMAIN:
            config = LOCK_SCHEMA(config)

        elif domain == SWITCH_DOMAIN:
            config = SWITCH_TYPE_SCHEMA(config)

        elif domain == HUMIDIFIER_DOMAIN:
            config = HUMIDIFIER_SCHEMA(config)

        elif domain == CLIMATE_DOMAIN:
            config = CLIMATE_SCHEMA(config)

        elif domain == COVER_DOMAIN:
            config = COVER_SCHEMA(config)

        elif domain == FAN_DOMAIN:
            config = FAN_SCHEMA(config)

        elif domain == SENSOR_DOMAIN:
            config = SENSOR_SCHEMA(config)

        elif domain == VALVE_DOMAIN:
            config = VALVE_SCHEMA(config)

        else:
            config = BASIC_INFO_SCHEMA(config)

        entities[entity] = config
    return entities


def get_media_player_features(state: State) -> list[str]:
    """Determine features for media players."""
    features = state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)

    supported_modes = []
    if features & (
        MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF
    ):
        supported_modes.append(FEATURE_ON_OFF)
    if features & (MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE):
        supported_modes.append(FEATURE_PLAY_PAUSE)
    if features & (MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.STOP):
        supported_modes.append(FEATURE_PLAY_STOP)
    if features & MediaPlayerEntityFeature.VOLUME_MUTE:
        supported_modes.append(FEATURE_TOGGLE_MUTE)
    return supported_modes


def validate_media_player_features(state: State, feature_list: str) -> bool:
    """Validate features for media players."""
    if not (supported_modes := get_media_player_features(state)):
        _LOGGER.error("%s does not support any media_player features", state.entity_id)
        return False

    if not feature_list:
        # Auto detected
        return True

    error_list = [feature for feature in feature_list if feature not in supported_modes]

    if error_list:
        _LOGGER.error(
            "%s does not support media_player features: %s", state.entity_id, error_list
        )
        return False
    return True


def async_show_setup_message(
    hass: HomeAssistant, entry_id: str, bridge_name: str, pincode: bytes, uri: str
) -> None:
    """Display persistent notification with setup information."""
    pin = pincode.decode()
    _LOGGER.info("Pincode: %s", pin)

    buffer = io.BytesIO()
    url = pyqrcode.create(uri)
    url.svg(buffer, scale=5, module_color="#000", background="#FFF")
    pairing_secret = secrets.token_hex(32)

    entry = cast(HomeKitConfigEntry, hass.config_entries.async_get_entry(entry_id))
    entry_data = entry.runtime_data

    entry_data.pairing_qr = buffer.getvalue()
    entry_data.pairing_qr_secret = pairing_secret

    message = (
        f"To set up {bridge_name} in the Home App, "
        "scan the QR code or enter the following code:\n"
        f"### {pin}\n"
        f"![image](/api/homekit/pairingqr?{entry_id}-{pairing_secret})"
    )
    persistent_notification.async_create(hass, message, "HomeKit Pairing", entry_id)


def async_dismiss_setup_message(hass: HomeAssistant, entry_id: str) -> None:
    """Dismiss persistent notification and remove QR code."""
    persistent_notification.async_dismiss(hass, entry_id)


def convert_to_float(state: Any) -> float | None:
    """Return float of state, catch errors."""
    try:
        return float(state)
    except ValueError, TypeError:
        return None


def coerce_int(state: str) -> int:
    """Return int."""
    try:
        return int(state)
    except ValueError, TypeError:
        return 0


def cleanup_name_for_homekit(name: str | None) -> str:
    """Ensure the name of the device will not crash homekit."""
    #
    # This is not a security measure.
    #
    # UNICODE_EMOJI is also not allowed but that
    # likely isn't a problem
    if name is None:
        return "None"  # None crashes apple watches
    return (
        name.translate(HOMEKIT_CHAR_TRANSLATIONS)
        .lstrip(INVALID_END_CHARS)[:MAX_NAME_LENGTH]
        .rstrip(INVALID_END_CHARS)
    )


def temperature_to_homekit(temperature: float, unit: str) -> float:
    """Convert temperature to Celsius for HomeKit."""
    return TemperatureConverter.convert(temperature, unit, UnitOfTemperature.CELSIUS)


def temperature_to_states(temperature: float, unit: str) -> float:
    """Convert temperature back from Celsius to Home Assistant unit."""
    # HomeKit steps by 0.1 °C, so two decimals keep the converted value exact
    return round(
        TemperatureConverter.convert(temperature, UnitOfTemperature.CELSIUS, unit), 2
    )


def density_to_air_quality(density: float) -> int:
    """Map PM2.5 μg/m3 density to HomeKit AirQuality level."""
    if density <= 9:  # US AQI 0-50 (HomeKit: Excellent)
        return 1
    if density <= 35.4:  # US AQI 51-100 (HomeKit: Good)
        return 2
    if density <= 55.4:  # US AQI 101-150 (HomeKit: Fair)
        return 3
    if density <= 125.4:  # US AQI 151-200 (HomeKit: Inferior)
        return 4
    return 5  # US AQI 201+ (HomeKit: Poor)


def density_to_air_quality_pm10(density: float) -> int:
    """Map PM10 μg/m3 density to HomeKit AirQuality level."""
    if density <= 54:  # US AQI 0-50 (HomeKit: Excellent)
        return 1
    if density <= 154:  # US AQI 51-100 (HomeKit: Good)
        return 2
    if density <= 254:  # US AQI 101-150 (HomeKit: Fair)
        return 3
    if density <= 354:  # US AQI 151-200 (HomeKit: Inferior)
        return 4
    return 5  # US AQI 201+ (HomeKit: Poor)


def density_to_air_quality_nitrogen_dioxide(density: float) -> int:
    """Map nitrogen dioxide μg/m3 to HomeKit AirQuality level."""
    if density <= 30:
        return 1
    if density <= 60:
        return 2
    if density <= 80:
        return 3
    if density <= 90:
        return 4
    return 5


def density_to_air_quality_voc(density: float) -> int:
    """Map VOCs μg/m3 to HomeKit AirQuality level.

    The VOC mappings use the IAQ guidelines for Europe released
    by the WHO (World Health Organization).
    Referenced from Sensirion_Gas_Sensors_SGP3x_TVOC_Concept.pdf
    https://github.com/paulvha/svm30/blob/master/extras/Sensirion_Gas_Sensors_SGP3x_TVOC_Concept.pdf
    """
    if density <= 250:  # WHO IAQ 1 (HomeKit: Excellent)
        return 1
    if density <= 500:  # WHO IAQ 2 (HomeKit: Good)
        return 2
    if density <= 1000:  # WHO IAQ 3 (HomeKit: Fair)
        return 3
    if density <= 3000:  # WHO IAQ 4 (HomeKit: Inferior)
        return 4
    return 5  # WHOA IAQ 5 (HomeKit: Poor)


def ppb_to_air_quality_ozone(ppb: float) -> int:
    """Map ozone ppb to HomeKit AirQuality level using US EPA 8-hour breakpoints."""
    if ppb <= 54:  # US AQI 0-50 (HomeKit: Excellent)
        return 1
    if ppb <= 70:  # US AQI 51-100 (HomeKit: Good)
        return 2
    if ppb <= 85:  # US AQI 101-150 (HomeKit: Fair)
        return 3
    if ppb <= 105:  # US AQI 151-200 (HomeKit: Inferior)
        return 4
    return 5  # US AQI 201+ (HomeKit: Poor)


def ppb_to_air_quality_sulphur_dioxide(ppb: float) -> int:
    """Map sulphur dioxide ppb to HomeKit AirQuality level using US EPA 1-hour breakpoints."""
    if ppb <= 35:  # US AQI 0-50 (HomeKit: Excellent)
        return 1
    if ppb <= 75:  # US AQI 51-100 (HomeKit: Good)
        return 2
    if ppb <= 185:  # US AQI 101-150 (HomeKit: Fair)
        return 3
    if ppb <= 304:  # US AQI 151-200 (HomeKit: Inferior)
        return 4
    return 5  # US AQI 201+ (HomeKit: Poor)


def get_persist_filename_for_entry_id(entry_id: str) -> str:
    """Determine the filename of the homekit state file."""
    return f"{DOMAIN}.{entry_id}.state"


def get_aid_storage_filename_for_entry_id(entry_id: str) -> str:
    """Determine the filename of homekit aid storage file."""
    return f"{DOMAIN}.{entry_id}.aids"


def get_iid_storage_filename_for_entry_id(entry_id: str) -> str:
    """Determine the filename of homekit iid storage file."""
    return f"{DOMAIN}.{entry_id}.iids"


def get_persist_fullpath_for_entry_id(hass: HomeAssistant, entry_id: str) -> str:
    """Determine the path to the homekit state file."""
    return hass.config.path(STORAGE_DIR, get_persist_filename_for_entry_id(entry_id))


def get_aid_storage_fullpath_for_entry_id(hass: HomeAssistant, entry_id: str) -> str:
    """Determine the path to the homekit aid storage file."""
    return hass.config.path(
        STORAGE_DIR, get_aid_storage_filename_for_entry_id(entry_id)
    )


def get_iid_storage_fullpath_for_entry_id(hass: HomeAssistant, entry_id: str) -> str:
    """Determine the path to the homekit iid storage file."""
    return hass.config.path(
        STORAGE_DIR, get_iid_storage_filename_for_entry_id(entry_id)
    )


def _format_version_part(version_part: str) -> str:
    return str(max(0, min(MAX_VERSION_PART, coerce_int(version_part))))


def format_version(version: str) -> str | None:
    """Extract the version string in a format homekit can consume."""
    split_ver = str(version).replace("-", ".").replace(" ", ".")
    num_only = NUMBERS_ONLY_RE.sub("", split_ver)
    if (match := VERSION_RE.search(num_only)) is None:
        return None
    value = ".".join(map(_format_version_part, match.group(0).split(".")))
    return None if _is_zero_but_true(value) else value


def _is_zero_but_true(value: Any) -> bool:
    """Zero but true values can crash apple watches."""
    return convert_to_float(value) == 0


def remove_state_files_for_entry_id(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the state files from disk."""
    for path in (
        get_persist_fullpath_for_entry_id(hass, entry_id),
        get_aid_storage_fullpath_for_entry_id(hass, entry_id),
        get_iid_storage_fullpath_for_entry_id(hass, entry_id),
    ):
        if os.path.exists(path):
            os.unlink(path)


def _get_test_socket() -> socket.socket:
    """Create a socket to test binding ports."""
    test_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    test_socket.setblocking(False)
    test_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    return test_socket


@callback
def async_port_is_available(port: int) -> bool:
    """Check to see if a port is available."""
    test_socket = _get_test_socket()
    try:
        test_socket.bind(("", port))
    except OSError:
        return False
    finally:
        test_socket.close()
    return True


@callback
def async_find_next_available_port(hass: HomeAssistant, start_port: int) -> int:
    """Find the next available port not assigned to a config entry."""
    exclude_ports = {
        entry.data[CONF_PORT]
        for entry in hass.config_entries.async_entries(DOMAIN)
        if CONF_PORT in entry.data
    }
    return _async_find_next_available_port(start_port, exclude_ports)


@callback
def _async_find_next_available_port(start_port: int, exclude_ports: set) -> int:
    """Find the next available port starting with the given port."""
    test_socket = _get_test_socket()
    for port in range(start_port, MAX_PORT + 1):
        if port in exclude_ports:
            continue
        try:
            test_socket.bind(("", port))
        except OSError:
            if port == MAX_PORT:
                raise
            continue
        else:
            return port
    raise RuntimeError("unreachable")


def pid_is_alive(pid: int) -> bool:
    """Check to see if a process is alive."""
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def accessory_friendly_name(hass_name: str, accessory: Accessory) -> str:
    """Return the combined name for the accessory.

    The mDNS name and the Home Assistant config entry
    name are usually different which means they need to
    see both to identify the accessory.
    """
    accessory_mdns_name = cast(str, accessory.display_name)
    if hass_name.casefold().startswith(accessory_mdns_name.casefold()):
        return hass_name
    if accessory_mdns_name.casefold().startswith(hass_name.casefold()):
        return accessory_mdns_name
    return f"{hass_name} ({accessory_mdns_name})"


def state_needs_accessory_mode(state: State) -> bool:
    """Return if the entity state must be paired in accessory mode."""
    if state.domain in (CAMERA_DOMAIN, LOCK_DOMAIN):
        return True

    return (
        state.domain == MEDIA_PLAYER_DOMAIN
        and state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        in (
            MediaPlayerDeviceClass.TV,
            MediaPlayerDeviceClass.RECEIVER,
            MediaPlayerDeviceClass.PROJECTOR,
        )
    ) or (
        state.domain == REMOTE_DOMAIN
        and state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)
        & RemoteEntityFeature.ACTIVITY
    )


def state_changed_event_is_same_state(event: Event[EventStateChangedData]) -> bool:
    """Check if a state changed event is the same state."""
    event_data = event.data
    old_state = event_data["old_state"]
    new_state = event_data["new_state"]
    return bool(new_state and old_state and new_state.state == old_state.state)


def get_min_max(value1: float, value2: float) -> tuple[float, float]:
    """Return the minimum and maximum of two values.

    HomeKit will go unavailable if the min and max are reversed
    so we make sure the min is always the min and the max is always the max
    as any mistakes made in integrations will cause the entire
    bridge to go unavailable.
    """
    return min(value1, value2), max(value1, value2)


@callback
def async_update_entries_from_yaml(
    hass: HomeAssistant, config: ConfigType, start_import_flow: bool
) -> None:
    """Update the config entries from YAML, optionally importing new ones."""
    current_entries = hass.config_entries.async_entries(DOMAIN)
    entries_by_name, entries_by_port = _async_get_imported_entries_indices(
        current_entries
    )
    hk_config: list[dict[str, Any]] = config[DOMAIN]

    for index, conf in enumerate(hk_config):
        if _async_update_config_entry_from_yaml(
            hass, entries_by_name, entries_by_port, conf
        ):
            continue

        if start_import_flow:
            conf[CONF_ENTRY_INDEX] = index
            hass.async_create_task(
                hass.config_entries.flow.async_init(
                    DOMAIN,
                    context={"source": SOURCE_IMPORT},
                    data=conf,
                ),
                eager_start=True,
            )


def async_all_homekit_instances(hass: HomeAssistant) -> list[HomeKit]:
    """All active HomeKit instances."""
    hk_data: HomeKitEntryData | None
    return [
        hk_data.homekit
        for entry in hass.config_entries.async_entries(DOMAIN)
        if (hk_data := getattr(entry, "runtime_data", None))
    ]


def _async_get_imported_entries_indices(
    current_entries: list[HomeKitConfigEntry],
) -> tuple[dict[str, HomeKitConfigEntry], dict[int, HomeKitConfigEntry]]:
    """Return a dicts of the entries by name and port."""

    # For backwards compat, its possible the first bridge is using the default
    # name.
    entries_by_name: dict[str, HomeKitConfigEntry] = {}
    entries_by_port: dict[int, HomeKitConfigEntry] = {}
    for entry in current_entries:
        if entry.source != SOURCE_IMPORT:
            continue
        entries_by_name[entry.data.get(CONF_NAME, BRIDGE_NAME)] = entry
        entries_by_port[entry.data.get(CONF_PORT, DEFAULT_PORT)] = entry
    return entries_by_name, entries_by_port


@callback
def _async_update_config_entry_from_yaml(
    hass: HomeAssistant,
    entries_by_name: dict[str, HomeKitConfigEntry],
    entries_by_port: dict[int, HomeKitConfigEntry],
    conf: ConfigType,
) -> bool:
    """Update a config entry with the latest yaml.

    Returns True if a matching config entry was found

    Returns False if there is no matching config entry
    """
    if not (
        matching_entry := entries_by_name.get(conf.get(CONF_NAME, BRIDGE_NAME))
        or entries_by_port.get(conf.get(CONF_PORT, DEFAULT_PORT))
    ):
        return False

    # If they alter the yaml config we import the changes
    # since there currently is no practical way to support
    # all the options in the UI at this time.
    data = conf.copy()
    options = {}
    for key in CONFIG_OPTIONS:
        if key in data:
            options[key] = data[key]
            del data[key]

    hass.config_entries.async_update_entry(matching_entry, data=data, options=options)
    return True


MAX_PROBESIZE = 100000000
MAX_ANALYZEDURATION = 60000000
_PROBESIZE_UNITS = {
    "": 1,
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "m": 1000000,
    "mb": 1000000,
    "kib": 1024,
    "mib": 1024 * 1024,
}
_ANALYZEDURATION_UNITS = {
    "": 1,
    "us": 1,
    "µs": 1,
    "ms": 1000,
    "s": 1000000,
}
_QUANTITY_RE = re.compile(r"(\d+(?:\.\d+)?)([a-zµ]*)")


def _parse_quantity(value: Any, units: dict[str, int]) -> int:
    """Parse a number with an optional unit suffix into an integer."""
    text = str(value).strip().lower().replace(" ", "")
    if (match := _QUANTITY_RE.fullmatch(text)) is None:
        raise ValueError(f"Invalid quantity: {value}")
    number, unit = match.groups()
    if unit not in units:
        raise ValueError(f"Invalid unit: {unit}")
    amount = Decimal(number) * units[unit]
    return int(amount.to_integral_value(rounding=ROUND_HALF_UP))


def parse_ffmpeg_probesize(value: Any) -> int:
    """Parse a probe size such as 131072, 128KiB or 5M into bytes."""
    size = _parse_quantity(value, _PROBESIZE_UNITS)
    if not 32 <= size <= MAX_PROBESIZE:
        raise ValueError(f"Probe size out of range: {size}")
    return size


def parse_ffmpeg_fpsprobesize(value: Any) -> int:
    """Parse an FPS probe frame count, where -1 means automatic."""
    if isinstance(value, bool):
        raise ValueError(f"Invalid FPS probe size: {value}")  # noqa: TRY004
    if isinstance(value, int):
        frames = value
    elif isinstance(value, str):
        if not re.fullmatch(r"-?\d+", value.strip()):
            raise ValueError(f"Invalid FPS probe size: {value}")
        frames = int(value)
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"Invalid FPS probe size: {value}")
        frames = int(value)
    else:
        raise ValueError(f"Invalid FPS probe size: {value}")  # noqa: TRY004
    if not -1 <= frames <= MAX_FPSPROBESIZE:
        raise ValueError(f"FPS probe size out of range: {frames}")
    return frames


def parse_ffmpeg_analyzeduration(value: Any) -> int:
    """Parse a duration such as 1000000, 1000ms or 1s into microseconds."""
    duration = _parse_quantity(value, _ANALYZEDURATION_UNITS)
    if not 0 <= duration <= MAX_ANALYZEDURATION:
        raise ValueError(f"Analyze duration out of range: {duration}")
    return duration


def format_ffmpeg_probesize(value: int) -> str:
    """Format bytes using the largest exact unit for the form default."""
    for unit, factor in (
        ("MiB", 1024 * 1024),
        ("KiB", 1024),
        ("M", 1000000),
        ("K", 1000),
    ):
        if value and value % factor == 0:
            return f"{value // factor}{unit}"
    return str(value)


def format_ffmpeg_analyzeduration(value: int) -> str:
    """Format microseconds using the largest exact unit for the form default."""
    if value and value % 1000000 == 0:
        return f"{value // 1000000}s"
    if value and value % 1000 == 0:
        return f"{value // 1000}ms"
    return str(value)
