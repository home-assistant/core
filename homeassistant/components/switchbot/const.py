"""Constants for the switchbot integration."""

from enum import StrEnum

import switchbot
from switchbot import SwitchbotModel

DOMAIN = "switchbot"
MANUFACTURER = "switchbot"

OAUTH_CLIENT_ID = "RuCCpYJPMcuZsWOfupJQYmuIPr"

# Config Attributes

DEFAULT_NAME = "Switchbot"


class SupportedModels(StrEnum):
    """Supported Switchbot models."""

    BOT = "bot"
    BULB = "bulb"
    CEILING_LIGHT = "ceiling_light"
    CEILING_LIGHT_PRO = "ceiling_light_pro"
    CURTAIN = "curtain"
    CURTAIN_3 = "curtain_3"
    METER = "meter"
    METER_PLUS = "meter_plus"
    METER_PRO = "meter_pro"
    METER_PRO_CO2 = "meter_pro_co2"
    INDOOR_OUTDOOR_THERMO_HYGROMETER = "indoor_outdoor_thermo_hygrometer"
    LIGHT_STRIP = "light_strip"
    CONTACT = "contact"
    PLUG_MINI_US = "plug_mini_us"
    PLUG_MINI_JP = "plug_mini_jp"
    MOTION = "motion"
    PRESENCE_SENSOR = "presence_sensor"
    HUMIDIFIER = "humidifier"
    LOCK = "lock"
    LOCK_PRO = "lock_pro"
    BLIND_TILT = "blind_tilt"
    HUB2 = "hub2"
    RELAY_SWITCH_1PM = "relay_switch_1pm"
    RELAY_SWITCH_1 = "relay_switch_1"
    LEAK = "leak"
    REMOTE = "remote"
    ROLLER_SHADE = "roller_shade"
    HUBMINI_MATTER = "hubmini_matter"
    CIRCULATOR_FAN = "circulator_fan"
    CIRCULATOR_FAN_PRO = "circulator_fan_pro"
    K20_VACUUM = "k20_vacuum"
    S10_VACUUM = "s10_vacuum"
    K10_VACUUM = "k10_vacuum"
    K10_PRO_VACUUM = "k10_pro_vacuum"
    K10_PRO_COMBO_VACUUM = "k10_pro_combo_vacumm"
    HUB3 = "hub3"
    HUB4 = "hub4"
    LOCK_LITE = "lock_lite"
    LOCK_ULTRA = "lock_ultra"
    LOCK_NANO = "lock_nano"
    LOCK_ULTRA_MAX = "lock_ultra_max"
    AIR_PURIFIER_JP = "air_purifier_jp"
    AIR_PURIFIER_US = "air_purifier_us"
    AIR_PURIFIER_TABLE_JP = "air_purifier_table_jp"
    AIR_PURIFIER_TABLE_US = "air_purifier_table_us"
    EVAPORATIVE_HUMIDIFIER = "evaporative_humidifier"
    FLOOR_LAMP = "floor_lamp"
    STRIP_LIGHT_3 = "strip_light_3"
    RGBICWW_STRIP_LIGHT = "rgbicww_strip_light"
    RGBICWW_FLOOR_LAMP = "rgbicww_floor_lamp"
    RGBICWW_CEILING_LIGHT = "rgbicww_ceiling_light"
    RGBICWW_LIGHT_BARS = "rgbicww_light_bars"
    PERMANENT_OUTDOOR_LIGHT = "permanent_outdoor_light"
    PLUG_MINI_EU = "plug_mini_eu"
    OUTDOOR_PLUG_EU = "outdoor_plug_eu"
    PLUG_MINI_IT = "plug_mini_it"
    RELAY_SWITCH_2PM = "relay_switch_2pm"
    K11_PLUS_VACUUM = "k11+_vacuum"
    GARAGE_DOOR_OPENER = "garage_door_opener"
    CLIMATE_PANEL = "climate_panel"
    SMART_THERMOSTAT_RADIATOR = "smart_thermostat_radiator"
    S20_VACUUM = "s20_vacuum"
    ART_FRAME = "art_frame"
    ART_FRAME_2 = "art_frame_luma"
    E_INK_PHOTO_MAGNET = "ai_memory_frame"
    KEYPAD = "keypad"
    KEYPAD_VISION = "keypad_vision"
    KEYPAD_VISION_PRO = "keypad_vision_pro"
    LOCK_VISION_PRO = "lock_vision_pro"
    LOCK_VISION = "lock_vision"
    LOCK_PRO_WIFI = "lock_pro_wifi"
    WEATHER_STATION = "weather_station"
    STANDING_FAN = "standing_fan"
    UNIVERSAL_REMOTE = "universal_remote"
    CANDLE_WARMER_LAMP = "candle_warmer_lamp"
    RGBIC_NEON_ROPE_LIGHT = "rgbic_neon_rope_light"
    RGBIC_NEON_WIRE_ROPE_LIGHT = "rgbic_neon_wire_rope_light"


CONNECTABLE_SUPPORTED_MODEL_TYPES = {
    SwitchbotModel.BOT: SupportedModels.BOT,
    SwitchbotModel.CURTAIN: SupportedModels.CURTAIN,
    SwitchbotModel.CURTAIN_3: SupportedModels.CURTAIN_3,
    SwitchbotModel.PLUG_MINI_US: SupportedModels.PLUG_MINI_US,
    SwitchbotModel.PLUG_MINI_JP: SupportedModels.PLUG_MINI_JP,
    SwitchbotModel.COLOR_BULB: SupportedModels.BULB,
    SwitchbotModel.LIGHT_STRIP: SupportedModels.LIGHT_STRIP,
    SwitchbotModel.CEILING_LIGHT: SupportedModels.CEILING_LIGHT,
    SwitchbotModel.CEILING_LIGHT_PRO: SupportedModels.CEILING_LIGHT_PRO,
    SwitchbotModel.HUMIDIFIER: SupportedModels.HUMIDIFIER,
    SwitchbotModel.LOCK: SupportedModels.LOCK,
    SwitchbotModel.LOCK_PRO: SupportedModels.LOCK_PRO,
    SwitchbotModel.BLIND_TILT: SupportedModels.BLIND_TILT,
    SwitchbotModel.HUB2: SupportedModels.HUB2,
    SwitchbotModel.RELAY_SWITCH_1PM: SupportedModels.RELAY_SWITCH_1PM,
    SwitchbotModel.RELAY_SWITCH_1: SupportedModels.RELAY_SWITCH_1,
    SwitchbotModel.ROLLER_SHADE: SupportedModels.ROLLER_SHADE,
    SwitchbotModel.CIRCULATOR_FAN: SupportedModels.CIRCULATOR_FAN,
    SwitchbotModel.CIRCULATOR_FAN_PRO: SupportedModels.CIRCULATOR_FAN_PRO,
    SwitchbotModel.K20_VACUUM: SupportedModels.K20_VACUUM,
    SwitchbotModel.S10_VACUUM: SupportedModels.S10_VACUUM,
    SwitchbotModel.S20_VACUUM: SupportedModels.S20_VACUUM,
    SwitchbotModel.K10_VACUUM: SupportedModels.K10_VACUUM,
    SwitchbotModel.K10_PRO_VACUUM: SupportedModels.K10_PRO_VACUUM,
    SwitchbotModel.K10_PRO_COMBO_VACUUM: SupportedModels.K10_PRO_COMBO_VACUUM,
    SwitchbotModel.LOCK_LITE: SupportedModels.LOCK_LITE,
    SwitchbotModel.LOCK_ULTRA: SupportedModels.LOCK_ULTRA,
    SwitchbotModel.LOCK_NANO: SupportedModels.LOCK_NANO,
    SwitchbotModel.LOCK_ULTRA_MAX: SupportedModels.LOCK_ULTRA_MAX,
    SwitchbotModel.AIR_PURIFIER_JP: SupportedModels.AIR_PURIFIER_JP,
    SwitchbotModel.AIR_PURIFIER_US: SupportedModels.AIR_PURIFIER_US,
    SwitchbotModel.AIR_PURIFIER_TABLE_JP: SupportedModels.AIR_PURIFIER_TABLE_JP,
    SwitchbotModel.AIR_PURIFIER_TABLE_US: SupportedModels.AIR_PURIFIER_TABLE_US,
    SwitchbotModel.EVAPORATIVE_HUMIDIFIER: SupportedModels.EVAPORATIVE_HUMIDIFIER,
    SwitchbotModel.FLOOR_LAMP: SupportedModels.FLOOR_LAMP,
    SwitchbotModel.STRIP_LIGHT_3: SupportedModels.STRIP_LIGHT_3,
    SwitchbotModel.RGBICWW_STRIP_LIGHT: SupportedModels.RGBICWW_STRIP_LIGHT,
    SwitchbotModel.RGBICWW_FLOOR_LAMP: SupportedModels.RGBICWW_FLOOR_LAMP,
    SwitchbotModel.RGBICWW_CEILING_LIGHT: SupportedModels.RGBICWW_CEILING_LIGHT,
    SwitchbotModel.RGBICWW_LIGHT_BARS: SupportedModels.RGBICWW_LIGHT_BARS,
    SwitchbotModel.PERMANENT_OUTDOOR_LIGHT: SupportedModels.PERMANENT_OUTDOOR_LIGHT,
    SwitchbotModel.PLUG_MINI_EU: SupportedModels.PLUG_MINI_EU,
    SwitchbotModel.OUTDOOR_PLUG_EU: SupportedModels.OUTDOOR_PLUG_EU,
    SwitchbotModel.PLUG_MINI_IT: SupportedModels.PLUG_MINI_IT,
    SwitchbotModel.RELAY_SWITCH_2PM: SupportedModels.RELAY_SWITCH_2PM,
    SwitchbotModel.K11_VACUUM: SupportedModels.K11_PLUS_VACUUM,
    SwitchbotModel.GARAGE_DOOR_OPENER: SupportedModels.GARAGE_DOOR_OPENER,
    SwitchbotModel.CLIMATE_PANEL: SupportedModels.CLIMATE_PANEL,
    SwitchbotModel.SMART_THERMOSTAT_RADIATOR: SupportedModels.SMART_THERMOSTAT_RADIATOR,
    SwitchbotModel.ART_FRAME: SupportedModels.ART_FRAME,
    SwitchbotModel.ART_FRAME_2: SupportedModels.ART_FRAME_2,
    SwitchbotModel.E_INK_PHOTO_MAGNET: SupportedModels.E_INK_PHOTO_MAGNET,
    SwitchbotModel.KEYPAD_VISION: SupportedModels.KEYPAD_VISION,
    SwitchbotModel.KEYPAD_VISION_PRO: SupportedModels.KEYPAD_VISION_PRO,
    SwitchbotModel.METER_PRO_CO2: SupportedModels.METER_PRO_CO2,
    SwitchbotModel.LOCK_VISION_PRO: SupportedModels.LOCK_VISION_PRO,
    SwitchbotModel.LOCK_VISION: SupportedModels.LOCK_VISION,
    SwitchbotModel.LOCK_PRO_WIFI: SupportedModels.LOCK_PRO_WIFI,
    SwitchbotModel.STANDING_FAN: SupportedModels.STANDING_FAN,
    SwitchbotModel.UNIVERSAL_REMOTE: SupportedModels.UNIVERSAL_REMOTE,
    SwitchbotModel.CANDLE_WARMER_LAMP: SupportedModels.CANDLE_WARMER_LAMP,
    SwitchbotModel.RGBIC_NEON_ROPE_LIGHT: SupportedModels.RGBIC_NEON_ROPE_LIGHT,
    SwitchbotModel.RGBIC_NEON_WIRE_ROPE_LIGHT: (
        SupportedModels.RGBIC_NEON_WIRE_ROPE_LIGHT
    ),
}

NON_CONNECTABLE_SUPPORTED_MODEL_TYPES = {
    SwitchbotModel.METER: SupportedModels.METER,
    SwitchbotModel.METER_PLUS: SupportedModels.METER_PLUS,
    SwitchbotModel.METER_PRO: SupportedModels.METER_PRO,
    SwitchbotModel.METER_PRO_CO2: SupportedModels.METER_PRO_CO2,
    SwitchbotModel.INDOOR_OUTDOOR_THERMO_HYGROMETER: (
        SupportedModels.INDOOR_OUTDOOR_THERMO_HYGROMETER
    ),
    SwitchbotModel.CONTACT_SENSOR: SupportedModels.CONTACT,
    SwitchbotModel.MOTION_SENSOR: SupportedModels.MOTION,
    SwitchbotModel.PRESENCE_SENSOR: SupportedModels.PRESENCE_SENSOR,
    SwitchbotModel.LEAK: SupportedModels.LEAK,
    SwitchbotModel.REMOTE: SupportedModels.REMOTE,
    SwitchbotModel.HUBMINI_MATTER: SupportedModels.HUBMINI_MATTER,
    SwitchbotModel.HUB3: SupportedModels.HUB3,
    SwitchbotModel.HUB4: SupportedModels.HUB4,
    SwitchbotModel.CLIMATE_PANEL: SupportedModels.CLIMATE_PANEL,
    SwitchbotModel.WEATHER_STATION: SupportedModels.WEATHER_STATION,
    SwitchbotModel.KEYPAD: SupportedModels.KEYPAD,
}

SUPPORTED_MODEL_TYPES = (
    CONNECTABLE_SUPPORTED_MODEL_TYPES | NON_CONNECTABLE_SUPPORTED_MODEL_TYPES
)

ENCRYPTED_MODELS = {
    SwitchbotModel.RELAY_SWITCH_1,
    SwitchbotModel.RELAY_SWITCH_1PM,
    SwitchbotModel.LOCK,
    SwitchbotModel.LOCK_PRO,
    SwitchbotModel.LOCK_LITE,
    SwitchbotModel.LOCK_ULTRA,
    SwitchbotModel.LOCK_NANO,
    SwitchbotModel.LOCK_ULTRA_MAX,
    SwitchbotModel.AIR_PURIFIER_JP,
    SwitchbotModel.AIR_PURIFIER_US,
    SwitchbotModel.AIR_PURIFIER_TABLE_JP,
    SwitchbotModel.AIR_PURIFIER_TABLE_US,
    SwitchbotModel.EVAPORATIVE_HUMIDIFIER,
    SwitchbotModel.FLOOR_LAMP,
    SwitchbotModel.STRIP_LIGHT_3,
    SwitchbotModel.RGBICWW_STRIP_LIGHT,
    SwitchbotModel.RGBICWW_FLOOR_LAMP,
    SwitchbotModel.RGBICWW_CEILING_LIGHT,
    SwitchbotModel.RGBICWW_LIGHT_BARS,
    SwitchbotModel.PERMANENT_OUTDOOR_LIGHT,
    SwitchbotModel.PLUG_MINI_EU,
    SwitchbotModel.OUTDOOR_PLUG_EU,
    SwitchbotModel.PLUG_MINI_IT,
    SwitchbotModel.RELAY_SWITCH_2PM,
    SwitchbotModel.GARAGE_DOOR_OPENER,
    SwitchbotModel.SMART_THERMOSTAT_RADIATOR,
    SwitchbotModel.ART_FRAME,
    SwitchbotModel.ART_FRAME_2,
    SwitchbotModel.E_INK_PHOTO_MAGNET,
    SwitchbotModel.KEYPAD_VISION,
    SwitchbotModel.KEYPAD_VISION_PRO,
    SwitchbotModel.LOCK_VISION_PRO,
    SwitchbotModel.LOCK_VISION,
    SwitchbotModel.LOCK_PRO_WIFI,
    SwitchbotModel.CANDLE_WARMER_LAMP,
    SwitchbotModel.CIRCULATOR_FAN_PRO,
    SwitchbotModel.RGBIC_NEON_ROPE_LIGHT,
    SwitchbotModel.RGBIC_NEON_WIRE_ROPE_LIGHT,
}

ENCRYPTED_SWITCHBOT_MODEL_TO_CLASS: dict[
    SwitchbotModel, switchbot.SwitchbotEncryptedDevice
] = {
    SwitchbotModel.LOCK: switchbot.SwitchbotLock,
    SwitchbotModel.LOCK_PRO: switchbot.SwitchbotLock,
    SwitchbotModel.RELAY_SWITCH_1PM: switchbot.SwitchbotRelaySwitch,
    SwitchbotModel.RELAY_SWITCH_1: switchbot.SwitchbotRelaySwitch,
    SwitchbotModel.LOCK_LITE: switchbot.SwitchbotLock,
    SwitchbotModel.LOCK_ULTRA: switchbot.SwitchbotLock,
    SwitchbotModel.LOCK_NANO: switchbot.SwitchbotLock,
    SwitchbotModel.LOCK_ULTRA_MAX: switchbot.SwitchbotLock,
    SwitchbotModel.AIR_PURIFIER_JP: switchbot.SwitchbotAirPurifier,
    SwitchbotModel.AIR_PURIFIER_US: switchbot.SwitchbotAirPurifier,
    SwitchbotModel.AIR_PURIFIER_TABLE_JP: switchbot.SwitchbotAirPurifier,
    SwitchbotModel.AIR_PURIFIER_TABLE_US: switchbot.SwitchbotAirPurifier,
    SwitchbotModel.EVAPORATIVE_HUMIDIFIER: switchbot.SwitchbotEvaporativeHumidifier,
    SwitchbotModel.FLOOR_LAMP: switchbot.SwitchbotStripLight3,
    SwitchbotModel.STRIP_LIGHT_3: switchbot.SwitchbotStripLight3,
    SwitchbotModel.RGBICWW_STRIP_LIGHT: switchbot.SwitchbotRgbicLight,
    SwitchbotModel.RGBICWW_FLOOR_LAMP: switchbot.SwitchbotRgbicLight,
    SwitchbotModel.RGBICWW_CEILING_LIGHT: switchbot.SwitchbotRgbicwwCeilingLight,
    SwitchbotModel.RGBICWW_LIGHT_BARS: switchbot.SwitchbotRgbicLight,
    SwitchbotModel.PERMANENT_OUTDOOR_LIGHT: switchbot.SwitchbotPermanentOutdoorLight,
    SwitchbotModel.PLUG_MINI_EU: switchbot.SwitchbotRelaySwitch,
    SwitchbotModel.OUTDOOR_PLUG_EU: switchbot.SwitchbotOutdoorPlug,
    SwitchbotModel.PLUG_MINI_IT: switchbot.SwitchbotRelaySwitch,
    SwitchbotModel.RELAY_SWITCH_2PM: switchbot.SwitchbotRelaySwitch2PM,
    SwitchbotModel.GARAGE_DOOR_OPENER: switchbot.SwitchbotRelaySwitch,
    SwitchbotModel.SMART_THERMOSTAT_RADIATOR: (
        switchbot.SwitchbotSmartThermostatRadiator
    ),
    SwitchbotModel.ART_FRAME: switchbot.SwitchbotArtFrame,
    SwitchbotModel.ART_FRAME_2: switchbot.SwitchbotArtFrame2,
    SwitchbotModel.E_INK_PHOTO_MAGNET: switchbot.SwitchbotEInkPhotoMagnet,
    SwitchbotModel.KEYPAD_VISION: switchbot.SwitchbotKeypadVision,
    SwitchbotModel.KEYPAD_VISION_PRO: switchbot.SwitchbotKeypadVision,
    SwitchbotModel.LOCK_VISION_PRO: switchbot.SwitchbotLock,
    SwitchbotModel.LOCK_VISION: switchbot.SwitchbotLock,
    SwitchbotModel.LOCK_PRO_WIFI: switchbot.SwitchbotLock,
    SwitchbotModel.CANDLE_WARMER_LAMP: switchbot.SwitchbotCandleWarmerLamp,
    SwitchbotModel.CIRCULATOR_FAN_PRO: switchbot.SwitchbotCirculatorFanPro,
    SwitchbotModel.RGBIC_NEON_ROPE_LIGHT: switchbot.SwitchbotRgbicNeonLight,
    SwitchbotModel.RGBIC_NEON_WIRE_ROPE_LIGHT: switchbot.SwitchbotRgbicNeonLight,
}

HASS_SENSOR_TYPE_TO_SWITCHBOT_MODEL = {
    str(v): k for k, v in SUPPORTED_MODEL_TYPES.items()
}

# Legacy migration inputs; new entries use the product-specific types.
DEPRECATED_SENSOR_TYPE_HYGROMETER = "hygrometer"
DEPRECATED_SENSOR_TYPE_HYGROMETER_CO2 = "hygrometer_co2"
DEPRECATED_SENSOR_TYPE_PLUG = "plug"

DEPRECATED_MODEL_TYPE_MIGRATIONS: dict[str, dict[SwitchbotModel, SupportedModels]] = {
    DEPRECATED_SENSOR_TYPE_HYGROMETER: {
        SwitchbotModel.METER: SupportedModels.METER,
        SwitchbotModel.METER_PLUS: SupportedModels.METER_PLUS,
        SwitchbotModel.METER_PRO: SupportedModels.METER_PRO,
        SwitchbotModel.INDOOR_OUTDOOR_THERMO_HYGROMETER: (
            SupportedModels.INDOOR_OUTDOOR_THERMO_HYGROMETER
        ),
    },
    SupportedModels.CURTAIN: {
        SwitchbotModel.CURTAIN: SupportedModels.CURTAIN,
        SwitchbotModel.CURTAIN_3: SupportedModels.CURTAIN_3,
    },
    SupportedModels.CEILING_LIGHT: {
        SwitchbotModel.CEILING_LIGHT: SupportedModels.CEILING_LIGHT,
        SwitchbotModel.CEILING_LIGHT_PRO: SupportedModels.CEILING_LIGHT_PRO,
    },
    DEPRECATED_SENSOR_TYPE_PLUG: {
        SwitchbotModel.PLUG_MINI_US: SupportedModels.PLUG_MINI_US,
        SwitchbotModel.PLUG_MINI_JP: SupportedModels.PLUG_MINI_JP,
    },
}

# Deprecated sensor type values used before pySwitchbot 2.0.0.
# AIR_PURIFIER and AIR_PURIFIER_TABLE were split into JP/US variants.
DEPRECATED_SENSOR_TYPE_AIR_PURIFIER = "air_purifier"
DEPRECATED_SENSOR_TYPE_AIR_PURIFIER_TABLE = "air_purifier_table"

# Config Defaults
DEFAULT_RETRY_COUNT = 3
DEFAULT_LOCK_NIGHTLATCH = False
DEFAULT_BOT_PRESS_BUTTON = False
DEFAULT_CURTAIN_SPEED = 255
CURTAIN_SPEED_MIN = 0
CURTAIN_SPEED_MAX = 255

# Config Options
CONF_RETRY_COUNT = "retry_count"
CONF_KEY_ID = "key_id"
CONF_ENCRYPTION_KEY = "encryption_key"
CONF_LOCK_NIGHTLATCH = "lock_force_nightlatch"
CONF_BOT_PRESS_BUTTON = "bot_press_button"
CONF_CURTAIN_SPEED = "curtain_speed"

# Roller shade motor modes, exposed as cover speeds
ROLLER_SHADE_SPEED_PERFORMANCE = "performance"
ROLLER_SHADE_SPEED_QUIET = "quiet"
ROLLER_SHADE_SPEED_TO_MODE = {
    ROLLER_SHADE_SPEED_PERFORMANCE: 0,
    ROLLER_SHADE_SPEED_QUIET: 1,
}

# Curtain movement speeds, exposed as cover speeds.
# Only the Curtain 3 (identified by its advertised model friendly name)
# honours the speed byte; other curtain models always move at normal speed.
CURTAIN_3_MODEL_FRIENDLY_NAME = "Curtain 3"
CURTAIN_SPEED_NORMAL = "normal"
CURTAIN_SPEED_SILENT = "silent"
CURTAIN_SPEED_TO_VALUE = {
    CURTAIN_SPEED_NORMAL: 255,
    CURTAIN_SPEED_SILENT: 1,
}

AIRPURIFIER_BASIC_MODELS = {
    SwitchbotModel.AIR_PURIFIER_JP,
    SwitchbotModel.AIR_PURIFIER_US,
}
AIRPURIFIER_TABLE_MODELS = {
    SwitchbotModel.AIR_PURIFIER_TABLE_JP,
    SwitchbotModel.AIR_PURIFIER_TABLE_US,
}
AIRPURIFIER_PM25_MODELS = {
    SwitchbotModel.AIR_PURIFIER_US,
    SwitchbotModel.AIR_PURIFIER_TABLE_US,
}
