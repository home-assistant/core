"""Support for Google Assistant Smart Home API."""

import asyncio
from collections.abc import Callable, Coroutine
from itertools import product
import logging
import pprint
from typing import Any

from homeassistant.const import ATTR_ENTITY_ID, __version__
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import instance_id
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.decorator import Registry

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


def _state_signature(state: State | None) -> tuple[str, dict[str, Any]] | None:
    """Return the parts of a state that end up in an EXECUTE response."""
    if state is None:
        return None
    return (state.state, state.attributes)


def _expected_state(command_payload: dict[str, Any]) -> tuple[str, Any] | None:
    """Return the state/attribute a Google command is expected to produce.

    Returns (kind, value); kind is a coarse dimension so that several commands
    for one entity can be merged (last one wins per dimension).
    """
    command = command_payload.get("command")
    params = command_payload.get("params") or {}

    if command == "action.devices.commands.OnOff" and "on" in params:
        return ("on_off", bool(params["on"]))

    if (
        command == "action.devices.commands.BrightnessAbsolute"
        and "brightness" in params
    ):
        return ("brightness", int(params["brightness"]))

    if command == "action.devices.commands.ColorAbsolute":
        color = params.get("color") or {}
        if "temperatureK" in color:
            return ("color_temp", int(color["temperatureK"]))
        if "spectrumHsv" in color:
            return ("color_hsv", color["spectrumHsv"])
        return None

    if command == "action.devices.commands.LockUnlock" and "lock" in params:
        return ("locked", bool(params["lock"]))

    if command == "action.devices.commands.OpenClose" and "openPercent" in params:
        return ("position", int(params["openPercent"]))

    if (
        command == "action.devices.commands.ThermostatSetMode"
        and "thermostatMode" in params
    ):
        return ("hvac_mode", params["thermostatMode"])

    if (
        command == "action.devices.commands.ThermostatTemperatureSetpoint"
        and "thermostatTemperatureSetpoint" in params
    ):
        return ("target_temp", float(params["thermostatTemperatureSetpoint"]))

    if command == "action.devices.commands.SetFanSpeed" and "fanSpeed" in params:
        return ("fan_speed", params["fanSpeed"])

    return None


def _state_matches(state: State, expected: tuple[str, Any]) -> bool:
    """Return True if the state already reflects the expected dimension."""
    kind, value = expected

    if kind == "on_off":
        return state.state == ("on" if value else "off")

    if kind == "brightness":
        brightness = state.attributes.get("brightness")
        return brightness is not None and round(brightness / 255 * 100) == value

    if kind == "color_temp":
        temp = state.attributes.get("color_temp_kelvin")
        return temp is not None and abs(temp - value) <= 100

    if kind == "color_hsv":
        hs_color = state.attributes.get("hs_color")
        if not hs_color:
            return False
        return (
            abs(hs_color[0] - value.get("hue", 0)) <= 5
            and abs(hs_color[1] - value.get("saturation", 0)) <= 5
        )

    if kind == "locked":
        return state.state == ("locked" if value else "unlocked")

    if kind == "position":
        if (position := state.attributes.get("current_position")) is not None:
            return position == value
        if value == 0:
            return state.state in ("closed", "closing")
        if value == 100:
            return state.state in ("open", "opening")
        return False

    if kind == "hvac_mode":
        return state.state == value

    if kind == "target_temp":
        target = state.attributes.get("temperature")
        return target is not None and abs(target - value) <= 0.5

    if kind == "fan_speed":
        return value in (
            state.attributes.get("fan_mode"),
            state.attributes.get("percentage"),
        )

    return False


def _expected_states(executions: list[Any]) -> dict[str, Any]:
    """Merge the expectations of all commands, last command wins per dimension."""
    expected: dict[str, Any] = {}
    for execution in executions:
        if (result := _expected_state(execution)) is not None:
            expected[result[0]] = result[1]
    return expected


async def _async_confirm_state(
    entity: GoogleEntity, before: State | None, executions: list[Any]
) -> None:
    """Wait briefly for the entity to reflect the executed commands.

    Integrations that are not optimistic (Zigbee, Z-Wave, ...) only update the
    state machine when the device reports back, which happens after the service
    call returns. The EXECUTE response must contain the new state, so wait for
    the reports instead of serializing the state from before the commands.

    Fixes https://github.com/home-assistant/core/issues/89521
    """
    if before is None:
        return

    expected = _expected_states(executions)
    # Commands we cannot map: fall back to "something changed".
    fallback = not expected
    before_sig = _state_signature(before)

    if not fallback:
        pending = {
            kind: value
            for kind, value in expected.items()
            if not _state_matches(before, (kind, value))
        }
        if not pending:
            return
    else:
        pending = {}

    hass = entity.hass
    done = asyncio.Event()

    @callback
    def _state_changed(event: Event[EventStateChangedData]) -> None:
        if (new_state := event.data["new_state"]) is None:
            return
        if fallback:
            if _state_signature(new_state) != before_sig:
                done.set()
        elif all(
            _state_matches(new_state, (kind, value)) for kind, value in pending.items()
        ):
            done.set()

    unsub = async_track_state_change_event(hass, [entity.entity_id], _state_changed)
    try:
        # The state may have changed before the listener was attached.
        current = hass.states.get(entity.entity_id)
        if current is not None:
            if fallback:
                if _state_signature(current) != before_sig:
                    return
            elif all(
                _state_matches(current, (kind, value))
                for kind, value in pending.items()
            ):
                return
        async with asyncio.timeout(EXECUTE_STATE_TIMEOUT):
            await done.wait()
    except TimeoutError:
        _LOGGER.debug(
            "State for %s did not reach the commanded value within %s seconds",
            entity.entity_id,
            EXECUTE_STATE_TIMEOUT,
        )
    finally:
        unsub()


async def _entity_execute(entity, data, executions):
    """Execute all commands for an entity.

    Returns a dict if a special result needs to be set.
    """
    before = entity.state

    for execution in executions:
        try:
            await entity.execute(data, execution)
        except SmartHomeError as err:
            return {
                "ids": [entity.entity_id],
                "status": "ERROR",
                **err.to_response(),
            }

    if executions:
        await _async_confirm_state(entity, before, executions)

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

    try:
        execute_results = await asyncio.wait_for(
            asyncio.shield(
                asyncio.gather(
                    *(
                        _entity_execute(entities[entity_id], data, execution)
                        for entity_id, execution in executions.items()
                    )
                )
            ),
            EXECUTE_LIMIT,
        )
        results.update(
            {
                entity_id: result
                for entity_id, result in zip(executions, execute_results, strict=False)
                if result is not None
            }
        )
    except TimeoutError:
        pass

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
