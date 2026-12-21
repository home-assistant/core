"""Select platform for Gree IR integration — Gree AC options."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Self, override

from infrared_protocols.commands.gree_ac import (
    GreeAcFreshAir,
    GreeYap1fHorizontalSwing,
    GreeYap1fVerticalSwing,
)

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
)
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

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
VANE_OPTIONS = [VANE_AUTO, *(str(int(p)) for p in GreeYap1fVerticalSwing)]
_ACTIVE_SWING_V_POSITIONS = (
    GreeYap1fVerticalSwing.FULL_SWING,
    GreeYap1fVerticalSwing.LOW_SWING,
    GreeYap1fVerticalSwing.MIDDLE_SWING,
    GreeYap1fVerticalSwing.HIGH_SWING,
)

_HORIZONTAL_CODE_TO_OPTION: dict[GreeYap1fHorizontalSwing, str] = {
    GreeYap1fHorizontalSwing.STOP: "off",
    GreeYap1fHorizontalSwing.FULL_SWING: "auto",
    GreeYap1fHorizontalSwing.MAX_LEFT: "max_left",
    GreeYap1fHorizontalSwing.LEFT: "left",
    GreeYap1fHorizontalSwing.MIDDLE: "middle",
    GreeYap1fHorizontalSwing.RIGHT: "right",
    GreeYap1fHorizontalSwing.MAX_RIGHT: "max_right",
    GreeYap1fHorizontalSwing.POSITION_12: "wide_fixed",
    GreeYap1fHorizontalSwing.SWING_13: "wide_auto",
}
_OPTION_TO_HORIZONTAL_CODE: dict[str, GreeYap1fHorizontalSwing] = {
    v: k for k, v in _HORIZONTAL_CODE_TO_OPTION.items()
}
HORIZONTAL_POSITION_OPTIONS = list(_OPTION_TO_HORIZONTAL_CODE)
_ACTIVE_SWING_H_POSITIONS = (
    GreeYap1fHorizontalSwing.FULL_SWING,
    GreeYap1fHorizontalSwing.SWING_13,
)

SCALE_OPTIONS = ["celsius", "fahrenheit"]


def _set_swing_v_position(option: str) -> dict[str, Any]:
    if option == VANE_AUTO:
        return {"swing_v_position": None}
    pos = GreeYap1fVerticalSwing(int(option))
    return {"swing_v_position": pos, "swing_v": pos in _ACTIVE_SWING_V_POSITIONS}


def _restore_swing_v_position(option: str) -> dict[str, Any]:
    return {
        "swing_v_position": (
            None if option == VANE_AUTO else GreeYap1fVerticalSwing(int(option))
        )
    }


def _set_swing_h_position(option: str) -> dict[str, Any]:
    code = _OPTION_TO_HORIZONTAL_CODE[option]
    return {"swing_h_position": code, "swing_h": code in _ACTIVE_SWING_H_POSITIONS}


def _restore_swing_h_position(option: str) -> dict[str, Any]:
    return {"swing_h_position": _OPTION_TO_HORIZONTAL_CODE[option]}


@dataclass(kw_only=True)
class _GreeAcSelectExtraStoredData(ExtraStoredData):
    """Extra data restored alongside vane position selects."""

    swing_active: bool | None = None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the select extra data."""
        return {"swing_active": self.swing_active}

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize stored data from a dict."""
        swing_active = restored.get("swing_active")
        if swing_active is not None and not isinstance(swing_active, bool):
            return None
        return cls(swing_active=swing_active)


@dataclass(frozen=True, kw_only=True)
class GreeAcSelectEntityDescription(SelectEntityDescription):
    """Describes a Gree AC select option carried by every state frame."""

    value_fn: Callable[[GreeAcState], str | None]
    set_value_fn: Callable[[str], dict[str, Any]]
    restore_value_fn: Callable[[str], dict[str, Any]] | None = None
    swing_field: str | None = None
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
            VANE_AUTO
            if state.swing_v_position is None
            else str(int(state.swing_v_position))
        ),
        set_value_fn=_set_swing_v_position,
        restore_value_fn=_restore_swing_v_position,
        swing_field="swing_v",
    ),
    GreeAcSelectEntityDescription(
        key="swing_h_position",
        translation_key="swing_h_position",
        options=HORIZONTAL_POSITION_OPTIONS,
        value_fn=lambda state: _HORIZONTAL_CODE_TO_OPTION.get(state.swing_h_position),
        set_value_fn=_set_swing_h_position,
        restore_value_fn=_restore_swing_h_position,
        swing_field="swing_h",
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

    @property
    @override
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """Return extra data to be restored alongside vane position selects."""
        if (swing_field := self.entity_description.swing_field) is None:
            return None
        return _GreeAcSelectExtraStoredData(
            swing_active=bool(getattr(self._runtime_data.ac_state, swing_field))
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed option across restarts."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime_data.register_listener(self._sync_from_runtime_data)
        )

        last_state = await self.async_get_last_state()
        if (
            not self._runtime_data.has_live_state
            and last_state is not None
            and last_state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            and last_state.state in self.options
        ):
            restore_fn = (
                self.entity_description.restore_value_fn
                or self.entity_description.set_value_fn
            )
            changes = restore_fn(last_state.state)
            if (
                (swing_field := self.entity_description.swing_field) is not None
                and (last_extra := await self.async_get_last_extra_data()) is not None
                and (
                    restored_extra := _GreeAcSelectExtraStoredData.from_dict(
                        last_extra.as_dict()
                    )
                )
                is not None
                and restored_extra.swing_active is not None
            ):
                changes[swing_field] = restored_extra.swing_active
            filtered_changes = {
                field: value
                for field, value in changes.items()
                if field not in self._runtime_data.restored_climate_fields
            }
            if filtered_changes and not self._runtime_data.has_live_state:
                self._runtime_data.ac_state = replace(
                    self._runtime_data.ac_state, **filtered_changes
                )
        self._attr_current_option = self.entity_description.value_fn(
            self._runtime_data.ac_state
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
