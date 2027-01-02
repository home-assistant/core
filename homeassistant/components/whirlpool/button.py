"""Button platform for the Whirlpool Appliances integration."""

from typing import override

from whirlpool.microwave import Microwave, MicrowaveCavityState
from whirlpool.oven import (
    Cavity as OvenCavity,
    KitchenTimerOperations,
    KitchenTimerState,
    Oven,
)

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN, NumberEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .const import DOMAIN
from .entity import WhirlpoolEntity, WhirlpoolOvenEntity

PARALLEL_UPDATES = 1

# Cavity states where Stop can cancel a cycle that is already underway.
_STOPPABLE_CAVITY_STATES = frozenset(
    {
        MicrowaveCavityState.Cooking,
        MicrowaveCavityState.Paused,
        MicrowaveCavityState.Preheating,
        MicrowaveCavityState.PreheatReached,
        MicrowaveCavityState.DelayedStart,
    }
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button platform."""
    appliances_manager = config_entry.runtime_data
    async_add_entities(
        [
            *(
                WhirlpoolOvenStopButton(oven, cavity)
                for oven in appliances_manager.ovens
                for cavity in (OvenCavity.Upper, OvenCavity.Lower)
                if oven.get_oven_cavity_exists(cavity)
            ),
            *(
                WhirlpoolMicrowaveStopButton(microwave)
                for microwave in appliances_manager.microwaves
            ),
            *(
                WhirlpoolMicrowaveKitchenTimerStartButton(microwave)
                for microwave in appliances_manager.microwaves
                if microwave.get_kitchen_timer().get_state() is not None
            ),
            *(
                WhirlpoolMicrowaveKitchenTimerCancelButton(microwave)
                for microwave in appliances_manager.microwaves
                if microwave.get_kitchen_timer().get_state() is not None
            ),
        ]
    )


class WhirlpoolOvenStopButton(WhirlpoolOvenEntity, ButtonEntity):
    """Button to stop the current cook in an oven cavity."""

    _appliance: Oven

    def __init__(self, appliance: Oven, cavity: OvenCavity) -> None:
        """Initialize the oven stop button."""
        super().__init__(appliance, cavity, "oven_stop", "-stop")

    @override
    async def async_press(self) -> None:
        """Stop cooking."""
        WhirlpoolOvenStopButton._check_service_request(
            await self._appliance.stop_cook(self.cavity)
        )


class WhirlpoolMicrowaveStopButton(WhirlpoolEntity, ButtonEntity):
    """Button to stop the current microwave cook."""

    _appliance: Microwave
    _attr_translation_key = "microwave_stop"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave stop button."""
        super().__init__(appliance, unique_id_suffix="-stop")

    @override
    async def async_press(self) -> None:
        """Stop cooking."""
        state = self._appliance.get_cavity_state()
        if state is not None and state not in _STOPPABLE_CAVITY_STATES:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="nothing_to_stop",
            )
        WhirlpoolMicrowaveStopButton._check_service_request(
            await self._appliance.stop_cook()
        )


class WhirlpoolMicrowaveKitchenTimerStartButton(WhirlpoolEntity, ButtonEntity):
    """Button to start the microwave kitchen timer."""

    _appliance: Microwave
    _attr_translation_key = "microwave_kitchen_timer_start"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the kitchen timer start button."""
        super().__init__(appliance, unique_id_suffix="-kitchen_timer_start")

    @override
    async def async_press(self) -> None:
        """Start the kitchen timer for the duration selected on the number entity."""
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "number", DOMAIN, f"{self._appliance.said}-kitchen_timer"
        )
        number_entity = (
            self.hass.data[NUMBER_DOMAIN].get_entity(entity_id) if entity_id else None
        )
        if (
            not isinstance(number_entity, NumberEntity)
            or (duration := number_entity.native_value) is None
            or duration < 1
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value_set",
            )
        duration = int(duration)
        WhirlpoolMicrowaveKitchenTimerStartButton._check_service_request(
            await self._appliance.get_kitchen_timer().set_timer(
                duration, KitchenTimerOperations.Start
            )
        )


class WhirlpoolMicrowaveKitchenTimerCancelButton(WhirlpoolEntity, ButtonEntity):
    """Button to cancel the microwave kitchen timer."""

    _appliance: Microwave
    _attr_translation_key = "microwave_kitchen_timer_cancel"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the kitchen timer cancel button."""
        super().__init__(appliance, unique_id_suffix="-kitchen_timer_cancel")

    @override
    async def async_press(self) -> None:
        """Cancel the kitchen timer."""
        timer_state = self._appliance.get_kitchen_timer().get_state()
        if timer_state is not None and timer_state is not KitchenTimerState.Running:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="kitchen_timer_not_running",
            )
        WhirlpoolMicrowaveKitchenTimerCancelButton._check_service_request(
            await self._appliance.get_kitchen_timer().cancel_timer()
        )
