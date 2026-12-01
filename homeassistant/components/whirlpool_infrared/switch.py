"""Switch platform for the Whirlpool Infrared integration."""

from dataclasses import replace
from typing import Any, override

from infrared_protocols.commands.whirlpool_wlp import WhirlpoolWlpCommand

from homeassistant.components.infrared import (
    InfraredEmitterConsumerEntity,
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import WhirlpoolIrConfigEntry
from .const import CONF_INFRARED_EMITTER_ENTITY_ID, CONF_INFRARED_RECEIVER_ENTITY_ID
from .entity import WhirlpoolIrEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WhirlpoolIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Whirlpool IR switches from a config entry."""
    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            [
                WhirlpoolDisplaySwitchWithReceiver(
                    entry, emitter_entity_id, receiver_entity_id
                )
            ]
        )
    else:
        async_add_entities([WhirlpoolDisplaySwitch(entry, emitter_entity_id)])


class WhirlpoolDisplaySwitch(
    WhirlpoolIrEntity, InfraredEmitterConsumerEntity, SwitchEntity, RestoreEntity
):
    """Switch controlling the AC display LED (DIM)."""

    _attr_translation_key = "panel_light"
    _attr_assumed_state = True

    def __init__(self, entry: WhirlpoolIrConfigEntry, emitter_entity_id: str) -> None:
        """Initialize the display LED switch."""
        super().__init__(entry, unique_id_suffix="panel_light")
        self._infrared_emitter_entity_id = emitter_entity_id
        self._attr_is_on = self._runtime_data.ac_state.display

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed display LED state."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            self._attr_is_on = last_state.state == STATE_ON
        self._runtime_data.ac_state = replace(
            self._runtime_data.ac_state, display=bool(self._attr_is_on)
        )

    async def _async_set_display(self, is_on: bool) -> None:
        """Transmit updated frame with the display LED flag toggled."""
        async with self._runtime_data.send_lock:
            await self._send_command(
                replace(self._runtime_data.ac_state, display=is_on).to_command()
            )
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, display=is_on
            )
        self._attr_is_on = is_on
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn display LED on."""
        await self._async_set_display(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn display LED off."""
        await self._async_set_display(False)


class WhirlpoolDisplaySwitchWithReceiver(
    WhirlpoolDisplaySwitch, InfraredReceiverConsumerEntity
):
    """Display LED switch synced with a paired infrared receiver."""

    def __init__(
        self,
        entry: WhirlpoolIrConfigEntry,
        emitter_entity_id: str,
        receiver_entity_id: str,
    ) -> None:
        """Initialize display switch with a receiver."""
        super().__init__(entry, emitter_entity_id)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> None:
        """Sync display state from physical remote captures."""
        command = WhirlpoolWlpCommand.from_raw_timings(signal.timings)
        if command is None or not self._runtime_data.apply_received_command(command):
            return
        self._attr_is_on = self._runtime_data.ac_state.display
        self.async_write_ha_state()
