"""Config flow for proximity."""

from typing import Any, cast, override

import probatio

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.person import DOMAIN as PERSON_DOMAIN
from homeassistant.components.zone import DOMAIN as ZONE_DOMAIN
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ZONE, UnitOfSpeed
from homeassistant.core import State, callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
)
from homeassistant.helpers.typing import VolDictType
from homeassistant.util import slugify

from .const import (
    CONF_IGNORED_ZONES,
    CONF_MIN_SPEED,
    CONF_TRACKED_ENTITIES,
    DEFAULT_MIN_SPEED,
    DEFAULT_PROXIMITY_ZONE,
    DOMAIN,
)
from .coordinator import ProximityConfigEntry

RESULT_SUCCESS = "success"


def _base_schema(user_input: dict[str, Any]) -> VolDictType:
    return {
        probatio.Required(
            CONF_TRACKED_ENTITIES, default=user_input.get(CONF_TRACKED_ENTITIES, [])
        ): EntitySelector(
            EntitySelectorConfig(
                domain=[DEVICE_TRACKER_DOMAIN, PERSON_DOMAIN], multiple=True
            ),
        ),
        probatio.Optional(
            CONF_IGNORED_ZONES, default=user_input.get(CONF_IGNORED_ZONES, [])
        ): EntitySelector(
            EntitySelectorConfig(domain=ZONE_DOMAIN, multiple=True),
        ),
        probatio.Required(
            CONF_MIN_SPEED,
            default=user_input.get(CONF_MIN_SPEED, DEFAULT_MIN_SPEED),
        ): NumberSelector(
            NumberSelectorConfig(
                min=0.1,
                max=10.0,
                step=0.1,
                unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
            ),
        ),
    }


class ProximityConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a proximity config flow."""

    VERSION = 2
    MINOR_VERSION = 2

    def _user_form_schema(
        self, user_input: dict[str, Any] | None = None
    ) -> probatio.Schema:
        if user_input is None:
            user_input = {}
        return probatio.Schema(
            {
                probatio.Required(
                    CONF_ZONE,
                    default=user_input.get(
                        CONF_ZONE, f"{ZONE_DOMAIN}.{DEFAULT_PROXIMITY_ZONE}"
                    ),
                ): EntitySelector(
                    EntitySelectorConfig(domain=ZONE_DOMAIN),
                ),
                **_base_schema(user_input),
            }
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: ProximityConfigEntry,
    ) -> ProximityOptionsFlow:
        """Get the options flow for this handler."""
        return ProximityOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        if user_input is not None:
            # min_speed is a tuning value, not part of the entry's identity, and
            # entries created before it existed do not have it.
            self._async_abort_entries_match(
                {k: v for k, v in user_input.items() if k != CONF_MIN_SPEED}
            )

            title = cast(State, self.hass.states.get(user_input[CONF_ZONE])).name

            slugified_existing_entry_titles = [
                slugify(e.title) for e in self._async_current_entries()
            ]

            possible_title = title
            tries = 1
            while slugify(possible_title) in slugified_existing_entry_titles:
                tries += 1
                possible_title = f"{title} {tries}"

            return self.async_create_entry(
                title=possible_title, data={}, options=user_input
            )

        return self.async_show_form(
            step_id="user",
            data_schema=self._user_form_schema(user_input),
        )


class ProximityOptionsFlow(OptionsFlowWithReload):
    """Handle a option flow."""

    def _user_form_schema(self, user_input: dict[str, Any]) -> probatio.Schema:
        return probatio.Schema(_base_schema(user_input))

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle options flow."""
        if user_input is not None:
            return self.async_create_entry(
                data={**self.config_entry.options, **user_input}
            )

        return self.async_show_form(
            step_id="init",
            data_schema=self._user_form_schema(dict(self.config_entry.options)),
        )
