"""Config flow for the Template integration."""

from collections.abc import Callable, Coroutine, Mapping
from functools import partial
from typing import Any, cast, override

import probatio

from homeassistant.components import websocket_api
from homeassistant.components.number import (
    DEFAULT_MAX_VALUE,
    DEFAULT_MIN_VALUE,
    DEFAULT_STEP,
)
from homeassistant.components.sensor import (
    CONF_STATE_CLASS,
    DEVICE_CLASS_STATE_CLASSES,
    DEVICE_CLASS_UNITS,
)
from homeassistant.const import (
    CONF_CONDITION,
    CONF_DEVICE_CLASS,
    CONF_DEVICE_ID,
    CONF_HS,
    CONF_ICON,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_OPTIONS,
    CONF_SOURCE,
    CONF_STATE,
    CONF_TEMPERATURE_UNIT,
    CONF_UNIT_OF_MEASUREMENT,
    CONF_URL,
    CONF_VALUE_TEMPLATE,
    CONF_VERIFY_SSL,
    DEGREE,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow, section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, selector
from homeassistant.helpers.schema_config_entry_flow import (
    SchemaCommonFlowHandler,
    SchemaConfigFlowHandler,
    SchemaFlowError,
    SchemaFlowFormStep,
    SchemaFlowMenuStep,
)

from . import validators as tcv
from .alarm_control_panel import (
    CONF_ARM_AWAY_ACTION,
    CONF_ARM_CUSTOM_BYPASS_ACTION,
    CONF_ARM_HOME_ACTION,
    CONF_ARM_NIGHT_ACTION,
    CONF_ARM_VACATION_ACTION,
    CONF_CODE_ARM_REQUIRED,
    CONF_CODE_FORMAT,
    CONF_DISARM_ACTION,
    CONF_TRIGGER_ACTION,
    TemplateCodeFormat,
    async_create_preview_alarm_control_panel,
)
from .binary_sensor import (
    CONF_DELAY_OFF,
    CONF_DELAY_ON,
    async_create_preview_binary_sensor,
)
from .climate import (
    CONF_CURRENT_TEMPERATURE,
    CONF_HVAC_ACTION,
    CONF_HVAC_MODE,
    CONF_HVAC_MODES,
    CONF_MAX_TEMPERATURE,
    CONF_MIN_TEMPERATURE,
    CONF_TARGET_TEMPERATURE,
    SET_HVAC_MODE_ACTION,
    SET_TEMPERATURE_ACTION,
    async_create_preview_climate,
)
from .const import (
    CONF_ADDITIONAL_OPTIONS,
    CONF_AVAILABILITY,
    CONF_MAX,
    CONF_MIN,
    CONF_PICTURE,
    CONF_PRESS,
    CONF_STEP,
    CONF_TURN_OFF,
    CONF_TURN_ON,
    DOMAIN,
)
from .cover import COVER_OPTIONS, async_create_preview_cover
from .device_tracker import (
    CONF_IN_ZONES,
    CONF_LOCATION_ACCURACY,
    async_create_preview_tracker,
)
from .event import CONF_EVENT_TYPE, CONF_EVENT_TYPES, async_create_preview_event
from .fan import (
    CONF_OFF_ACTION,
    CONF_ON_ACTION,
    CONF_PERCENTAGE,
    CONF_SET_PERCENTAGE_ACTION,
    CONF_SPEED_COUNT,
    async_create_preview_fan,
)
from .helpers import async_validate_actions
from .light import (
    CONF_HS_ACTION,
    CONF_LEVEL,
    CONF_LEVEL_ACTION,
    CONF_TEMPERATURE,
    CONF_TEMPERATURE_ACTION,
    CONF_TEMPERATURE_KELVIN,
    async_create_preview_light,
)
from .lock import CONF_LOCK, CONF_OPEN, CONF_UNLOCK, async_create_preview_lock
from .media_player import (
    CONF_IS_VOLUME_MUTED,
    CONF_MEDIA_NEXT_TRACK_ACTION,
    CONF_MEDIA_PAUSE_ACTION,
    CONF_MEDIA_PLAY_ACTION,
    CONF_MEDIA_PREVIOUS_TRACK_ACTION,
    CONF_MEDIA_STOP_ACTION,
    CONF_SELECT_SOURCE_ACTION,
    CONF_SOURCE_LIST,
    CONF_VOLUME_DOWN_ACTION,
    CONF_VOLUME_LEVEL,
    CONF_VOLUME_MUTE_ACTION,
    CONF_VOLUME_SET_ACTION,
    CONF_VOLUME_UP_ACTION,
    async_create_preview_media_player,
)
from .number import CONF_SET_VALUE, async_create_preview_number
from .options import TemplatePlatformOptions, collapsible_section
from .select import CONF_SELECT_OPTION, async_create_preview_select
from .sensor import async_create_preview_sensor
from .switch import async_create_preview_switch
from .template_entity import TemplateEntity
from .update import (
    CONF_BACKUP,
    CONF_IN_PROGRESS,
    CONF_INSTALL,
    CONF_INSTALLED_VERSION,
    CONF_LATEST_VERSION,
    CONF_RELEASE_SUMMARY,
    CONF_RELEASE_URL,
    CONF_SPECIFIC_VERSION,
    CONF_TITLE,
    CONF_UPDATE_PERCENTAGE,
    async_create_preview_update,
)
from .vacuum import (
    CONF_CLEAN_SPOT_ACTION,
    CONF_FAN_SPEED,
    CONF_FAN_SPEED_LIST,
    CONF_LOCATE_ACTION,
    CONF_PAUSE_ACTION,
    CONF_RETURN_TO_BASE_ACTION,
    CONF_SET_FAN_SPEED_ACTION,
    CONF_START_ACTION,
    CONF_STOP_ACTION,
    async_create_preview_vacuum,
)
from .water_heater import (
    CONF_AWAY_MODE,
    CONF_CURRENT_TEMPERATURE as CONF_WATER_HEATER_CURRENT_TEMPERATURE,
    CONF_MAX_TEMPERATURE as CONF_WATER_HEATER_MAX_TEMPERATURE,
    CONF_MIN_TEMPERATURE as CONF_WATER_HEATER_MIN_TEMPERATURE,
    CONF_OPERATION_LIST,
    CONF_OPERATION_MODE,
    CONF_TARGET_TEMPERATURE as CONF_WATER_HEATER_TARGET_TEMPERATURE,
    SET_OPERATION_MODE_ACTION,
    SET_TEMPERATURE_ACTION as SET_WATER_HEATER_TEMPERATURE_ACTION,
    TURN_AWAY_MODE_OFF_ACTION,
    TURN_AWAY_MODE_ON_ACTION,
    async_create_preview_water_heater,
)
from .weather import (
    CONF_FORECAST_DAILY,
    CONF_FORECAST_HOURLY,
    CONF_HUMIDITY,
    CONF_TEMPERATURE as CONF_WEATHER_TEMPERATURE,
    async_create_preview_weather,
)

_SCHEMA_STATE: dict[probatio.Marker, Any] = {
    probatio.Required(CONF_STATE): selector.TemplateSelector(),
}

# (option, the option it requires, error when missing)
# Option, the option it requires and the error when it is missing
_REQUIRED_OPTIONS: dict[str, tuple[tuple[str, str, str], ...]] = {
    Platform.CLIMATE: (
        (CONF_TARGET_TEMPERATURE, SET_TEMPERATURE_ACTION, "set_temperature_required"),
    ),
    Platform.LIGHT: (
        (CONF_HS, CONF_HS_ACTION, "hs_action_required"),
        (CONF_LEVEL, CONF_LEVEL_ACTION, "level_action_required"),
        (
            CONF_TEMPERATURE_KELVIN,
            CONF_TEMPERATURE_ACTION,
            "temperature_action_required",
        ),
    ),
    Platform.MEDIA_PLAYER: (
        (CONF_SOURCE, CONF_SOURCE_LIST, "source_list_required"),
        (CONF_SELECT_SOURCE_ACTION, CONF_SOURCE_LIST, "source_list_required"),
        (CONF_VOLUME_UP_ACTION, CONF_VOLUME_DOWN_ACTION, "volume_up_and_down_required"),
        (CONF_VOLUME_DOWN_ACTION, CONF_VOLUME_UP_ACTION, "volume_up_and_down_required"),
    ),
    Platform.VACUUM: (
        (CONF_FAN_SPEED, CONF_FAN_SPEED_LIST, "fan_speeds_required"),
        (CONF_SET_FAN_SPEED_ACTION, CONF_FAN_SPEED_LIST, "fan_speeds_required"),
        (CONF_FAN_SPEED_LIST, CONF_SET_FAN_SPEED_ACTION, "set_fan_speed_required"),
    ),
    Platform.WATER_HEATER: (
        (
            CONF_WATER_HEATER_TARGET_TEMPERATURE,
            SET_WATER_HEATER_TEMPERATURE_ACTION,
            "set_temperature_required",
        ),
        (CONF_AWAY_MODE, TURN_AWAY_MODE_ON_ACTION, "away_mode_actions_required"),
        (
            TURN_AWAY_MODE_ON_ACTION,
            TURN_AWAY_MODE_OFF_ACTION,
            "away_mode_actions_required",
        ),
        (
            TURN_AWAY_MODE_OFF_ACTION,
            TURN_AWAY_MODE_ON_ACTION,
            "away_mode_actions_required",
        ),
    ),
}

_ALARM_CONTROL_PANEL_ARM_SECTION = "arm_actions"
_ALARM_CONTROL_PANEL_CODE_SECTION = "code_options"
_BINARY_SENSOR_DELAY_SECTION = "delay_options"
_CLIMATE_HVAC_MODE_SECTION = "hvac_mode_options"
_CLIMATE_TEMPERATURE_SECTION = "temperature_options"
_FAN_SPEED_SECTION = "speed_options"
_LIGHT_BRIGHTNESS_SECTION = "brightness_options"
_LIGHT_HS_SECTION = "hs_options"
_LIGHT_COLOR_TEMPERATURE_SECTION = "color_temperature_options"
_MEDIA_PLAYER_MUTE_SECTION = "mute_options"
_MEDIA_PLAYER_PLAYBACK_SECTION = "playback_options"
_MEDIA_PLAYER_SOURCE_SECTION = "source_options"
_MEDIA_PLAYER_VOLUME_SECTION = "volume_options"
_VACUUM_COMMAND_ACTIONS_SECTION = "command_actions"
_VACUUM_FAN_SPEED_SECTION = "fan_speed_options"
_UPDATE_INSTALL_SECTION = "install_options"
_UPDATE_RELEASE_SECTION = "release_options"
_WATER_HEATER_AWAY_MODE_SECTION = "away_mode_options"
_WATER_HEATER_ON_OFF_SECTION = "on_off_actions"
_WATER_HEATER_TEMPERATURE_SECTION = "temperature_options"
_WEATHER_FORECAST_SECTION = "forecast_options"

_PLATFORM_OPTIONS: dict[str, TemplatePlatformOptions] = {
    Platform.COVER: COVER_OPTIONS,
}

# Device class can only be chosen when the entity is created.
_CONFIG_DEVICE_CLASS_DOMAINS = (
    Platform.BUTTON,
    Platform.EVENT,
    Platform.MEDIA_PLAYER,
    Platform.UPDATE,
)


def _platform_flow_schema(
    platform_options: TemplatePlatformOptions,
    flow_type: str,
    options: Mapping[str, Any] | None,
) -> tuple[dict[probatio.Marker, Any], dict[probatio.Marker, Any]]:
    """Return the platform's form fields and its fields in the additional options."""
    schema = platform_options.flow_schema(flow_type, options or {})
    additional = schema.pop(probatio.Optional(CONF_ADDITIONAL_OPTIONS), None)
    return schema, {} if additional is None else dict(additional.schema.schema)


def generate_schema(
    domain: str, flow_type: str, options: Mapping[str, Any] | None = None
) -> probatio.Schema:
    """Generate schema."""
    schema: dict[probatio.Marker, Any] = {}
    additional_options: dict[probatio.Marker, Any] = {}

    if flow_type == "config":
        schema = {probatio.Required(CONF_NAME): selector.TextSelector()}

    if domain == Platform.ALARM_CONTROL_PANEL:
        schema |= {
            probatio.Optional(CONF_VALUE_TEMPLATE): selector.TemplateSelector(),
            probatio.Optional(CONF_DISARM_ACTION): selector.ActionSelector(),
            probatio.Optional(_ALARM_CONTROL_PANEL_ARM_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_ARM_AWAY_ACTION): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_ARM_CUSTOM_BYPASS_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_ARM_HOME_ACTION): selector.ActionSelector(),
                    probatio.Optional(CONF_ARM_NIGHT_ACTION): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_ARM_VACATION_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_TRIGGER_ACTION): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_ALARM_CONTROL_PANEL_CODE_SECTION): collapsible_section(
                {
                    probatio.Optional(
                        CONF_CODE_ARM_REQUIRED, default=True
                    ): selector.BooleanSelector(),
                    probatio.Optional(
                        CONF_CODE_FORMAT, default=TemplateCodeFormat.number.name
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[e.name for e in TemplateCodeFormat],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                            translation_key="alarm_control_panel_code_format",
                        )
                    ),
                }
            ),
        }

    if domain == Platform.BINARY_SENSOR:
        schema |= _SCHEMA_STATE | {
            probatio.Optional(CONF_DEVICE_CLASS): selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(domain=Platform.BINARY_SENSOR),
            ),
            probatio.Optional(_BINARY_SENSOR_DELAY_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_DELAY_ON): selector.DurationSelector(
                        selector.DurationSelectorConfig(allow_negative=False)
                    ),
                    probatio.Optional(CONF_DELAY_OFF): selector.DurationSelector(
                        selector.DurationSelectorConfig(allow_negative=False)
                    ),
                }
            ),
        }

    if domain == Platform.BUTTON:
        schema |= {
            probatio.Optional(CONF_PRESS): selector.ActionSelector(),
        }

    if domain == Platform.CLIMATE:
        schema |= {
            probatio.Required(_CLIMATE_HVAC_MODE_SECTION): collapsible_section(
                {
                    probatio.Required(CONF_HVAC_MODES): selector.TemplateSelector(),
                    probatio.Optional(CONF_HVAC_MODE): selector.TemplateSelector(),
                    probatio.Required(SET_HVAC_MODE_ACTION): selector.ActionSelector(),
                    probatio.Optional(CONF_HVAC_ACTION): selector.TemplateSelector(),
                }
            ),
            probatio.Optional(_CLIMATE_TEMPERATURE_SECTION): collapsible_section(
                {
                    probatio.Optional(
                        CONF_CURRENT_TEMPERATURE
                    ): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_TARGET_TEMPERATURE
                    ): selector.TemplateSelector(),
                    probatio.Optional(
                        SET_TEMPERATURE_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_TEMPERATURE_UNIT): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[cls.value for cls in UnitOfTemperature],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                            sort=True,
                        ),
                    ),
                    probatio.Optional(CONF_MIN_TEMPERATURE): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement=DEGREE,
                            step=0.1,
                        )
                    ),
                    probatio.Optional(CONF_MAX_TEMPERATURE): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement=DEGREE,
                            step=0.1,
                        )
                    ),
                }
            ),
        }

    if (platform_options := _PLATFORM_OPTIONS.get(domain)) is not None:
        platform_schema, platform_additional = _platform_flow_schema(
            platform_options, flow_type, options
        )
        schema |= platform_schema
        additional_options |= platform_additional

    if domain == Platform.DEVICE_TRACKER:
        schema |= {
            probatio.Optional(CONF_IN_ZONES): selector.TemplateSelector(),
            probatio.Optional(CONF_LATITUDE): selector.TemplateSelector(),
            probatio.Optional(CONF_LONGITUDE): selector.TemplateSelector(),
        }
        additional_options |= {
            probatio.Optional(CONF_LOCATION_ACCURACY): selector.TemplateSelector(),
        }

    if domain == Platform.EVENT:
        schema |= {
            probatio.Required(CONF_EVENT_TYPE): selector.TemplateSelector(),
            probatio.Required(CONF_EVENT_TYPES): selector.TemplateSelector(),
        }

    if domain == Platform.FAN:
        schema |= {
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Required(CONF_ON_ACTION): selector.ActionSelector(),
            probatio.Required(CONF_OFF_ACTION): selector.ActionSelector(),
            probatio.Optional(_FAN_SPEED_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_PERCENTAGE): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_SET_PERCENTAGE_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_SPEED_COUNT): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1,
                            max=100,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                        ),
                    ),
                }
            ),
        }

    if domain == Platform.IMAGE:
        schema |= {
            probatio.Required(CONF_URL): selector.TemplateSelector(),
            probatio.Optional(
                CONF_VERIFY_SSL, default=True
            ): selector.BooleanSelector(),
        }

    if domain == Platform.LIGHT:
        schema |= {
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Required(CONF_TURN_ON): selector.ActionSelector(),
            probatio.Required(CONF_TURN_OFF): selector.ActionSelector(),
        }
        color_temperature: dict[probatio.Marker, Any] = {
            probatio.Optional(CONF_TEMPERATURE_KELVIN): selector.TemplateSelector(),
        }
        # The deprecated temperature option is only shown to existing helpers
        if options and CONF_TEMPERATURE in options:
            color_temperature |= {
                probatio.Optional(CONF_TEMPERATURE): selector.TemplateSelector(
                    selector.TemplateSelectorConfig(read_only=True)
                ),
            }
        color_temperature |= {
            probatio.Optional(CONF_TEMPERATURE_ACTION): selector.ActionSelector(),
        }
        schema |= {
            probatio.Optional(_LIGHT_BRIGHTNESS_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_LEVEL): selector.TemplateSelector(),
                    probatio.Optional(CONF_LEVEL_ACTION): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_LIGHT_HS_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_HS): selector.TemplateSelector(),
                    probatio.Optional(CONF_HS_ACTION): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_LIGHT_COLOR_TEMPERATURE_SECTION): collapsible_section(
                color_temperature
            ),
        }

    if domain == Platform.LOCK:
        schema |= {
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Required(CONF_LOCK): selector.ActionSelector(),
            probatio.Required(CONF_UNLOCK): selector.ActionSelector(),
            probatio.Optional(CONF_CODE_FORMAT): selector.TemplateSelector(),
            probatio.Optional(CONF_OPEN): selector.ActionSelector(),
        }

    if domain == Platform.MEDIA_PLAYER:
        schema |= {
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Optional(CONF_TURN_ON): selector.ActionSelector(),
            probatio.Optional(CONF_TURN_OFF): selector.ActionSelector(),
            probatio.Optional(_MEDIA_PLAYER_VOLUME_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_VOLUME_LEVEL): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_VOLUME_SET_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_VOLUME_UP_ACTION): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_VOLUME_DOWN_ACTION
                    ): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_MEDIA_PLAYER_MUTE_SECTION): collapsible_section(
                {
                    probatio.Optional(
                        CONF_IS_VOLUME_MUTED
                    ): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_VOLUME_MUTE_ACTION
                    ): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_MEDIA_PLAYER_SOURCE_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_SOURCE): selector.TemplateSelector(),
                    probatio.Optional(CONF_SOURCE_LIST): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_SELECT_SOURCE_ACTION
                    ): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_MEDIA_PLAYER_PLAYBACK_SECTION): collapsible_section(
                {
                    probatio.Optional(
                        CONF_MEDIA_PLAY_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_MEDIA_PAUSE_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_MEDIA_STOP_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_MEDIA_NEXT_TRACK_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_MEDIA_PREVIOUS_TRACK_ACTION
                    ): selector.ActionSelector(),
                }
            ),
        }

    if domain == Platform.NUMBER:
        schema |= {
            probatio.Optional(CONF_DEVICE_CLASS): selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(
                    domain=Platform.NUMBER,
                    context={"filter_unit_of_measurement": CONF_UNIT_OF_MEASUREMENT},
                ),
            ),
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Required(
                CONF_MIN, default=DEFAULT_MIN_VALUE
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX),
            ),
            probatio.Required(
                CONF_MAX, default=DEFAULT_MAX_VALUE
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX),
            ),
            probatio.Required(CONF_STEP, default=DEFAULT_STEP): selector.NumberSelector(
                selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX),
            ),
            probatio.Optional(
                CONF_UNIT_OF_MEASUREMENT
            ): selector.UnitOfMeasurementSelector(
                selector.UnitOfMeasurementSelectorConfig(
                    context={"filter_device_class": CONF_DEVICE_CLASS}
                ),
            ),
            probatio.Required(CONF_SET_VALUE): selector.ActionSelector(),
        }

    if domain == Platform.SELECT:
        schema |= {
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Required(CONF_OPTIONS): selector.TemplateSelector(),
            probatio.Optional(CONF_SELECT_OPTION): selector.ActionSelector(),
        }

    if domain == Platform.SENSOR:
        schema |= _SCHEMA_STATE | {
            probatio.Optional(CONF_DEVICE_CLASS): selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(
                    domain=Platform.SENSOR,
                    context={"filter_unit_of_measurement": CONF_UNIT_OF_MEASUREMENT},
                ),
            ),
            probatio.Optional(CONF_STATE_CLASS): selector.StateClassSelector(),
            probatio.Optional(
                CONF_UNIT_OF_MEASUREMENT
            ): selector.UnitOfMeasurementSelector(
                selector.UnitOfMeasurementSelectorConfig(
                    context={
                        "filter_device_class": CONF_DEVICE_CLASS,
                        "filter_state_class": CONF_STATE_CLASS,
                    }
                ),
            ),
        }

    if domain == Platform.SWITCH:
        schema |= {
            probatio.Optional(CONF_VALUE_TEMPLATE): selector.TemplateSelector(),
            probatio.Optional(CONF_TURN_ON): selector.ActionSelector(),
            probatio.Optional(CONF_TURN_OFF): selector.ActionSelector(),
        }

    if domain == Platform.UPDATE:
        schema |= {
            probatio.Optional(CONF_INSTALLED_VERSION): selector.TemplateSelector(),
            probatio.Optional(CONF_LATEST_VERSION): selector.TemplateSelector(),
            probatio.Optional(_UPDATE_INSTALL_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_INSTALL): selector.ActionSelector(),
                    probatio.Optional(CONF_IN_PROGRESS): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_UPDATE_PERCENTAGE
                    ): selector.TemplateSelector(),
                    probatio.Optional(CONF_BACKUP): selector.BooleanSelector(),
                    probatio.Optional(
                        CONF_SPECIFIC_VERSION
                    ): selector.BooleanSelector(),
                }
            ),
            probatio.Optional(_UPDATE_RELEASE_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_TITLE): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_RELEASE_SUMMARY
                    ): selector.TemplateSelector(),
                    probatio.Optional(CONF_RELEASE_URL): selector.TemplateSelector(),
                }
            ),
        }

    if domain == Platform.VACUUM:
        schema |= {
            probatio.Optional(CONF_STATE): selector.TemplateSelector(),
            probatio.Required(CONF_START_ACTION): selector.ActionSelector(),
            probatio.Optional(_VACUUM_FAN_SPEED_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_FAN_SPEED): selector.TemplateSelector(),
                    probatio.Optional(CONF_FAN_SPEED_LIST): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[],
                            multiple=True,
                            custom_value=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    probatio.Optional(
                        CONF_SET_FAN_SPEED_ACTION
                    ): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_VACUUM_COMMAND_ACTIONS_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_STOP_ACTION): selector.ActionSelector(),
                    probatio.Optional(CONF_PAUSE_ACTION): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_RETURN_TO_BASE_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(
                        CONF_CLEAN_SPOT_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_LOCATE_ACTION): selector.ActionSelector(),
                }
            ),
        }

    if domain == Platform.WATER_HEATER:
        schema |= {
            probatio.Required(CONF_OPERATION_LIST): selector.TemplateSelector(),
            probatio.Optional(CONF_OPERATION_MODE): selector.TemplateSelector(),
            probatio.Required(SET_OPERATION_MODE_ACTION): selector.ActionSelector(),
            probatio.Optional(_WATER_HEATER_ON_OFF_SECTION): collapsible_section(
                {
                    probatio.Inclusive(
                        CONF_TURN_ON, "on_off_actions"
                    ): selector.ActionSelector(),
                    probatio.Inclusive(
                        CONF_TURN_OFF, "on_off_actions"
                    ): selector.ActionSelector(),
                }
            ),
            probatio.Optional(_WATER_HEATER_TEMPERATURE_SECTION): collapsible_section(
                {
                    probatio.Optional(
                        CONF_WATER_HEATER_CURRENT_TEMPERATURE
                    ): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_WATER_HEATER_TARGET_TEMPERATURE
                    ): selector.TemplateSelector(),
                    probatio.Optional(
                        SET_WATER_HEATER_TEMPERATURE_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(CONF_TEMPERATURE_UNIT): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[cls.value for cls in UnitOfTemperature],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                            sort=True,
                        ),
                    ),
                    probatio.Optional(
                        CONF_WATER_HEATER_MIN_TEMPERATURE
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement=DEGREE,
                            step=0.1,
                        )
                    ),
                    probatio.Optional(
                        CONF_WATER_HEATER_MAX_TEMPERATURE
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement=DEGREE,
                            step=0.1,
                        )
                    ),
                }
            ),
            probatio.Optional(_WATER_HEATER_AWAY_MODE_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_AWAY_MODE): selector.TemplateSelector(),
                    probatio.Optional(
                        TURN_AWAY_MODE_ON_ACTION
                    ): selector.ActionSelector(),
                    probatio.Optional(
                        TURN_AWAY_MODE_OFF_ACTION
                    ): selector.ActionSelector(),
                }
            ),
        }

    if domain == Platform.WEATHER:
        schema |= {
            probatio.Required(CONF_CONDITION): selector.TemplateSelector(),
            probatio.Required(CONF_HUMIDITY): selector.TemplateSelector(),
            probatio.Required(CONF_WEATHER_TEMPERATURE): selector.TemplateSelector(),
            probatio.Optional(CONF_TEMPERATURE_UNIT): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[cls.value for cls in UnitOfTemperature],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    sort=True,
                ),
            ),
            probatio.Optional(_WEATHER_FORECAST_SECTION): collapsible_section(
                {
                    probatio.Optional(CONF_FORECAST_DAILY): selector.TemplateSelector(),
                    probatio.Optional(
                        CONF_FORECAST_HOURLY
                    ): selector.TemplateSelector(),
                }
            ),
        }

    if flow_type == "config" and domain in _CONFIG_DEVICE_CLASS_DOMAINS:
        schema |= {
            probatio.Optional(CONF_DEVICE_CLASS): selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(domain=Platform(domain)),
            ),
        }

    appearance_options: dict[probatio.Marker, Any] = {
        probatio.Optional(CONF_ICON): selector.TemplateSelector(),
    }
    # The entity picture of an image entity is the image itself
    if domain != Platform.IMAGE:
        appearance_options[probatio.Optional(CONF_PICTURE)] = (
            selector.TemplateSelector()
        )

    schema |= {
        probatio.Optional(CONF_DEVICE_ID): selector.DeviceSelector(),
        probatio.Optional(CONF_ADDITIONAL_OPTIONS): collapsible_section(
            {
                probatio.Optional(CONF_AVAILABILITY): selector.TemplateSelector(),
                **appearance_options,
                **additional_options,
            }
        ),
    }

    return probatio.Schema(schema)


def _section_fields(schema: probatio.Schema) -> dict[str, list[probatio.Marker]]:
    """Return the fields of each section in the schema."""
    return {
        key.schema: list(value.schema.schema)
        for key, value in schema.schema.items()
        if isinstance(value, section)
    }


def _flatten_sections(
    schema: probatio.Schema, user_input: Mapping[str, Any]
) -> dict[str, Any]:
    """Move the values of each section to the top level.

    Sections only group fields in the UI, the options are stored flat.
    """
    flat = dict(user_input)
    for section_key in _section_fields(schema):
        flat |= flat.pop(section_key, {})
    return flat


def _nest_sections(
    schema: probatio.Schema, options: Mapping[str, Any]
) -> dict[str, Any]:
    """Move the options shown in a section into that section."""
    nested = dict(options)
    for section_key, fields in _section_fields(schema).items():
        nested[section_key] = {
            field.schema: nested.pop(field.schema)
            for field in fields
            if field.schema in nested
        }
    return nested


options_schema = partial(generate_schema, flow_type="options")

config_schema = partial(generate_schema, flow_type="config")


def _stored_options_schema(
    domain: str,
) -> Callable[[SchemaCommonFlowHandler], Coroutine[Any, Any, probatio.Schema]]:
    """Return the options schema for the options of the config entry."""

    async def _schema(handler: SchemaCommonFlowHandler) -> probatio.Schema:
        return options_schema(domain, options=handler.options)

    return _schema


async def _light_options_schema(handler: SchemaCommonFlowHandler) -> probatio.Schema:
    """Return the light options schema for the options of the config entry."""
    return options_schema(Platform.LIGHT, options=handler.options)


async def _options_suggested_values(
    handler: SchemaCommonFlowHandler,
) -> dict[str, Any]:
    """Return the stored options, nested in the sections of the options schema."""
    schema = options_schema(handler.options["template_type"], options=handler.options)
    return _nest_sections(schema, handler.options)


async def _get_forecast_description_place_holders(
    handler: SchemaCommonFlowHandler,
) -> dict[str, str]:
    return {
        "daily_link": "https://www.home-assistant.io/integrations/template/#daily-weather-forecast",
        "hourly_link": "https://www.home-assistant.io/integrations/template/#hourly-weather-forecast",
    }


async def choose_options_step(options: dict[str, Any]) -> str:
    """Return next step_id for options flow according to template_type."""
    return cast(str, options["template_type"])


def _validate_unit(options: dict[str, Any]) -> None:
    """Validate unit of measurement."""
    if (
        (device_class := options.get(CONF_DEVICE_CLASS))
        and (units := DEVICE_CLASS_UNITS.get(device_class)) is not None
        and (unit := options.get(CONF_UNIT_OF_MEASUREMENT)) not in units
    ):
        # Sort twice to make sure strings with same case-insensitive order of
        # letters are sorted consistently still.
        sorted_units = sorted(
            sorted(
                [f"'{unit!s}'" if unit else "no unit of measurement" for unit in units],
            ),
            key=str.casefold,
        )
        if len(sorted_units) == 1:
            units_string = sorted_units[0]
        else:
            units_string = f"one of {', '.join(sorted_units)}"

        raise probatio.Invalid(
            f"'{unit}' is not a valid unit for device class '{device_class}'; "
            f"expected {units_string}"
        )


def _validate_state_class(options: dict[str, Any]) -> None:
    """Validate state class."""
    if (
        (state_class := options.get(CONF_STATE_CLASS))
        and (device_class := options.get(CONF_DEVICE_CLASS))
        and (state_classes := DEVICE_CLASS_STATE_CLASSES.get(device_class)) is not None
        and state_class not in state_classes
    ):
        sorted_state_classes = sorted(
            [f"'{state_class!s}'" for state_class in state_classes],
            key=str.casefold,
        )
        if len(sorted_state_classes) == 0:
            state_classes_string = "no state class"
        elif len(sorted_state_classes) == 1:
            state_classes_string = sorted_state_classes[0]
        else:
            state_classes_string = f"one of {', '.join(sorted_state_classes)}"

        raise probatio.Invalid(
            f"'{state_class}' is not a valid state class for device class "
            f"'{device_class}'; expected {state_classes_string}"
        )


def _action_fields(schema: probatio.Schema) -> list[str]:
    """Return the fields of the schema, also in sections, that are actions."""
    fields: list[str] = []
    for key, value in schema.schema.items():
        if isinstance(value, section):
            fields.extend(_action_fields(value.schema))
        elif isinstance(value, selector.ActionSelector):
            fields.append(key.schema)
    return fields


async def _action_errors(
    hass: HomeAssistant, schema: probatio.Schema, user_input: Mapping[str, Any]
) -> dict[str, str]:
    """Return the errors of the actions in the flattened user input, by field.

    The actions are validated like they are when the entity is set up.
    """
    errors: dict[str, str] = {}
    for field in _action_fields(schema):
        if (actions := user_input.get(field)) is None:
            continue
        try:
            await async_validate_actions(hass, actions)
        except (probatio.Invalid, HomeAssistantError) as err:
            errors[field] = str(err)
    return errors


def _removed_options(template_type: str, user_input: Mapping[str, Any]) -> list[str]:
    """Return the stored options the input removes without omitting them."""
    removed_options: list[str] = []
    if template_type == Platform.LIGHT and (
        CONF_TEMPERATURE_KELVIN in user_input
        or CONF_TEMPERATURE_ACTION not in user_input
    ):
        # The deprecated temperature is read only, it is removed by replacing it
        # with temperature_kelvin or by removing the color temperature action
        removed_options.append(CONF_TEMPERATURE)
    if template_type == Platform.VACUUM and not user_input.get(CONF_FAN_SPEED_LIST):
        # The frontend sends an empty list when all fan speeds are removed
        removed_options.append(CONF_FAN_SPEED_LIST)
    return removed_options


def _kept_options(
    template_type: str,
    user_input: Mapping[str, Any],
    stored_options: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the stored options the flattened input does not remove."""
    removed_options = _removed_options(template_type, user_input)
    return {
        key: value
        for key, value in stored_options.items()
        if key not in removed_options
    }


def validate_user_input(
    template_type: str,
) -> Callable[
    [SchemaCommonFlowHandler, dict[str, Any]],
    Coroutine[Any, Any, dict[str, Any]],
]:
    """Do post validation of user input.

    For sensors: Validate unit of measurement and state class.
    For platforms with option definitions: Validate the rules between options.
    For all domains: Validate actions like the entity does when it is set up.
    For climates, lights, media players, vacuums and water heaters: Validate
    options that require another option.
    For all domaines: Flatten sections and set template type.
    """

    async def _validate_user_input(
        handler: SchemaCommonFlowHandler,
        user_input: dict[str, Any],
    ) -> dict[str, Any]:
        """Add template type to user input."""
        # Sections are the same in the config and options flows
        schema = options_schema(template_type, options=handler.options)
        user_input = _flatten_sections(schema, user_input)
        if template_type == Platform.SENSOR:
            try:
                _validate_unit(user_input)
            except probatio.Invalid as err:
                raise SchemaFlowError("unit_of_measurement_invalid") from err
            try:
                _validate_state_class(user_input)
            except probatio.Invalid as err:
                raise SchemaFlowError("state_class_invalid") from err
        removed_options = _removed_options(template_type, user_input)
        for option in removed_options:
            user_input.pop(option, None)
        for option, required_option, error in _REQUIRED_OPTIONS.get(template_type, ()):
            if option in user_input and required_option not in user_input:
                raise SchemaFlowError(error)
        if (platform_options := _PLATFORM_OPTIONS.get(template_type)) is not None:
            platform_options.validate_flow_input(
                user_input, _kept_options(template_type, user_input, handler.options)
            )
        if await _action_errors(handler.parent_handler.hass, schema, user_input):
            raise SchemaFlowError("invalid_action")
        # Removed only now, so a rejected input keeps the options for the retry
        for option in removed_options:
            handler.options.pop(option, None)
        # The flow only removes omitted top level options; do the same in
        # sections, keeping read only fields like the flow does
        for value in schema.schema.values():
            if not isinstance(value, section):
                continue
            for field, validator in value.schema.schema.items():
                if (
                    isinstance(field, probatio.Optional)
                    and field.schema not in user_input
                    and not (
                        isinstance(validator, selector.Selector)
                        and validator.config.get("read_only")
                    )
                ):
                    handler.options.pop(field.schema, None)
        return {"template_type": template_type} | user_input

    return _validate_user_input


async def _validate_wake_on_lan_import(
    handler: SchemaCommonFlowHandler,
    user_input: dict[str, Any],
) -> dict[str, Any]:
    """Abort if an equivalent Template switch already exists.

    Can be removed when Wake on LAN import is removed in 2027.8.
    """
    options = {"template_type": Platform.SWITCH} | user_input
    compared_keys = (
        "template_type",
        CONF_ON_ACTION,
        CONF_OFF_ACTION,
        CONF_VALUE_TEMPLATE,
    )
    for entry in handler.parent_handler.hass.config_entries.async_entries(DOMAIN):
        if all(
            entry.options.get(key) == options.get(key) for key in compared_keys
        ) and not entry.options.get(CONF_AVAILABILITY):
            raise AbortFlow("already_configured")
    return options


TEMPLATE_TYPES = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.FAN,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
    Platform.VACUUM,
    Platform.WATER_HEATER,
    Platform.WEATHER,
]

CONFIG_FLOW = {
    "user": SchemaFlowMenuStep(TEMPLATE_TYPES, True),
    Platform.ALARM_CONTROL_PANEL: SchemaFlowFormStep(
        config_schema(Platform.ALARM_CONTROL_PANEL),
        preview="template",
        validate_user_input=validate_user_input(Platform.ALARM_CONTROL_PANEL),
    ),
    Platform.BINARY_SENSOR: SchemaFlowFormStep(
        config_schema(Platform.BINARY_SENSOR),
        preview="template",
        validate_user_input=validate_user_input(Platform.BINARY_SENSOR),
    ),
    Platform.BUTTON: SchemaFlowFormStep(
        config_schema(Platform.BUTTON),
        validate_user_input=validate_user_input(Platform.BUTTON),
    ),
    Platform.CLIMATE: SchemaFlowFormStep(
        config_schema(Platform.CLIMATE),
        preview="template",
        validate_user_input=validate_user_input(Platform.CLIMATE),
    ),
    Platform.COVER: SchemaFlowFormStep(
        config_schema(Platform.COVER),
        preview="template",
        validate_user_input=validate_user_input(Platform.COVER),
    ),
    Platform.DEVICE_TRACKER: SchemaFlowFormStep(
        config_schema(Platform.DEVICE_TRACKER),
        preview="template",
        validate_user_input=validate_user_input(Platform.DEVICE_TRACKER),
    ),
    Platform.EVENT: SchemaFlowFormStep(
        config_schema(Platform.EVENT),
        preview="template",
        validate_user_input=validate_user_input(Platform.EVENT),
    ),
    Platform.FAN: SchemaFlowFormStep(
        config_schema(Platform.FAN),
        preview="template",
        validate_user_input=validate_user_input(Platform.FAN),
    ),
    Platform.IMAGE: SchemaFlowFormStep(
        config_schema(Platform.IMAGE),
        validate_user_input=validate_user_input(Platform.IMAGE),
    ),
    Platform.LIGHT: SchemaFlowFormStep(
        config_schema(Platform.LIGHT),
        preview="template",
        validate_user_input=validate_user_input(Platform.LIGHT),
    ),
    Platform.LOCK: SchemaFlowFormStep(
        config_schema(Platform.LOCK),
        preview="template",
        validate_user_input=validate_user_input(Platform.LOCK),
    ),
    Platform.MEDIA_PLAYER: SchemaFlowFormStep(
        config_schema(Platform.MEDIA_PLAYER),
        preview="template",
        validate_user_input=validate_user_input(Platform.MEDIA_PLAYER),
    ),
    Platform.NUMBER: SchemaFlowFormStep(
        config_schema(Platform.NUMBER),
        preview="template",
        validate_user_input=validate_user_input(Platform.NUMBER),
    ),
    Platform.SELECT: SchemaFlowFormStep(
        config_schema(Platform.SELECT),
        preview="template",
        validate_user_input=validate_user_input(Platform.SELECT),
    ),
    Platform.SENSOR: SchemaFlowFormStep(
        config_schema(Platform.SENSOR),
        preview="template",
        validate_user_input=validate_user_input(Platform.SENSOR),
    ),
    Platform.SWITCH: SchemaFlowFormStep(
        config_schema(Platform.SWITCH),
        preview="template",
        validate_user_input=validate_user_input(Platform.SWITCH),
    ),
    Platform.UPDATE: SchemaFlowFormStep(
        config_schema(Platform.UPDATE),
        preview="template",
        validate_user_input=validate_user_input(Platform.UPDATE),
    ),
    Platform.VACUUM: SchemaFlowFormStep(
        config_schema(Platform.VACUUM),
        preview="template",
        validate_user_input=validate_user_input(Platform.VACUUM),
    ),
    Platform.WATER_HEATER: SchemaFlowFormStep(
        config_schema(Platform.WATER_HEATER),
        preview="template",
        validate_user_input=validate_user_input(Platform.WATER_HEATER),
    ),
    Platform.WEATHER: SchemaFlowFormStep(
        config_schema(Platform.WEATHER),
        preview="template",
        validate_user_input=validate_user_input(Platform.WEATHER),
        description_placeholders=_get_forecast_description_place_holders,
    ),
    "import": SchemaFlowFormStep(
        # Can be removed when Wake on LAN import is removed in 2027.8
        config_schema(Platform.SWITCH),
        validate_user_input=_validate_wake_on_lan_import,
    ),
}


OPTIONS_FLOW = {
    "init": SchemaFlowFormStep(next_step=choose_options_step),
    Platform.ALARM_CONTROL_PANEL: SchemaFlowFormStep(
        options_schema(Platform.ALARM_CONTROL_PANEL),
        preview="template",
        validate_user_input=validate_user_input(Platform.ALARM_CONTROL_PANEL),
        suggested_values=_options_suggested_values,
    ),
    Platform.BINARY_SENSOR: SchemaFlowFormStep(
        options_schema(Platform.BINARY_SENSOR),
        preview="template",
        validate_user_input=validate_user_input(Platform.BINARY_SENSOR),
        suggested_values=_options_suggested_values,
    ),
    Platform.BUTTON: SchemaFlowFormStep(
        options_schema(Platform.BUTTON),
        validate_user_input=validate_user_input(Platform.BUTTON),
        suggested_values=_options_suggested_values,
    ),
    Platform.CLIMATE: SchemaFlowFormStep(
        options_schema(Platform.CLIMATE),
        preview="template",
        validate_user_input=validate_user_input(Platform.CLIMATE),
        suggested_values=_options_suggested_values,
    ),
    Platform.COVER: SchemaFlowFormStep(
        _stored_options_schema(Platform.COVER),
        preview="template",
        validate_user_input=validate_user_input(Platform.COVER),
        suggested_values=_options_suggested_values,
    ),
    Platform.DEVICE_TRACKER: SchemaFlowFormStep(
        options_schema(Platform.DEVICE_TRACKER),
        preview="template",
        validate_user_input=validate_user_input(Platform.DEVICE_TRACKER),
        suggested_values=_options_suggested_values,
    ),
    Platform.EVENT: SchemaFlowFormStep(
        options_schema(Platform.EVENT),
        preview="template",
        validate_user_input=validate_user_input(Platform.EVENT),
        suggested_values=_options_suggested_values,
    ),
    Platform.FAN: SchemaFlowFormStep(
        options_schema(Platform.FAN),
        preview="template",
        validate_user_input=validate_user_input(Platform.FAN),
        suggested_values=_options_suggested_values,
    ),
    Platform.IMAGE: SchemaFlowFormStep(
        options_schema(Platform.IMAGE),
        validate_user_input=validate_user_input(Platform.IMAGE),
        suggested_values=_options_suggested_values,
    ),
    Platform.LIGHT: SchemaFlowFormStep(
        _light_options_schema,
        preview="template",
        validate_user_input=validate_user_input(Platform.LIGHT),
        suggested_values=_options_suggested_values,
    ),
    Platform.LOCK: SchemaFlowFormStep(
        options_schema(Platform.LOCK),
        preview="template",
        validate_user_input=validate_user_input(Platform.LOCK),
        suggested_values=_options_suggested_values,
    ),
    Platform.MEDIA_PLAYER: SchemaFlowFormStep(
        options_schema(Platform.MEDIA_PLAYER),
        preview="template",
        validate_user_input=validate_user_input(Platform.MEDIA_PLAYER),
        suggested_values=_options_suggested_values,
    ),
    Platform.NUMBER: SchemaFlowFormStep(
        options_schema(Platform.NUMBER),
        preview="template",
        validate_user_input=validate_user_input(Platform.NUMBER),
        suggested_values=_options_suggested_values,
    ),
    Platform.SELECT: SchemaFlowFormStep(
        options_schema(Platform.SELECT),
        preview="template",
        validate_user_input=validate_user_input(Platform.SELECT),
        suggested_values=_options_suggested_values,
    ),
    Platform.SENSOR: SchemaFlowFormStep(
        options_schema(Platform.SENSOR),
        preview="template",
        validate_user_input=validate_user_input(Platform.SENSOR),
        suggested_values=_options_suggested_values,
    ),
    Platform.SWITCH: SchemaFlowFormStep(
        options_schema(Platform.SWITCH),
        preview="template",
        validate_user_input=validate_user_input(Platform.SWITCH),
        suggested_values=_options_suggested_values,
    ),
    Platform.UPDATE: SchemaFlowFormStep(
        options_schema(Platform.UPDATE),
        preview="template",
        validate_user_input=validate_user_input(Platform.UPDATE),
        suggested_values=_options_suggested_values,
    ),
    Platform.VACUUM: SchemaFlowFormStep(
        options_schema(Platform.VACUUM),
        preview="template",
        validate_user_input=validate_user_input(Platform.VACUUM),
        suggested_values=_options_suggested_values,
    ),
    Platform.WATER_HEATER: SchemaFlowFormStep(
        options_schema(Platform.WATER_HEATER),
        preview="template",
        validate_user_input=validate_user_input(Platform.WATER_HEATER),
        suggested_values=_options_suggested_values,
    ),
    Platform.WEATHER: SchemaFlowFormStep(
        options_schema(Platform.WEATHER),
        preview="template",
        validate_user_input=validate_user_input(Platform.WEATHER),
        suggested_values=_options_suggested_values,
        description_placeholders=_get_forecast_description_place_holders,
    ),
}

CREATE_PREVIEW_ENTITY: dict[
    str,
    Callable[[HomeAssistant, str, dict[str, Any]], TemplateEntity],
] = {
    Platform.ALARM_CONTROL_PANEL: async_create_preview_alarm_control_panel,
    Platform.BINARY_SENSOR: async_create_preview_binary_sensor,
    Platform.CLIMATE: async_create_preview_climate,
    Platform.COVER: async_create_preview_cover,
    Platform.DEVICE_TRACKER: async_create_preview_tracker,
    Platform.EVENT: async_create_preview_event,
    Platform.FAN: async_create_preview_fan,
    Platform.LIGHT: async_create_preview_light,
    Platform.LOCK: async_create_preview_lock,
    Platform.MEDIA_PLAYER: async_create_preview_media_player,
    Platform.NUMBER: async_create_preview_number,
    Platform.SELECT: async_create_preview_select,
    Platform.SENSOR: async_create_preview_sensor,
    Platform.SWITCH: async_create_preview_switch,
    Platform.UPDATE: async_create_preview_update,
    Platform.VACUUM: async_create_preview_vacuum,
    Platform.WATER_HEATER: async_create_preview_water_heater,
    Platform.WEATHER: async_create_preview_weather,
}


class TemplateConfigFlowHandler(SchemaConfigFlowHandler, domain=DOMAIN):
    """Handle config flow for template helper."""

    config_flow = CONFIG_FLOW
    options_flow = OPTIONS_FLOW
    options_flow_reloads = True

    VERSION = 3

    @callback
    @override
    def async_config_entry_title(self, options: Mapping[str, Any]) -> str:
        """Return config entry title."""
        return cast(str, options["name"])

    @staticmethod
    @override
    async def async_setup_preview(hass: HomeAssistant) -> None:
        """Set up preview WS API."""
        websocket_api.async_register_command(hass, ws_start_preview)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "template/start_preview",
        probatio.Required("flow_id"): str,
        probatio.Required("flow_type"): probatio.Any("config_flow", "options_flow"),
        probatio.Required("user_input"): dict,
    }
)
@websocket_api.async_response
async def ws_start_preview(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Generate a preview."""

    async def _validate(
        schema: probatio.Schema,
        domain: str,
        user_input: dict[str, Any],
        stored_options: Mapping[str, Any],
    ) -> Any:
        errors = {}
        key: probatio.Marker
        for key, validator in schema.schema.items():
            if key.schema not in user_input:
                continue
            try:
                validator(user_input[key.schema])
            except probatio.MultipleInvalid as ex:
                if not isinstance(validator, section):
                    errors[key.schema] = str(ex.msg)
                    continue
                for error in ex.errors:
                    field = error.path[0] if error.path else key.schema
                    errors[field] = str(error.msg)
            except probatio.Invalid as ex:
                errors[key.schema] = str(ex.msg)
        if errors:
            return errors

        user_input = _flatten_sections(schema, user_input)
        if domain == Platform.SENSOR:
            try:
                _validate_unit(user_input)
            except probatio.Invalid as ex:
                errors[CONF_UNIT_OF_MEASUREMENT] = str(ex.msg)
            try:
                _validate_state_class(user_input)
            except probatio.Invalid as ex:
                errors[CONF_STATE_CLASS] = str(ex.msg)

        required_input = user_input
        if domain == Platform.VACUUM and not user_input.get(CONF_FAN_SPEED_LIST):
            required_input = {
                key: value
                for key, value in user_input.items()
                if key != CONF_FAN_SPEED_LIST
            }
        for option, required_option, _ in _REQUIRED_OPTIONS.get(domain, ()):
            try:
                tcv.requires_option(option, required_option)(required_input)
            except probatio.Invalid as ex:
                errors[option] = str(ex.msg)
        if (platform_options := _PLATFORM_OPTIONS.get(domain)) is not None:
            errors |= platform_options.preview_errors(
                user_input, _kept_options(domain, user_input, stored_options)
            )

        return await _action_errors(hass, schema, user_input) | errors

    entity_registry_entry: er.RegistryEntry | None = None
    stored_options: Mapping[str, Any] = {}
    if msg["flow_type"] == "config_flow":
        flow_status = hass.config_entries.flow.async_get(msg["flow_id"])
        template_type = flow_status["step_id"]
        form_step = cast(SchemaFlowFormStep, CONFIG_FLOW[template_type])
        schema = cast(probatio.Schema, form_step.schema)
        name = msg["user_input"]["name"]
    else:
        flow_status = hass.config_entries.options.async_get(msg["flow_id"])
        config_entry = hass.config_entries.async_get_entry(flow_status["handler"])
        if not config_entry:
            raise HomeAssistantError
        template_type = config_entry.options["template_type"]
        name = config_entry.options["name"]
        stored_options = config_entry.options
        schema = options_schema(template_type, options=config_entry.options)
        entity_registry = er.async_get(hass)
        entries = er.async_entries_for_config_entry(
            entity_registry, flow_status["handler"]
        )
        if entries:
            entity_registry_entry = entries[0]

    # A placeholder subscription that closing the connection or unsubscribing
    # removes during the await
    connection.subscriptions[msg["id"]] = lambda: None
    errors = await _validate(schema, template_type, msg["user_input"], stored_options)
    if connection.subscriptions.pop(msg["id"], None) is None:
        connection.send_result(msg["id"])
        return

    @callback
    def async_preview_updated(
        state: str | None,
        attributes: Mapping[str, Any] | None,
        listeners: dict[str, bool | set[str]] | None,
        error: str | None,
    ) -> None:
        """Forward config entry state events to websocket."""
        if error is not None:
            connection.send_message(
                websocket_api.event_message(
                    msg["id"],
                    {"error": error},
                )
            )
            return
        connection.send_message(
            websocket_api.event_message(
                msg["id"],
                {
                    "attributes": attributes,
                    "domain": template_type,
                    "listeners": listeners,
                    "state": state,
                },
            )
        )

    if errors:
        connection.send_message(
            {
                "id": msg["id"],
                "type": websocket_api.TYPE_RESULT,
                "success": False,
                "error": {"code": "invalid_user_input", "message": errors},
            }
        )
        return

    preview_config = _flatten_sections(schema, msg["user_input"])
    if (platform_options := _PLATFORM_OPTIONS.get(template_type)) is not None:
        preview_config = platform_options.with_hidden_options(
            preview_config,
            _kept_options(template_type, preview_config, stored_options),
        )
    preview_entity = CREATE_PREVIEW_ENTITY[template_type](hass, name, preview_config)
    preview_entity.hass = hass
    preview_entity.registry_entry = entity_registry_entry

    connection.send_result(msg["id"])
    connection.subscriptions[msg["id"]] = preview_entity.async_start_preview(
        async_preview_updated
    )
