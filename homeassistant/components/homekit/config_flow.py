"""Config flow for HomeKit integration."""

import random
import string
from typing import Any, TypedDict, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_IP_ADDRESS,
    CONF_NAME,
    CONF_PORT,
    EntityStateAttribute,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    BRIDGE_NAME,
    CONF_ADVERTISE_IP,
    CONF_FILTER,
    CONF_HOMEKIT_MODE,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    CONF_YAML_NAME,
    CONF_YAML_PORT,
    DEFAULT_CONFIG_FLOW_PORT,
    DEFAULT_PORT,
    DOMAIN,
    FIRST_BRIDGE_NAME,
    HOMEKIT_MODE_ACCESSORY,
    HOMEKIT_MODE_BRIDGE,
)
from .models import entry_is_accessory
from .rules import Rules
from .util import async_find_next_available_port, mdns_name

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

    # Version 2 entries have their entity options in Apple Home, and rules,
    # which older versions do not know
    VERSION = 2
    MINOR_VERSION = 1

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
        # A bridge added for the main one listens and announces as it does
        network = {
            key: bridge_input[key]
            for key in (CONF_IP_ADDRESS, CONF_ADVERTISE_IP)
            if key in bridge_input
        }
        return self._async_create_bridge(
            name, Rules.from_dict(bridge_input[CONF_RULES]), network
        )

    @callback
    def _async_create_bridge(
        self, name: str, rules: Rules, network: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_create_entry(
            title=name,
            data={
                CONF_NAME: name,
                CONF_PORT: async_find_next_available_port(
                    self.hass, DEFAULT_CONFIG_FLOW_PORT
                ),
                CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE,
                CONF_UNIQUE_LINKED_SENSORS: True,
                **(network or {}),
            },
            options={CONF_RULES: rules.as_dict()},
        )

    async def async_step_accessory(
        self, accessory_input: dict[str, Any]
    ) -> ConfigFlowResult:
        """Pair a single entity on its own."""
        entity_id = accessory_input[CONF_ENTITY_ID]
        # It can go while a repair about it is open
        if (state := self.hass.states.get(entity_id)) is None:
            return self.async_abort(reason="not_found")
        port = async_find_next_available_port(self.hass, DEFAULT_CONFIG_FLOW_PORT)
        title = state.attributes.get(EntityStateAttribute.FRIENDLY_NAME) or entity_id
        # A name in another script has no character mDNS takes
        name = self._async_available_name(
            title if mdns_name(title).strip() else entity_id
        )

        entry_data = {
            CONF_PORT: port,
            CONF_NAME: name,
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            # One from a bridge links the sensors as it did there
            CONF_UNIQUE_LINKED_SENSORS: accessory_input.get(
                CONF_UNIQUE_LINKED_SENSORS, True
            ),
            CONF_FILTER: _make_entity_filter(include_entities=[entity_id]),
        }
        return self.async_create_entry(title=title, data=entry_data)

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
            # Entries from before the migration, disabled since, have no data
            entry.data.get(CONF_NAME, BRIDGE_NAME)
            for entry in self._async_current_entries(include_ignore=False)
        }

    @callback
    def _async_available_name(self, requested_name: str) -> str:
        """Return an available for the bridge."""
        current_names = self._async_current_names()
        valid_mdns_name = mdns_name(requested_name)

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
            # Entries from before the migration, disabled since, have no data
            entry.data.get(CONF_NAME, BRIDGE_NAME) == name
            or entry.data.get(CONF_PORT, DEFAULT_PORT) == port
            for entry in self._async_current_entries(include_ignore=False)
        )
