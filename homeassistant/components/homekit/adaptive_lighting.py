"""Apply HAP-python Adaptive Lighting schedules to Home Assistant lights."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, override

from pyhap.adaptive_lighting import (
    AdaptiveLightingController as _PyhapAdaptiveLightingController,
)

from homeassistant.components.light import LightEntityStateAttribute
from homeassistant.const import STATE_ON
from homeassistant.core import Event, EventStateChangedData, callback
from homeassistant.helpers.event import async_track_state_change_event

if TYPE_CHECKING:
    from pyhap.service import Service

    from .type_lights import Light


class _ReportingController(_PyhapAdaptiveLightingController):  # type: ignore[misc]
    """Notify the accessory when HAP-python ends a transition."""

    def __init__(
        self, *args: Any, on_disable: Callable[[], None], **kwargs: Any
    ) -> None:
        """Register the transition cleanup callback."""
        super().__init__(*args, **kwargs)
        self._on_disable = on_disable

    @override
    def disable(self, reason: str) -> None:
        """Discard queued temperatures only when a transition was active."""
        was_active = self.transition is not None
        super().disable(reason)
        if was_active:
            self._on_disable()


class AdaptiveLightingController:
    """Keep the schedule in sync with the light's power and brightness."""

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
    def applying(self) -> bool:
        """Whether the controller is writing colour right now."""
        return bool(self._lib.applying)

    @callback
    def start(self) -> None:
        """Subscribe after the accessory so the curve uses the updated brightness."""
        if self._cancel_state is None:
            self._cancel_state = async_track_state_change_event(
                self.hass, [self.entity_id], self._handle_state_change
            )

    def schedule_restore(self) -> None:
        """Resume the schedule persisted in the accessory's driver state."""
        self._lib.restore()

    @callback
    def _apply_temperature(self, mireds: int) -> None:
        """Apply a scheduled temperature when the light is ready."""
        state = self.hass.states.get(self.entity_id)
        if (
            state is None
            or state.state != STATE_ON
            or self.accessory.turn_off_pending
            or self.accessory.outdated
        ):
            # HAP-python marks the point as applied before calling us.
            self._lib.discard_applied()
            return
        self.accessory.async_set_adaptive_color_temperature(mireds)

    @callback
    def _handle_state_change(self, event: Event[EventStateChangedData]) -> None:
        """Recalculate immediately after a power or brightness change."""
        new_state = event.data["new_state"]
        if new_state is None or new_state.state != STATE_ON:
            # The light may need the same temperature again on power-up.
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
        """Stop updates without deleting the saved schedule."""
        self._lib.stop()
        if self._cancel_state is not None:
            self._cancel_state()
            self._cancel_state = None

    @callback
    def notify_manual_change(self) -> None:
        """Disable the schedule on a manual colour change."""
        if not self.applying:
            self._lib.disable("manual colour change")

    @callback
    def discard_applied(self) -> None:
        """Forget the last colour sent, so the next cycle writes it again."""
        self._lib.discard_applied()

    @callback
    def disable(self, reason: str) -> None:
        """Stop adaptive lighting, as Apple expects on any manual colour change."""
        self._lib.disable(reason)
