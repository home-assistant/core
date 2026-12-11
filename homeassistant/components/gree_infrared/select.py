"""Select platform for Gree IR integration — Gree AC options."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, override

from infrared_protocols.commands.gree_ac import YAP1F_SWING_POSITIONS, GreeAcFreshAir

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import GreeAcState, GreeIrConfigEntry
from .const import CONF_INFRARED_EMITTER_ENTITY_ID, CONF_INFRARED_RECEIVER_ENTITY_ID
from .entity import GreeIrEmitterEntity

PARALLEL_UPDATES = 1

_FRESH_AIR_TO_OPTION: dict[GreeAcFreshAir, str] = {
    GreeAcFreshAir.OFF: "off",
    GreeAcFreshAir.LEVEL_1: "level_1",
    GreeAcFreshAir.LEVEL_2: "level_2",
}
_OPTION_TO_FRESH_AIR: dict[str, GreeAcFreshAir] = {
    v: k for k, v in _FRESH_AIR_TO_OPTION.items()
}

VANE_AUTO = "auto"
VANE_OPTIONS = [VANE_AUTO, *(str(p) for p in YAP1F_SWING_POSITIONS)]
_ACTIVE_SWING_V_POSITIONS = (1, 7, 9, 11)

_HORIZONTAL_CODE_TO_OPTION: dict[int, str] = {
    0: "off",
    1: "auto",
    2: "max_left",
    3: "left",
    4: "middle",
    5: "right",
    6: "max_right",
    12: "wide_fixed",
    13: "wide_auto",
}
_OPTION_TO_HORIZONTAL_CODE: dict[str, int] = {
    v: k for k, v in _HORIZONTAL_CODE_TO_OPTION.items()
}
HORIZONTAL_POSITION_OPTIONS = list(_OPTION_TO_HORIZONTAL_CODE)
_ACTIVE_SWING_H_POSITIONS = (1, 13)

DISPLAY_TEMP_OPTIONS = ["off", "setpoint", "indoor", "outdoor"]
SCALE_OPTIONS = ["celsius", "fahrenheit"]


def _set_swing_v_position(option: str) -> dict[str, Any]:
    if option == VANE_AUTO:
        return {"swing_v_position": None}
    pos = int(option)
    return {"swing_v_position": pos, "swing_v": pos in _ACTIVE_SWING_V_POSITIONS}


def _set_swing_h_position(option: str) -> dict[str, Any]:
    code = _OPTION_TO_HORIZONTAL_CODE[option]
    return {"swing_h_position": code, "swing_h": code in _ACTIVE_SWING_H_POSITIONS}


@dataclass(frozen=True, kw_only=True)
class GreeAcSelectEntityDescription(SelectEntityDescription):
    """Describes a Gree AC select option carried by every state frame."""

    value_fn: Callable[[GreeAcState], str | None]
    set_value_fn: Callable[[str], dict[str, Any]]
    clear_received_fahrenheit: bool = False


_COMMON_SELECT_DESCRIPTIONS: tuple[GreeAcSelectEntityDescription, ...] = (
    GreeAcSelectEntityDescription(
        key="fresh_air",
        translation_key="fresh_air",
        entity_category=EntityCategory.CONFIG,
        options=list(_OPTION_TO_FRESH_AIR),
        value_fn=lambda state: _FRESH_AIR_TO_OPTION[state.fresh_air],
        set_value_fn=lambda option: {"fresh_air": _OPTION_TO_FRESH_AIR[option]},
    ),
)

_YAP1F_SELECT_DESCRIPTIONS: tuple[GreeAcSelectEntityDescription, ...] = (
    GreeAcSelectEntityDescription(
        key="swing_v_position",
        translation_key="swing_v_position",
        options=VANE_OPTIONS,
        value_fn=lambda state: (
            VANE_AUTO if state.swing_v_position is None else str(state.swing_v_position)
        ),
        set_value_fn=_set_swing_v_position,
    ),
    GreeAcSelectEntityDescription(
        key="swing_h_position",
        translation_key="swing_h_position",
        options=HORIZONTAL_POSITION_OPTIONS,
        value_fn=lambda state: _HORIZONTAL_CODE_TO_OPTION.get(state.swing_h_position),
        set_value_fn=_set_swing_h_position,
    ),
    GreeAcSelectEntityDescription(
        key="display_temp",
        translation_key="display_temp",
        entity_category=EntityCategory.CONFIG,
        options=DISPLAY_TEMP_OPTIONS,
        value_fn=lambda state: DISPLAY_TEMP_OPTIONS[state.display_temp],
        set_value_fn=lambda option: {
            "display_temp": DISPLAY_TEMP_OPTIONS.index(option)
        },
    ),
    GreeAcSelectEntityDescription(
        key="fahrenheit",
        translation_key="fahrenheit",
        entity_category=EntityCategory.CONFIG,
        options=SCALE_OPTIONS,
        value_fn=lambda state: "fahrenheit" if state.is_fahrenheit else "celsius",
        set_value_fn=lambda option: {"is_fahrenheit": option == "fahrenheit"},
        clear_received_fahrenheit=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Gree AC selects from a config entry."""
    descriptions = list(_COMMON_SELECT_DESCRIPTIONS)
    if entry.runtime_data.is_yap1f:
        descriptions.extend(_YAP1F_SELECT_DESCRIPTIONS)

    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            GreeAcSelectWithReceiver(
                entry, emitter_entity_id, receiver_entity_id, description
            )
            for description in descriptions
        )
    else:
        async_add_entities(
            GreeAcSelect(entry, emitter_entity_id, description)
            for description in descriptions
        )


class GreeAcSelect(GreeIrEmitterEntity, SelectEntity, RestoreEntity):
    """A Gree AC select option carried by every state frame."""

    _attr_assumed_state = True
    entity_description: GreeAcSelectEntityDescription

    def __init__(
        self,
        entry: GreeIrConfigEntry,
        emitter_entity_id: str,
        description: GreeAcSelectEntityDescription,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(entry, unique_id_suffix=description.key)
        self._infrared_emitter_entity_id = emitter_entity_id
        self.entity_description = description
        self._attr_current_option = description.value_fn(self._runtime_data.ac_state)

    @callback
    def _sync_from_runtime_data(self) -> None:
        """Sync current option from shared runtime ac_state."""
        self._attr_current_option = self.entity_description.value_fn(
            self._runtime_data.ac_state
        )
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed option across restarts."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime_data.register_listener(self._sync_from_runtime_data)
        )
        self.async_on_remove(self._runtime_data.register_sender(self))

        last_state = await self.async_get_last_state()
        if (
            last_state is not None
            and last_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and last_state.state in self.options
        ):
            self._attr_current_option = last_state.state
            changes = self.entity_description.set_value_fn(last_state.state)
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, **changes
            )

    @override
    async def async_select_option(self, option: str) -> None:
        """Send a frame carrying the selected option."""
        changes = self.entity_description.set_value_fn(option)
        await self._runtime_data.async_send_changes(
            self,
            changes,
            clear_received_fahrenheit=self.entity_description.clear_received_fahrenheit,
        )


class GreeAcSelectWithReceiver(GreeAcSelect, InfraredReceiverConsumerEntity):
    """A Gree AC select that also tracks a configured infrared receiver."""

    def __init__(
        self,
        entry: GreeIrConfigEntry,
        emitter_entity_id: str,
        receiver_entity_id: str,
        description: GreeAcSelectEntityDescription,
    ) -> None:
        """Initialize the select entity with a receiver."""
        super().__init__(entry, emitter_entity_id, description)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update state from a physical remote signal."""
        return self._runtime_data.apply_received_signal(signal)
