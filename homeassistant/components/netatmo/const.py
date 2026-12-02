"""Constants used by the Netatmo component."""

from enum import StrEnum

from homeassistant.const import Platform

API = "api"

DOMAIN = "netatmo"
MANUFACTURER = "Netatmo"
DEFAULT_ATTRIBUTION = f"Data provided by {MANUFACTURER}"

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.FAN,
    Platform.LIGHT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONF_URL_SECURITY = "https://home.netatmo.com/security"
CONF_URL_ENERGY = "https://my.netatmo.com/app/energy"
CONF_URL_WEATHER = "https://my.netatmo.com/app/weather"
CONF_URL_CONTROL = "https://home.netatmo.com/control"
CONF_URL_PUBLIC_WEATHER = "https://weathermap.netatmo.com/"

CONF_PUBLIC = "public_sensor_config"
CAMERA_DATA = "netatmo_camera"
HOME_DATA = "netatmo_home_data"
SIGNAL_NAME = "signal_name"

API_SCOPES_EXCLUDED_FROM_CLOUD = [
    "access_cameraextnoc2",
    "access_camerapro",
    "access_doorbell",
    "read_boreal",
    "read_cameraextnoc2",
    "read_doorbell",
    "read_mhs1",
    "write_cameraextnoc2",
    "write_mhs1",
]

NETATMO_CREATE_BOILER_BINARY_SENSOR = "netatmo_create_boiler_binary_sensor"
NETATMO_CREATE_CAMERA = "netatmo_create_camera"
NETATMO_CREATE_CAMERA_LIGHT = "netatmo_create_camera_light"
NETATMO_CREATE_CLIMATE = "netatmo_create_climate"
NETATMO_CREATE_CLIMATE_BATTERY_SENSOR = "netatmo_create_climate_battery_sensor"
NETATMO_CREATE_COVER = "netatmo_create_cover"
NETATMO_CREATE_CONNECTIVITY_BINARY_SENSOR = "netatmo_create_connectivity_binary_sensor"
NETATMO_CREATE_BUTTON = "netatmo_create_button"
NETATMO_CREATE_FAN = "netatmo_create_fan"
NETATMO_CREATE_LEGACY_SENSOR = "netatmo_create_legacy_sensor"
NETATMO_CREATE_LIGHT = "netatmo_create_light"
NETATMO_CREATE_OPENING_BINARY_SENSOR = "netatmo_create_opening_binary_sensor"
NETATMO_CREATE_ROOM_SENSOR = "netatmo_create_room_sensor"
NETATMO_CREATE_SELECT = "netatmo_create_select"
NETATMO_CREATE_SENSOR = "netatmo_create_sensor"
NETATMO_CREATE_SWITCH = "netatmo_create_switch"
NETATMO_CREATE_WEATHER_BINARY_SENSOR = "netatmo_create_weather_binary_sensor"
NETATMO_CREATE_WEATHER_SENSOR = "netatmo_create_weather_sensor"

CONF_AREA_NAME = "area_name"
CONF_CLOUDHOOK_URL = "cloudhook_url"
CONF_LAT_NE = "lat_ne"
CONF_LAT_SW = "lat_sw"
CONF_LON_NE = "lon_ne"
CONF_LON_SW = "lon_sw"
CONF_NEW_AREA = "new_area"
CONF_PUBLIC_MODE = "mode"
CONF_WEATHER_AREAS = "weather_areas"

OAUTH2_AUTHORIZE = "https://api.netatmo.com/oauth2/authorize"
OAUTH2_TOKEN = "https://api.netatmo.com/oauth2/token"

NETATMO_EVENT = "netatmo_event"

DEFAULT_DISCOVERY = True
DEFAULT_PERSON = "unknown"
DEFAULT_WEBHOOKS = False

ATTR_DEVICE_ID = "device_id"
ATTR_EVENT_TYPE = "event_type"
ATTR_FACE_URL = "face_url"
ATTR_HEATING_POWER_REQUEST = "heating_power_request"
ATTR_HOME_ID = "home_id"
ATTR_HOME_NAME = "home_name"
ATTR_ID = "id"
ATTR_IS_KNOWN = "is_known"
ATTR_NAME = "name"
ATTR_PERSONS = "persons"
ATTR_PSEUDO = "pseudo"
ATTR_SCHEDULE_ID = "schedule_id"
ATTR_SELECTED_SCHEDULE = "selected_schedule"
ATTR_SELECTED_SCHEDULE_ID = "selected_schedule_id"


# Climate events
EVENT_TYPE_CANCEL_SET_POINT = "cancel_set_point"
EVENT_TYPE_SCHEDULE = "schedule"
EVENT_TYPE_SET_POINT = "set_point"
EVENT_TYPE_THERM_MODE = "therm_mode"
# Camera events
EVENT_TYPE_ANIMAL = "animal"
EVENT_TYPE_HUMAN = "human"
EVENT_TYPE_MOVEMENT = "movement"
EVENT_TYPE_OUTDOOR = "outdoor"
EVENT_TYPE_PERSON = "person"
EVENT_TYPE_PERSON_AWAY = "person_away"
EVENT_TYPE_VEHICLE = "vehicle"
EVENT_TYPE_LIGHT_MODE = "light_mode"
# Door tags
EVENT_TYPE_ALARM_STARTED = "alarm_started"
EVENT_TYPE_TAG_BIG_MOVE = "tag_big_move"
EVENT_TYPE_TAG_OPEN = "tag_open"
EVENT_TYPE_TAG_SMALL_MOVE = "tag_small_move"
# Generic events
EVENT_TYPE_CONNECTION = "connection"
EVENT_TYPE_DISCONNECTION = "disconnection"
EVENT_TYPE_MODULE_CONNECT = "module_connect"
EVENT_TYPE_MODULE_DISCONNECT = "module_disconnect"
EVENT_TYPE_OFF = "off"
EVENT_TYPE_ON = "on"

CAMERA_TRIGGERS = [
    EVENT_TYPE_CONNECTION,
    EVENT_TYPE_DISCONNECTION,
    EVENT_TYPE_LIGHT_MODE,
    EVENT_TYPE_OFF,
    EVENT_TYPE_ON,
]

DOORBELL_TRIGGERS = [
    EVENT_TYPE_CONNECTION,
    EVENT_TYPE_DISCONNECTION,
]

OUTDOOR_CAMERA_TRIGGERS = [
    EVENT_TYPE_ANIMAL,
    EVENT_TYPE_HUMAN,
    EVENT_TYPE_OUTDOOR,
    EVENT_TYPE_VEHICLE,
]
INDOOR_CAMERA_TRIGGERS = [
    EVENT_TYPE_ALARM_STARTED,
    EVENT_TYPE_MOVEMENT,
    EVENT_TYPE_PERSON_AWAY,
    EVENT_TYPE_PERSON,
]
DOOR_TAG_TRIGGERS = [
    EVENT_TYPE_TAG_BIG_MOVE,
    EVENT_TYPE_TAG_OPEN,
    EVENT_TYPE_TAG_SMALL_MOVE,
]
CLIMATE_TRIGGERS = [
    EVENT_TYPE_CANCEL_SET_POINT,
    EVENT_TYPE_SET_POINT,
    EVENT_TYPE_THERM_MODE,
]
EVENT_ID_MAP = {
    EVENT_TYPE_ALARM_STARTED: "device_id",
    EVENT_TYPE_ANIMAL: "device_id",
    EVENT_TYPE_HUMAN: "device_id",
    EVENT_TYPE_MOVEMENT: "device_id",
    EVENT_TYPE_OUTDOOR: "device_id",
    EVENT_TYPE_PERSON_AWAY: "device_id",
    EVENT_TYPE_PERSON: "device_id",
    EVENT_TYPE_VEHICLE: "device_id",
    EVENT_TYPE_CANCEL_SET_POINT: "room_id",
    EVENT_TYPE_TAG_BIG_MOVE: "device_id",
    EVENT_TYPE_TAG_OPEN: "device_id",
    EVENT_TYPE_TAG_SMALL_MOVE: "device_id",
    EVENT_TYPE_LIGHT_MODE: "device_id",
    EVENT_TYPE_MODULE_CONNECT: "module_id",
    EVENT_TYPE_MODULE_DISCONNECT: "module_id",
    EVENT_TYPE_SET_POINT: "room_id",
    EVENT_TYPE_THERM_MODE: "home_id",
}

MODE_LIGHT_AUTO = "auto"
MODE_LIGHT_OFF = "off"
MODE_LIGHT_ON = "on"
CAMERA_LIGHT_MODES = [MODE_LIGHT_ON, MODE_LIGHT_OFF, MODE_LIGHT_AUTO]

# Door tag categories
DOORTAG_CATEGORY_DOOR = "door"
DOORTAG_CATEGORY_FURNITURE = "furniture"
DOORTAG_CATEGORY_GARAGE = "garage"
DOORTAG_CATEGORY_GATE = "gate"
DOORTAG_CATEGORY_OTHER = "other"
DOORTAG_CATEGORY_WINDOW = "window"
# Door tag statuses
DOORTAG_STATUS_CALIBRATING = "calibrating"
DOORTAG_STATUS_CALIBRATION_FAILED = "calibration_failed"
DOORTAG_STATUS_CLOSED = "closed"
DOORTAG_STATUS_MAINTENANCE = "maintenance"
DOORTAG_STATUS_NO_NEWS = "no_news"
DOORTAG_STATUS_OPEN = "open"
DOORTAG_STATUS_UNDEFINED = "undefined"
DOORTAG_STATUS_WEAK_SIGNAL = "weak_signal"

# Webhook push_types MUST follow exactly Netatmo's naming on products!
# See https://dev.netatmo.com/apidocumentation
# e.g. cameras: NACamera, NOC, etc.
WEBHOOK_ACTIVATION = "webhook_activation"
WEBHOOK_DEACTIVATION = "webhook_deactivation"
WEBHOOK_NACAMERA_CONNECTION = "NACamera-connection"
WEBHOOK_NOCAMERA_CONNECTION = "NOC-connection"
WEBHOOK_NDB_CONNECTION = "NDB-connection"
WEBHOOK_PUSH_TYPE = "push_type"

WEBHOOK_RETRY_DELAY = 30
MAX_WEBHOOK_RETRY_DELAY = 3600
# Netatmo's answer to registering while the application already has a webhook
WEBHOOK_LIMIT_REACHED_CODE = "WH009"
# Activations can take one to two minutes to arrive
WEBHOOK_REARM_GRACE = 150
# Netatmo refuses a registration that follows a drop too closely
WEBHOOK_REARM_PAUSE = 10

CAMERA_CONNECTION_WEBHOOKS = [
    WEBHOOK_NACAMERA_CONNECTION,
    WEBHOOK_NOCAMERA_CONNECTION,
    WEBHOOK_NDB_CONNECTION,
]

# Alimentation status (alim_status) for cameras and door bells (NDB).
# For NDB there is no monitoring attribute in status but only alim_status.
# 2 = Full power/online for NDB (and also Correct power adapter for NACamera).
NETATMO_ALIM_STATUS_ONLINE = 2


class NetatmoService(StrEnum):
    """Store keys for Netatmo services."""

    SET_CAMERA_LIGHT = "set_camera_light"
    SET_SCHEDULE = "set_schedule"
    SET_PRESET_MODE_WITH_END_DATETIME = "set_preset_mode_with_end_datetime"
    SET_TEMPERATURE_WITH_END_DATETIME = "set_temperature_with_end_datetime"
    SET_TEMPERATURE_WITH_TIME_PERIOD = "set_temperature_with_time_period"
    CLEAR_TEMPERATURE_SETTING = "clear_temperature_setting"
    SET_PERSONS_HOME = "set_persons_home"
    SET_PERSON_AWAY = "set_person_away"
    REGISTER_WEBHOOK = "register_webhook"
    UNREGISTER_WEBHOOK = "unregister_webhook"


class NetatmoServiceArgument(StrEnum):
    """Store keys for Netatmo service arguments."""

    CAMERA_LIGHT_MODE = "camera_light_mode"
    SCHEDULE_NAME = "schedule_name"
    PRESET_MODE = "preset_mode"
    END_DATETIME = "end_datetime"
    TARGET_TEMPERATURE = "target_temperature"
    TIME_PERIOD = "time_period"
    PERSONS = "persons"
    PERSON = "person"


NETATMO_DOORBELLS = ["NDB"]
