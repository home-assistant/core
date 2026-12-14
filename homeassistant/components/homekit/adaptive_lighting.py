"""Apple Adaptive Lighting glue between Home Assistant and HAP-python.

The wire protocol, the TLV8 codec, the curve maths and the update loop
live in ``pyhap.adaptive_lighting`` (HAP-python). This module keeps the
Home Assistant facing surface unchanged: it wraps the library
controller, feeds it the state of the light entity and exposes the
helpers the callers already use. Schedules persist inside
``driver.accessory_state``, which the bridge already writes to disk.
"""

from collections.abc import Callable
import logging
from typing import TYPE_CHECKING, Any, override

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
from homeassistant.core import Event, EventStateChangedData, callback
from homeassistant.helpers.event import async_track_state_change_event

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
]

_LOGGER = logging.getLogger(__name__)


class _ReportingController(_PyhapAdaptiveLightingController):  # type: ignore[misc]
    """The library controller, telling its owner when a transition ends."""

    def __init__(
        self, *args: Any, on_disable: Callable[[], None], **kwargs: Any
    ) -> None:
        """Create the controller with the callback for a transition that ends."""
        super().__init__(*args, **kwargs)
        self._on_disable = on_disable

    @override
    def disable(self, reason: str) -> None:
        """Drop the transition and let the owner forget what it still holds."""
        was_active = self.transition is not None
        super().disable(reason)
        if was_active:
            self._on_disable()


class AdaptiveLightingController:
    """Drive one Lightbulb service from the schedule the Home app sends.

    Thin wrapper over
    :class:`pyhap.adaptive_lighting.AdaptiveLightingController`: the
    library owns the protocol and the curve evaluation, this class owns
    the Home Assistant side — the light-state guard on applies and the
    reaction to entity state changes.
    """

    def __init__(self, accessory: Light, service: Service, entity_id: str) -> None:
        """Wire the transition characteristics of a configured Lightbulb service."""
        self.accessory = accessory
        self.hass = accessory.hass
        self.entity_id = entity_id
        self._lib = _ReportingController(
            service,
            loop=accessory.driver.loop,
            on_apply_temperature=self._apply_temperature,
            on_disable=accessory.async_forget_curve,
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
        """Resume the schedule persisted in the accessory's driver state."""
        self._lib.restore()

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
        if state is None or state.state != STATE_ON or self.accessory.turn_off_pending:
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
            # moved. A point not sent yet must not reach it either.
            self.accessory.async_forget_curve()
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
        """Forget the last colour sent, so the next cycle writes it again."""
        self._lib.discard_applied()

    @callback
    def update_now(self) -> None:
        """Re-evaluate the curve and apply the current point immediately."""
        self._lib.update_now()

    @callback
    def disable(self, reason: str) -> None:
        """Stop adaptive lighting, as Apple expects on any manual colour change."""
        self._lib.disable(reason)
