"""Constants for the KNX integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Final, TypedDict

from xknx.dpt.dpt_20 import HVACControllerMode
from xknx.telegram import Telegram

from homeassistant.components.climate import FAN_AUTO, FAN_OFF, HVACAction, HVACMode
from homeassistant.const import Platform
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.signal_type import SignalType

if TYPE_CHECKING:
    from .knx_module import KNXModule
    from .telegrams import TelegramDict

DOMAIN: Final = "knx"
KNX_MODULE_KEY: HassKey[KNXModule] = HassKey(DOMAIN)


@dataclass(slots=True, frozen=True)
class KnxEntityIdentifier:
    """Class to identify KNX entities in KNX frontend."""

    platform: str
    unique_id: str
    ui: bool  # ui or yaml entity


class GroupAddressEntity(TypedDict):
    """An entity using a group address, as reported to the KNX frontend."""

    platform: str
    unique_id: str
    entity_id: str | None  # None without an entity registry entry
    ui: bool
    disabled: bool  # disabled in the entity registry


class ExposeGroupAddress(TypedDict):
    """A group address of an exposed entity, as reported to the KNX frontend."""

    ga: str
    ui: bool  # ui or yaml expose


# Prefix of device identifiers created via the `knx/create_device` websocket
# command (see websocket.py). A YAML `device.id` matching this prefix is
# assumed to reference such a device verbatim and is not slugified.
UI_DEVICE_ID_PREFIX: Final = "knx_vdev_"

# Address is used for configuration and services by the
# same functions so the key has to match
KNX_ADDRESS: Final = "address"

CONF_INVERT: Final = "invert"
CONF_KNX_EXPOSE: Final = "expose"
CONF_KNX_INDIVIDUAL_ADDRESS: Final = "individual_address"
CONF_VALUE: Final = "value"

##
# Connection constants
##
CONF_KNX_CONNECTION_TYPE: Final = "connection_type"
CONF_KNX_AUTOMATIC: Final = "automatic"
CONF_KNX_ROUTING: Final = "routing"
CONF_KNX_ROUTING_BACKBONE_KEY: Final = "backbone_key"
CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE: Final = "sync_latency_tolerance"
CONF_KNX_ROUTING_SECURE: Final = "routing_secure"
CONF_KNX_TUNNELING: Final = "tunneling"
CONF_KNX_TUNNELING_TCP: Final = "tunneling_tcp"
CONF_KNX_TUNNELING_TCP_SECURE: Final = "tunneling_tcp_secure"
CONF_KNX_LOCAL_IP: Final = "local_ip"
CONF_KNX_MCAST_GRP: Final = "multicast_group"
CONF_KNX_MCAST_PORT: Final = "multicast_port"
CONF_KNX_TUNNEL_ENDPOINT_IA: Final = "tunnel_endpoint_ia"

CONF_KNX_RATE_LIMIT: Final = "rate_limit"
CONF_KNX_ROUTE_BACK: Final = "route_back"
CONF_KNX_STATE_UPDATER: Final = "state_updater"
CONF_KNX_DEFAULT_STATE_UPDATER: Final = True
CONF_KNX_DEFAULT_RATE_LIMIT: Final = 0

DEFAULT_ROUTING_IA: Final = "0.0.240"

CONF_KNX_TELEGRAM_DB_BACKEND: Final = "telegram_db_backend"
CONF_KNX_TELEGRAM_DB_RETENTION_DAYS: Final = "telegram_db_retention_days"
CONF_KNX_TELEGRAM_DB_LOAD_HOURS: Final = "telegram_db_load_hours"
CONF_KNX_TELEGRAM_DB_POSTGRES_DSN: Final = "telegram_db_postgres_dsn"

CONF_KNX_TELEGRAM_DB_HOST: Final = "host"
CONF_KNX_TELEGRAM_DB_PORT: Final = "port"
CONF_KNX_TELEGRAM_DB_USER: Final = "user"
CONF_KNX_TELEGRAM_DB_PASSWORD: Final = "password"
CONF_KNX_TELEGRAM_DB_DATABASE: Final = "database"
CONF_KNX_TELEGRAM_DB_TLS: Final = "tls"

KNX_TELEGRAM_BACKEND_SQLITE: Final = "sqlite"
KNX_TELEGRAM_BACKEND_POSTGRES: Final = "postgres"

KNX_TELEGRAM_DB_RETENTION_DEFAULT: Final = 10  # days
KNX_TELEGRAM_LOAD_HOURS_DEFAULT: Final = 24  # 1 day
KNX_TELEGRAM_DB_PATH_SQLITE: Final = "knx/telegrams.db"  # relative to STORAGE_DIR

# Event for KNX telegram sender attribution in Activity.
EVENT_KNX_STATE_CHANGED = "knx_state_changed"

SIGNAL_KNX_CONNECTION_STATE_CHANGED: SignalType[()] = SignalType(
    "knx_connection_state_changed"
)

# dispatcher signal for KNX interface device triggers
SIGNAL_KNX_TELEGRAM: SignalType[Telegram, TelegramDict] = SignalType("knx_telegram")
SIGNAL_KNX_DATA_SECURE_ISSUE_TELEGRAM: SignalType[Telegram, TelegramDict] = SignalType(
    "knx_data_secure_issue_telegram"
)

##
# Secure constants
##
CONST_KNX_STORAGE_KEY: Final = "knx/"
CONF_KNX_KNXKEY_FILENAME: Final = "knxkeys_filename"
CONF_KNX_KNXKEY_PASSWORD: Final = "knxkeys_password"

CONF_KNX_SECURE_USER_ID: Final = "user_id"
CONF_KNX_SECURE_USER_PASSWORD: Final = "user_password"
CONF_KNX_SECURE_DEVICE_AUTHENTICATION: Final = "device_authentication"


CONF_DEFAULT_ENTITY_ID: Final = "default_entity_id"
CONF_CONTEXT_TIMEOUT: Final = "context_timeout"
CONF_IGNORE_INTERNAL_STATE: Final = "ignore_internal_state"
CONF_PAYLOAD_LENGTH: Final = "payload_length"
CONF_RESET_AFTER: Final = "reset_after"
CONF_RESPOND_TO_READ: Final = "respond_to_read"
CONF_STATE_ADDRESS: Final = "state_address"
CONF_SYNC_STATE: Final = "sync_state"

# original hass yaml config
DATA_HASS_CONFIG: Final = "knx_hass_config"

ATTR_COUNTER: Final = "counter"
ATTR_SOURCE: Final = "source"


type AsyncMessageCallbackType = Callable[[Telegram], Awaitable[None]]
type MessageCallbackType = Callable[[Telegram], None]

REPAIR_ISSUE_DATA_SECURE_GROUP_KEY: Final = "data_secure_group_key_issue"
REPAIR_ISSUE_ENTITY_VALIDATION_ERROR: Final = "entity_validation_error"
REPAIR_ISSUE_EXPOSE_VALIDATION_ERROR: Final = "expose_validation_error"
REPAIR_ISSUE_TIME_SERVER_VALIDATION_ERROR: Final = "time_server_validation_error"
REPAIR_ISSUE_TELEGRAM_BACKEND_ERROR: Final = "telegram_backend_error"


class KNXConfigEntryData(TypedDict, total=False):
    """Config entry data for the KNX integration."""

    connection_type: str
    individual_address: str
    local_ip: str | None  # not required
    multicast_group: str
    multicast_port: int
    route_back: bool  # not required
    host: str  # only required for tunneling
    port: int  # only required for tunneling
    tunnel_endpoint_ia: str | None  # tunneling only - not required (use get())
    # KNX secure
    user_id: int | None  # not required
    user_password: str | None  # not required
    device_authentication: str | None  # not required
    knxkeys_filename: str | None  # not required
    knxkeys_password: str | None  # not required
    backbone_key: str | None  # not required
    sync_latency_tolerance: int | None  # not required


class KNXConfigEntryOptions(TypedDict, total=False):
    """Config entry options for the KNX integration."""

    state_updater: bool  # default state updater: True -> expire 60; False -> init
    rate_limit: int
    #   Integration only (not forwarded to xknx)
    telegram_db_retention_days: int
    telegram_db_load_hours: int
    telegram_db_backend: str  # sqlite | postgres
    telegram_db_postgres_dsn: str


class ColorTempModes(Enum):
    """Color temperature modes for config validation."""

    # YAML uses Enum.name (with probatio.Upper), UI uses Enum.value for lookup
    ABSOLUTE = "7.600"
    ABSOLUTE_FLOAT = "9"
    RELATIVE = "5.001"


class FanZeroMode(StrEnum):
    """Enum for setting the fan zero mode."""

    OFF = FAN_OFF
    AUTO = FAN_AUTO


SUPPORTED_PLATFORMS_YAML: Final = {
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DATE,
    Platform.DATETIME,
    Platform.FAN,
    Platform.LIGHT,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SCENE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.TIME,
    Platform.VALVE,
    Platform.WEATHER,
}

# read-only platforms raising when added with `EntityCategory.CONFIG`
PLATFORMS_WITHOUT_CONFIG_CATEGORY: Final = frozenset(
    {Platform.BINARY_SENSOR, Platform.SENSOR}
)

SUPPORTED_PLATFORMS_UI: Final = {
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DATE,
    Platform.FAN,
    Platform.DATETIME,
    Platform.LIGHT,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SCENE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.TIME,
    Platform.VALVE,
    Platform.WEATHER,
}

# Map KNX controller modes to HA modes. This list might not be complete.
CONTROLLER_MODES: Final = {
    # Map DPT 20.105 HVAC control modes
    HVACControllerMode.AUTO: HVACMode.AUTO,
    HVACControllerMode.HEAT: HVACMode.HEAT,
    HVACControllerMode.COOL: HVACMode.COOL,
    HVACControllerMode.OFF: HVACMode.OFF,
    HVACControllerMode.FAN_ONLY: HVACMode.FAN_ONLY,
    HVACControllerMode.DEHUMIDIFICATION: HVACMode.DRY,
}

CURRENT_HVAC_ACTIONS: Final = {
    HVACMode.HEAT: HVACAction.HEATING,
    HVACMode.COOL: HVACAction.COOLING,
    HVACMode.OFF: HVACAction.OFF,
    HVACMode.FAN_ONLY: HVACAction.FAN,
    HVACMode.DRY: HVACAction.DRYING,
}


class CoverConf:
    """Common config keys for cover."""

    TRAVELLING_TIME_DOWN: Final = "travelling_time_down"
    TRAVELLING_TIME_UP: Final = "travelling_time_up"
    INVERT_UPDOWN: Final = "invert_updown"
    INVERT_POSITION: Final = "invert_position"
    INVERT_ANGLE: Final = "invert_angle"
    OPEN_TILT_POSITION: Final = "open_tilt_position"


class ClimateConf:
    """Common config keys for climate."""

    MIN_TEMP: Final = "min_temp"
    MAX_TEMP: Final = "max_temp"
    TEMPERATURE_STEP: Final = "temperature_step"
    SETPOINT_SHIFT_MAX: Final = "setpoint_shift_max"
    SETPOINT_SHIFT_MIN: Final = "setpoint_shift_min"

    ON_OFF_INVERT: Final = "on_off_invert"

    OPERATION_MODES: Final = "operation_modes"
    CONTROLLER_MODES: Final = "controller_modes"
    DEFAULT_CONTROLLER_MODE: Final = "default_controller_mode"

    FAN_MAX_STEP: Final = "fan_max_step"
    FAN_SPEED_MODE: Final = "fan_speed_mode"
    FAN_ZERO_MODE: Final = "fan_zero_mode"


class FanConf:
    """Common config keys for fan."""

    MAX_STEP: Final = "max_step"


class NumberConf:
    """Common config keys for number."""

    MAX: Final = "max"
    MIN: Final = "min"
    STEP: Final = "step"


class SceneConf:
    """Common config keys for scene."""

    SCENE_NUMBER: Final = "scene_number"


class SelectConf:
    """Config keys for select."""

    # shared between YAML and UI
    OPTIONS: Final = "options"
    OPTION: Final = "option"
    # UI only
    OPTIONS_SOURCE: Final = "options_source"
    GA_ENUM: Final = "ga_enum"
    GA_CUSTOM: Final = "ga_custom"
    CUSTOM_OPTIONS: Final = "custom_options"


class ValveConf:
    """Common config keys for cover."""

    TRAVELLING_TIME_CLOSE: Final = "travelling_time_close"
    TRAVELLING_TIME_OPEN: Final = "travelling_time_open"
    INVERT_OPEN_CLOSE: Final = "invert_open_close"
    INVERT_POSITION: Final = "invert_position"
