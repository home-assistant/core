"""The Intent integration."""

from collections.abc import Collection
import logging
from typing import Any, Protocol, override

from aiohttp import web
import probatio

from homeassistant.components import http, sensor
from homeassistant.components.button import (
    DOMAIN as BUTTON_DOMAIN,
    ButtonDeviceClass,
    ButtonService,
)
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverDeviceClass,
    CoverEntityFeature,
    CoverService,
    CoverServiceArgument,
)
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.components.http.data_validator import RequestDataValidator
from homeassistant.components.input_button import (
    DOMAIN as INPUT_BUTTON_DOMAIN,
    InputButtonService,
)
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService
from homeassistant.components.media_player import MediaPlayerDeviceClass
from homeassistant.components.switch import SwitchDeviceClass
from homeassistant.components.valve import (
    DOMAIN as VALVE_DOMAIN,
    ValveDeviceClass,
    ValveService,
)
from homeassistant.const import EntityStateAttribute, TargetKey
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, State
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    integration_platform,
    intent,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import DOMAIN, TIMER_DATA
from .timers import (
    CancelAllTimersIntentHandler,
    CancelTimerIntentHandler,
    DecreaseTimerIntentHandler,
    IncreaseTimerIntentHandler,
    PauseTimerIntentHandler,
    StartTimerIntentHandler,
    TimerEventType,
    TimerInfo,
    TimerManager,
    TimerStatusIntentHandler,
    UnpauseTimerIntentHandler,
    async_device_supports_timers,
    async_register_timer_handler,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

__all__ = [
    "DOMAIN",
    "TimerEventType",
    "TimerInfo",
    "async_device_supports_timers",
    "async_register_timer_handler",
]

ONOFF_DEVICE_CLASSES = {
    ButtonDeviceClass,
    CoverDeviceClass,
    ValveDeviceClass,
    SwitchDeviceClass,
    MediaPlayerDeviceClass,
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Intent component."""
    hass.data[TIMER_DATA] = TimerManager(hass)

    hass.http.register_view(IntentHandleView())

    await integration_platform.async_process_integration_platforms(
        hass, DOMAIN, _async_process_intent
    )

    intent.async_register(
        hass,
        OnOffIntentHandler(
            intent.INTENT_TURN_ON,
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.TURN_ON,
            description=(
                "Turns on/opens/presses a device or entity."
                " For locks, this performs a 'lock' action."
                " Use for requests like 'turn on',"
                " 'activate', 'enable', or 'lock'."
            ),
            device_classes=ONOFF_DEVICE_CLASSES,
        ),
    )
    intent.async_register(
        hass,
        OnOffIntentHandler(
            intent.INTENT_TURN_OFF,
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.TURN_OFF,
            description=(
                "Turns off/closes a device or entity."
                " For locks, this performs an 'unlock' action."
                " Use for requests like 'turn off',"
                " 'deactivate', 'disable', or 'unlock'."
            ),
            device_classes=ONOFF_DEVICE_CLASSES,
        ),
    )
    intent.async_register(
        hass,
        intent.ServiceIntentHandler(
            intent.INTENT_TOGGLE,
            HOMEASSISTANT_DOMAIN,
            HomeAssistantService.TOGGLE,
            description="Toggles a device or entity",
            device_classes=ONOFF_DEVICE_CLASSES,
        ),
    )
    intent.async_register(
        hass,
        GetStateIntentHandler(),
    )
    intent.async_register(
        hass,
        NevermindIntentHandler(),
    )
    intent.async_register(hass, SetPositionIntentHandler())
    intent.async_register(hass, StopMovingIntentHandler())
    intent.async_register(hass, StartTimerIntentHandler())
    intent.async_register(hass, CancelTimerIntentHandler())
    intent.async_register(hass, CancelAllTimersIntentHandler())
    intent.async_register(hass, IncreaseTimerIntentHandler())
    intent.async_register(hass, DecreaseTimerIntentHandler())
    intent.async_register(hass, PauseTimerIntentHandler())
    intent.async_register(hass, UnpauseTimerIntentHandler())
    intent.async_register(hass, TimerStatusIntentHandler())
    intent.async_register(hass, GetCurrentDateIntentHandler())
    intent.async_register(hass, GetCurrentTimeIntentHandler())
    intent.async_register(hass, RespondIntentHandler())
    intent.async_register(hass, GetTemperatureIntent())

    return True


class IntentPlatformProtocol(Protocol):
    """Define the format that intent platforms can have."""

    async def async_setup_intents(self, hass: HomeAssistant) -> None:
        """Set up platform intents."""


def _cover_uses_tilt(
    state: State, lift_feature: CoverEntityFeature, tilt_feature: CoverEntityFeature
) -> bool:
    """Return whether the cover supports tilt for this action but not lift."""
    features: int = state.attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)
    return bool(features & tilt_feature and not (features & lift_feature))


class OnOffIntentHandler(intent.ServiceIntentHandler):
    """Intent handler for on/off that also supports covers, valves, locks, etc."""

    @override
    async def async_call_service(
        self, domain: str, service: str, intent_obj: intent.Intent, state: State
    ) -> None:
        """Call service on entity with handling for special cases."""
        hass = intent_obj.hass

        if state.domain in (BUTTON_DOMAIN, INPUT_BUTTON_DOMAIN):
            if service != HomeAssistantService.TURN_ON:
                raise intent.IntentHandleError(
                    f"Entity {state.entity_id} cannot be turned off"
                )

            await self._run_then_background(
                hass.async_create_task(
                    hass.services.async_call(
                        state.domain,
                        ButtonService.PRESS
                        if state.domain == BUTTON_DOMAIN
                        else InputButtonService.PRESS,
                        {TargetKey.ENTITY_ID: state.entity_id},
                        context=intent_obj.context,
                        blocking=True,
                    )
                )
            )
            return

        if state.domain == COVER_DOMAIN:
            if service == HomeAssistantService.TURN_ON:
                service_name: str = (
                    CoverService.OPEN_TILT
                    if _cover_uses_tilt(
                        state, CoverEntityFeature.OPEN, CoverEntityFeature.OPEN_TILT
                    )
                    else CoverService.OPEN
                )
            else:
                service_name = (
                    CoverService.CLOSE_TILT
                    if _cover_uses_tilt(
                        state, CoverEntityFeature.CLOSE, CoverEntityFeature.CLOSE_TILT
                    )
                    else CoverService.CLOSE
                )

            await self._run_then_background(
                hass.async_create_task(
                    hass.services.async_call(
                        COVER_DOMAIN,
                        service_name,
                        {TargetKey.ENTITY_ID: state.entity_id},
                        context=intent_obj.context,
                        blocking=True,
                    )
                )
            )
            return

        if state.domain == LOCK_DOMAIN:
            # on = lock
            # off = unlock
            if service == HomeAssistantService.TURN_ON:
                service_name = LockService.LOCK
            else:
                service_name = LockService.UNLOCK

            await self._run_then_background(
                hass.async_create_task(
                    hass.services.async_call(
                        LOCK_DOMAIN,
                        service_name,
                        {TargetKey.ENTITY_ID: state.entity_id},
                        context=intent_obj.context,
                        blocking=True,
                    )
                )
            )
            return

        if state.domain == VALVE_DOMAIN:
            # on = opened
            # off = closed
            if service == HomeAssistantService.TURN_ON:
                service_name = ValveService.OPEN
            else:
                service_name = ValveService.CLOSE

            await self._run_then_background(
                hass.async_create_task(
                    hass.services.async_call(
                        VALVE_DOMAIN,
                        service_name,
                        {TargetKey.ENTITY_ID: state.entity_id},
                        context=intent_obj.context,
                        blocking=True,
                    )
                )
            )
            return

        if not hass.services.has_service(state.domain, service):
            raise intent.IntentHandleError(
                f"Service {service} does not support entity {state.entity_id}"
            )

        # Fall back to homeassistant.turn_on/off
        await super().async_call_service(domain, service, intent_obj, state)


class GetStateIntentHandler(intent.IntentHandler):
    """Answer questions about entity states."""

    intent_type = intent.INTENT_GET_STATE
    description = "Gets or checks the state of a device or entity"
    slot_schema = {
        probatio.Any("name", "area", "floor"): cv.string,
        probatio.Optional("domain"): probatio.All(probatio.EnsureList(), [cv.string]),
        probatio.Optional("device_class"): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        probatio.Optional("state"): probatio.All(probatio.EnsureList(), [cv.string]),
        probatio.Optional("preferred_area_id"): cv.string,
        probatio.Optional("preferred_floor_id"): cv.string,
    }

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the hass intent."""
        hass = intent_obj.hass
        slots = self.async_validate_slots(intent_obj.slots)

        # Entity name to match
        name_slot = slots.get("name", {})
        entity_name: str | None = name_slot.get("value")

        # Get area/floor info
        area_slot = slots.get("area", {})
        area_id = area_slot.get("value")

        floor_slot = slots.get("floor", {})
        floor_id = floor_slot.get("value")

        # Optional domain/device class filters.
        # Convert to sets for speed.
        domains: set[str] | None = None
        device_classes: set[str] | None = None

        if "domain" in slots:
            domains = set(slots["domain"]["value"])

        if "device_class" in slots:
            device_classes = set(slots["device_class"]["value"])

        state_names: set[str] | None = None
        if "state" in slots:
            state_names = set(slots["state"]["value"])

        match_constraints = intent.MatchTargetsConstraints(
            name=entity_name,
            area_name=area_id,
            floor_name=floor_id,
            domains=domains,
            device_classes=device_classes,
            assistant=intent_obj.assistant,
        )
        match_preferences = intent.MatchTargetsPreferences(
            area_id=slots.get("preferred_area_id", {}).get("value"),
            floor_id=slots.get("preferred_floor_id", {}).get("value"),
        )
        match_result = intent.async_match_targets(
            hass, match_constraints, match_preferences
        )
        no_match_reason = match_result.no_match_reason
        if (
            (not match_result.is_match)
            and (no_match_reason is not None)
            and (
                (not no_match_reason.is_no_entities_reason())
                or (
                    entity_name
                    and (no_match_reason is intent.MatchFailedReason.ASSISTANT)
                )
            )
        ):
            # Don't try to answer questions for certain errors or for named entities that are not exposed.
            raise intent.MatchFailedError(
                result=match_result, constraints=match_constraints
            )

        # Create response
        response = intent_obj.create_response()
        response.response_type = intent.IntentResponseType.QUERY_ANSWER

        success_results: list[intent.IntentResponseTarget] = []
        if match_result.areas:
            success_results.extend(
                intent.IntentResponseTarget(
                    type=intent.IntentResponseTargetType.AREA,
                    name=area.name,
                    id=area.id,
                )
                for area in match_result.areas
            )

        if match_result.floors:
            success_results.extend(
                intent.IntentResponseTarget(
                    type=intent.IntentResponseTargetType.FLOOR,
                    name=floor.name,
                    id=floor.floor_id,
                )
                for floor in match_result.floors
            )

        # If we are matching a state name (e.g., "which lights are on?"), then
        # we split the filtered states into two groups:
        #
        # 1. matched - entity states that match the requested state ("on")
        # 2. unmatched - entity states that don't match ("off")
        #
        # In the response template, we can access these as query.matched and
        # query.unmatched.
        matched_states: list[State] = []
        unmatched_states: list[State] = []

        for state in match_result.states:
            success_results.append(
                intent.IntentResponseTarget(
                    type=intent.IntentResponseTargetType.ENTITY,
                    name=state.name,
                    id=state.entity_id,
                ),
            )

            if (not state_names) or (state.state in state_names):
                # If no state constraint, then all states will be "matched"
                matched_states.append(state)
            else:
                unmatched_states.append(state)

        response.async_set_results(success_results=success_results)
        response.async_set_states(matched_states, unmatched_states)

        return response


class NevermindIntentHandler(intent.IntentHandler):
    """Takes no action."""

    intent_type = intent.INTENT_NEVERMIND
    description = "Cancels the current request and does nothing"

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Do nothing and produces an empty response."""
        return intent_obj.create_response()


class SetPositionIntentHandler(intent.DynamicServiceIntentHandler):
    """Intent handler for setting positions."""

    def __init__(self) -> None:
        """Create set position handler."""
        super().__init__(
            intent.INTENT_SET_POSITION,
            required_slots={
                "position": probatio.All(probatio.Coerce(int), probatio.Percentage())
            },
            description="Sets the position of a device or entity",
            platforms={COVER_DOMAIN, VALVE_DOMAIN},
            device_classes={CoverDeviceClass, ValveDeviceClass},
        )

    @override
    def get_domain_and_service(
        self, intent_obj: intent.Intent, state: State
    ) -> tuple[str, str]:
        """Get the domain and service name to call."""
        if state.domain == COVER_DOMAIN:
            return (
                COVER_DOMAIN,
                CoverService.SET_TILT_POSITION
                if _cover_uses_tilt(
                    state,
                    CoverEntityFeature.SET_POSITION,
                    CoverEntityFeature.SET_TILT_POSITION,
                )
                else CoverService.SET_POSITION,
            )

        if state.domain == VALVE_DOMAIN:
            return (VALVE_DOMAIN, ValveService.SET_POSITION)

        raise intent.IntentHandleError(f"Domain not supported: {state.domain}")

    @override
    async def async_call_service(
        self, domain: str, service: str, intent_obj: intent.Intent, state: State
    ) -> None:
        """Call the set position service."""
        if service != CoverService.SET_TILT_POSITION:
            await super().async_call_service(domain, service, intent_obj, state)
            return

        hass = intent_obj.hass
        await self._run_then_background(
            hass.async_create_task(
                hass.services.async_call(
                    domain,
                    service,
                    {
                        TargetKey.ENTITY_ID: state.entity_id,
                        CoverServiceArgument.TILT_POSITION: intent_obj.slots[
                            "position"
                        ]["value"],
                    },
                    context=intent_obj.context,
                    blocking=True,
                )
            )
        )


class StopMovingIntentHandler(intent.DynamicServiceIntentHandler):
    """Intent handler for stopping covers and valves."""

    def __init__(self) -> None:
        """Create stop moving handler."""
        super().__init__(
            intent.INTENT_STOP_MOVING,
            description="Stops a moving device or entity",
            platforms={COVER_DOMAIN, VALVE_DOMAIN},
            device_classes={CoverDeviceClass, ValveDeviceClass},
        )

    @override
    def get_domain_and_service(
        self, intent_obj: intent.Intent, state: State
    ) -> tuple[str, str]:
        """Get the domain and service name to call."""
        if state.domain == COVER_DOMAIN:
            return (
                COVER_DOMAIN,
                CoverService.STOP_TILT
                if _cover_uses_tilt(
                    state, CoverEntityFeature.STOP, CoverEntityFeature.STOP_TILT
                )
                else CoverService.STOP,
            )

        if state.domain == VALVE_DOMAIN:
            return (VALVE_DOMAIN, ValveService.STOP)

        raise intent.IntentHandleError(f"Domain not supported: {state.domain}")


class GetCurrentDateIntentHandler(intent.IntentHandler):
    """Gets the current date."""

    intent_type = intent.INTENT_GET_CURRENT_DATE
    description = "Gets the current date"

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        response = intent_obj.create_response()
        response.async_set_speech_slots({"date": dt_util.now().date()})
        return response


class GetCurrentTimeIntentHandler(intent.IntentHandler):
    """Gets the current time."""

    intent_type = intent.INTENT_GET_CURRENT_TIME
    description = "Gets the current time"

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        response = intent_obj.create_response()
        response.async_set_speech_slots({"time": dt_util.now().time()})
        return response


class RespondIntentHandler(intent.IntentHandler):
    """Responds with no action."""

    intent_type = intent.INTENT_RESPOND
    description = "Returns the provided response with no action."

    slot_schema = {
        probatio.Optional("response"): cv.string,
    }

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Return the provided response, but take no action."""
        slots = self.async_validate_slots(intent_obj.slots)
        response = intent_obj.create_response()

        if "response" in slots:
            response.async_set_speech(slots["response"]["value"])

        return response


class GetTemperatureIntent(intent.IntentHandler):
    """Handle GetTemperature intents."""

    intent_type = intent.INTENT_GET_TEMPERATURE
    description = "Gets the current temperature of a climate device or entity"
    slot_schema = {
        probatio.Optional("area"): intent.non_empty_string,
        probatio.Optional("name"): intent.non_empty_string,
        probatio.Optional("floor"): intent.non_empty_string,
        probatio.Optional("preferred_area_id"): cv.string,
        probatio.Optional("preferred_floor_id"): cv.string,
    }
    platforms = {CLIMATE_DOMAIN}

    @override
    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        """Handle the intent."""
        hass = intent_obj.hass
        slots = self.async_validate_slots(intent_obj.slots)

        name: str | None = None
        if "name" in slots:
            name = slots["name"]["value"]

        area: str | None = None
        if "area" in slots:
            area = slots["area"]["value"]

        floor_name: str | None = None
        if "floor" in slots:
            floor_name = slots["floor"]["value"]

        match_preferences = intent.MatchTargetsPreferences(
            area_id=slots.get("preferred_area_id", {}).get("value"),
            floor_id=slots.get("preferred_floor_id", {}).get("value"),
        )

        if (not name) and (area or match_preferences.area_id):
            # Look for temperature sensors assigned to an area
            area_registry = ar.async_get(hass)
            area_temperature_ids: dict[str, str] = {}

            # Keep candidates that are registered as area temperature sensors
            def area_candidate_filter(
                candidate: intent.MatchTargetsCandidate,
                possible_area_ids: Collection[str],
            ) -> bool:
                for area_id in possible_area_ids:
                    temperature_id = area_temperature_ids.get(area_id)
                    if (temperature_id is None) and (
                        area_entry := area_registry.async_get_area(area_id)
                    ):
                        temperature_id = area_entry.temperature_entity_id or ""
                        area_temperature_ids[area_id] = temperature_id

                    if candidate.state.entity_id == temperature_id:
                        return True

                return False

            match_constraints = intent.MatchTargetsConstraints(
                area_name=area,
                floor_name=floor_name,
                domains=[sensor.DOMAIN],
                device_classes=[sensor.SensorDeviceClass.TEMPERATURE],
                assistant=intent_obj.assistant,
                single_target=True,
            )
            match_result = intent.async_match_targets(
                hass,
                match_constraints,
                match_preferences,
                area_candidate_filter=area_candidate_filter,
            )
            if match_result.is_match:
                # Found temperature sensor
                response = intent_obj.create_response()
                response.response_type = intent.IntentResponseType.QUERY_ANSWER
                response.async_set_states(matched_states=match_result.states)
                return response

        # Look for climate devices
        match_constraints = intent.MatchTargetsConstraints(
            name=name,
            area_name=area,
            floor_name=floor_name,
            domains=[CLIMATE_DOMAIN],
            assistant=intent_obj.assistant,
            single_target=True,
        )
        match_result = intent.async_match_targets(
            hass, match_constraints, match_preferences
        )
        if not match_result.is_match:
            raise intent.MatchFailedError(
                result=match_result, constraints=match_constraints
            )

        response = intent_obj.create_response()
        response.response_type = intent.IntentResponseType.QUERY_ANSWER
        response.async_set_states(matched_states=match_result.states)
        return response


async def _async_process_intent(
    hass: HomeAssistant, domain: str, platform: IntentPlatformProtocol
) -> None:
    """Process the intents of an integration."""
    await platform.async_setup_intents(hass)


class IntentHandleView(http.HomeAssistantView):
    """View to handle intents from JSON."""

    url = "/api/intent/handle"
    name = "api:intent:handle"

    @RequestDataValidator(
        probatio.Schema(
            {
                probatio.Required("name"): cv.string,
                probatio.Optional("data"): probatio.Schema({cv.string: object}),
                probatio.Optional("language"): cv.string,
                probatio.Optional("assistant"): probatio.Any(cv.string, None),
                probatio.Optional("device_id"): probatio.Any(cv.string, None),
                probatio.Optional("satellite_id"): probatio.Any(cv.string, None),
            }
        )
    )
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle intent with name/data."""
        hass = request.app[http.KEY_HASS]
        language = data.get("language", hass.config.language)

        try:
            intent_name = data["name"]
            slots = {
                key: {"value": value} for key, value in data.get("data", {}).items()
            }
            intent_result = await intent.async_handle(
                hass,
                DOMAIN,
                intent_name,
                slots,
                "",
                self.context(request),
                language=language,
                assistant=data.get("assistant"),
                device_id=data.get("device_id"),
                satellite_id=data.get("satellite_id"),
            )
        except (intent.IntentHandleError, intent.MatchFailedError) as err:
            intent_result = intent.IntentResponse(language=language)
            intent_result.async_set_error(
                intent.IntentResponseErrorCode.FAILED_TO_HANDLE, str(err)
            )

        return self.json(intent_result)
