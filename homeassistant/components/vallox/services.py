"""Services for the Vallox integration."""

from datetime import timedelta
from enum import StrEnum, auto
import logging

import probatio
from vallox_websocket_api import Profile, ValloxApiException

from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, issue_registry as ir, service
from homeassistant.helpers.typing import VolDictType

from .const import DOMAIN, PRESET_MODE_TO_VALLOX_PROFILE, PROFILE_DURATION_INDEFINITE
from .coordinator import ValloxConfigEntry, ValloxDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)


class ValloxService(StrEnum):
    """Vallox service names."""

    SET_PROFILE_FAN_SPEED_HOME = auto()
    SET_PROFILE_FAN_SPEED_AWAY = auto()
    SET_PROFILE_FAN_SPEED_BOOST = auto()
    SET_PROFILE = auto()
    SET_PRESET_MODE_WITH_DURATION = auto()


class ValloxServiceArgument(StrEnum):
    """Vallox service argument names."""

    FAN_SPEED = auto()
    PROFILE = auto()
    DURATION = auto()
    PRESET_MODE = auto()
    NO_TIME_LIMIT = auto()


SERVICE_SCHEMA_SET_PROFILE_FAN_SPEED = probatio.Schema(
    {
        probatio.Required(ValloxServiceArgument.FAN_SPEED): probatio.All(
            probatio.Coerce(int), probatio.Clamp(min=0, max=100)
        )
    }
)

SERVICE_SCHEMA_SET_PROFILE = probatio.Schema(
    {
        probatio.Required(ValloxServiceArgument.PROFILE): probatio.In(
            PRESET_MODE_TO_VALLOX_PROFILE
        ),
        probatio.Optional(ValloxServiceArgument.DURATION): probatio.All(
            probatio.Coerce(int), probatio.Clamp(min=1, max=PROFILE_DURATION_INDEFINITE)
        ),
    }
)


def _whole_minutes(value: timedelta) -> timedelta:
    """Reject durations with seconds, as the unit's timers count minutes."""
    if value % timedelta(minutes=1):
        raise probatio.Invalid("Duration must be a whole number of minutes")
    return value


_DURATION_OR_NO_TIME_LIMIT = "Set either a duration or no time limit, not both"

SERVICE_SCHEMA_SET_PRESET_MODE_WITH_DURATION: VolDictType = {
    probatio.Required(ValloxServiceArgument.PRESET_MODE): probatio.In(
        ["boost", "fireplace", "extra"]
    ),
    probatio.Exclusive(
        ValloxServiceArgument.DURATION, "time_limit", msg=_DURATION_OR_NO_TIME_LIMIT
    ): probatio.All(
        cv.positive_time_period_dict,
        _whole_minutes,
        # The unit takes a timer of PROFILE_DURATION_INDEFINITE (65535) minutes
        # as no time limit, so the longest real duration is one minute less.
        probatio.Range(
            min=timedelta(minutes=1),
            max=timedelta(minutes=PROFILE_DURATION_INDEFINITE - 1),
        ),
    ),
    probatio.Exclusive(
        ValloxServiceArgument.NO_TIME_LIMIT,
        "time_limit",
        msg=_DURATION_OR_NO_TIME_LIMIT,
    ): cv.boolean,
}


def _get_coordinator(
    hass: HomeAssistant,
) -> ValloxDataUpdateCoordinator:
    """Return the coordinator for the Vallox config entry."""
    entries: list[ValloxConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    if len(entries) != 1:
        raise ValueError("Expected exactly one loaded Vallox config entry")

    return entries[0].runtime_data


@callback
def _async_create_deprecated_action_issue(
    call: ServiceCall, translation_key: str
) -> None:
    """Point users of a deprecated action at its replacement."""
    ir.async_create_issue(
        call.hass,
        DOMAIN,
        f"deprecated_action_{call.service}",
        breaks_in_ha_version="2027.7.0",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=translation_key,
        translation_placeholders={"action": f"{DOMAIN}.{call.service}"},
    )


async def _async_set_profile_fan_speed(call: ServiceCall, profile: Profile) -> None:
    """Set the fan speed in percent for the profile matching the called service."""
    _async_create_deprecated_action_issue(call, "deprecated_fan_speed_action")
    fan_speed: int = call.data[ValloxServiceArgument.FAN_SPEED]
    _LOGGER.debug("Setting %s fan speed to: %d%%", profile.name, fan_speed)

    coordinator = _get_coordinator(call.hass)
    try:
        await coordinator.client.set_fan_speed(profile, fan_speed)
    except ValloxApiException as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="failed_to_set_fan_speed_for_profile",
            translation_placeholders={
                "profile": profile.name.lower(),
                "fan_speed": str(fan_speed),
            },
        ) from err
    else:
        await coordinator.async_request_refresh()


async def _async_set_profile_fan_speed_away(call: ServiceCall) -> None:
    """Set the fan speed in percent for the Away profile."""
    await _async_set_profile_fan_speed(call, Profile.AWAY)


async def _async_set_profile_fan_speed_boost(call: ServiceCall) -> None:
    """Set the fan speed in percent for the Boost profile."""
    await _async_set_profile_fan_speed(call, Profile.BOOST)


async def _async_set_profile_fan_speed_home(call: ServiceCall) -> None:
    """Set the fan speed in percent for the Home profile."""
    await _async_set_profile_fan_speed(call, Profile.HOME)


async def _async_set_profile(call: ServiceCall) -> None:
    """Activate the given profile for the given duration."""
    _async_create_deprecated_action_issue(call, "deprecated_profile_action")
    profile_key: str = call.data[ValloxServiceArgument.PROFILE]
    duration: int | None = call.data.get(ValloxServiceArgument.DURATION)
    _LOGGER.debug("Activating profile %s for %s min", profile_key, duration)

    coordinator = _get_coordinator(call.hass)
    try:
        await coordinator.client.set_profile(
            PRESET_MODE_TO_VALLOX_PROFILE[profile_key], duration
        )
    except ValloxApiException as err:
        placeholders = {"profile": profile_key}
        if duration is not None and duration != PROFILE_DURATION_INDEFINITE:
            placeholders["duration"] = str(duration)
            translation_key = "failed_to_set_profile_for_duration"
        else:
            translation_key = "failed_to_set_profile"
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        ) from err
    else:
        await coordinator.async_request_refresh()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the Vallox services."""
    hass.services.async_register(
        DOMAIN,
        ValloxService.SET_PROFILE_FAN_SPEED_AWAY,
        _async_set_profile_fan_speed_away,
        schema=SERVICE_SCHEMA_SET_PROFILE_FAN_SPEED,
    )
    hass.services.async_register(
        DOMAIN,
        ValloxService.SET_PROFILE_FAN_SPEED_BOOST,
        _async_set_profile_fan_speed_boost,
        schema=SERVICE_SCHEMA_SET_PROFILE_FAN_SPEED,
    )
    hass.services.async_register(
        DOMAIN,
        ValloxService.SET_PROFILE_FAN_SPEED_HOME,
        _async_set_profile_fan_speed_home,
        schema=SERVICE_SCHEMA_SET_PROFILE_FAN_SPEED,
    )
    hass.services.async_register(
        DOMAIN,
        ValloxService.SET_PROFILE,
        _async_set_profile,
        schema=SERVICE_SCHEMA_SET_PROFILE,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ValloxService.SET_PRESET_MODE_WITH_DURATION,
        entity_domain=FAN_DOMAIN,
        schema=SERVICE_SCHEMA_SET_PRESET_MODE_WITH_DURATION,
        func="async_set_preset_mode_with_duration",
    )
