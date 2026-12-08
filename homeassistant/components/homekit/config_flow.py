"""Config flow for HomeKit integration."""

import random
import re
import string
from typing import Any, TypedDict, override

import probatio

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_NAME,
    CONF_PORT,
    EntityStateAttribute,
)
from homeassistant.core import callback, split_entity_id
from homeassistant.helpers import selector

from .const import (
    CAMERA_MODE_SECURE_VIDEO,
    CONF_CAMERA_MODE,
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_HOMEKIT_MODE,
    CONF_LINKED_MOTION_SENSOR,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    CONF_VIDEO_CODEC,
    CONF_YAML_NAME,
    CONF_YAML_PORT,
    DEFAULT_CONFIG_FLOW_PORT,
    DOMAIN,
    FIRST_BRIDGE_NAME,
    HOMEKIT_MODE_ACCESSORY,
    HOMEKIT_MODE_BRIDGE,
    VIDEO_CODEC_COPY,
)
from .linked_sensors import async_detect_linked_sensors
from .manager import entry_is_accessory
from .rules import Rules
from .util import async_find_next_available_port

CONF_SHARE = "share"
SHARE_RECOMMENDED = "recommended"
SHARE_EMPTY = "empty"


class EntityFilterDict(TypedDict, total=False):
    """Entity filter dict."""

    include_domains: list[str]
    include_entities: list[str]
    exclude_domains: list[str]
    exclude_entities: list[str]


def _make_entity_filter(
    include_domains: list[str] | None = None,
    include_entities: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    exclude_entities: list[str] | None = None,
) -> EntityFilterDict:
    """Create a filter dict."""
    return EntityFilterDict(
        include_domains=include_domains or [],
        include_entities=include_entities or [],
        exclude_domains=exclude_domains or [],
        exclude_entities=exclude_entities or [],
    )


class HomeKitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create HomeKit bridges and accessories.

    What they share is set on the Apple Home page, which starts the
    internal bridge and accessory steps.
    """

    VERSION = 1
    MINOR_VERSION = 2

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a bridge that shares the default domains, or nothing yet."""
        # More bridges are added on the Apple Home page, which manages them
        if any(
            not entry_is_accessory(entry)
            for entry in self._async_current_entries(include_ignore=False)
        ):
            return self.async_abort(reason="already_set_up")
        name = self._async_available_name(FIRST_BRIDGE_NAME)
        if user_input is not None:
            rules = Rules.empty() if user_input[CONF_SHARE] == SHARE_EMPTY else Rules()
            return self._async_create_bridge(name, rules)
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_SHARE, default=SHARE_RECOMMENDED
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[SHARE_RECOMMENDED, SHARE_EMPTY],
                            translation_key=CONF_SHARE,
                        )
                    )
                }
            ),
            description_placeholders={"name": name},
        )

    async def async_step_bridge(self, bridge_input: dict[str, Any]) -> ConfigFlowResult:
        """Add a bridge from the Apple Home page."""
        name = self._async_available_name(bridge_input[CONF_NAME])
        return self._async_create_bridge(
            name, Rules.from_dict(bridge_input[CONF_RULES])
        )

    @callback
    def _async_create_bridge(self, name: str, rules: Rules) -> ConfigFlowResult:
        return self.async_create_entry(
            title=name,
            data={
                CONF_NAME: name,
                CONF_PORT: async_find_next_available_port(
                    self.hass, DEFAULT_CONFIG_FLOW_PORT
                ),
                CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE,
                CONF_UNIQUE_LINKED_SENSORS: True,
            },
            options={CONF_RULES: rules.as_dict()},
        )

    async def async_step_accessory(
        self, accessory_input: dict[str, Any]
    ) -> ConfigFlowResult:
        """Pair a single entity on its own."""
        entity_id = accessory_input[CONF_ENTITY_ID]
        port = accessory_input.get(CONF_PORT) or async_find_next_available_port(
            self.hass, DEFAULT_CONFIG_FLOW_PORT
        )

        state = self.hass.states.get(entity_id)
        assert state is not None
        name = self._async_available_name(
            state.attributes.get(EntityStateAttribute.FRIENDLY_NAME) or entity_id
        )

        entry_data: dict[str, Any] = {
            CONF_PORT: port,
            CONF_NAME: name,
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_UNIQUE_LINKED_SENSORS: True,
            CONF_FILTER: _make_entity_filter(include_entities=[entity_id]),
        }
        # The options the entity had on a bridge, also none, keep what it used
        previous: dict[str, Any] | None = accessory_input.get(CONF_ENTITY_CONFIG)
        entity_config: dict[str, Any] = {}
        if previous is None and split_entity_id(entity_id)[0] == CAMERA_DOMAIN:
            entity_config[CONF_VIDEO_CODEC] = VIDEO_CODEC_COPY
            # Kept, so adding a second motion sensor to the device later does
            # not leave recording without one
            if motion := async_detect_linked_sensors(self.hass, entity_id).get(
                CONF_LINKED_MOTION_SENSOR
            ):
                entity_config[CONF_LINKED_MOTION_SENSOR] = motion
                entity_config[CONF_CAMERA_MODE] = CAMERA_MODE_SECURE_VIDEO
        entity_config.update(previous or {})
        if entity_config:
            entry_data[CONF_ENTITY_CONFIG] = {entity_id: entity_config}

        return self.async_create_entry(title=name, data=entry_data)

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a bridge or accessory from YAML once."""
        if not self._async_is_unique_name_port(import_data):
            return self.async_abort(reason="port_name_in_use")
        return self.async_create_entry(
            title=f"{import_data[CONF_NAME]}:{import_data[CONF_PORT]}",
            # Bridges from YAML link sensors as they always did
            data={
                **import_data,
                CONF_UNIQUE_LINKED_SENSORS: False,
                CONF_YAML_NAME: import_data[CONF_NAME],
                CONF_YAML_PORT: import_data[CONF_PORT],
            },
        )

    @callback
    def _async_current_names(self) -> set[str]:
        """Return a set of bridge names."""
        return {
            entry.data[CONF_NAME]
            for entry in self._async_current_entries(include_ignore=False)
            if CONF_NAME in entry.data
        }

    @callback
    def _async_available_name(self, requested_name: str) -> str:
        """Return an available for the bridge."""
        current_names = self._async_current_names()
        valid_mdns_name = re.sub("[^A-Za-z0-9 ]+", " ", requested_name)

        if valid_mdns_name not in current_names:
            return valid_mdns_name

        acceptable_mdns_chars = string.ascii_uppercase + string.digits
        suggested_name: str | None = None
        while not suggested_name or suggested_name in current_names:
            trailer = "".join(random.choices(acceptable_mdns_chars, k=2))
            suggested_name = f"{valid_mdns_name} {trailer}"

        return suggested_name

    @callback
    def _async_is_unique_name_port(self, user_input: dict[str, Any]) -> bool:
        """Determine is a name or port is already used."""
        name = user_input[CONF_NAME]
        port = user_input[CONF_PORT]
        return not any(
            entry.data[CONF_NAME] == name or entry.data[CONF_PORT] == port
            for entry in self._async_current_entries(include_ignore=False)
        )
