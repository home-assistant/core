"""Alexa message handlers."""

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
import ipaddress
import logging
import math
from typing import Any

from webrtc_models import RTCIceCandidateInit

from homeassistant import core as ha
from homeassistant.components import (
    alarm_control_panel,
    camera,
    cover,
    fan,
    media_player,
    valve,
)
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelService,
    AlarmControlPanelServiceArgument,
)
from homeassistant.components.alert import DOMAIN as ALERT_DOMAIN, AlertService
from homeassistant.components.automation import (
    DOMAIN as AUTOMATION_DOMAIN,
    AutomationService,
)
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
)
from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityCapabilityAttribute,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.group import DOMAIN as GROUP_DOMAIN
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.components.humidifier import (
    DOMAIN as HUMIDIFIER_DOMAIN,
    HumidifierEntityCapabilityAttribute,
    HumidifierEntityStateAttribute,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.components.input_boolean import (
    DOMAIN as INPUT_BOOLEAN_DOMAIN,
    InputBooleanService,
)
from homeassistant.components.input_button import (
    DOMAIN as INPUT_BUTTON_DOMAIN,
    InputButtonService,
)
from homeassistant.components.input_number import (
    DOMAIN as INPUT_NUMBER_DOMAIN,
    InputNumberService,
    InputNumberServiceArgument,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.lock import LockService
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberEntityCapabilityAttribute,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.remote import (
    DOMAIN as REMOTE_DOMAIN,
    RemoteEntityStateAttribute,
    RemoteService,
    RemoteServiceArgument,
)
from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN, SceneService
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN, ScriptService
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.timer import DOMAIN as TIMER_DOMAIN, TimerService
from homeassistant.components.vacuum import (
    DOMAIN as VACUUM_DOMAIN,
    VacuumEntityCapabilityAttribute,
    VacuumEntityStateAttribute,
    VacuumService,
    VacuumServiceArgument,
)
from homeassistant.components.valve import (
    DOMAIN as VALVE_DOMAIN,
    ValveEntityStateAttribute,
    ValveService,
    ValveServiceArgument,
)
from homeassistant.components.water_heater import (
    DOMAIN as WATER_HEATER_DOMAIN,
    WaterHeaterCapabilityAttribute,
    WaterHeaterService,
    WaterHeaterServiceArgument,
)
from homeassistant.const import (
    ATTR_CODE,
    EntityStateAttribute,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import network
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.redact import async_redact_data
from homeassistant.util import color as color_util, dt as dt_util
from homeassistant.util.decorator import Registry
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.unit_conversion import (
    TemperatureConverter,
    TemperatureDeltaConverter,
)

from .config import AbstractConfig
from .const import (
    API_TEMP_UNITS,
    API_THERMOSTAT_MODES,
    API_THERMOSTAT_MODES_CUSTOM,
    API_THERMOSTAT_PRESETS,
    DATE_FORMAT,
    DOMAIN,
    PRESET_MODE_NA,
    Cause,
    Inputs,
)
from .entities import async_get_camera_entity, async_get_entities
from .errors import (
    AlexaEndpointUnreachableError,
    AlexaInvalidDirectiveError,
    AlexaInvalidValueError,
    AlexaSecurityPanelAuthorizationRequired,
    AlexaTempRangeError,
    AlexaUnsupportedThermostatModeError,
    AlexaUnsupportedThermostatTargetStateError,
    AlexaVideoActionNotPermittedForContentError,
)
from .state_report import AlexaDirective, AlexaResponse, async_enable_proactive_mode

_LOGGER = logging.getLogger(__name__)
DIRECTIVE_NOT_SUPPORTED = "Entity does not support directive"
TO_REDACT_SERVICE_DATA = {ATTR_CODE}

# Alexa expects the SDP answer within 6 seconds, including the Home Assistant
# Cloud round trip, and does not support trickle ICE. Negotiation and candidate
# gathering therefore share one overall deadline.
RTC_ANSWER_TIMEOUT = 5
RTC_CANDIDATE_GATHERING_TIMEOUT = 1.5

# Alexa does not send SessionDisconnected when an Echo loses power or its network
# connection, so sessions are closed after a maximum duration.
RTC_MAX_SESSION_DURATION = 3600
DATA_RTC_SESSIONS: HassKey[dict[str, ha.CALLBACK_TYPE]] = HassKey(
    f"{DOMAIN}_rtc_sessions"
)

DATA_RTC_PENDING_DISCONNECTS: HassKey[dict[str, bool]] = HassKey(
    f"{DOMAIN}_rtc_pending_disconnects"
)

MIN_MAX_TEMP: dict[str, dict[str, str]] = {
    CLIMATE_DOMAIN: {
        "min_temp": ClimateEntityCapabilityAttribute.MIN_TEMP,
        "max_temp": ClimateEntityCapabilityAttribute.MAX_TEMP,
    },
    WATER_HEATER_DOMAIN: {
        "min_temp": WaterHeaterCapabilityAttribute.MIN_TEMP,
        "max_temp": WaterHeaterCapabilityAttribute.MAX_TEMP,
    },
}

SERVICE_SET_TEMPERATURE: dict[str, str] = {
    CLIMATE_DOMAIN: ClimateService.SET_TEMPERATURE,
    WATER_HEATER_DOMAIN: WaterHeaterService.SET_TEMPERATURE,
}

SET_TEMPERATURE_FIELD: dict[str, str] = {
    CLIMATE_DOMAIN: ClimateServiceArgument.TEMPERATURE,
    WATER_HEATER_DOMAIN: WaterHeaterServiceArgument.TEMPERATURE,
}

# Groups are switched through the homeassistant domain
_TURN_ON_SERVICES: dict[str, str] = {
    ALERT_DOMAIN: AlertService.TURN_ON,
    AUTOMATION_DOMAIN: AutomationService.TURN_ON,
    CLIMATE_DOMAIN: ClimateService.TURN_ON,
    COVER_DOMAIN: CoverService.OPEN,
    FAN_DOMAIN: FanService.TURN_ON,
    GROUP_DOMAIN: HomeAssistantService.TURN_ON,
    HUMIDIFIER_DOMAIN: HumidifierService.TURN_ON,
    INPUT_BOOLEAN_DOMAIN: InputBooleanService.TURN_ON,
    LIGHT_DOMAIN: LightService.TURN_ON,
    MEDIA_PLAYER_DOMAIN: MediaPlayerService.TURN_ON,
    REMOTE_DOMAIN: RemoteService.TURN_ON,
    SWITCH_DOMAIN: SwitchService.TURN_ON,
    TIMER_DOMAIN: TimerService.START,
    VACUUM_DOMAIN: VacuumService.START,
    WATER_HEATER_DOMAIN: WaterHeaterService.TURN_ON,
}

_TURN_OFF_SERVICES: dict[str, str] = {
    ALERT_DOMAIN: AlertService.TURN_OFF,
    AUTOMATION_DOMAIN: AutomationService.TURN_OFF,
    CLIMATE_DOMAIN: ClimateService.TURN_OFF,
    COVER_DOMAIN: CoverService.CLOSE,
    FAN_DOMAIN: FanService.TURN_OFF,
    GROUP_DOMAIN: HomeAssistantService.TURN_OFF,
    HUMIDIFIER_DOMAIN: HumidifierService.TURN_OFF,
    INPUT_BOOLEAN_DOMAIN: InputBooleanService.TURN_OFF,
    LIGHT_DOMAIN: LightService.TURN_OFF,
    MEDIA_PLAYER_DOMAIN: MediaPlayerService.TURN_OFF,
    REMOTE_DOMAIN: RemoteService.TURN_OFF,
    SWITCH_DOMAIN: SwitchService.TURN_OFF,
    TIMER_DOMAIN: TimerService.CANCEL,
    VACUUM_DOMAIN: VacuumService.RETURN_TO_BASE,
    WATER_HEATER_DOMAIN: WaterHeaterService.TURN_OFF,
}

_ACTIVATE_SERVICES: dict[str, str] = {
    BUTTON_DOMAIN: ButtonService.PRESS,
    INPUT_BUTTON_DOMAIN: InputButtonService.PRESS,
    SCENE_DOMAIN: SceneService.TURN_ON,
    SCRIPT_DOMAIN: ScriptService.TURN_ON,
}

HANDLERS: Registry[
    tuple[str, str],
    Callable[
        [ha.HomeAssistant, AbstractConfig, AlexaDirective, ha.Context],
        Coroutine[Any, Any, AlexaResponse],
    ],
] = Registry()


async def _async_call_service(
    hass: ha.HomeAssistant,
    directive: AlexaDirective,
    domain: str,
    service: str,
    service_data: dict[str, Any],
    *,
    blocking: bool,
    context: ha.Context,
) -> None:
    """Call an action and log it with the Alexa directive that triggered it."""
    _LOGGER.debug(
        "Calling action %s.%s for Alexa directive %s.%s with data: %s",
        domain,
        service,
        directive.namespace,
        directive.name,
        async_redact_data(service_data, TO_REDACT_SERVICE_DATA),
    )
    await hass.services.async_call(
        domain, service, service_data, blocking=blocking, context=context
    )


@HANDLERS.register(("Alexa.Discovery", "Discover"))
async def async_api_discovery(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Create a API formatted discovery response.

    Async friendly.
    """
    discovery_endpoints: list[dict[str, Any]] = []
    for alexa_entity in async_get_entities(hass, config):
        if not config.should_expose(alexa_entity.entity_id):
            continue
        try:
            discovered_serialized_entity = alexa_entity.serialize_discovery()
        except Exception:
            _LOGGER.exception(
                "Unable to serialize %s for discovery", alexa_entity.entity_id
            )
        else:
            discovery_endpoints.append(discovered_serialized_entity)

    return directive.response(
        name="Discover.Response",
        namespace="Alexa.Discovery",
        payload={"endpoints": discovery_endpoints},
    )


@HANDLERS.register(("Alexa.Authorization", "AcceptGrant"))
async def async_api_accept_grant(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Create a API formatted AcceptGrant response.

    Async friendly.
    """
    auth_code: str = directive.payload["grant"]["code"]

    if config.supports_auth:
        await config.async_accept_grant(auth_code)

        if config.should_report_state:
            await async_enable_proactive_mode(hass, config)

    return directive.response(
        name="AcceptGrant.Response", namespace="Alexa.Authorization", payload={}
    )


@HANDLERS.register(("Alexa.PowerController", "TurnOn"))
async def async_api_turn_on(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a turn on request."""
    entity = directive.entity
    domain = entity.domain

    service = _TURN_ON_SERVICES[domain]
    if domain == MEDIA_PLAYER_DOMAIN:
        supported = entity.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)
        power_features = (
            media_player.MediaPlayerEntityFeature.TURN_ON
            | media_player.MediaPlayerEntityFeature.TURN_OFF
        )
        if not supported & power_features:
            service = MediaPlayerService.MEDIA_PLAY

    await _async_call_service(
        hass,
        directive,
        ha.DOMAIN if domain == GROUP_DOMAIN else domain,
        service,
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.PowerController", "TurnOff"))
async def async_api_turn_off(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a turn off request."""
    entity = directive.entity
    domain = entity.domain

    service = _TURN_OFF_SERVICES[domain]
    if domain == MEDIA_PLAYER_DOMAIN:
        supported = entity.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)
        power_features = (
            media_player.MediaPlayerEntityFeature.TURN_ON
            | media_player.MediaPlayerEntityFeature.TURN_OFF
        )
        if not supported & power_features:
            service = MediaPlayerService.MEDIA_STOP

    await _async_call_service(
        hass,
        directive,
        ha.DOMAIN if domain == GROUP_DOMAIN else domain,
        service,
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.BrightnessController", "SetBrightness"))
async def async_api_set_brightness(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set brightness request."""
    entity = directive.entity
    brightness = int(directive.payload["brightness"])

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.BRIGHTNESS_PCT: brightness,
        },
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.BrightnessController", "AdjustBrightness"))
async def async_api_adjust_brightness(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an adjust brightness request."""
    entity = directive.entity
    brightness_delta = int(directive.payload["brightnessDelta"])

    # set brightness
    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.BRIGHTNESS_STEP_PCT: brightness_delta,
        },
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.ColorController", "SetColor"))
async def async_api_set_color(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set color request."""
    entity = directive.entity
    rgb = color_util.color_hsb_to_RGB(
        float(directive.payload["color"]["hue"]),
        float(directive.payload["color"]["saturation"]),
        float(directive.payload["color"]["brightness"]),
    )

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity.entity_id, LightServiceArgument.RGB_COLOR: rgb},
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.ColorTemperatureController", "SetColorTemperature"))
async def async_api_set_color_temperature(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set color temperature request."""
    entity = directive.entity
    kelvin = int(directive.payload["colorTemperatureInKelvin"])

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: kelvin,
        },
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.ColorTemperatureController", "DecreaseColorTemperature"))
async def async_api_decrease_color_temp(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a decrease color temperature request."""
    entity = directive.entity
    current = int(entity.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN])
    min_kelvin = int(
        entity.attributes[LightEntityCapabilityAttribute.MIN_COLOR_TEMP_KELVIN]
    )

    value = max(min_kelvin, current - 500)
    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: value,
        },
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.ColorTemperatureController", "IncreaseColorTemperature"))
async def async_api_increase_color_temp(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an increase color temperature request."""
    entity = directive.entity
    current = int(entity.attributes[LightEntityStateAttribute.COLOR_TEMP_KELVIN])
    max_kelvin = int(
        entity.attributes[LightEntityCapabilityAttribute.MAX_COLOR_TEMP_KELVIN]
    )

    value = min(max_kelvin, current + 500)
    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity.entity_id,
            LightServiceArgument.COLOR_TEMP_KELVIN: value,
        },
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.SceneController", "Activate"))
async def async_api_activate(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an activate request."""
    entity = directive.entity
    domain = entity.domain

    await _async_call_service(
        hass,
        directive,
        domain,
        _ACTIVATE_SERVICES[domain],
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=False,
        context=context,
    )

    payload: dict[str, Any] = {
        "cause": {"type": Cause.VOICE_INTERACTION},
        "timestamp": dt_util.utcnow().strftime(DATE_FORMAT),
    }

    return directive.response(
        name="ActivationStarted", namespace="Alexa.SceneController", payload=payload
    )


@HANDLERS.register(("Alexa.SceneController", "Deactivate"))
async def async_api_deactivate(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a deactivate request."""
    entity = directive.entity
    domain = entity.domain

    await _async_call_service(
        hass,
        directive,
        domain,
        ScriptService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=False,
        context=context,
    )

    payload: dict[str, Any] = {
        "cause": {"type": Cause.VOICE_INTERACTION},
        "timestamp": dt_util.utcnow().strftime(DATE_FORMAT),
    }

    return directive.response(
        name="DeactivationStarted", namespace="Alexa.SceneController", payload=payload
    )


@HANDLERS.register(("Alexa.LockController", "Lock"))
async def async_api_lock(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a lock request."""
    entity = directive.entity
    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LockService.LOCK,
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=False,
        context=context,
    )

    response = directive.response()
    response.add_context_property(
        {"name": "lockState", "namespace": "Alexa.LockController", "value": "LOCKED"}
    )
    return response


@HANDLERS.register(("Alexa.LockController", "Unlock"))
async def async_api_unlock(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an unlock request."""
    if config.locale not in {
        "ar-SA",
        "de-DE",
        "en-AU",
        "en-CA",
        "en-GB",
        "en-IN",
        "en-US",
        "es-ES",
        "es-MX",
        "es-US",
        "fr-CA",
        "fr-FR",
        "hi-IN",
        "it-IT",
        "ja-JP",
        "nl-NL",
        "pt-BR",
    }:
        msg = (
            "The unlock directive is not supported for the following locales:"
            f" {config.locale}"
        )
        raise AlexaInvalidDirectiveError(msg)

    entity = directive.entity
    await _async_call_service(
        hass,
        directive,
        entity.domain,
        LockService.UNLOCK,
        {TargetKey.ENTITY_ID: entity.entity_id},
        blocking=False,
        context=context,
    )

    response = directive.response()
    response.add_context_property(
        {"namespace": "Alexa.LockController", "name": "lockState", "value": "UNLOCKED"}
    )

    return response


@HANDLERS.register(("Alexa.Speaker", "SetVolume"))
async def async_api_set_volume(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set volume request."""
    volume = round(float(directive.payload["volume"] / 100), 2)
    entity = directive.entity

    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        MediaPlayerServiceArgument.VOLUME_LEVEL: volume,
    }

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.VOLUME_SET,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.InputController", "SelectInput"))
async def async_api_select_input(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set input request."""
    media_input = directive.payload["input"]
    entity = directive.entity

    # Attempt to map the ALL UPPERCASE payload name to a source.
    # Strips trailing 1 to match single input devices.
    source_list = (
        entity.attributes.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)
        or []
    )
    for source in source_list:
        formatted_source = (
            source.lower().replace("-", "").replace("_", "").replace(" ", "")
        )
        media_input = media_input.lower().replace(" ", "")
        if (
            formatted_source in Inputs.VALID_SOURCE_NAME_MAP
            and formatted_source == media_input
        ) or (
            media_input.endswith("1") and formatted_source == media_input.rstrip("1")
        ):
            media_input = source
            break
    else:
        msg = (
            f"failed to map input {media_input} to a media source on {entity.entity_id}"
        )
        raise AlexaInvalidValueError(msg)

    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        MediaPlayerServiceArgument.SOURCE: media_input,
    }

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.SELECT_SOURCE,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.Speaker", "AdjustVolume"))
async def async_api_adjust_volume(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an adjust volume request."""
    volume_delta = int(directive.payload["volume"])

    entity = directive.entity
    current_level = entity.attributes[
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
    ]

    # read current state
    try:
        current = math.floor(int(current_level * 100))
    except ZeroDivisionError:
        current = 0

    volume = float(max(0, volume_delta + current) / 100)

    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        MediaPlayerServiceArgument.VOLUME_LEVEL: volume,
    }

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.VOLUME_SET,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.StepSpeaker", "AdjustVolume"))
async def async_api_adjust_volume_step(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an adjust volume step request."""
    # media_player volume up/down service does not support specifying steps
    # each component handles it differently e.g. via config.
    # This workaround will simply call the volume up/Volume down the amount of
    # steps asked for. When no steps are called in the request, Alexa sends
    # a default of 10 steps which for most purposes is too high. The default
    # is set 1 in this case.
    entity = directive.entity
    volume_int = int(directive.payload["volumeSteps"])
    is_default = bool(directive.payload["volumeStepsDefault"])
    default_steps = 1

    if volume_int < 0:
        service_volume = MediaPlayerService.VOLUME_DOWN
        if is_default:
            volume_int = -default_steps
    else:
        service_volume = MediaPlayerService.VOLUME_UP
        if is_default:
            volume_int = default_steps

    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    for _ in range(abs(volume_int)):
        await _async_call_service(
            hass,
            directive,
            entity.domain,
            service_volume,
            data,
            blocking=False,
            context=context,
        )

    return directive.response()


@HANDLERS.register(("Alexa.StepSpeaker", "SetMute"))
@HANDLERS.register(("Alexa.Speaker", "SetMute"))
async def async_api_set_mute(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set mute request."""
    mute = bool(directive.payload["mute"])
    entity = directive.entity
    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        MediaPlayerServiceArgument.IS_VOLUME_MUTED: mute,
    }

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.VOLUME_MUTE,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.PlaybackController", "Play"))
async def async_api_play(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a play request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.MEDIA_PLAY,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.PlaybackController", "Pause"))
async def async_api_pause(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a pause request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.MEDIA_PAUSE,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.PlaybackController", "Stop"))
async def async_api_stop(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a stop request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    if entity.domain == COVER_DOMAIN:
        supported: int = entity.attributes.get(
            EntityStateAttribute.SUPPORTED_FEATURES, 0
        )
        feature_services: dict[int, str] = {
            cover.CoverEntityFeature.STOP.value: CoverService.STOP,
            cover.CoverEntityFeature.STOP_TILT.value: CoverService.STOP_TILT,
        }
        await asyncio.gather(
            *(
                _async_call_service(
                    hass,
                    directive,
                    entity.domain,
                    service,
                    data,
                    blocking=False,
                    context=context,
                )
                for feature, service in feature_services.items()
                if feature & supported
            )
        )
    else:
        await _async_call_service(
            hass,
            directive,
            entity.domain,
            MediaPlayerService.MEDIA_STOP,
            data,
            blocking=False,
            context=context,
        )

    return directive.response()


@HANDLERS.register(("Alexa.PlaybackController", "Next"))
async def async_api_next(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a next request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.MEDIA_NEXT_TRACK,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.PlaybackController", "Previous"))
async def async_api_previous(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a previous request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.MEDIA_PREVIOUS_TRACK,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


def temperature_from_object(
    temp_obj: dict[str, Any], to_unit: str, interval: bool = False
) -> float:
    """Get temperature from Temperature object in requested unit."""
    from_unit = UnitOfTemperature.CELSIUS
    temp = float(temp_obj["value"])

    if temp_obj["scale"] == "FAHRENHEIT":
        from_unit = UnitOfTemperature.FAHRENHEIT
    elif temp_obj["scale"] == "KELVIN" and not interval:
        # convert to Celsius if absolute temperature
        temp -= 273.15

    if interval:
        return TemperatureDeltaConverter.convert(temp, from_unit, to_unit)
    return TemperatureConverter.convert(temp, from_unit, to_unit)


@HANDLERS.register(("Alexa.ThermostatController", "SetTargetTemperature"))
async def async_api_set_target_temp(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set target temperature request."""
    entity = directive.entity
    domain = entity.domain

    min_temp = entity.attributes[MIN_MAX_TEMP[domain]["min_temp"]]
    max_temp = entity.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP]
    unit = entity.attributes[ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT]

    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    payload = directive.payload
    response = directive.response()
    if "targetSetpoint" in payload:
        temp = temperature_from_object(payload["targetSetpoint"], unit)
        if temp < min_temp or temp > max_temp:
            raise AlexaTempRangeError(unit, temp, min_temp, max_temp)
        data[SET_TEMPERATURE_FIELD[domain]] = temp
        response.add_context_property(
            {
                "name": "targetSetpoint",
                "namespace": "Alexa.ThermostatController",
                "value": {"value": temp, "scale": API_TEMP_UNITS[unit]},
            }
        )
    if "lowerSetpoint" in payload:
        temp_low = temperature_from_object(payload["lowerSetpoint"], unit)
        if temp_low < min_temp or temp_low > max_temp:
            raise AlexaTempRangeError(unit, temp_low, min_temp, max_temp)
        data[ClimateServiceArgument.TARGET_TEMP_LOW] = temp_low
        response.add_context_property(
            {
                "name": "lowerSetpoint",
                "namespace": "Alexa.ThermostatController",
                "value": {"value": temp_low, "scale": API_TEMP_UNITS[unit]},
            }
        )
    if "upperSetpoint" in payload:
        temp_high = temperature_from_object(payload["upperSetpoint"], unit)
        if temp_high < min_temp or temp_high > max_temp:
            raise AlexaTempRangeError(unit, temp_high, min_temp, max_temp)
        data[ClimateServiceArgument.TARGET_TEMP_HIGH] = temp_high
        response.add_context_property(
            {
                "name": "upperSetpoint",
                "namespace": "Alexa.ThermostatController",
                "value": {"value": temp_high, "scale": API_TEMP_UNITS[unit]},
            }
        )

    service = SERVICE_SET_TEMPERATURE[domain]

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        service,
        data,
        blocking=False,
        context=context,
    )

    return response


@HANDLERS.register(("Alexa.ThermostatController", "AdjustTargetTemperature"))
async def async_api_adjust_target_temp(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an adjust target temperature request for climates and water heaters."""
    data: dict[str, Any]
    entity = directive.entity
    domain = entity.domain
    min_temp = entity.attributes[MIN_MAX_TEMP[domain]["min_temp"]]
    max_temp = entity.attributes[MIN_MAX_TEMP[domain]["max_temp"]]
    unit = entity.attributes[ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT]

    temp_delta = temperature_from_object(
        directive.payload["targetSetpointDelta"], unit, interval=True
    )

    response = directive.response()

    current_target_temp_high = entity.attributes.get(
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH
    )
    current_target_temp_low = entity.attributes.get(
        ClimateEntityStateAttribute.TARGET_TEMP_LOW
    )
    if current_target_temp_high is not None and current_target_temp_low is not None:
        target_temp_high = float(current_target_temp_high) + temp_delta
        if target_temp_high < min_temp or target_temp_high > max_temp:
            raise AlexaTempRangeError(unit, target_temp_high, min_temp, max_temp)

        target_temp_low = float(current_target_temp_low) + temp_delta
        if target_temp_low < min_temp or target_temp_low > max_temp:
            raise AlexaTempRangeError(unit, target_temp_low, min_temp, max_temp)

        data = {
            TargetKey.ENTITY_ID: entity.entity_id,
            ClimateServiceArgument.TARGET_TEMP_HIGH: target_temp_high,
            ClimateServiceArgument.TARGET_TEMP_LOW: target_temp_low,
        }

        response.add_context_property(
            {
                "name": "upperSetpoint",
                "namespace": "Alexa.ThermostatController",
                "value": {"value": target_temp_high, "scale": API_TEMP_UNITS[unit]},
            }
        )
        response.add_context_property(
            {
                "name": "lowerSetpoint",
                "namespace": "Alexa.ThermostatController",
                "value": {"value": target_temp_low, "scale": API_TEMP_UNITS[unit]},
            }
        )
    else:
        current_target_temp: str | None = entity.attributes.get(
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        )
        if current_target_temp is None:
            raise AlexaUnsupportedThermostatTargetStateError(
                "The current target temperature is not set, "
                "cannot adjust target temperature"
            )
        target_temp = float(current_target_temp) + temp_delta

        if target_temp < min_temp or target_temp > max_temp:
            raise AlexaTempRangeError(unit, target_temp, min_temp, max_temp)

        data = {
            TargetKey.ENTITY_ID: entity.entity_id,
            SET_TEMPERATURE_FIELD[domain]: target_temp,
        }
        response.add_context_property(
            {
                "name": "targetSetpoint",
                "namespace": "Alexa.ThermostatController",
                "value": {"value": target_temp, "scale": API_TEMP_UNITS[unit]},
            }
        )

    service = SERVICE_SET_TEMPERATURE[domain]

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        service,
        data,
        blocking=False,
        context=context,
    )

    return response


@HANDLERS.register(("Alexa.ThermostatController", "SetThermostatMode"))
async def async_api_set_thermostat_mode(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a set thermostat mode request."""
    operation_list: list[str]

    entity = directive.entity
    mode = directive.payload["thermostatMode"]
    mode = mode if isinstance(mode, str) else mode["value"]

    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    ha_preset = next((k for k, v in API_THERMOSTAT_PRESETS.items() if v == mode), None)

    if ha_preset:
        presets = (
            entity.attributes.get(ClimateEntityCapabilityAttribute.PRESET_MODES) or []
        )

        if ha_preset not in presets:
            msg = f"The requested thermostat mode {ha_preset} is not supported"
            raise AlexaUnsupportedThermostatModeError(msg)

        service = ClimateService.SET_PRESET_MODE
        data[ClimateServiceArgument.PRESET_MODE] = ha_preset

    elif mode == "CUSTOM":
        operation_list = (
            entity.attributes.get(ClimateEntityCapabilityAttribute.HVAC_MODES) or []
        )
        custom_mode = directive.payload["thermostatMode"]["customName"]
        custom_mode = next(
            (k for k, v in API_THERMOSTAT_MODES_CUSTOM.items() if v == custom_mode),
            None,
        )
        if custom_mode not in operation_list:
            msg = (
                f"The requested thermostat mode {mode}: {custom_mode} is not supported"
            )
            raise AlexaUnsupportedThermostatModeError(msg)

        service = ClimateService.SET_HVAC_MODE
        data[ClimateServiceArgument.HVAC_MODE] = custom_mode

    else:
        operation_list = (
            entity.attributes.get(ClimateEntityCapabilityAttribute.HVAC_MODES) or []
        )
        ha_modes: dict[str, str] = {
            k: v for k, v in API_THERMOSTAT_MODES.items() if v == mode
        }
        ha_mode: str | None = next(
            iter(set(ha_modes).intersection(operation_list)), None
        )
        if ha_mode not in operation_list:
            msg = f"The requested thermostat mode {mode} is not supported"
            raise AlexaUnsupportedThermostatModeError(msg)

        service = ClimateService.SET_HVAC_MODE
        data[ClimateServiceArgument.HVAC_MODE] = ha_mode

    response = directive.response()
    await _async_call_service(
        hass, directive, CLIMATE_DOMAIN, service, data, blocking=False, context=context
    )
    response.add_context_property(
        {
            "name": "thermostatMode",
            "namespace": "Alexa.ThermostatController",
            "value": mode,
        }
    )

    return response


@HANDLERS.register(("Alexa", "ReportState"))
async def async_api_reportstate(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a ReportState request."""
    return directive.response(name="StateReport")


@HANDLERS.register(("Alexa.SecurityPanelController", "Arm"))
async def async_api_arm(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a Security Panel Arm request."""
    entity = directive.entity
    service = None
    arm_state = directive.payload["armState"]
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    # Per Alexa Documentation: users are not allowed to switch from armed_away
    # directly to another armed state without first disarming the system.
    # https://developer.amazon.com/en-US/docs/alexa/device-apis/alexa-securitypanelcontroller.html#arming
    if (
        entity.state == alarm_control_panel.AlarmControlPanelState.ARMED_AWAY
        and arm_state != "ARMED_AWAY"
    ):
        msg = "You must disarm the system before you can set the requested arm state."
        raise AlexaSecurityPanelAuthorizationRequired(msg)

    if arm_state == "ARMED_AWAY":
        service = AlarmControlPanelService.ARM_AWAY
    elif arm_state == "ARMED_NIGHT":
        service = AlarmControlPanelService.ARM_NIGHT
    elif arm_state == "ARMED_STAY":
        service = AlarmControlPanelService.ARM_HOME
    else:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, entity.domain, service, data, blocking=False, context=context
    )

    # return 0 until alarm integration supports an exit delay
    payload: dict[str, Any] = {"exitDelayInSeconds": 0}

    response = directive.response(
        name="Arm.Response", namespace="Alexa.SecurityPanelController", payload=payload
    )

    response.add_context_property(
        {
            "name": "armState",
            "namespace": "Alexa.SecurityPanelController",
            "value": arm_state,
        }
    )

    return response


@HANDLERS.register(("Alexa.SecurityPanelController", "Disarm"))
async def async_api_disarm(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a Security Panel Disarm request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}
    response = directive.response()

    # Per Alexa Documentation: If you receive a Disarm directive, and the
    # system is already disarmed, respond with a success response,
    # not an error response.
    if entity.state == alarm_control_panel.AlarmControlPanelState.DISARMED:
        return response

    payload = directive.payload
    if "authorization" in payload:
        value = payload["authorization"]["value"]
        if payload["authorization"]["type"] == "FOUR_DIGIT_PIN":
            data[AlarmControlPanelServiceArgument.CODE] = value

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        AlarmControlPanelService.DISARM,
        data,
        blocking=True,
        context=context,
    )

    response.add_context_property(
        {
            "name": "armState",
            "namespace": "Alexa.SecurityPanelController",
            "value": "DISARMED",
        }
    )

    return response


@HANDLERS.register(("Alexa.ModeController", "SetMode"))
async def async_api_set_mode(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a SetMode directive."""
    entity = directive.entity
    instance = directive.instance
    domain = entity.domain
    service: str | None = None
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}
    mode = directive.payload["mode"]

    # Fan Direction
    if instance == f"{FAN_DOMAIN}.{FanServiceArgument.DIRECTION}":
        direction = mode.split(".")[1]
        if direction in (fan.DIRECTION_REVERSE, fan.DIRECTION_FORWARD):
            service = FanService.SET_DIRECTION
            data[FanServiceArgument.DIRECTION] = direction

    # Fan preset_mode
    elif instance == f"{FAN_DOMAIN}.{FanServiceArgument.PRESET_MODE}":
        preset_mode = mode.split(".")[1]
        preset_modes: list[str] | None = entity.attributes.get(
            FanEntityCapabilityAttribute.PRESET_MODES
        )
        if (
            preset_mode != PRESET_MODE_NA
            and preset_modes
            and preset_mode in preset_modes
        ):
            service = FanService.SET_PRESET_MODE
            data[FanServiceArgument.PRESET_MODE] = preset_mode
        else:
            msg = f"Entity '{entity.entity_id}' does not support Preset '{preset_mode}'"
            raise AlexaInvalidValueError(msg)

    # Humidifier mode
    elif instance == f"{HUMIDIFIER_DOMAIN}.{HumidifierServiceArgument.MODE}":
        mode = mode.split(".")[1]
        modes: list[str] | None = entity.attributes.get(
            HumidifierEntityCapabilityAttribute.AVAILABLE_MODES
        )
        if mode != PRESET_MODE_NA and modes and mode in modes:
            service = HumidifierService.SET_MODE
            data[HumidifierServiceArgument.MODE] = mode
        else:
            msg = f"Entity '{entity.entity_id}' does not support Mode '{mode}'"
            raise AlexaInvalidValueError(msg)

    # Remote Activity
    elif instance == f"{REMOTE_DOMAIN}.{RemoteServiceArgument.ACTIVITY}":
        activity = mode.split(".")[1]
        activities: list[str] | None = entity.attributes.get(
            RemoteEntityStateAttribute.ACTIVITY_LIST
        )
        if activity != PRESET_MODE_NA and activities and activity in activities:
            service = RemoteService.TURN_ON
            data[RemoteServiceArgument.ACTIVITY] = activity
        else:
            msg = f"Entity '{entity.entity_id}' does not support Mode '{mode}'"
            raise AlexaInvalidValueError(msg)

    # Water heater operation mode
    elif (
        instance == f"{WATER_HEATER_DOMAIN}.{WaterHeaterServiceArgument.OPERATION_MODE}"
    ):
        operation_mode = mode.split(".")[1]
        operation_modes: list[str] | None = entity.attributes.get(
            WaterHeaterCapabilityAttribute.OPERATION_LIST
        )
        if (
            operation_mode != PRESET_MODE_NA
            and operation_modes
            and operation_mode in operation_modes
        ):
            service = WaterHeaterService.SET_OPERATION_MODE
            data[WaterHeaterServiceArgument.OPERATION_MODE] = operation_mode
        else:
            msg = (
                f"Entity '{entity.entity_id}' does not support"
                f" Operation mode '{operation_mode}'"
            )
            raise AlexaInvalidValueError(msg)

    # Cover Position
    elif instance == f"{COVER_DOMAIN}.{CoverServiceArgument.POSITION}":
        position = mode.split(".")[1]

        if position == cover.CoverState.CLOSED:
            service = CoverService.CLOSE
        elif position == cover.CoverState.OPEN:
            service = CoverService.OPEN
        elif position == "custom":
            service = CoverService.STOP

    # Valve position state
    elif instance == f"{VALVE_DOMAIN}.state":
        position = mode.split(".")[1]

        if position == valve.STATE_CLOSED:
            service = ValveService.CLOSE
        elif position == valve.STATE_OPEN:
            service = ValveService.OPEN

    if not service:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, domain, service, data, blocking=False, context=context
    )

    response = directive.response()
    response.add_context_property(
        {
            "namespace": "Alexa.ModeController",
            "instance": instance,
            "name": "mode",
            "value": mode,
        }
    )

    return response


@HANDLERS.register(("Alexa.ModeController", "AdjustMode"))
async def async_api_adjust_mode(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a AdjustMode request.

    Requires capabilityResources supportedModes to be ordered.
    Only supportedModes with ordered=True support the adjustMode directive.
    """

    # Currently no supportedModes are configured with ordered=True
    # to support this request.
    raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)


@HANDLERS.register(("Alexa.ToggleController", "TurnOn"))
async def async_api_toggle_on(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a toggle on request."""
    entity = directive.entity
    instance = directive.instance
    domain = entity.domain

    data: dict[str, Any]

    # Fan Oscillating
    if instance == f"{FAN_DOMAIN}.{FanServiceArgument.OSCILLATING}":
        service: str = FanService.OSCILLATE
        data = {
            TargetKey.ENTITY_ID: entity.entity_id,
            FanServiceArgument.OSCILLATING: True,
        }
    elif instance == f"{VALVE_DOMAIN}.stop":
        service = ValveService.STOP
        data = {
            TargetKey.ENTITY_ID: entity.entity_id,
        }
    else:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, domain, service, data, blocking=False, context=context
    )

    response = directive.response()
    response.add_context_property(
        {
            "namespace": "Alexa.ToggleController",
            "instance": instance,
            "name": "toggleState",
            "value": "ON",
        }
    )

    return response


@HANDLERS.register(("Alexa.ToggleController", "TurnOff"))
async def async_api_toggle_off(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a toggle off request."""
    entity = directive.entity
    instance = directive.instance
    domain = entity.domain

    # Fan Oscillating
    if instance != f"{FAN_DOMAIN}.{FanServiceArgument.OSCILLATING}":
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    service = FanService.OSCILLATE
    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        FanServiceArgument.OSCILLATING: False,
    }

    await _async_call_service(
        hass, directive, domain, service, data, blocking=False, context=context
    )

    response = directive.response()
    response.add_context_property(
        {
            "namespace": "Alexa.ToggleController",
            "instance": instance,
            "name": "toggleState",
            "value": "OFF",
        }
    )

    return response


@HANDLERS.register(("Alexa.RangeController", "SetRangeValue"))
async def async_api_set_range(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a next request."""
    entity = directive.entity
    instance = directive.instance
    domain = entity.domain
    service: str | None = None
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}
    range_value = directive.payload["rangeValue"]
    supported = entity.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)

    # Cover Position
    if instance == f"{COVER_DOMAIN}.{CoverServiceArgument.POSITION}":
        range_value = int(range_value)
        if supported & cover.CoverEntityFeature.CLOSE and range_value == 0:
            service = CoverService.CLOSE
        elif supported & cover.CoverEntityFeature.OPEN and range_value == 100:
            service = CoverService.OPEN
        else:
            service = CoverService.SET_POSITION
            data[CoverServiceArgument.POSITION] = range_value

    # Cover Tilt
    elif instance == f"{COVER_DOMAIN}.tilt":
        range_value = int(range_value)
        if supported & cover.CoverEntityFeature.CLOSE_TILT and range_value == 0:
            service = CoverService.CLOSE_TILT
        elif supported & cover.CoverEntityFeature.OPEN_TILT and range_value == 100:
            service = CoverService.OPEN_TILT
        else:
            service = CoverService.SET_TILT_POSITION
            data[CoverServiceArgument.TILT_POSITION] = range_value

    # Fan Speed
    elif instance == f"{FAN_DOMAIN}.{FanServiceArgument.PERCENTAGE}":
        range_value = int(range_value)
        if range_value == 0:
            service = FanService.TURN_OFF
        elif supported & fan.FanEntityFeature.SET_SPEED:
            service = FanService.SET_PERCENTAGE
            data[FanServiceArgument.PERCENTAGE] = range_value
        else:
            service = FanService.TURN_ON

    # Humidifier target humidity
    elif instance == f"{HUMIDIFIER_DOMAIN}.{HumidifierServiceArgument.HUMIDITY}":
        range_value = int(range_value)
        service = HumidifierService.SET_HUMIDITY
        data[HumidifierServiceArgument.HUMIDITY] = range_value

    # Input Number Value
    elif instance == f"{INPUT_NUMBER_DOMAIN}.{InputNumberServiceArgument.VALUE}":
        range_value = float(range_value)
        service = InputNumberService.SET_VALUE
        min_value = float(entity.attributes[NumberEntityCapabilityAttribute.MIN])
        max_value = float(entity.attributes[NumberEntityCapabilityAttribute.MAX])
        data[InputNumberServiceArgument.VALUE] = min(
            max_value, max(min_value, range_value)
        )

    # Input Number Value
    elif instance == f"{NUMBER_DOMAIN}.{NumberServiceArgument.VALUE}":
        range_value = float(range_value)
        service = NumberService.SET_VALUE
        min_value = float(entity.attributes[NumberEntityCapabilityAttribute.MIN])
        max_value = float(entity.attributes[NumberEntityCapabilityAttribute.MAX])
        data[NumberServiceArgument.VALUE] = min(max_value, max(min_value, range_value))

    # Vacuum Fan Speed
    elif instance == f"{VACUUM_DOMAIN}.{VacuumServiceArgument.FAN_SPEED}":
        service = VacuumService.SET_FAN_SPEED
        speed_list = entity.attributes[VacuumEntityCapabilityAttribute.FAN_SPEED_LIST]
        speed = next(
            (v for i, v in enumerate(speed_list) if i == int(range_value)), None
        )

        if not speed:
            msg = "Entity does not support value"
            raise AlexaInvalidValueError(msg)

        data[VacuumServiceArgument.FAN_SPEED] = speed

    # Valve Position
    elif instance == f"{VALVE_DOMAIN}.{ValveServiceArgument.POSITION}":
        range_value = int(range_value)
        if supported & valve.ValveEntityFeature.CLOSE and range_value == 0:
            service = ValveService.CLOSE
        elif supported & valve.ValveEntityFeature.OPEN and range_value == 100:
            service = ValveService.OPEN
        else:
            service = ValveService.SET_POSITION
            data[ValveServiceArgument.POSITION] = range_value

    else:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, domain, service, data, blocking=False, context=context
    )

    response = directive.response()
    response.add_context_property(
        {
            "namespace": "Alexa.RangeController",
            "instance": instance,
            "name": "rangeValue",
            "value": range_value,
        }
    )

    return response


@HANDLERS.register(("Alexa.RangeController", "AdjustRangeValue"))
async def async_api_adjust_range(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a next request."""
    entity = directive.entity
    instance = directive.instance
    domain = entity.domain
    service: str | None = None
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}
    range_delta = directive.payload["rangeValueDelta"]
    range_delta_default = bool(directive.payload["rangeValueDeltaDefault"])
    response_value: float | None = 0

    # Cover Position
    if instance == f"{COVER_DOMAIN}.{CoverServiceArgument.POSITION}":
        range_delta = int(range_delta * 20) if range_delta_default else int(range_delta)
        service = CoverService.SET_POSITION
        if (
            current := entity.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION)
        ) is None:
            msg = f"Unable to determine {entity.entity_id} current position"
            raise AlexaInvalidValueError(msg)
        position = response_value = min(100, max(0, range_delta + current))
        if position == 100:
            service = CoverService.OPEN
        elif position == 0:
            service = CoverService.CLOSE
        else:
            data[CoverServiceArgument.POSITION] = position

    # Cover Tilt
    elif instance == f"{COVER_DOMAIN}.tilt":
        range_delta = int(range_delta * 20) if range_delta_default else int(range_delta)
        service = CoverService.SET_TILT_POSITION
        current = entity.attributes.get(CoverEntityStateAttribute.CURRENT_TILT_POSITION)
        if current is None:
            msg = f"Unable to determine {entity.entity_id} current tilt position"
            raise AlexaInvalidValueError(msg)
        tilt_position = response_value = min(100, max(0, range_delta + current))
        if tilt_position == 100:
            service = CoverService.OPEN_TILT
        elif tilt_position == 0:
            service = CoverService.CLOSE_TILT
        else:
            data[CoverServiceArgument.TILT_POSITION] = tilt_position

    # Fan speed percentage
    elif instance == f"{FAN_DOMAIN}.{FanServiceArgument.PERCENTAGE}":
        percentage_step = (
            entity.attributes.get(FanEntityStateAttribute.PERCENTAGE_STEP) or 20
        )
        range_delta = (
            int(range_delta * percentage_step)
            if range_delta_default
            else int(range_delta)
        )
        service = FanService.SET_PERCENTAGE
        if not (current := entity.attributes.get(FanEntityStateAttribute.PERCENTAGE)):
            msg = f"Unable to determine {entity.entity_id} current fan speed"
            raise AlexaInvalidValueError(msg)
        percentage = response_value = min(100, max(0, range_delta + current))
        if percentage:
            data[FanServiceArgument.PERCENTAGE] = percentage
        else:
            service = FanService.TURN_OFF

    # Humidifier target humidity
    elif instance == f"{HUMIDIFIER_DOMAIN}.{HumidifierServiceArgument.HUMIDITY}":
        percentage_step = 5
        range_delta = (
            int(range_delta * percentage_step)
            if range_delta_default
            else int(range_delta)
        )
        service = HumidifierService.SET_HUMIDITY
        if not (
            current := entity.attributes.get(HumidifierEntityStateAttribute.HUMIDITY)
        ):
            msg = f"Unable to determine {entity.entity_id} current target humidity"
            raise AlexaInvalidValueError(msg)
        min_value = entity.attributes.get(
            HumidifierEntityCapabilityAttribute.MIN_HUMIDITY, 10
        )
        max_value = entity.attributes.get(
            HumidifierEntityCapabilityAttribute.MAX_HUMIDITY, 90
        )
        percentage = response_value = min(
            max_value, max(min_value, range_delta + current)
        )
        if percentage:
            data[HumidifierServiceArgument.HUMIDITY] = percentage

    # Input Number Value
    elif instance == f"{INPUT_NUMBER_DOMAIN}.{InputNumberServiceArgument.VALUE}":
        range_delta = float(range_delta)
        service = InputNumberService.SET_VALUE
        min_value = float(entity.attributes[NumberEntityCapabilityAttribute.MIN])
        max_value = float(entity.attributes[NumberEntityCapabilityAttribute.MAX])
        current = float(entity.state)
        data[InputNumberServiceArgument.VALUE] = response_value = min(
            max_value, max(min_value, range_delta + current)
        )

    # Number Value
    elif instance == f"{NUMBER_DOMAIN}.{NumberServiceArgument.VALUE}":
        range_delta = float(range_delta)
        service = NumberService.SET_VALUE
        min_value = float(entity.attributes[NumberEntityCapabilityAttribute.MIN])
        max_value = float(entity.attributes[NumberEntityCapabilityAttribute.MAX])
        current = float(entity.state)
        data[NumberServiceArgument.VALUE] = response_value = min(
            max_value, max(min_value, range_delta + current)
        )

    # Vacuum Fan Speed
    elif instance == f"{VACUUM_DOMAIN}.{VacuumServiceArgument.FAN_SPEED}":
        range_delta = int(range_delta)
        service = VacuumService.SET_FAN_SPEED
        speed_list = entity.attributes[VacuumEntityCapabilityAttribute.FAN_SPEED_LIST]
        current_speed = entity.attributes[VacuumEntityStateAttribute.FAN_SPEED]
        current_speed_index = next(
            (i for i, v in enumerate(speed_list) if v == current_speed), 0
        )
        new_speed_index = min(
            len(speed_list) - 1, max(0, current_speed_index + range_delta)
        )
        speed = next(
            (v for i, v in enumerate(speed_list) if i == new_speed_index), None
        )
        data[VacuumServiceArgument.FAN_SPEED] = response_value = speed

    # Valve Position
    elif instance == f"{VALVE_DOMAIN}.{ValveServiceArgument.POSITION}":
        range_delta = int(range_delta * 20) if range_delta_default else int(range_delta)
        service = ValveService.SET_POSITION
        if (
            current := entity.attributes.get(ValveEntityStateAttribute.CURRENT_POSITION)
        ) is None:
            msg = f"Unable to determine {entity.entity_id} current position"
            raise AlexaInvalidValueError(msg)
        position = response_value = min(100, max(0, range_delta + current))
        if position == 100:
            service = ValveService.OPEN
        elif position == 0:
            service = ValveService.CLOSE
        else:
            data[ValveServiceArgument.POSITION] = position

    else:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, domain, service, data, blocking=False, context=context
    )

    response = directive.response()
    response.add_context_property(
        {
            "namespace": "Alexa.RangeController",
            "instance": instance,
            "name": "rangeValue",
            "value": response_value,
        }
    )

    return response


@HANDLERS.register(("Alexa.ChannelController", "ChangeChannel"))
async def async_api_changechannel(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a change channel request."""
    channel = "0"
    entity = directive.entity
    channel_payload = directive.payload["channel"]
    metadata_payload = directive.payload["channelMetadata"]
    payload_name = "number"

    if "number" in channel_payload:
        channel = channel_payload["number"]
        payload_name = "number"
    elif "callSign" in channel_payload:
        channel = channel_payload["callSign"]
        payload_name = "callSign"
    elif "affiliateCallSign" in channel_payload:
        channel = channel_payload["affiliateCallSign"]
        payload_name = "affiliateCallSign"
    elif "uri" in channel_payload:
        channel = channel_payload["uri"]
        payload_name = "uri"
    elif "name" in metadata_payload:
        channel = metadata_payload["name"]
        payload_name = "callSign"

    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        MediaPlayerServiceArgument.MEDIA_CONTENT_ID: channel,
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: (media_player.MediaType.CHANNEL),
    }

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.PLAY_MEDIA,
        data,
        blocking=False,
        context=context,
    )

    response = directive.response()

    response.add_context_property(
        {
            "namespace": "Alexa.ChannelController",
            "name": "channel",
            "value": {payload_name: channel},
        }
    )

    return response


@HANDLERS.register(("Alexa.ChannelController", "SkipChannels"))
async def async_api_skipchannel(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a skipchannel request."""
    channel = int(directive.payload["channelCount"])
    entity = directive.entity

    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    if channel < 0:
        service_media = MediaPlayerService.MEDIA_PREVIOUS_TRACK
    else:
        service_media = MediaPlayerService.MEDIA_NEXT_TRACK

    for _ in range(abs(channel)):
        await _async_call_service(
            hass,
            directive,
            entity.domain,
            service_media,
            data,
            blocking=False,
            context=context,
        )

    response = directive.response()

    response.add_context_property(
        {
            "namespace": "Alexa.ChannelController",
            "name": "channel",
            "value": {"number": ""},
        }
    )

    return response


@HANDLERS.register(("Alexa.SeekController", "AdjustSeekPosition"))
async def async_api_seek(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a seek request."""
    entity = directive.entity
    position_delta = int(directive.payload["deltaPositionMilliseconds"])

    current_position = entity.attributes.get(
        MediaPlayerEntityStateAttribute.MEDIA_POSITION
    )
    if not current_position:
        msg = f"{entity} did not return the current media position."
        raise AlexaVideoActionNotPermittedForContentError(msg)

    seek_position = max(int(current_position) + int(position_delta / 1000), 0)

    media_duration = entity.attributes.get(
        MediaPlayerEntityStateAttribute.MEDIA_DURATION
    )
    if media_duration and 0 < int(media_duration) < seek_position:
        seek_position = media_duration

    data: dict[str, Any] = {
        TargetKey.ENTITY_ID: entity.entity_id,
        MediaPlayerServiceArgument.SEEK_POSITION: seek_position,
    }

    await _async_call_service(
        hass,
        directive,
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        data,
        blocking=False,
        context=context,
    )

    # convert seconds to milliseconds for StateReport.
    seek_position = int(seek_position * 1000)

    payload: dict[str, Any] = {
        "properties": [{"name": "positionMilliseconds", "value": seek_position}]
    }
    return directive.response(
        name="StateReport", namespace="Alexa.SeekController", payload=payload
    )


@HANDLERS.register(("Alexa.EqualizerController", "SetMode"))
async def async_api_set_eq_mode(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a SetMode request for EqualizerController."""
    mode: str = directive.payload["mode"]
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    sound_mode_list = entity.attributes.get(
        MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST
    )
    if sound_mode_list and mode.lower() in sound_mode_list:
        data[MediaPlayerServiceArgument.SOUND_MODE] = mode.lower()
    else:
        msg = f"failed to map sound mode {mode} to a mode on {entity.entity_id}"
        raise AlexaInvalidValueError(msg)

    await _async_call_service(
        hass,
        directive,
        entity.domain,
        MediaPlayerService.SELECT_SOUND_MODE,
        data,
        blocking=False,
        context=context,
    )

    return directive.response()


@HANDLERS.register(("Alexa.EqualizerController", "AdjustBands"))
@HANDLERS.register(("Alexa.EqualizerController", "ResetBands"))
@HANDLERS.register(("Alexa.EqualizerController", "SetBands"))
async def async_api_bands_directive(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Handle an AdjustBands, ResetBands, SetBands request.

    Only mode directives are currently supported for the EqualizerController.
    """
    # Currently bands directives are not supported.
    raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)


@HANDLERS.register(("Alexa.TimeHoldController", "Hold"))
async def async_api_hold(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a TimeHoldController Hold request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    if entity.domain == TIMER_DOMAIN:
        service: str = TimerService.PAUSE

    elif entity.domain == VACUUM_DOMAIN:
        service = VacuumService.PAUSE

    else:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, entity.domain, service, data, blocking=False, context=context
    )

    return directive.response()


@HANDLERS.register(("Alexa.TimeHoldController", "Resume"))
async def async_api_resume(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a TimeHoldController Resume request."""
    entity = directive.entity
    data: dict[str, Any] = {TargetKey.ENTITY_ID: entity.entity_id}

    if entity.domain == TIMER_DOMAIN:
        service: str = TimerService.START

    elif entity.domain == VACUUM_DOMAIN:
        service = VacuumService.START

    else:
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    await _async_call_service(
        hass, directive, entity.domain, service, data, blocking=False, context=context
    )

    return directive.response()


@HANDLERS.register(("Alexa.CameraStreamController", "InitializeCameraStreams"))
async def async_api_initialize_camera_stream(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a InitializeCameraStreams request."""
    entity = directive.entity
    stream_source = await camera.async_request_stream(hass, entity.entity_id, fmt="hls")
    state = hass.states.get(entity.entity_id)
    assert state
    camera_image = state.attributes[EntityStateAttribute.ENTITY_PICTURE]

    try:
        external_url = network.get_url(
            hass,
            allow_internal=False,
            allow_ip=False,
            require_ssl=True,
            require_standard_port=True,
        )
    except network.NoURLAvailableError as err:
        raise AlexaInvalidValueError(
            "Failed to find suitable URL to serve to Alexa"
        ) from err

    payload: dict[str, Any] = {
        "cameraStreams": [
            {
                "uri": f"{external_url}{stream_source}",
                "protocol": "HLS",
                "resolution": {"width": 1280, "height": 720},
                "authorizationType": "NONE",
                "videoCodec": "H264",
                "audioCodec": "AAC",
            }
        ],
        "imageUri": f"{external_url}{camera_image}",
    }
    return directive.response(
        name="Response", namespace="Alexa.CameraStreamController", payload=payload
    )


def _is_ipv4_candidate(candidate: str) -> bool:
    """Return if the ICE candidate has an IPv4 address."""
    parts = candidate.split()
    try:
        return ipaddress.ip_address(parts[4]).version == 4
    except IndexError, ValueError:
        return False


def _embed_candidates(sdp: str, candidates: list[RTCIceCandidateInit]) -> str:
    """Add gathered ICE candidates to the media sections of an SDP answer."""
    lines = sdp.replace("\r\n", "\n").rstrip("\n").split("\n")
    media_starts = [idx for idx, line in enumerate(lines) if line.startswith("m=")]
    if not media_starts:
        return sdp

    mids: dict[str, int] = {}
    for section, start in enumerate(media_starts):
        end = media_starts[section + 1] if section + 1 < len(media_starts) else None
        for line in lines[start:end]:
            if line.startswith("a=mid:"):
                mids[line.removeprefix("a=mid:")] = section

    extra_lines: dict[int, list[str]] = {}
    for candidate in candidates:
        if not _is_ipv4_candidate(candidate.candidate):
            _LOGGER.debug("Skipping non-IPv4 candidate %s", candidate.candidate)
            continue
        if candidate.sdp_mid is not None and candidate.sdp_mid in mids:
            section = mids[candidate.sdp_mid]
        elif (
            candidate.sdp_m_line_index is not None
            and candidate.sdp_m_line_index < len(media_starts)
        ):
            section = candidate.sdp_m_line_index
        else:
            _LOGGER.debug(
                "Adding candidate %s to the first media section", candidate.candidate
            )
            section = 0
        extra_lines.setdefault(section, []).append(f"a={candidate.candidate}")

    result: list[str] = lines[: media_starts[0]]
    for section, start in enumerate(media_starts):
        end = media_starts[section + 1] if section + 1 < len(media_starts) else None
        section_lines = [
            line
            for line in lines[start:end]
            if line != "a=end-of-candidates"
            and (
                not line.startswith("a=candidate:")
                or _is_ipv4_candidate(line.removeprefix("a="))
            )
        ]
        result.extend(section_lines)
        result.extend(extra_lines.get(section, []))
        result.append("a=end-of-candidates")

    return "\r\n".join(result) + "\r\n"


async def _async_get_webrtc_answer(
    hass: ha.HomeAssistant, camera_entity: camera.Camera, offer: str, session_id: str
) -> str:
    """Negotiate a WebRTC session and return a complete SDP answer."""
    answer_future: asyncio.Future[str] = hass.loop.create_future()
    gathering_done = asyncio.Event()
    candidates: list[RTCIceCandidateInit] = []
    error: str | None = None

    @ha.callback
    def send_message(message: camera.WebRTCMessage) -> None:
        """Collect the answer and candidates from the camera.

        Messages arriving after the answer is returned are ignored, since Alexa
        does not support trickle ICE.
        """
        nonlocal error
        match message:
            case camera.WebRTCAnswer():
                if not answer_future.done():
                    answer_future.set_result(message.answer)
            case camera.WebRTCCandidate(candidate=RTCIceCandidateInit() as candidate):
                if candidate.candidate:
                    candidates.append(candidate)
                else:
                    gathering_done.set()
            case camera.WebRTCCandidate(candidate=candidate):
                candidates.append(RTCIceCandidateInit(candidate.candidate))
            case camera.WebRTCError():
                error = message.message
                gathering_done.set()
                if not answer_future.done():
                    answer_future.set_exception(HomeAssistantError(message.message))

    deadline = hass.loop.time() + RTC_ANSWER_TIMEOUT
    try:
        async with asyncio.timeout_at(deadline):
            await camera_entity.async_handle_async_webrtc_offer(
                offer, session_id, send_message
            )
            answer = await answer_future
    except TimeoutError as err:
        camera_entity.close_webrtc_session(session_id)
        raise AlexaEndpointUnreachableError(
            "Failed to negotiate WebRTC session: camera did not answer in time"
        ) from err
    except HomeAssistantError as err:
        camera_entity.close_webrtc_session(session_id)
        raise AlexaEndpointUnreachableError(
            f"Failed to negotiate WebRTC session: {err}"
        ) from err

    try:
        async with asyncio.timeout_at(
            min(deadline, hass.loop.time() + RTC_CANDIDATE_GATHERING_TIMEOUT)
        ):
            await gathering_done.wait()
    except TimeoutError:
        _LOGGER.debug(
            "ICE candidate gathering for WebRTC session %s did not complete in time",
            session_id,
        )

    if error is not None:
        camera_entity.close_webrtc_session(session_id)
        raise AlexaEndpointUnreachableError(
            f"Failed to negotiate WebRTC session: {error}"
        )

    answer = _embed_candidates(answer, candidates)
    ipv4_candidates = [
        line.removeprefix("a=")
        for line in answer.split("\r\n")
        if line.startswith("a=candidate:")
    ]
    if not ipv4_candidates:
        camera_entity.close_webrtc_session(session_id)
        raise AlexaEndpointUnreachableError(
            "Failed to negotiate WebRTC session: no IPv4 ICE candidates available"
        )
    _LOGGER.debug(
        "WebRTC answer for session %s includes ICE candidates: %s",
        session_id,
        ipv4_candidates,
    )
    return answer


def _get_webrtc_camera(hass: ha.HomeAssistant, entity_id: str) -> camera.Camera:
    """Return the camera entity if it supports WebRTC."""
    try:
        camera_entity = camera.get_camera_from_entity_id(hass, entity_id)
    except HomeAssistantError as err:
        raise AlexaEndpointUnreachableError(str(err)) from err

    if (
        camera.StreamType.WEB_RTC
        not in camera_entity.camera_capabilities.frontend_stream_types
    ):
        raise AlexaInvalidDirectiveError(DIRECTIVE_NOT_SUPPORTED)

    return camera_entity


@HANDLERS.register(("Alexa.RTCSessionController", "InitiateSessionWithOffer"))
async def async_api_initiate_session_with_offer(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process an InitiateSessionWithOffer request."""
    camera_entity = _get_webrtc_camera(hass, directive.entity.entity_id)
    session_id: str = directive.payload["sessionId"]
    offer: str = directive.payload["offer"]["value"]
    _LOGGER.debug(
        "Starting WebRTC session %s for %s", session_id, camera_entity.entity_id
    )

    # The provider may only register the session late during negotiation, so
    # a disconnect is recorded and handled once negotiation completes.
    pending_disconnects = hass.data.setdefault(DATA_RTC_PENDING_DISCONNECTS, {})
    pending_disconnects[session_id] = False
    start = hass.loop.time()
    try:
        answer = await _async_get_webrtc_answer(hass, camera_entity, offer, session_id)
    except asyncio.CancelledError:
        camera_entity.close_webrtc_session(session_id)
        raise
    finally:
        disconnected = pending_disconnects.pop(session_id, False)

    if disconnected:
        camera_entity.close_webrtc_session(session_id)
        raise AlexaEndpointUnreachableError(
            "WebRTC session was disconnected during negotiation"
        )
    _LOGGER.debug(
        "Generated WebRTC answer for session %s in %.2f s",
        session_id,
        hass.loop.time() - start,
    )

    @ha.callback
    def async_expire_session(_now: datetime) -> None:
        """Close the session when Alexa did not disconnect it in time."""
        hass.data[DATA_RTC_SESSIONS].pop(session_id, None)
        _LOGGER.debug(
            "WebRTC session %s for %s expired", session_id, camera_entity.entity_id
        )
        camera_entity.close_webrtc_session(session_id)

    hass.data.setdefault(DATA_RTC_SESSIONS, {})[session_id] = async_call_later(
        hass, RTC_MAX_SESSION_DURATION, async_expire_session
    )

    return directive.response(
        name="AnswerGeneratedForSession",
        namespace="Alexa.RTCSessionController",
        payload={"answer": {"format": "SDP", "value": answer}},
    )


@HANDLERS.register(("Alexa.RTCSessionController", "SessionConnected"))
async def async_api_rtc_session_connected(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a SessionConnected request."""
    session_id: str = directive.payload["sessionId"]
    _LOGGER.debug("WebRTC session %s connected for %s", session_id, directive.entity_id)
    return directive.response(
        name="SessionConnected",
        namespace="Alexa.RTCSessionController",
        payload={"sessionId": session_id},
    )


@HANDLERS.register(("Alexa.RTCSessionController", "SessionDisconnected"))
async def async_api_rtc_session_disconnected(
    hass: ha.HomeAssistant,
    config: AbstractConfig,
    directive: AlexaDirective,
    context: ha.Context,
) -> AlexaResponse:
    """Process a SessionDisconnected request."""
    session_id: str = directive.payload["sessionId"]
    _LOGGER.debug(
        "WebRTC session %s disconnected for %s", session_id, directive.entity_id
    )
    pending_disconnects = hass.data.get(DATA_RTC_PENDING_DISCONNECTS, {})
    if session_id in pending_disconnects:
        pending_disconnects[session_id] = True
    if cancel_expiry := hass.data.get(DATA_RTC_SESSIONS, {}).pop(session_id, None):
        cancel_expiry()
    if camera_entity := async_get_camera_entity(hass, directive.entity.entity_id):
        camera_entity.close_webrtc_session(session_id)
    else:
        _LOGGER.debug("Cannot close WebRTC session %s: camera not found", session_id)

    return directive.response(
        name="SessionDisconnected",
        namespace="Alexa.RTCSessionController",
        payload={"sessionId": session_id},
    )
