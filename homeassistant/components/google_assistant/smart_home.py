"""Support for Google Assistant Smart Home API."""

import asyncio
from collections.abc import Callable, Coroutine
from itertools import product
import logging
import pprint
from typing import Any

from homeassistant.components import light
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_UNKNOWN,
    UnitOfTemperature,
    __version__,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import instance_id
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import color as color_util
from homeassistant.util.decorator import Registry
from homeassistant.util.percentage import ordered_list_item_to_percentage
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    ERR_DEVICE_OFFLINE,
    ERR_PROTOCOL_ERROR,
    ERR_UNKNOWN_ERROR,
    EVENT_COMMAND_RECEIVED,
    EVENT_QUERY_RECEIVED,
    EVENT_SYNC_RECEIVED,
)
from .data_redaction import async_redact_msg
from .error import SmartHomeError
from .helpers import GoogleEntity, RequestData, async_get_entities
from .trait import (
    COMMAND_BRIGHTNESS_ABSOLUTE,
    COMMAND_COLOR_ABSOLUTE,
    COMMAND_LOCK_UNLOCK,
    COMMAND_ON_OFF,
    COMMAND_OPEN_CLOSE,
    COMMAND_SET_FAN_SPEED,
    COMMAND_THERMOSTAT_SET_MODE,
    COMMAND_THERMOSTAT_TEMPERATURE_SETPOINT,
    TemperatureSettingTrait,
    ordered_fan_speeds,
)

EXECUTE_LIMIT = 2  # Wait 2 seconds for execute to finish
EXECUTE_STATE_TIMEOUT = 1  # Wait up to 1 second for the device to report back

HANDLERS: Registry[
    str,
    Callable[
        [HomeAssistant, RequestData, dict[str, Any]],
        Coroutine[Any, Any, dict[str, Any] | None],
    ],
] = Registry()
_LOGGER = logging.getLogger(__name__)


async def async_handle_message(
    hass, config, agent_user_id, local_user_id, message, source
):
    """Handle incoming API messages."""
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug(
            "Processing message:\n%s",
            pprint.pformat(async_redact_msg(message, agent_user_id)),
        )

    data = RequestData(
        config, local_user_id, source, message["requestId"], message.get("devices")
    )

    response = await _process(hass, data, message)
    if _LOGGER.isEnabledFor(logging.DEBUG):
        if response:
            _LOGGER.debug(
                "Response:\n%s",
                pprint.pformat(async_redact_msg(response["payload"], agent_user_id)),
            )
        else:
            _LOGGER.debug("Empty response")

    if response and "errorCode" in response["payload"]:
        _LOGGER.error(
            "Error handling message\n:%s\nResponse:\n%s",
            pprint.pformat(async_redact_msg(message, agent_user_id)),
            pprint.pformat(async_redact_msg(response["payload"], agent_user_id)),
        )

    return response


async def _process(hass, data, message):
    """Process a message."""
    inputs: list = message.get("inputs")

    if len(inputs) != 1:
        return {
            "requestId": data.request_id,
            "payload": {"errorCode": ERR_PROTOCOL_ERROR},
        }

    if (handler := HANDLERS.get(inputs[0].get("intent"))) is None:
        return {
            "requestId": data.request_id,
            "payload": {"errorCode": ERR_PROTOCOL_ERROR},
        }

    try:
        result = await handler(hass, data, inputs[0].get("payload"))
    except SmartHomeError as err:
        return {"requestId": data.request_id, "payload": {"errorCode": err.code}}
    except Exception:
        _LOGGER.exception("Unexpected error")
        return {
            "requestId": data.request_id,
            "payload": {"errorCode": ERR_UNKNOWN_ERROR},
        }

    if result is None:
        return None

    return {"requestId": data.request_id, "payload": result}


async def async_devices_sync_response(hass, config, agent_user_id):
    """Generate the device serialization."""
    entities = async_get_entities(hass, config)
    instance_uuid = await instance_id.async_get(hass)
    devices = []

    for entity in entities:
        if not entity.should_expose():
            continue

        try:
            devices.append(entity.sync_serialize(agent_user_id, instance_uuid))
        except Exception:
            _LOGGER.exception("Error serializing %s", entity.entity_id)

    return devices


@HANDLERS.register("action.devices.SYNC")
async def async_devices_sync(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> dict[str, Any]:
    """Handle action.devices.SYNC request.

    https://developers.google.com/assistant/smarthome/develop/process-intents#SYNC
    """
    hass.bus.async_fire(
        EVENT_SYNC_RECEIVED,
        {"request_id": data.request_id, "source": data.source},
        context=data.context,
    )

    agent_user_id = data.config.get_agent_user_id_from_context(data.context)
    await data.config.async_connect_agent_user(agent_user_id)

    devices = await async_devices_sync_response(hass, data.config, agent_user_id)
    return create_sync_response(agent_user_id, devices)


@HANDLERS.register("action.devices.QUERY")
async def async_devices_query(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> dict[str, Any]:
    """Handle action.devices.QUERY request.

    https://developers.google.com/assistant/smarthome/develop/process-intents#QUERY
    """
    payload_devices = payload.get("devices", [])

    hass.bus.async_fire(
        EVENT_QUERY_RECEIVED,
        {
            "request_id": data.request_id,
            ATTR_ENTITY_ID: [device["id"] for device in payload_devices],
            "source": data.source,
        },
        context=data.context,
    )

    return await async_devices_query_response(hass, data.config, payload_devices)


async def async_devices_query_response(hass, config, payload_devices):
    """Generate the device serialization."""
    devices = {}
    for device in payload_devices:
        devid = device["id"]

        if not (state := hass.states.get(devid)):
            # If we can't find a state, the device is offline
            devices[devid] = {"online": False}
            continue

        entity = GoogleEntity(hass, config, state)
        try:
            devices[devid] = entity.query_serialize()
        except Exception:
            _LOGGER.exception("Unexpected error serializing query for %s", state)
            devices[devid] = {"online": False}

    return {"devices": devices}


def _expected_state(
    command_payload: dict[str, Any], state: State
) -> list[tuple[str, Any]] | None:
    """Return the attribute values a Google command should produce.

    Returns a list of (kind, value) pairs; several commands for one entity are
    merged by kind (last command wins), so e.g. OnOff + Brightness both apply.
    Returns None for a command without a state expectation, which is not
    awaited.
    """
    command = command_payload.get("command")
    params = command_payload.get("params") or {}

    if command == COMMAND_ON_OFF and "on" in params:
        return [("on_off", bool(params["on"]))]

    if command == COMMAND_BRIGHTNESS_ABSOLUTE and "brightness" in params:
        brightness = int(params["brightness"])
        # Brightness 0 turns the light off and clears the brightness attribute.
        if brightness == 0:
            return [("on_off", False)]
        return [("brightness", brightness), ("on_off", True)]

    if command == COMMAND_COLOR_ABSOLUTE:
        color = params.get("color") or {}
        expected: list[tuple[str, Any]] = []
        if "temperature" in color:
            expected.append(("color_temp", int(color["temperature"])))
        elif "spectrumRGB" in color:
            expected.append(
                (
                    "color_hs",
                    color_util.color_RGB_to_hs(
                        *color_util.rgb_hex_to_rgb_list(f"{color['spectrumRGB']:06x}")
                    ),
                )
            )
        elif "spectrumHSV" in color:
            hsv = color["spectrumHSV"]
            # A zero brightness value is executed as turn_off.
            if hsv["value"] == 0:
                return [("on_off", False)]
            expected.append(("color_hs", (hsv["hue"], hsv["saturation"] * 100)))
            expected.append(("brightness", round(hsv["value"] * 100)))
        else:
            return None
        expected.append(("on_off", True))
        return expected

    if command == COMMAND_LOCK_UNLOCK and "lock" in params:
        return [("locked", bool(params["lock"]))]

    if command == COMMAND_OPEN_CLOSE and "openPercent" in params:
        return [("position", int(params["openPercent"]))]

    if command == COMMAND_THERMOSTAT_SET_MODE and "thermostatMode" in params:
        mode = params["thermostatMode"]
        if mode == "on":
            return [("on_off", True)]
        if mode == "off":
            return [("on_off", False)]
        if (preset := TemperatureSettingTrait.google_to_preset.get(mode)) is not None:
            return [("preset", preset)]
        if (hvac_mode := TemperatureSettingTrait.google_to_hvac.get(mode)) is None:
            return None
        return [("hvac_mode", hvac_mode)]

    if (
        command == COMMAND_THERMOSTAT_TEMPERATURE_SETPOINT
        and "thermostatTemperatureSetpoint" in params
    ):
        return [("setpoint", float(params["thermostatTemperatureSetpoint"]))]

    if command == COMMAND_SET_FAN_SPEED:
        if state.domain == "climate" and (fan_mode := params.get("fanSpeed")):
            return [("fan_mode", fan_mode)]
        if state.domain == "fan":
            if (fan_speed := params.get("fanSpeed")) is not None:
                ordered_speeds = ordered_fan_speeds(state)
                if fan_speed not in ordered_speeds:
                    return None
                percentage = ordered_list_item_to_percentage(ordered_speeds, fan_speed)
            elif (percent := params.get("fanSpeedPercent")) is not None:
                percentage = int(percent)
            else:
                return None
            if percentage == 0:
                return [("on_off", False)]
            return [("fan_percentage", percentage), ("on_off", True)]

    return None


def _state_matches(state: State, expected: tuple[str, Any], *, tolerant: bool) -> bool:
    """Return True if the state reflects the expected dimension.

    tolerant allows for the rounding devices apply to reported values. It is
    used for reports that follow the commands, never to decide that a command
    is already satisfied.
    """
    kind, value = expected

    if kind == "on_off":
        # OnOffTrait reports on for anything that is not off/unknown.
        return (state.state not in (STATE_OFF, STATE_UNKNOWN)) == value

    if kind == "brightness":
        brightness = state.attributes.get("brightness")
        if brightness is None:
            return False
        reported = round(brightness / 255 * 100)
        # Z-Wave reports brightness through a 0-99 scale, so allow 1 %.
        return abs(reported - value) <= 1 if tolerant else reported == value

    if kind == "color_temp":
        temp = state.attributes.get("color_temp_kelvin")
        if not temp:
            return False
        # Mired-based devices round trip Kelvin through whole mireds.
        difference = abs(
            color_util.color_temperature_kelvin_to_mired(temp)
            - color_util.color_temperature_kelvin_to_mired(value)
        )
        return difference <= 1 if tolerant else difference == 0

    if kind == "color_hs":
        # hs_color is derived in non-color modes too, but only a color mode is
        # serialized as HSV by ColorSettingTrait.query_attributes().
        color_mode: str | None = state.attributes.get("color_mode")
        if color_mode is None or not light.color_supported([color_mode]):
            return False
        hs_color = state.attributes.get("hs_color")
        if not hs_color:
            return False
        return abs(hs_color[0] - value[0]) <= 2 and abs(hs_color[1] - value[1]) <= 2

    if kind == "locked":
        return state.state == ("locked" if value else "unlocked")

    if kind == "position":
        if (position := state.attributes.get("current_position")) is not None:
            return position == value
        if value == 0:
            # Without a position, a closing cover still reports openPercent 100,
            # so only "closed" counts as confirmation.
            return state.state == "closed"
        if value == 100:
            return state.state in ("open", "opening")
        return False

    if kind == "hvac_mode":
        return state.state == value

    if kind == "preset":
        return state.attributes.get("preset_mode") == value

    if kind == "setpoint":
        target = state.attributes.get("temperature")
        if target is None:
            return False
        unit = state.attributes.get("temperature_unit", UnitOfTemperature.CELSIUS)
        converted = TemperatureConverter.convert(value, UnitOfTemperature.CELSIUS, unit)
        if unit == UnitOfTemperature.FAHRENHEIT:
            converted = round(converted)
        return abs(target - converted) <= 0.1 if tolerant else target == converted

    if kind == "fan_mode":
        return state.attributes.get("fan_mode") == value

    if kind == "fan_percentage":
        percentage = state.attributes.get("percentage")
        if percentage is None:
            return False
        if not tolerant:
            return percentage == value
        # Fans snap the requested speed to their percentage step.
        step = state.attributes.get("percentage_step") or 1
        return abs(percentage - value) <= step

    return False


def _merge_expectation(expected: dict[str, Any], result: list[tuple[str, Any]]) -> None:
    """Merge a command's expectations, dropping the ones it supersedes."""
    for kind, value in result:
        if kind == "on_off":
            # Turning on restores a mode we cannot predict; turning off clears
            # the attributes only a powered device reports.
            expected.pop("hvac_mode", None)
            expected.pop("preset", None)
            if not value:
                for cleared in ("brightness", "color_temp", "color_hs"):
                    expected.pop(cleared, None)
        elif kind == "hvac_mode":
            expected.pop("on_off", None)
            expected.pop("preset", None)
        elif kind == "preset":
            expected.pop("on_off", None)
            expected.pop("hvac_mode", None)
        elif kind == "color_temp":
            expected.pop("color_hs", None)
        elif kind == "color_hs":
            expected.pop("color_temp", None)
        expected[kind] = value


def _expected_states(state: State, executions: list[Any]) -> dict[str, Any]:
    """Merge expectations of all commands, last command wins per dimension."""
    expected: dict[str, Any] = {}
    for execution in executions:
        if (result := _expected_state(execution, state)) is not None:
            _merge_expectation(expected, result)
    return expected


async def _async_confirm_state(
    entity: GoogleEntity, executions: list[Any], deadline: float
) -> None:
    """Wait for the entity to report the expected state of the commands.

    Integrations that are not optimistic (Zigbee, Z-Wave, ...) only update the
    state machine when the device reports back, which happens after the service
    call returns. The EXECUTE response must contain the new state, so wait for
    the reports instead of serializing the state from before the commands.
    """
    hass = entity.hass
    timeout = min(EXECUTE_STATE_TIMEOUT, deadline - asyncio.get_running_loop().time())
    current = hass.states.get(entity.entity_id)
    if current is None or timeout <= 0:
        return

    before = entity.state
    expected = _expected_states(before, executions)
    if not expected:
        return
    # Tolerance only applies once the integration or device reported a change;
    # before that the command must not be treated as a no-op because the
    # current value happens to be within the rounding tolerance.
    reported = (current.state, current.attributes) != (before.state, before.attributes)
    if all(
        _state_matches(current, (kind, value), tolerant=reported)
        for kind, value in expected.items()
    ):
        return

    done = asyncio.Event()

    @callback
    def _state_changed(event: Event[EventStateChangedData]) -> None:
        if (new_state := event.data["new_state"]) is None:
            return
        # Every expected dimension, not just the initially pending ones: a
        # report can move an already matching dimension away again.
        if not all(
            _state_matches(new_state, (kind, value), tolerant=True)
            for kind, value in expected.items()
        ):
            return
        done.set()

    unsub = async_track_state_change_event(hass, [entity.entity_id], _state_changed)
    try:
        async with asyncio.timeout(timeout):
            await done.wait()
    except TimeoutError:
        _LOGGER.debug(
            "State for %s did not reach the commanded value within %s seconds",
            entity.entity_id,
            timeout,
        )
    finally:
        unsub()


async def _entity_execute(entity, data, executions):
    """Execute all commands for an entity.

    Returns a dict if a special result needs to be set.
    """
    for execution in executions:
        try:
            await entity.execute(data, execution)
        except SmartHomeError as err:
            return {
                "ids": [entity.entity_id],
                "status": "ERROR",
                **err.to_response(),
            }

    return None


@HANDLERS.register("action.devices.EXECUTE")
async def handle_devices_execute(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> dict[str, Any]:
    """Handle action.devices.EXECUTE request.

    https://developers.google.com/assistant/smarthome/develop/process-intents#EXECUTE
    """
    entities: dict[str, GoogleEntity] = {}
    executions: dict[str, list[Any]] = {}
    results: dict[str, dict[str, Any]] = {}

    for command in payload["commands"]:
        hass.bus.async_fire(
            EVENT_COMMAND_RECEIVED,
            {
                "request_id": data.request_id,
                ATTR_ENTITY_ID: [device["id"] for device in command["devices"]],
                "execution": command["execution"],
                "source": data.source,
            },
            context=data.context,
        )

        for device, execution in product(command["devices"], command["execution"]):
            entity_id = device["id"]

            # Happens if error occurred. Skip entity for further processing
            if entity_id in results:
                continue

            if entity_id in entities:
                executions[entity_id].append(execution)
                continue

            if (state := hass.states.get(entity_id)) is None:
                results[entity_id] = {
                    "ids": [entity_id],
                    "status": "ERROR",
                    "errorCode": ERR_DEVICE_OFFLINE,
                }
                continue

            entities[entity_id] = GoogleEntity(hass, data.config, state)
            executions[entity_id] = [execution]

    deadline = asyncio.get_running_loop().time() + EXECUTE_LIMIT
    tasks = {
        entity_id: asyncio.create_task(
            _entity_execute(entities[entity_id], data, execution)
        )
        for entity_id, execution in executions.items()
    }
    try:
        async with asyncio.timeout(EXECUTE_LIMIT):
            # Shielded, so commands that outlive the deadline still complete.
            await asyncio.shield(
                asyncio.gather(*tasks.values(), return_exceptions=True)
            )
    except TimeoutError:
        pass

    for entity_id, task in tasks.items():
        if not task.done() or task.cancelled():
            continue
        if (exception := task.exception()) is not None:
            raise exception
        if (result := task.result()) is not None:
            results[entity_id] = result

    # Confirmation is separate from execution so that a wait which outlives the
    # deadline cannot drop results that are already known, such as errors.
    await asyncio.gather(
        *(
            _async_confirm_state(entities[entity_id], executions[entity_id], deadline)
            for entity_id, task in tasks.items()
            if entity_id not in results and task.done() and not task.cancelled()
        )
    )

    final_results = list(results.values())

    for entity in entities.values():
        if entity.entity_id in results:
            continue

        entity.async_update()

        final_results.append(
            {
                "ids": [entity.entity_id],
                "status": "SUCCESS",
                "states": entity.query_serialize(),
            }
        )

    return {"commands": final_results}


@HANDLERS.register("action.devices.DISCONNECT")
async def async_devices_disconnect(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> None:
    """Handle action.devices.DISCONNECT request.

    https://developers.google.com/assistant/smarthome/develop/process-intents#DISCONNECT
    """
    assert data.context.user_id is not None
    await data.config.async_disconnect_agent_user(data.context.user_id)


@HANDLERS.register("action.devices.IDENTIFY")
async def async_devices_identify(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> dict[str, Any]:
    """Handle action.devices.IDENTIFY request.

    https://developers.google.com/assistant/smarthome/develop/local#implement_the_identify_handler
    """
    return {
        "device": {
            "id": data.config.get_agent_user_id_from_context(data.context),
            "isLocalOnly": True,
            "isProxy": True,
            "deviceInfo": {
                "hwVersion": "UNKNOWN_HW_VERSION",
                "manufacturer": "Home Assistant",
                "model": "Home Assistant",
                "swVersion": __version__,
            },
        }
    }


@HANDLERS.register("action.devices.REACHABLE_DEVICES")
async def async_devices_reachable(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> dict[str, Any]:
    """Handle action.devices.REACHABLE_DEVICES request.

    https://developers.google.com/assistant/smarthome/develop/local#implement_the_reachable_devices_handler_hub_integrations_only
    """
    google_ids = {dev["id"] for dev in (data.devices or [])}

    return {
        "devices": [
            entity.reachable_device_serialize()
            for entity in async_get_entities(hass, data.config)
            if entity.entity_id in google_ids and entity.should_expose_local()
        ]
    }


@HANDLERS.register("action.devices.PROXY_SELECTED")
async def async_devices_proxy_selected(
    hass: HomeAssistant, data: RequestData, payload: dict[str, Any]
) -> dict[str, Any]:
    """Handle action.devices.PROXY_SELECTED request.

    When selected for local SDK.
    """
    return {}


def create_sync_response(agent_user_id: str, devices: list):
    """Return an empty sync response."""
    return {
        "agentUserId": agent_user_id,
        "devices": devices,
    }


def api_disabled_response(message, agent_user_id):
    """Return a device turned off response."""
    inputs: list = message.get("inputs")

    if inputs and inputs[0].get("intent") == "action.devices.SYNC":
        payload = create_sync_response(agent_user_id, [])
    else:
        payload = {"errorCode": "deviceTurnedOff"}

    return {
        "requestId": message.get("requestId"),
        "payload": payload,
    }
