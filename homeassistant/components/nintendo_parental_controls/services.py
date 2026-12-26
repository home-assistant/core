"""Services for Nintendo Parental integration."""

from enum import StrEnum
import logging

from aiohttp import ClientError
import probatio
from pynintendoauth.exceptions import HttpException
from pynintendoparental.const import DAYS_OF_WEEK
from pynintendoparental.device import Device
from pynintendoparental.enum import SafeLaunchSetting
from pynintendoparental.exceptions import (
    BedtimeOutOfRangeError,
    ExtraPlayingTimeActiveError,
    ExtraPlayingTimeRequestError,
    InvalidDeviceStateError,
)
from pynintendoparental.player import Player

from homeassistant.const import CommonServiceArgument
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    service,
)
from homeassistant.util.json import JsonValueType

from .const import (
    BEDTIME_ALARM_DISABLE,
    BEDTIME_ALARM_MAX,
    BEDTIME_ALARM_MIN,
    BEDTIME_END_TIME_MAX,
    BEDTIME_END_TIME_MIN,
    DOMAIN,
)
from .coordinator import NintendoParentalControlsConfigEntry
from .sensor import NintendoParentalControlsSensor

_LOGGER = logging.getLogger(__name__)


class NintendoParentalService(StrEnum):
    """Store keys for Nintendo Parental services."""

    ADD_BONUS_TIME = "add_bonus_time"
    CANCEL_BONUS_TIME = "cancel_bonus_time"
    UPDATE_PIN_CODE = "update_pin_code"
    PLAYER_USAGE_REPORT = "player_usage_report"
    DEVICE_USAGE_REPORT = "device_usage_report"
    UPDATE_DAILY_RESTRICTIONS = "update_daily_restrictions"


class NintendoParentalServiceArgument(StrEnum):
    """Store keys for Nintendo Parental service arguments."""

    BONUS_TIME = "bonus_time"
    UNLIMITED = "unlimited"
    PIN = "pin"
    DAY_OF_WEEK = "day_of_week"
    BEDTIME_START = "bedtime_start"
    BEDTIME_END = "bedtime_end"
    MAX_PLAY_TIME = "max_play_time"


@callback
def async_setup_services(
    hass: HomeAssistant,
):
    """Set up the Nintendo Parental services."""
    service.async_register_admin_service(
        hass,
        DOMAIN,
        NintendoParentalService.ADD_BONUS_TIME,
        async_add_bonus_time,
        probatio.All(
            probatio.Schema(
                {
                    probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                    probatio.Exclusive(
                        NintendoParentalServiceArgument.BONUS_TIME, "bonus"
                    ): probatio.All(int, probatio.Range(min=5, max=60)),
                    probatio.Exclusive(
                        NintendoParentalServiceArgument.UNLIMITED, "bonus"
                    ): cv.boolean,
                }
            ),
            probatio.AtLeastOne(
                NintendoParentalServiceArgument.BONUS_TIME,
                NintendoParentalServiceArgument.UNLIMITED,
            ),
        ),
    )
    hass.services.async_register(
        domain=DOMAIN,
        service=NintendoParentalService.PLAYER_USAGE_REPORT,
        service_func=async_get_player_usage,
        supports_response=SupportsResponse.ONLY,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                probatio.Required(CommonServiceArgument.ENTITY_ID): cv.string,
            }
        ),
    )
    hass.services.async_register(
        domain=DOMAIN,
        service=NintendoParentalService.DEVICE_USAGE_REPORT,
        service_func=async_get_device_usage_report,
        supports_response=SupportsResponse.ONLY,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
            }
        ),
    )
    service.async_register_admin_service(
        hass,
        DOMAIN,
        NintendoParentalService.UPDATE_DAILY_RESTRICTIONS,
        async_set_per_day_controls,
        probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                probatio.Required(
                    NintendoParentalServiceArgument.DAY_OF_WEEK
                ): probatio.In(DAYS_OF_WEEK),
                probatio.Inclusive(
                    NintendoParentalServiceArgument.BEDTIME_START, "bedtime"
                ): cv.time,
                probatio.Inclusive(
                    NintendoParentalServiceArgument.BEDTIME_END, "bedtime"
                ): cv.time,
                probatio.Optional(
                    NintendoParentalServiceArgument.MAX_PLAY_TIME
                ): probatio.All(int, probatio.Range(min=0, max=360)),
            }
        ),
    )
    service.async_register_admin_service(
        hass,
        DOMAIN,
        NintendoParentalService.CANCEL_BONUS_TIME,
        async_cancel_bonus_time,
        probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
            }
        ),
    )
    service.async_register_admin_service(
        hass,
        DOMAIN,
        NintendoParentalService.UPDATE_PIN_CODE,
        async_update_pin_code,
        probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                probatio.Required(
                    probatio.Secret(NintendoParentalServiceArgument.PIN)
                ): cv.string,
            }
        ),
    )


def _get_nintendo_device(hass: HomeAssistant, device_id: str) -> Device:
    """Get the Nintendo device from a device ID."""
    config_entry: NintendoParentalControlsConfigEntry
    device, config_entry = service.async_get_device_and_config_entry(
        hass, DOMAIN, device_id
    )
    nintendo_device_id = None
    for identifier in device.identifiers:
        if identifier[0] == DOMAIN:
            nintendo_device_id = identifier[1].split("_")[-1]
            break
    if (
        nintendo_device_id
        and nintendo_device_id in config_entry.runtime_data.api.devices
    ):
        return config_entry.runtime_data.api.devices[nintendo_device_id]
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="invalid_device",
    )


def _get_nintendo_player(hass: HomeAssistant, device: Device, entity_id: str) -> Player:
    """Return a given player for a given device."""
    prefix = f"{device.device_id}_"
    suffix = f"_{NintendoParentalControlsSensor.PLAYER_PLAYING_TIME}"
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None or entry.platform != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="invalid_entity"
        )
    if entry.unique_id.startswith(prefix) and entry.unique_id.endswith(suffix):
        player_id = entry.unique_id[len(prefix) : -len(suffix)]
        if player_id in device.players:
            return device.players.get_player(player_id)
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="invalid_player"
    )


def _build_player_app_report(player: Player) -> list[dict[str, JsonValueType]]:
    """Produce a player application report."""
    return [
        {
            "playing_time": app.playing_time,
            "name": app.application.name,
            "image": app.application.image_url,
            "whitelisted": app.application.safe_launch_setting
            == SafeLaunchSetting.ALLOW,
        }
        for app in player.apps
    ]


async def async_add_bonus_time(call: ServiceCall) -> None:
    """Add bonus time to a device."""
    data = call.data
    device_id: str = data[CommonServiceArgument.DEVICE_ID]
    bonus_time: int
    if data.get(NintendoParentalServiceArgument.UNLIMITED):
        # Nintendo's "unlimited for the rest of the day"; the library sends it for -1
        bonus_time = -1
    elif NintendoParentalServiceArgument.BONUS_TIME in data:
        bonus_time = data[NintendoParentalServiceArgument.BONUS_TIME]
    else:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="bonus_time_required",
        )
    device = _get_nintendo_device(call.hass, device_id)
    try:
        await device.add_extra_time(bonus_time)
    except ExtraPlayingTimeRequestError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="add_bonus_time_failed",
            translation_placeholders={"status": err.status},
        ) from err


async def async_cancel_bonus_time(call: ServiceCall) -> None:
    """Cancel bonus time on a device."""
    device_id: str = call.data[CommonServiceArgument.DEVICE_ID]
    device = _get_nintendo_device(call.hass, device_id)
    try:
        await device.cancel_extra_time()
    except (
        ExtraPlayingTimeRequestError,
        HttpException,
        ClientError,
        TimeoutError,
    ) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cancel_bonus_time_failed",
        ) from err


async def async_update_pin_code(call: ServiceCall) -> None:
    """Update the PIN code for a device."""
    data = call.data
    device_id: str = data[CommonServiceArgument.DEVICE_ID]
    new_pin: str = data[NintendoParentalServiceArgument.PIN]
    if not new_pin.isdigit() or len(new_pin) < 4 or len(new_pin) > 8:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_pin_length",
        )
    device = _get_nintendo_device(call.hass, device_id)
    return await device.set_new_pin(new_pin)


async def async_get_player_usage(call: ServiceCall) -> dict:
    """Get player usage."""
    data = call.data
    device_id: str = data[CommonServiceArgument.DEVICE_ID]
    entity_id: str = data[CommonServiceArgument.ENTITY_ID]
    device = _get_nintendo_device(call.hass, device_id)
    player = _get_nintendo_player(call.hass, device, entity_id)
    return {"apps": _build_player_app_report(player)}


async def async_get_device_usage_report(call: ServiceCall) -> dict:
    """Return the device usage report."""
    data = call.data
    device_id: str = data[CommonServiceArgument.DEVICE_ID]
    device = _get_nintendo_device(call.hass, device_id)
    return {
        player.nickname: _build_player_app_report(player) for player in device.players
    }


async def async_set_per_day_controls(call: ServiceCall) -> None:
    """Set per-day restrictions for a given device."""
    data = call.data
    device_id: str = data[CommonServiceArgument.DEVICE_ID]
    device = _get_nintendo_device(call.hass, device_id)
    restriction_enabled = (
        data.get(NintendoParentalServiceArgument.MAX_PLAY_TIME) is not None
    )
    bedtime_enabled = (
        data.get(NintendoParentalServiceArgument.BEDTIME_START)
        and data.get(NintendoParentalServiceArgument.BEDTIME_END)
    ) is not None
    try:
        await device.set_daily_restrictions(
            enabled=restriction_enabled,
            bedtime_enabled=bedtime_enabled,
            day_of_week=data[NintendoParentalServiceArgument.DAY_OF_WEEK],
            bedtime_start=data.get(NintendoParentalServiceArgument.BEDTIME_END),
            bedtime_end=data.get(NintendoParentalServiceArgument.BEDTIME_START),
            max_daily_playtime=data.get(NintendoParentalServiceArgument.MAX_PLAY_TIME),
        )
    except InvalidDeviceStateError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="requires_daily_restrictions",
        ) from err
    except ExtraPlayingTimeActiveError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="extra_playing_time_active",
        ) from err
    except BedtimeOutOfRangeError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="bedtime_out_of_range",
            translation_placeholders={
                "bedtime_alarm_min": BEDTIME_ALARM_MIN,
                "bedtime_alarm_max": BEDTIME_ALARM_MAX,
                "bedtime_end_time_min": BEDTIME_END_TIME_MIN,
                "bedtime_end_time_max": BEDTIME_END_TIME_MAX,
                "bedtime_alarm_disable": BEDTIME_ALARM_DISABLE,
            },
        ) from err
