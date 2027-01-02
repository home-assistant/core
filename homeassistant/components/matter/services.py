"""Services for Matter devices."""

from collections.abc import Callable

import probatio

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateServiceArgument,
)
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.components.water_heater import DOMAIN as WATER_HEATER_DOMAIN
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.helpers import config_validation as cv, service

from .const import (
    CLEAR_ALL_INDEX,
    CREDENTIAL_RULE_REVERSE_MAP,
    CREDENTIAL_TYPE_REVERSE_MAP,
    DEFAULT_MESSAGE_DURATION,
    DEFAULT_MESSAGE_PRIORITY,
    DOMAIN,
    MESSAGE_PRIORITY_MAP,
    OPERATING_MODE_REVERSE_MAP,
    PRESET_SCENARIO_REVERSE_MAP,
    SCHEDULE_CLEAR_ALL_INDEX,
    SCHEDULE_USER_INDEX_MAX,
    SERVICE_CREDENTIAL_TYPES,
    USER_TYPE_REVERSE_MAP,
    WEEKDAY_MAP,
    MatterService,
    MatterServiceArgument,
)


def _max_utf8_bytes(max_bytes: int) -> Callable[[str], str]:
    """Return a validator for a string of at most `max_bytes` UTF-8 bytes."""

    def validate(value: str) -> str:
        if len(value.encode()) > max_bytes:
            raise probatio.Invalid(f"must be at most {max_bytes} bytes long")
        return value

    return validate


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the Matter services."""

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_THERMOSTAT_SCHEDULES,
        entity_domain=CLIMATE_DOMAIN,
        schema={},
        func="async_get_thermostat_schedules",
        supports_response=SupportsResponse.ONLY,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_THERMOSTAT_ACTIVE_SCHEDULE,
        entity_domain=CLIMATE_DOMAIN,
        schema=probatio.All(
            cv.make_entity_service_schema(
                {
                    probatio.Optional(
                        MatterServiceArgument.SCHEDULE_HANDLE
                    ): probatio.All(cv.string, probatio.Base64(), probatio.NonEmpty()),
                    probatio.Optional(
                        MatterServiceArgument.SCHEDULE_NAME
                    ): probatio.All(cv.string, probatio.NonEmpty()),
                }
            ),
            probatio.ExactlyOne(
                MatterServiceArgument.SCHEDULE_HANDLE,
                MatterServiceArgument.SCHEDULE_NAME,
            ),
        ),
        func="async_set_thermostat_active_schedule",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.WATER_HEATER_BOOST,
        entity_domain=WATER_HEATER_DOMAIN,
        schema={
            # duration >=1
            probatio.Required(MatterServiceArgument.DURATION): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1)
            ),
            probatio.Optional(MatterServiceArgument.EMERGENCY_BOOST): cv.boolean,
            probatio.Optional(MatterServiceArgument.TEMPORARY_SETPOINT): probatio.All(
                probatio.Coerce(int), probatio.Range(min=30, max=65)
            ),
        },
        func="async_set_boost",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.PRESENT_MESSAGE,
        entity_domain=NOTIFY_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.MESSAGE): cv.string,
            probatio.Optional(
                MatterServiceArgument.PRIORITY, default=DEFAULT_MESSAGE_PRIORITY
            ): probatio.In(MESSAGE_PRIORITY_MAP.keys()),
            probatio.Optional(
                MatterServiceArgument.DURATION, default=DEFAULT_MESSAGE_DURATION
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=86400)),
        },
        func="async_present_message",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CANCEL_MESSAGES,
        entity_domain=NOTIFY_DOMAIN,
        schema=None,
        func="async_cancel_messages",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_THERMOSTAT_SETPOINT_HOLD,
        entity_domain=CLIMATE_DOMAIN,
        schema=probatio.All(
            cv.make_entity_service_schema(
                {
                    probatio.Required(MatterServiceArgument.ENABLED): cv.boolean,
                    probatio.Optional(MatterServiceArgument.DURATION): probatio.All(
                        probatio.Coerce(float),
                        probatio.Range(min=1, max=1440),
                        probatio.Check(float.is_integer, "expected a whole number"),
                        probatio.Coerce(int),
                    ),
                }
            ),
            probatio.Check(
                lambda data: (
                    data[MatterServiceArgument.ENABLED]
                    or MatterServiceArgument.DURATION not in data
                ),
                "A duration can only be specified when enabling a setpoint hold",
            ),
        ),
        func="async_set_thermostat_setpoint_hold",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_THERMOSTAT_PRESET,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            probatio.Optional(ClimateServiceArgument.PRESET_MODE): cv.string,
            probatio.Optional(MatterServiceArgument.PRESET_SCENARIO): probatio.In(
                PRESET_SCENARIO_REVERSE_MAP.keys()
            ),
            probatio.Optional(MatterServiceArgument.NAME): probatio.All(
                cv.string, _max_utf8_bytes(64)
            ),
            probatio.Optional(MatterServiceArgument.HEATING_SETPOINT): probatio.All(
                probatio.Coerce(float), probatio.Range(min=-50, max=100)
            ),
            probatio.Optional(MatterServiceArgument.COOLING_SETPOINT): probatio.All(
                probatio.Coerce(float), probatio.Range(min=-50, max=100)
            ),
        },
        func="async_set_thermostat_preset",
        admin_only=True,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CLEAR_THERMOSTAT_PRESET,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            probatio.Required(ClimateServiceArgument.PRESET_MODE): cv.string,
        },
        func="async_clear_thermostat_preset",
        admin_only=True,
    )

    # Lock services - Full user CRUD
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_LOCK_USER,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Optional(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1)
            ),
            probatio.Optional(MatterServiceArgument.USER_NAME): probatio.Any(str, None),
            probatio.Optional(MatterServiceArgument.USER_TYPE): probatio.In(
                USER_TYPE_REVERSE_MAP.keys()
            ),
            probatio.Optional(MatterServiceArgument.CREDENTIAL_RULE): probatio.In(
                CREDENTIAL_RULE_REVERSE_MAP.keys()
            ),
        },
        func="async_set_lock_user",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CLEAR_LOCK_USER,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int),
                probatio.Any(probatio.Range(min=1), CLEAR_ALL_INDEX),
            ),
        },
        func="async_clear_lock_user",
    )

    # Lock services - Query operations
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_LOCK_INFO,
        entity_domain=LOCK_DOMAIN,
        schema={},
        func="async_get_lock_info",
        supports_response=SupportsResponse.ONLY,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_LOCK_USERS,
        entity_domain=LOCK_DOMAIN,
        schema={},
        func="async_get_lock_users",
        supports_response=SupportsResponse.ONLY,
    )

    # Lock services - Credential management
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_LOCK_CREDENTIAL,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.CREDENTIAL_TYPE): probatio.In(
                SERVICE_CREDENTIAL_TYPES
            ),
            probatio.Required(MatterServiceArgument.CREDENTIAL_DATA): cv.string,
            probatio.Optional(MatterServiceArgument.CREDENTIAL_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=0)
            ),
            probatio.Optional(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1)
            ),
            probatio.Optional(MatterServiceArgument.USER_STATUS): probatio.In(
                ["occupied_enabled", "occupied_disabled"]
            ),
            probatio.Optional(MatterServiceArgument.USER_TYPE): probatio.In(
                USER_TYPE_REVERSE_MAP.keys()
            ),
        },
        func="async_set_lock_credential",
        supports_response=SupportsResponse.ONLY,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CLEAR_LOCK_CREDENTIAL,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.CREDENTIAL_TYPE): probatio.In(
                SERVICE_CREDENTIAL_TYPES
            ),
            probatio.Required(MatterServiceArgument.CREDENTIAL_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=0)
            ),
        },
        func="async_clear_lock_credential",
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_LOCK_CREDENTIAL_STATUS,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.CREDENTIAL_TYPE): probatio.In(
                CREDENTIAL_TYPE_REVERSE_MAP.keys()
            ),
            probatio.Required(MatterServiceArgument.CREDENTIAL_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=0)
            ),
        },
        func="async_get_lock_credential_status",
        supports_response=SupportsResponse.ONLY,
    )

    # Lock services - Week day schedule management
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_WEEK_DAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.WEEK_DAY_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=253)
            ),
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=SCHEDULE_USER_INDEX_MAX)
            ),
            probatio.Required(MatterServiceArgument.DAYS): probatio.All(
                probatio.EnsureList(),
                [probatio.In(WEEKDAY_MAP)],
                probatio.Length(min=1),
            ),
            probatio.Required(MatterServiceArgument.START_TIME): cv.time,
            probatio.Required(MatterServiceArgument.END_TIME): cv.time,
        },
        func="async_set_week_day_schedule",
        admin_only=True,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_WEEK_DAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.WEEK_DAY_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=253)
            ),
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=SCHEDULE_USER_INDEX_MAX)
            ),
        },
        func="async_get_week_day_schedule",
        supports_response=SupportsResponse.ONLY,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CLEAR_WEEK_DAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.WEEK_DAY_INDEX): probatio.All(
                probatio.Coerce(int),
                probatio.Range(min=1, max=SCHEDULE_CLEAR_ALL_INDEX),
            ),
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int),
                probatio.Range(min=1, max=SCHEDULE_USER_INDEX_MAX),
            ),
        },
        func="async_clear_week_day_schedule",
        admin_only=True,
    )

    # Lock services - Year day schedule management
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_YEAR_DAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.YEAR_DAY_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=253)
            ),
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=SCHEDULE_USER_INDEX_MAX)
            ),
            probatio.Required(MatterServiceArgument.START_DATE_TIME): cv.datetime,
            probatio.Required(MatterServiceArgument.END_DATE_TIME): cv.datetime,
        },
        func="async_set_year_day_schedule",
        admin_only=True,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_YEAR_DAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.YEAR_DAY_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=253)
            ),
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=SCHEDULE_USER_INDEX_MAX)
            ),
        },
        func="async_get_year_day_schedule",
        supports_response=SupportsResponse.ONLY,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CLEAR_YEAR_DAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.YEAR_DAY_INDEX): probatio.All(
                probatio.Coerce(int),
                probatio.Range(min=1, max=SCHEDULE_CLEAR_ALL_INDEX),
            ),
            probatio.Required(MatterServiceArgument.USER_INDEX): probatio.All(
                probatio.Coerce(int),
                probatio.Range(min=1, max=SCHEDULE_USER_INDEX_MAX),
            ),
        },
        func="async_clear_year_day_schedule",
        admin_only=True,
    )

    # Lock services - Holiday schedule management (lock-wide, no user_index)
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.SET_HOLIDAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.HOLIDAY_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=253)
            ),
            probatio.Required(MatterServiceArgument.START_DATE_TIME): cv.datetime,
            probatio.Required(MatterServiceArgument.END_DATE_TIME): cv.datetime,
            probatio.Required(MatterServiceArgument.OPERATING_MODE): probatio.In(
                OPERATING_MODE_REVERSE_MAP.keys()
            ),
        },
        func="async_set_holiday_schedule",
        admin_only=True,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.GET_HOLIDAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.HOLIDAY_INDEX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=253)
            ),
        },
        func="async_get_holiday_schedule",
        supports_response=SupportsResponse.ONLY,
    )

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        MatterService.CLEAR_HOLIDAY_SCHEDULE,
        entity_domain=LOCK_DOMAIN,
        schema={
            probatio.Required(MatterServiceArgument.HOLIDAY_INDEX): probatio.All(
                probatio.Coerce(int),
                probatio.Range(min=1, max=SCHEDULE_CLEAR_ALL_INDEX),
            ),
        },
        func="async_clear_holiday_schedule",
        admin_only=True,
    )
