"""Offer Z-Wave JS event listening automation trigger."""

from collections.abc import Callable
import functools
from typing import Any, override

import probatio
from pydantic import ValidationError
from zwave_js_server.model.controller import CONTROLLER_EVENT_MODEL_MAP
from zwave_js_server.model.driver import DRIVER_EVENT_MODEL_MAP, Driver
from zwave_js_server.model.node import NODE_EVENT_MODEL_MAP

from homeassistant.const import (
    ATTR_DEVICE_ID,
    CONF_DEVICE_ID,
    CONF_ENTITY_ID,
    CONF_OPTIONS,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.automation import validate_top_level_schema_fields_in_options
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.trigger import (
    Trigger,
    TriggerActionRunner,
    TriggerConfig,
    TriggerNotTriggeredReporter,
)
from homeassistant.helpers.typing import ConfigType

from ..const import (
    ATTR_EVENT,
    ATTR_EVENT_DATA,
    ATTR_EVENT_SOURCE,
    ATTR_NODE_ID,
    ATTR_PARTIAL_DICT_MATCH,
    CONF_CONFIG_ENTRY_ID,
    DOMAIN,
)
from ..helpers import (
    async_bypass_dynamic_config_validation,
    async_get_config_entry_from_node,
    async_get_nodes_from_targets,
    get_device_id,
    get_home_and_node_id_from_device_entry,
)

# Relative platform type should be <SUBMODULE_NAME>
RELATIVE_PLATFORM_TYPE = f"{__name__.rsplit('.', maxsplit=1)[-1]}"

# Platform type should be <DOMAIN>.<SUBMODULE_NAME>
PLATFORM_TYPE = f"{DOMAIN}.{RELATIVE_PLATFORM_TYPE}"


def validate_event_source_targets(obj: dict) -> dict:
    """Validate that the targets match the event source."""
    if obj[ATTR_EVENT_SOURCE] == "node":
        if CONF_DEVICE_ID not in obj and CONF_ENTITY_ID not in obj:
            raise probatio.Invalid(
                f"Node event triggers must contain {CONF_DEVICE_ID} or "
                f"{CONF_ENTITY_ID}."
            )
        return obj
    if CONF_CONFIG_ENTRY_ID not in obj:
        raise probatio.Invalid(
            f"Non node event triggers must contain {CONF_CONFIG_ENTRY_ID}."
        )
    if CONF_DEVICE_ID in obj or CONF_ENTITY_ID in obj:
        raise probatio.Invalid(
            f"Non node event triggers must not contain {CONF_DEVICE_ID} or "
            f"{CONF_ENTITY_ID}."
        )
    return obj


def validate_event_name(obj: dict) -> dict:
    """Validate that a trigger has a valid event name."""
    event_source = obj[ATTR_EVENT_SOURCE]
    event_name = obj[ATTR_EVENT]
    # the keys to the event source's model map are the event names
    if event_source == "controller":
        probatio.In(CONTROLLER_EVENT_MODEL_MAP)(event_name)
    elif event_source == "driver":
        probatio.In(DRIVER_EVENT_MODEL_MAP)(event_name)
    else:
        probatio.In(NODE_EVENT_MODEL_MAP)(event_name)
    return obj


def validate_event_data(obj: dict) -> dict:
    """Validate that a trigger has a valid event data."""
    # Return if there's no event data to validate
    if ATTR_EVENT_DATA not in obj:
        return obj

    event_source: str = obj[ATTR_EVENT_SOURCE]
    event_name: str = obj[ATTR_EVENT]
    event_data: dict = obj[ATTR_EVENT_DATA]
    try:
        if event_source == "controller":
            CONTROLLER_EVENT_MODEL_MAP[event_name](**event_data)
        elif event_source == "driver":
            DRIVER_EVENT_MODEL_MAP[event_name](**event_data)
        else:
            NODE_EVENT_MODEL_MAP[event_name](**event_data)
    except ValidationError as exc:
        # Filter out required field errors if keys can be missing, and if there are
        # still errors, raise an exception
        if [error for error in exc.errors() if error["type"] != "missing"]:
            raise probatio.MultipleInvalid from exc
    return obj


_OPTIONS_SCHEMA_DICT = {
    probatio.Optional(CONF_CONFIG_ENTRY_ID): str,
    probatio.Optional(CONF_DEVICE_ID): probatio.All(probatio.EnsureList(), [cv.string]),
    probatio.Optional(CONF_ENTITY_ID): cv.entity_ids,
    probatio.Required(ATTR_EVENT_SOURCE): probatio.In(["controller", "driver", "node"]),
    probatio.Required(ATTR_EVENT): cv.string,
    probatio.Optional(ATTR_EVENT_DATA): dict,
    probatio.Optional(ATTR_PARTIAL_DICT_MATCH, default=False): bool,
}

_CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_OPTIONS): probatio.All(
            _OPTIONS_SCHEMA_DICT,
            validate_event_name,
            validate_event_data,
            validate_event_source_targets,
        )
    }
)


class EventTrigger(Trigger):
    """Z-Wave JS event trigger."""

    _options: dict[str, Any]

    _event_source: str
    _event_name: str
    _event_data_filter: dict
    _unsubs: list[Callable]
    _action_runner: TriggerActionRunner

    @classmethod
    @override
    async def async_validate_complete_config(
        cls, hass: HomeAssistant, complete_config: ConfigType
    ) -> ConfigType:
        """Validate complete config."""
        with validate_top_level_schema_fields_in_options(
            complete_config, _OPTIONS_SCHEMA_DICT
        ) as config:
            return await super().async_validate_complete_config(hass, config)

    @classmethod
    @override
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        config = _CONFIG_SCHEMA(config)
        options = config[CONF_OPTIONS]

        if CONF_CONFIG_ENTRY_ID in options:
            entry_id = options[CONF_CONFIG_ENTRY_ID]
            if hass.config_entries.async_get_entry(entry_id) is None:
                raise probatio.Invalid(f"Config entry '{entry_id}' not found")

        if async_bypass_dynamic_config_validation(hass, options):
            return config  # type: ignore[no-any-return]

        if options[ATTR_EVENT_SOURCE] == "node" and not async_get_nodes_from_targets(
            hass,
            entity_ids=options.get(CONF_ENTITY_ID, []),
            device_ids=options.get(CONF_DEVICE_ID, []),
        ):
            raise probatio.Invalid(
                f"No nodes found for given {CONF_DEVICE_ID}s or {CONF_ENTITY_ID}s."
            )

        return config  # type: ignore[no-any-return]

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Initialize trigger."""
        super().__init__(hass, config)
        assert config.options is not None
        self._options = config.options

    @override
    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Attach a trigger."""
        dev_reg = dr.async_get(self._hass)
        options = self._options
        if options[ATTR_EVENT_SOURCE] == "node" and not async_get_nodes_from_targets(
            self._hass,
            entity_ids=options.get(CONF_ENTITY_ID, []),
            device_ids=options.get(CONF_DEVICE_ID, []),
            dev_reg=dev_reg,
        ):
            raise ValueError(
                f"No nodes found for given {CONF_DEVICE_ID}s or {CONF_ENTITY_ID}s."
            )

        self._event_source = options[ATTR_EVENT_SOURCE]
        self._event_name = options[ATTR_EVENT]
        self._event_data_filter = options.get(ATTR_EVENT_DATA, {})
        self._action_runner = run_action
        self._unsubs: list[Callable] = []

        self._create_zwave_listeners()
        return self._async_remove

    @callback
    def _async_on_event(
        self, event_data: dict, device: dr.DeviceEntry | None = None
    ) -> None:
        """Handle event."""
        for key, val in self._event_data_filter.items():
            if key not in event_data:
                return
            if (
                self._options[ATTR_PARTIAL_DICT_MATCH]
                and isinstance(event_data[key], dict)
                and isinstance(val, dict)
            ):
                for key2, val2 in val.items():
                    if key2 not in event_data[key] or event_data[key][key2] != val2:
                        return
                continue
            if event_data[key] != val:
                return

        payload: dict[str, Any] = {
            ATTR_EVENT_SOURCE: self._event_source,
            ATTR_EVENT: self._event_name,
            ATTR_EVENT_DATA: event_data,
        }

        primary_desc = (
            f"Z-Wave JS '{self._event_source}' event '{self._event_name}' was emitted"
        )

        description = primary_desc
        if device:
            device_name = device.name_by_user or device.name
            payload[ATTR_DEVICE_ID] = device.id
            home_and_node_id = get_home_and_node_id_from_device_entry(device)
            assert home_and_node_id
            payload[ATTR_NODE_ID] = home_and_node_id[1]
            description = f"{primary_desc} on {device_name}"

        description = f"{description} with event data: {event_data}"
        self._action_runner(payload, description)

    @callback
    def _async_remove(self) -> None:
        """Remove state listeners async."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    @callback
    def _create_zwave_listeners(self) -> None:
        """Create Z-Wave JS listeners."""
        self._async_remove()
        # Nodes list can come from different drivers and we will need to listen to
        # server connections for all of them.
        drivers: set[Driver] = set()
        dev_reg = dr.async_get(self._hass)
        if not (
            nodes := async_get_nodes_from_targets(
                self._hass,
                entity_ids=self._options.get(CONF_ENTITY_ID, []),
                device_ids=self._options.get(CONF_DEVICE_ID, []),
                dev_reg=dev_reg,
            )
        ):
            entry_id = self._options[CONF_CONFIG_ENTRY_ID]
            entry = self._hass.config_entries.async_get_entry(entry_id)
            assert entry
            client = entry.runtime_data.client
            driver = client.driver
            assert driver
            drivers.add(driver)
            if self._event_source == "controller":
                self._unsubs.append(
                    driver.controller.on(self._event_name, self._async_on_event)
                )
            else:
                self._unsubs.append(driver.on(self._event_name, self._async_on_event))

        for node in nodes:
            driver = node.client.driver
            assert driver is not None  # The node comes from the driver.
            drivers.add(driver)
            node_entry = async_get_config_entry_from_node(self._hass, node)
            device_identifier = get_device_id(driver, node)
            device = dev_reg.async_get_device_by_identifier(
                device_identifier, node_entry.entry_id
            )
            assert device
            # We need to store the device for the callback
            self._unsubs.append(
                node.on(
                    self._event_name,
                    functools.partial(self._async_on_event, device=device),
                )
            )
        self._unsubs.extend(
            async_dispatcher_connect(
                self._hass,
                f"{DOMAIN}_{driver.controller.home_id}_connected_to_server",
                self._create_zwave_listeners,
            )
            for driver in drivers
        )
