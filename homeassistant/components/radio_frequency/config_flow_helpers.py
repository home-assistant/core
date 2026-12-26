"""Config flow helpers for integrations that consume radio frequency transmitters."""

from abc import ABCMeta, abstractmethod
from collections.abc import Mapping
from typing import Any, override

import probatio
from rf_protocols import RadioFrequencyCommand

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from .const import DOMAIN
from .helpers import async_get_transmitters


class RadioFrequencyConsumerConfigFlow(ConfigFlow, metaclass=ABCMeta):
    """Base config flow for integrations that consume radio frequency entities.

    Subclasses need the `no_transmitters`, `no_compatible_transmitters` and
    `already_configured` abort translations, and the `reconfigure` step
    translations.
    """

    RF_TRANSMITTER_KEY: str

    @abstractmethod
    async def _async_rf_sample_command(self) -> RadioFrequencyCommand:
        """Return a command of the device, to find the transmitters that can send it."""

    @abstractmethod
    async def _async_rf_entry_title(self, user_input: dict[str, Any]) -> str:
        """Return the title of a new entry."""

    @callback
    def _async_rf_schema(self, transmitters: list[str]) -> probatio.Schema:
        """Return the schema of the user step."""
        return probatio.Schema(self._async_rf_entity_fields(transmitters))

    @callback
    def _async_rf_match_dict(self, user_input: dict[str, Any]) -> dict[str, Any]:
        """Return the data an entry must also match to count as a duplicate."""
        return {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        transmitters = await self._async_get_rf_transmitters()

        # The transmitter may be gone or renamed since the form was shown.
        if (
            user_input is not None
            and user_input[self.RF_TRANSMITTER_KEY] in transmitters
        ):
            self._async_abort_rf_entities_match(
                user_input, self._async_rf_match_dict(user_input)
            )
            return self.async_create_entry(
                title=await self._async_rf_entry_title(user_input),
                data=user_input,
            )

        return self.async_show_form(
            step_id="user", data_schema=self._async_rf_schema(transmitters)
        )

    @callback
    def _async_rf_reconfigure_schema(self, transmitters: list[str]) -> probatio.Schema:
        """Return the schema of the reconfigure step."""
        return probatio.Schema(self._async_rf_entity_fields(transmitters))

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the entry."""
        entry = self._get_reconfigure_entry()
        transmitters = await self._async_get_rf_transmitters()
        schema = self._async_rf_reconfigure_schema(transmitters)

        # The transmitter may be gone or renamed since the form was shown.
        if (
            user_input is not None
            and user_input[self.RF_TRANSMITTER_KEY] in transmitters
        ):
            # Keep the data the form does not show, and drop cleared optional fields.
            data = {
                key: value
                for key, value in entry.data.items()
                if key not in schema.schema
            } | user_input
            self._async_abort_rf_entities_match(data, self._async_rf_match_dict(data))
            return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, entry.data),
        )

    @callback
    def _async_rf_entity_fields(
        self, transmitters: list[str]
    ) -> dict[probatio.Marker, EntitySelector]:
        """Return the schema fields to select the radio frequency entities."""
        return {
            probatio.Required(self.RF_TRANSMITTER_KEY): EntitySelector(
                EntitySelectorConfig(domain=DOMAIN, include_entities=transmitters)
            ),
        }

    async def _async_get_rf_transmitters(self) -> list[str]:
        """Return the transmitters that can send the device commands.

        Aborts the flow if there are none.
        """
        command = await self._async_rf_sample_command()
        try:
            transmitters = async_get_transmitters(
                self.hass, command.frequency, command.modulation
            )
        except HomeAssistantError as err:
            raise AbortFlow("no_transmitters") from err

        if not transmitters:
            raise AbortFlow(
                "no_compatible_transmitters",
                description_placeholders={
                    "frequency": f"{command.frequency / 1_000_000} MHz",
                    "modulation": command.modulation.name,
                },
            )
        return transmitters

    @callback
    def _async_abort_rf_entities_match(
        self,
        user_input: Mapping[str, Any],
        match_dict: dict[str, Any] | None = None,
    ) -> None:
        """Abort if an entry already uses the selected transmitter.

        The transmitter is matched together with `match_dict`.
        """
        self._async_abort_entries_match(
            {
                **(match_dict or {}),
                self.RF_TRANSMITTER_KEY: user_input[self.RF_TRANSMITTER_KEY],
            }
        )
