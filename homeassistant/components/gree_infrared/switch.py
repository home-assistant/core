"""Switch platform for Gree IR integration — Gree AC features."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, override

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverConsumerEntity,
    async_subscribe_receiver,
)
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import (
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import RestoreEntity

from . import GreeAcState, GreeIrConfigEntry
from .const import (
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DOMAIN,
    ECONO_ALLOWED_MODES,
    LIB_MODE_TO_HA,
    SLEEP_BLOCKED_HVAC_MODES,
)
from .entity import GreeIrEmitterEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class GreeAcSwitchEntityDescription(SwitchEntityDescription):
    """Describes a Gree AC feature carried as one flag of every state frame."""

    value_fn: Callable[[GreeAcState], bool]
    set_value_fn: Callable[[GreeAcState, bool], dict[str, Any]]
    available_fn: Callable[[GreeAcState], bool] = lambda _state: True
    unavailable_key: str | None = None


_COMMON_SWITCH_DESCRIPTIONS: tuple[GreeAcSwitchEntityDescription, ...] = (
    GreeAcSwitchEntityDescription(
        key="turbo",
        translation_key="turbo",
        value_fn=lambda state: state.turbo,
        set_value_fn=lambda _state, value: {"turbo": value},
    ),
    GreeAcSwitchEntityDescription(
        key="light",
        translation_key="light",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda state: state.display,
        set_value_fn=lambda _state, value: {"display": value},
    ),
    GreeAcSwitchEntityDescription(
        key="xfan",
        translation_key="xfan",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda state: state.blow,
        set_value_fn=lambda _state, value: {"blow": value},
    ),
    GreeAcSwitchEntityDescription(
        key="health",
        translation_key="health",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda state: state.anion,
        set_value_fn=lambda _state, value: {"anion": value},
    ),
    GreeAcSwitchEntityDescription(
        key="sleep",
        translation_key="sleep",
        value_fn=lambda state: state.sleep,
        set_value_fn=lambda _state, value: {"sleep": value},
        available_fn=lambda state: (
            state.power and LIB_MODE_TO_HA[state.mode] not in SLEEP_BLOCKED_HVAC_MODES
        ),
        unavailable_key="sleep_not_available",
    ),
)

_YAP1F_SWITCH_DESCRIPTIONS: tuple[GreeAcSwitchEntityDescription, ...] = (
    GreeAcSwitchEntityDescription(
        key="ifeel",
        translation_key="ifeel",
        value_fn=lambda state: state.ifeel,
        set_value_fn=lambda _state, value: {"ifeel": value},
    ),
    GreeAcSwitchEntityDescription(
        key="econo",
        translation_key="econo",
        value_fn=lambda state: state.econo,
        set_value_fn=lambda _state, value: {"econo": value},
        available_fn=lambda state: state.power and state.mode in ECONO_ALLOWED_MODES,
        unavailable_key="econo_not_available",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeIrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Gree AC switches from a config entry."""
    descriptions = list(_COMMON_SWITCH_DESCRIPTIONS)
    if entry.runtime_data.is_yap1f:
        descriptions.extend(_YAP1F_SWITCH_DESCRIPTIONS)

    emitter_entity_id = entry.data[CONF_INFRARED_EMITTER_ENTITY_ID]
    if receiver_entity_id := entry.data.get(CONF_INFRARED_RECEIVER_ENTITY_ID):
        async_add_entities(
            GreeAcSwitchWithReceiver(
                entry, emitter_entity_id, receiver_entity_id, description
            )
            for description in descriptions
        )
    else:
        async_add_entities(
            GreeAcSwitch(entry, emitter_entity_id, description)
            for description in descriptions
        )


class GreeAcSwitch(GreeIrEmitterEntity, SwitchEntity, RestoreEntity):
    """A Gree AC feature carried by every state frame."""

    _attr_assumed_state = True
    entity_description: GreeAcSwitchEntityDescription

    def __init__(
        self,
        entry: GreeIrConfigEntry,
        emitter_entity_id: str,
        description: GreeAcSwitchEntityDescription,
    ) -> None:
        """Initialize the switch."""
        super().__init__(entry, unique_id_suffix=description.key)
        self._infrared_emitter_entity_id = emitter_entity_id
        self.entity_description = description
        self._attr_is_on = description.value_fn(self._runtime_data.ac_state)

    @callback
    def _sync_from_runtime_data(self) -> None:
        """Sync switch state from shared runtime ac_state."""
        self._attr_is_on = self.entity_description.value_fn(self._runtime_data.ac_state)
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the assumed state, as infrared cannot read it back from the AC."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime_data.register_listener(self._sync_from_runtime_data)
        )
        self.async_on_remove(self._runtime_data.register_sender(self))

        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            restored_on = last_state.state == STATE_ON
            self._attr_is_on = restored_on
            changes = self.entity_description.set_value_fn(
                self._runtime_data.ac_state, restored_on
            )
            self._runtime_data.ac_state = replace(
                self._runtime_data.ac_state, **changes
            )

    @property
    def _transport_available(self) -> bool:
        """Return whether tracked infrared transport entities are available."""
        if hasattr(self, "_infrared_availability") and self._infrared_availability:
            return all(self._infrared_availability.values())
        return super().available

    @property
    @override
    def available(self) -> bool:
        """Return whether the emitter/receiver and mode prerequisites are met."""
        return super().available and self.entity_description.available_fn(
            self._runtime_data.ac_state
        )

    async def _async_send_state(self, is_on: bool) -> None:
        """Send a frame carrying this feature alongside the rest of the state."""
        description = self.entity_description

        def _changes(state: GreeAcState) -> dict[str, Any]:
            if (
                is_on
                and description.unavailable_key is not None
                and not description.available_fn(state)
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key=description.unavailable_key,
                )
            return description.set_value_fn(state, is_on)

        await self._runtime_data.async_send_changes(self, _changes)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the feature on."""
        await self._async_send_state(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the feature off."""
        await self._async_send_state(False)


class GreeAcSwitchWithReceiver(GreeAcSwitch, InfraredReceiverConsumerEntity):
    """A Gree AC feature switch that also tracks a configured infrared receiver."""

    def __init__(
        self,
        entry: GreeIrConfigEntry,
        emitter_entity_id: str,
        receiver_entity_id: str,
        description: GreeAcSwitchEntityDescription,
    ) -> None:
        """Initialize the switch with a receiver."""
        super().__init__(entry, emitter_entity_id, description)
        self._infrared_receiver_entity_id = receiver_entity_id

    @override
    async def async_added_to_hass(self) -> None:
        """Keep receiver subscription synced with transport availability."""
        await super().async_added_to_hass()
        self._attr_available = self._transport_available
        self._async_update_receiver_subscription()
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._infrared_emitter_entity_id, self._infrared_receiver_entity_id],
                self._on_transport_state_change,
            )
        )

    @callback
    def _on_transport_state_change(self, _event: Event[EventStateChangedData]) -> None:
        """Sync receiver subscription even when mode gating makes the switch unavailable."""
        transport_available = self._transport_available
        if self._attr_available != transport_available:
            self._attr_available = transport_available
            self.async_write_ha_state()
        self._async_update_receiver_subscription()

    @override
    @callback
    def _async_update_receiver_subscription(self) -> None:
        """Gate receiver subscriptions on transport availability rather than mode gating."""
        if not self._transport_available:
            self._async_unsubscribe_receiver()
        elif self._remove_signal_subscription is None:
            self._remove_signal_subscription = async_subscribe_receiver(
                self.hass, self._infrared_receiver_entity_id, self._handle_signal
            )

    @override
    @callback
    def _handle_signal(self, signal: InfraredReceivedSignal) -> bool:
        """Update state from a physical remote signal."""
        return self._runtime_data.apply_received_signal(signal)
