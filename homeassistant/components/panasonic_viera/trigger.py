"""Triggers for Panasonic Viera TVs."""

from functools import partial
from typing import TYPE_CHECKING, Any, override

import probatio

from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID, CONF_OPTIONS
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.trigger import (
    PluggableAction,
    Trigger,
    TriggerActionRunner,
    TriggerConfig,
    TriggerNotTriggeredReporter,
)
from homeassistant.helpers.typing import ConfigType

from . import turn_on_trigger_key
from .const import DOMAIN

_CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_OPTIONS): probatio.All(
            {
                probatio.Optional(ATTR_DEVICE_ID): probatio.All(
                    probatio.EnsureList(), [cv.string]
                ),
                probatio.Optional(ATTR_ENTITY_ID): cv.entity_ids,
            },
            probatio.AtLeastOne(ATTR_DEVICE_ID, ATTR_ENTITY_ID),
        )
    }
)


@callback
def _async_tv_device(hass: HomeAssistant, device_id: str) -> dr.AnyDeviceEntry | None:
    """Return the device if a Panasonic Viera config entry owns it."""
    device, entry = dr.async_get_device_and_config_entry_for_domain(
        hass, device_id, domain=DOMAIN
    )
    return device if entry is not None else None


@callback
def _async_entity_device_id(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the device of a Panasonic Viera entity, or None."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.platform != DOMAIN:
        return None
    return entry.device_id


class TurnOnTrigger(Trigger):
    """Trigger when a TV is requested to turn on.

    Home Assistant runs the attached automations instead of sending the power
    key to the TV, so they can turn it on by other means, like a Wake-on-LAN
    packet.
    """

    @classmethod
    @override
    async def async_validate_config(
        cls, hass: HomeAssistant, config: ConfigType
    ) -> ConfigType:
        """Validate config."""
        config = _CONFIG_SCHEMA(config)
        options = config[CONF_OPTIONS]
        device_ids: set[str] = set(options.get(ATTR_DEVICE_ID, []))
        for entity_id in options.get(ATTR_ENTITY_ID, []):
            device_id = _async_entity_device_id(hass, entity_id)
            if device_id is None:
                raise probatio.Invalid(
                    f"Entity {entity_id} is not a Panasonic Viera TV"
                )
            device_ids.add(device_id)
        for device_id in device_ids:
            if _async_tv_device(hass, device_id) is None:
                raise probatio.Invalid(
                    f"Device {device_id} is not a Panasonic Viera TV"
                )

        return config

    def __init__(self, hass: HomeAssistant, config: TriggerConfig) -> None:
        """Initialize the trigger."""
        super().__init__(hass, config)
        if TYPE_CHECKING:
            assert config.options is not None
        self._options: dict[str, Any] = config.options

    @override
    async def async_attach_runner(
        self,
        run_action: TriggerActionRunner,
        did_not_trigger: TriggerNotTriggeredReporter | None = None,
    ) -> CALLBACK_TYPE:
        """Attach the trigger to an action runner."""
        device_ids: set[str] = set(self._options.get(ATTR_DEVICE_ID, []))
        device_ids.update(
            device_id
            for entity_id in self._options.get(ATTR_ENTITY_ID, [])
            if (device_id := _async_entity_device_id(self._hass, entity_id)) is not None
        )

        async def async_run(
            description: str,
            variables: dict[str, Any],
            context: Context | None = None,
        ) -> None:
            """Run the action and wait for it, so turning on waits as well."""
            await run_action(variables, description, context)

        # The TV is registered under the id of its own device, which may differ
        # from a selected id: a device the TV was split from resolves to the TV's
        # device, and several selections may name the same TV. A device removed
        # since the automation was validated is skipped.
        devices = {
            device.id: device
            for device_id in device_ids
            if (device := _async_tv_device(self._hass, device_id)) is not None
        }
        unsubscribes = [
            PluggableAction.async_attach_trigger(
                self._hass,
                turn_on_trigger_key(device_id),
                partial(
                    async_run,
                    f"turn on requested for {device.name_by_user or device.name}",
                ),
                {ATTR_DEVICE_ID: device_id},
            )
            for device_id, device in devices.items()
        ]

        @callback
        def async_remove() -> None:
            """Detach from the TVs."""
            for unsubscribe in unsubscribes:
                unsubscribe()

        return async_remove


TRIGGERS: dict[str, type[Trigger]] = {
    "turn_on": TurnOnTrigger,
}


async def async_get_triggers(hass: HomeAssistant) -> dict[str, type[Trigger]]:
    """Return the triggers for Panasonic Viera."""
    return TRIGGERS
