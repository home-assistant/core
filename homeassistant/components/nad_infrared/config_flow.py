"""Config flow for NAD Infrared integration."""

from typing import Any, override

import probatio

from homeassistant.components.infrared import InfraredConsumerConfigFlow
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback

from .const import (
    CONF_DEVICE_TYPE,
    CONF_INFRARED_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DEVICE_NAMES,
    DOMAIN,
    NADDeviceType,
)

# Device types whose media player can follow the device's own remote through an
# infrared receiver. A tuner has no media player, so it has nothing to follow.
INFRARED_RECEIVER_DEVICE_TYPES: frozenset[NADDeviceType] = frozenset(
    {
        NADDeviceType.RECEIVER,
        NADDeviceType.AMPLIFIER,
        NADDeviceType.CD_PLAYER,
        NADDeviceType.CASSETTE_DECK,
    }
)


class NadIrConfigFlow(InfraredConsumerConfigFlow, domain=DOMAIN):
    """Handle config flow for NAD Infrared."""

    VERSION = 1
    INFRARED_EMITTER_KEY = CONF_INFRARED_ENTITY_ID
    INFRARED_RECEIVER_KEY = CONF_INFRARED_RECEIVER_ENTITY_ID

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle device type selection."""
        self._async_abort_if_no_infrared_emitters()

        return self.async_show_menu(
            step_id="user",
            menu_options=[device_type.value for device_type in NADDeviceType],
        )

    async def async_step_receiver(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle receiver emitter selection."""
        return await self._async_step_device(NADDeviceType.RECEIVER, user_input)

    async def async_step_amplifier(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle amplifier emitter selection."""
        return await self._async_step_device(NADDeviceType.AMPLIFIER, user_input)

    async def async_step_tuner(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle tuner emitter selection."""
        return await self._async_step_device(NADDeviceType.TUNER, user_input)

    async def async_step_cd_player(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle CD player emitter selection."""
        return await self._async_step_device(NADDeviceType.CD_PLAYER, user_input)

    async def async_step_cassette_deck(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle cassette deck emitter selection."""
        return await self._async_step_device(NADDeviceType.CASSETTE_DECK, user_input)

    async def _async_step_device(
        self, device_type: NADDeviceType, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Select the emitter for a device type and create the entry."""
        if user_input is not None:
            data = {CONF_DEVICE_TYPE: device_type, **user_input}
            self._async_abort_infrared_entities_match(
                data, self._async_infrared_match_dict(data)
            )
            return self.async_create_entry(
                title=await self._async_infrared_entry_title(data), data=data
            )

        return self.async_show_form(
            step_id=device_type.value,
            data_schema=self._async_device_schema(device_type),
        )

    @callback
    def _async_device_schema(self, device_type: NADDeviceType) -> probatio.Schema:
        """Return the infrared entity fields, with a receiver where it is used."""
        fields = self._async_infrared_entity_fields()
        if device_type not in INFRARED_RECEIVER_DEVICE_TYPES:
            fields = {
                key: value
                for key, value in fields.items()
                if key != CONF_INFRARED_RECEIVER_ENTITY_ID
            }
        return probatio.Schema(fields)

    @override
    @callback
    def _async_infrared_reconfigure_schema(self) -> probatio.Schema:
        """Return the schema of the reconfigure step for the entry's device type."""
        return self._async_device_schema(
            self._get_reconfigure_entry().data[CONF_DEVICE_TYPE]
        )

    @override
    @callback
    def _async_infrared_match_dict(self, user_input: dict[str, Any]) -> dict[str, Any]:
        """Return the device type, so each device type can use the same emitter."""
        return {CONF_DEVICE_TYPE: user_input[CONF_DEVICE_TYPE]}

    @override
    async def _async_infrared_entry_title(self, user_input: dict[str, Any]) -> str:
        """Return the title of a new entry."""
        return DEVICE_NAMES[user_input[CONF_DEVICE_TYPE]]
