"""Select platform for the Whirlpool Infrared integration."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import override

from infrared_protocols.commands.whirlpool_wlp import WhirlpoolWlpCommand

from homeassistant.components.infrared import (
    InfraredEmitterConsumerEntity,
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import WhirlpoolAcState, WhirlpoolIrConfigEntry
from .const import (
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    CONVERT_OPTIONS,
    LIB_CONVERT_TO_OPTION,
    LIB_SWING_TO_OPTION,
    SWING_POSITION_OPTIONS,
)
from .entity import WhirlpoolIrEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class WhirlpoolSelectDescription(SelectEntityDescription):
    """Describes a Whirlpool WLP select control."""

    value_fn: Callable[[WhirlpoolAcState], str]
    set_value_fn: Callable[[WhirlpoolAcState, str], WhirlpoolAcState]


SELECT_DESCRIPTIONS: tuple[WhirlpoolSelectDescription, ...] = (
    WhirlpoolSelectDescription(
        key="convert",
        translation_key="convert",
        options=list(CONVERT_OPTIONS),
        value_fn=lambda state: LIB_CONVERT_TO_OPTION[state.convert],
        set_value_fn=lambda state, option: replace(
            state, convert=CONVERT_OPTIONS[option]
        ),
    ),
    WhirlpoolSelectDescription(
        key="swing_position",
        translation_key="swing_position",
        options=list(SWING_POSITION_OPTIONS),
        value_fn=lambda state: LIB_SWING_TO_OPTION[state.swing_v],
        set_value_fn=lambda state, option: replace(
            state, swing_v=SWING_POSITION_OPTIONS[option]
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WhirlpoolIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Whirlpool IR select entities from a config entry."""
    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            WhirlpoolSelectWithReceiver(
                entry, emitter_entity_id, receiver_entity_id, description
            )
            for description in SELECT_DESCRIPTIONS
        )
    else:
        async_add_entities(
            WhirlpoolSelect(entry, emitter_entity_id, description)
            for description in SELECT_DESCRIPTIONS
        )


class WhirlpoolSelect(
    WhirlpoolIrEntity, InfraredEmitterConsumerEntity, SelectEntity, RestoreEntity
):
    """Select control backed by shared Whirlpool WLP frame state."""

    _attr_assumed_state = True
    entity_description: WhirlpoolSelectDescription

    def __init__(
        self,
        entry: WhirlpoolIrConfigEntry,
        emitter_entity_id: str,
        description: WhirlpoolSelectDescription,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(entry, unique_id_suffix=description.key)
        self._infrared_emitter_entity_id = emitter_entity_id
        self.entity_description = description
        self._attr_current_option = description.value_fn(self._runtime_data.ac_state)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last assumed option."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            last_state is not None
            and last_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and last_state.state in self.options
        ):
            self._attr_current_option = last_state.state
        if self._attr_current_option is not None:
            self._runtime_data.ac_state = self.entity_description.set_value_fn(
                self._runtime_data.ac_state, self._attr_current_option
            )
        self.async_on_remove(
            self._runtime_data.async_add_listener(self._sync_from_runtime)
        )

    @callback
    def _sync_from_runtime(self) -> None:
        """Sync select option if updated via climate entity."""
        option = self.entity_description.value_fn(self._runtime_data.ac_state)
        if self._attr_current_option != option:
            self._attr_current_option = option
            self.async_write_ha_state()

    @override
    async def async_select_option(self, option: str) -> None:
        """Select a new option and transmit updated IR state."""
        async with self._runtime_data.send_lock:
            await self._send_command(
                self.entity_description.set_value_fn(
                    self._runtime_data.ac_state, option
                ).to_command()
            )
            self._runtime_data.ac_state = self.entity_description.set_value_fn(
                self._runtime_data.ac_state, option
            )
        self._attr_current_option = option
        self.async_write_ha_state()
        self._runtime_data.async_notify_listeners()


class WhirlpoolSelectWithReceiver(WhirlpoolSelect, InfraredReceiverConsumerEntity):
    """Whirlpool select entity synced with a paired infrared receiver."""

    def __init__(
        self,
        entry: WhirlpoolIrConfigEntry,
        emitter_entity_id: str,
        receiver_entity_id: str,
        description: WhirlpoolSelectDescription,
    ) -> None:
        """Initialize select entity with a receiver."""
        super().__init__(entry, emitter_entity_id, description)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> None:
        """Update current option when the physical remote sends a signal."""
        command = WhirlpoolWlpCommand.from_raw_timings(signal.timings)
        if command is None or not self._runtime_data.apply_received_command(command):
            return
        self._attr_current_option = self.entity_description.value_fn(
            self._runtime_data.ac_state
        )
        self.async_write_ha_state()
