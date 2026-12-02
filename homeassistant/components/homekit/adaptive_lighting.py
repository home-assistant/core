"""Apple Adaptive Lighting glue between Home Assistant and HAP-python.

The wire protocol, the TLV8 codec, the curve maths and the update loop
live in ``pyhap.adaptive_lighting`` (HAP-python). This module keeps the
Home Assistant facing surface unchanged: it wraps the library
controller, feeds it the state of the light entity, migrates schedules
persisted by the previous implementation and exposes the helpers the
callers already use.
"""

from collections.abc import Callable
import logging
from typing import TYPE_CHECKING, Any

from pyhap.adaptive_lighting import (
    ADAPTIVE_LIGHTING_CHARS,
    CHAR_ACTIVE_TRANSITION_COUNT,
    CHAR_SUPPORTED_TRANSITION_CONFIGURATION,
    CHAR_TRANSITION_CONTROL,
    STATE_KEY,
    AdaptiveLightingController as _PyhapAdaptiveLightingController,
)

from homeassistant.components.light import LightEntityStateAttribute
from homeassistant.const import STATE_ON
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store

if TYPE_CHECKING:
    from pyhap.adaptive_lighting import ActiveTransition
    from pyhap.service import Service

    from .type_lights import Light

__all__ = [
    "ADAPTIVE_LIGHTING_CHARS",
    "CHAR_ACTIVE_TRANSITION_COUNT",
    "CHAR_SUPPORTED_TRANSITION_CONFIGURATION",
    "CHAR_TRANSITION_CONTROL",
    "STATE_KEY",
    "AdaptiveLightingController",
    "async_delete_entry_schedules",
    "async_delete_stored_schedule",
]

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "homekit.adaptive_lighting"
STORAGE_VERSION = 2
DATA_STORE = "homekit_adaptive_lighting_store"


def _store_key(entry_id: str, entity_id: str) -> str:
    """Schedules are scoped to the HomeKit config entry that owns the accessory."""
    return f"{entry_id}/{entity_id}"


class _TransitionStore:
    """Read/delete access to schedules persisted by the previous implementation.

    New schedules live in ``driver.accessory_state`` via the library
    controller; this store is only copied by the one-time migration and
    cleaned up by the helpers below. Entries are kept so a rollback to
    the previous implementation still finds them.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Set up the store without touching disk yet."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] | None = None

    async def _async_load(self) -> dict[str, Any]:
        """Load the stored transitions once, keeping concurrent waiters on one dict."""
        if self._data is None:
            data = await self._store.async_load() or {}
            if self._data is None:
                self._data = data
        return self._data

    async def async_get(self, entry_id: str, entity_id: str) -> dict[str, Any] | None:
        """Return the stored transition for an entity, if any."""
        return (await self._async_load()).get(_store_key(entry_id, entity_id))

    async def async_set(
        self, entry_id: str, entity_id: str, data: dict[str, Any] | None
    ) -> None:
        """Store or drop the transition of an entity."""
        transitions = await self._async_load()
        key = _store_key(entry_id, entity_id)
        if data is None:
            transitions.pop(key, None)
        else:
            transitions[key] = data
        await self._store.async_save(transitions)

    async def async_delete_entry(self, entry_id: str) -> None:
        """Drop every stored transition of a removed HomeKit config entry."""
        transitions = await self._async_load()
        prefix = f"{entry_id}/"
        kept = {
            key: value
            for key, value in transitions.items()
            if not key.startswith(prefix)
        }
        if len(kept) != len(transitions):
            self._data = kept
            await self._store.async_save(kept)


def _get_store(hass: HomeAssistant) -> _TransitionStore:
    """Return the shared store, creating it on first use."""
    if DATA_STORE not in hass.data:
        hass.data[DATA_STORE] = _TransitionStore(hass)
    store: _TransitionStore = hass.data[DATA_STORE]
    return store


async def async_delete_stored_schedule(
    hass: HomeAssistant, entry_id: str, entity_id: str
) -> None:
    """Drop a persisted schedule for an entity no longer using adaptive lighting."""
    store = _get_store(hass)
    if await store.async_get(entry_id, entity_id) is not None:
        await store.async_set(entry_id, entity_id, None)


async def async_delete_entry_schedules(hass: HomeAssistant, entry_id: str) -> None:
    """Drop every persisted schedule of a removed HomeKit config entry."""
    if DATA_STORE in hass.data:
        await _get_store(hass).async_delete_entry(entry_id)


class AdaptiveLightingController:
    """Drive one Lightbulb service from the schedule the Home app sends.

    Thin wrapper over
    :class:`pyhap.adaptive_lighting.AdaptiveLightingController`: the
    library owns the protocol and the curve evaluation, this class owns
    the Home Assistant side — the light-state guard on applies, the
    reaction to entity state changes and the one-time migration of
    schedules stored by the previous implementation.
    """

    def __init__(self, accessory: Light, service: Service, entity_id: str) -> None:
        """Wire the transition characteristics of a configured Lightbulb service."""
        self.accessory = accessory
        self.hass = accessory.hass
        self.entity_id = entity_id
        self._entry_id = accessory.driver.entry_id
        self._lib = _PyhapAdaptiveLightingController(
            service,
            loop=accessory.driver.loop,
            on_apply_temperature=self._apply_temperature,
        )
        self._cancel_state: Callable[[], None] | None = None

    @property
    def transition(self) -> ActiveTransition | None:
        """The schedule currently driving the light, if any."""
        return self._lib.transition

    @property
    def applying(self) -> bool:
        """Whether the controller is writing colour right now."""
        return bool(self._lib.applying)

    def _schedule(self, coro: Any) -> None:
        """Run a coroutine on the event loop.

        The accessory driver shares the Home Assistant loop, so the
        callbacks and Accessory.run already run on it.
        """
        self.hass.async_create_task(coro)

    @callback
    def start(self) -> None:
        """Subscribe to the light's state changes.

        Called from ``Accessory.run`` after the accessory's own state
        listener is in place, so a brightness change reaches the
        characteristics before the curve is re-evaluated against them.
        Registering here also means an accessory that never runs never
        leaks the subscription.
        """
        if self._cancel_state is None:
            self._cancel_state = async_track_state_change_event(
                self.hass, [self.entity_id], self._handle_state_change
            )

    def schedule_restore(self) -> None:
        """Queue the restore, migrating any schedule stored by the old store."""
        self._schedule(self._async_restore())

    async def _async_restore(self) -> None:
        """Move a stored schedule into the accessory state, then restore."""
        stored = await _get_store(self.hass).async_get(self._entry_id, self.entity_id)
        if stored is not None:
            await self._async_migrate(stored)
        self._lib.restore()

    async def _async_migrate(self, stored: dict[str, Any]) -> None:
        """Copy a schedule saved by the previous implementation, once.

        The library keeps transitions inside ``driver.accessory_state``,
        which the bridge already persists. The Home Assistant storage
        store entry is kept on purpose: rolling back to the previous
        implementation must still find the schedules. Running the
        migration again is a no-op because ``STATE_KEY`` is already set.
        """
        accessory = self.accessory
        if accessory.aid is not None:
            state = accessory.driver.accessory_state(accessory.aid)
            if STATE_KEY not in state:
                state[STATE_KEY] = stored
                accessory.driver.async_persist()

    @callback
    def _apply_temperature(self, mireds: int) -> None:
        """Write the curve's colour temperature to the light, if it is on.

        Writing colour to a light that is off would turn it on, so the
        value is dropped instead. The applied marker is also forgotten:
        the library records the mireds before calling this, and without
        the reset the next tick would deduplicate the write away and the
        bulb would keep its old colour.
        """
        state = self.hass.states.get(self.entity_id)
        if state is None or state.state != STATE_ON:
            self._lib.discard_applied()
            return
        self.accessory.async_set_adaptive_color_temperature(mireds)

    @callback
    def _handle_state_change(self, event: Event[EventStateChangedData]) -> None:
        """Re-evaluate the curve when the light state changes.

        Apple shifts the colour with the brightness level, so switching
        the light on and changing its brightness both land on a new point
        of the curve. Waiting for the next interval leaves the light on
        the old colour for as long as that interval.
        """
        new_state = event.data["new_state"]
        if new_state is None or new_state.state != STATE_ON:
            # A bulb keeps its own colour while it is off, so the curve has
            # to be written again on the way back even if the point has not
            # moved.
            self._lib.discard_applied()
            return
        old_state = event.data["old_state"]
        if (
            old_state is not None
            and old_state.state == STATE_ON
            and old_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
            == new_state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
        ):
            return
        self._lib.update_now()

    @callback
    def stop(self) -> None:
        """Cancel the timers and the state tracking on accessory teardown.

        The stored schedule is kept, like the previous implementation: a
        bridge reload restores it through :meth:`schedule_restore`.
        """
        self._lib.stop()
        if self._cancel_state is not None:
            self._cancel_state()
            self._cancel_state = None

    @callback
    def notify_manual_change(self) -> None:
        """Called when something other than us writes colour or brightness."""
        if not self.applying:
            self._lib.disable("manual colour change")

    @callback
    def discard_applied(self) -> None:
        """Forget the last colour sent, because the light never received it.

        Without this the next cycle would see the same curve point and skip
        the write, leaving the bulb on the old colour until the curve moves.
        """
        self._lib.discard_applied()

    @callback
    def update_now(self) -> None:
        """Re-evaluate the curve and apply the current point immediately.

        Same logic as a scheduled tick; call it when the consumer knows
        the light's state changed outside the curve, e.g. it was switched
        on.
        """
        self._lib.update_now()

    @callback
    def disable(self, reason: str) -> None:
        """Stop adaptive lighting, as Apple expects on any manual colour change."""
        self._lib.disable(reason)
