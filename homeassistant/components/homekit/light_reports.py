"""Distinguish HomeKit light reports from manual colour selections."""

from collections import deque
from collections.abc import Mapping
from enum import Enum, auto
from typing import Any

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import ATTR_ENTITY_ID, EVENT_CALL_SERVICE, STATE_ON
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventCallServiceData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.util.hass_dict import HassKey

_COLOURS = {
    ColorMode.COLOR_TEMP: LightEntityStateAttribute.COLOR_TEMP_KELVIN,
    ColorMode.RGBWW: LightEntityStateAttribute.RGBWW_COLOR,
    ColorMode.RGBW: LightEntityStateAttribute.RGBW_COLOR,
    ColorMode.RGB: LightEntityStateAttribute.RGB_COLOR,
    ColorMode.HS: LightEntityStateAttribute.HS_COLOR,
    ColorMode.XY: LightEntityStateAttribute.XY_COLOR,
}
_COLOUR_KEYS = {*_COLOURS.values(), LightServiceArgument.COLOR_NAME}
type _Colour = tuple[LightEntityStateAttribute, Any]


def _colour(attrs: Mapping[str, Any]) -> _Colour | None:
    """Prefer the native channels over derived colour representations."""
    key = _COLOURS.get(
        attrs.get(LightEntityStateAttribute.COLOR_MODE, ColorMode.UNKNOWN)
    )
    if key and attrs.get(key) is not None:
        return key, attrs[key]
    for candidate in _COLOURS.values():
        if (value := attrs.get(candidate)) is not None:
            return candidate, value
    return None


def _matches(first: _Colour | None, second: _Colour) -> bool:
    """Allow one mired or a channel rounding step when comparing colours."""
    key, value = second
    if first is None or first[0] != key:
        return False
    old = first[1]
    if key == LightEntityStateAttribute.COLOR_TEMP_KELVIN:
        return bool(
            old == value
            or (old > 0 and value > 0 and abs(1_000_000 / old - 1_000_000 / value) <= 1)
        )
    if key in (
        LightEntityStateAttribute.RGB_COLOR,
        LightEntityStateAttribute.RGBW_COLOR,
        LightEntityStateAttribute.RGBWW_COLOR,
    ):
        # Cross-multiply to compare channel ratios without dividing by brightness.
        peak, previous = max(value), max(old)
        if not peak or not previous:
            return bool(peak == previous)
        return all(
            abs(a * peak - b * previous) <= max(peak, previous)
            for a, b in zip(old, value, strict=True)
        )
    return bool(old == value)


class ReportSource(Enum):
    """How a state change affects queued commands and the active schedule."""

    BRIDGE = auto()
    EXTERNAL = auto()
    MANUAL_COLOUR = auto()


class LightReports:
    """Correlate service requests and device reports across bridges and reloads."""

    def __init__(self) -> None:
        """Keep active calls and a bounded history of delayed reports."""
        self._active: dict[str, _Colour | None] = {}
        self._recent: deque[tuple[str, _Colour | None]] = deque(maxlen=16)
        self._manual: deque[str] = deque(maxlen=16)
        self._expected: _Colour | None = None

    def begin(self, context: Context, params: Mapping[str, Any]) -> None:
        """Record the actual service values after conversion and range clamping."""
        colour = _colour(params)
        self._active[context.id] = colour
        if colour:
            self._expected = colour

    def end(self, context: Context, *, succeeded: bool) -> None:
        """A failed command cannot confirm a later physical change."""
        colour = self._active.pop(context.id)
        if succeeded:
            self._recent.append((context.id, colour))
        elif colour is self._expected:
            self._expected = None

    def manual(self, context: Context) -> None:
        """Remember explicit colour intent even if the light was off."""
        if not self._is_bridge_context(context):
            self._manual.append(context.id)

    def _is_bridge_context(self, context: Context) -> bool:
        ids = (context.id, context.parent_id)
        return any(key in self._active for key in ids) or any(
            key in ids for key, _ in self._recent
        )

    def classify(self, old: State, new: State) -> ReportSource:
        """Identify explicit colour requests before interpreting device reports."""
        ids = (new.context.id, new.context.parent_id)
        if new.state == STATE_ON and any(key in self._manual for key in ids):
            self._expected = None
            return ReportSource.MANUAL_COLOUR

        current = _colour(new.attributes)
        if (
            old.state == new.state == STATE_ON
            and current is not None
            and not _matches(_colour(old.attributes), current)
        ):
            # Polling can outlive the service context. The latest target still applies.
            if _matches(self._expected, current) or any(
                key in ids and _matches(colour, current)
                for key, colour in (*self._active.items(), *self._recent)
            ):
                return ReportSource.BRIDGE
            self._expected = None
            return ReportSource.MANUAL_COLOUR

        if self._is_bridge_context(new.context):
            return ReportSource.BRIDGE
        return ReportSource.EXTERNAL


_LISTENERS: HassKey[dict[str, list[LightReports]]] = HassKey("homekit_light_reports")
_CANCEL: HassKey[CALLBACK_TYPE] = HassKey("homekit_light_reports_cancel")


@callback
def async_track_colour_requests(
    hass: HomeAssistant, entity_id: str, reports: LightReports
) -> CALLBACK_TYPE:
    """Share one service listener across all adaptive lights."""
    listeners = hass.data.setdefault(_LISTENERS, {})

    @callback
    def is_colour_request(data: EventCallServiceData) -> bool:
        return (
            data["domain"] == LIGHT_DOMAIN
            and data["service"] == LightService.TURN_ON
            and not _COLOUR_KEYS.isdisjoint(data["service_data"])
        )

    @callback
    def handle(event: Event[EventCallServiceData]) -> None:
        targets = event.data["service_data"].get(ATTR_ENTITY_ID) or ()
        if isinstance(targets, str):
            targets = (targets,)
        for target in targets:
            if registered := listeners.get(target):
                registered[0].manual(event.context)

    if not listeners:
        hass.data[_CANCEL] = hass.bus.async_listen(
            EVENT_CALL_SERVICE, handle, event_filter=is_colour_request
        )
    listeners.setdefault(entity_id, []).append(reports)

    @callback
    def remove() -> None:
        listeners[entity_id].remove(reports)
        if not listeners[entity_id]:
            del listeners[entity_id]
        if not listeners:
            hass.data.pop(_CANCEL)()

    return remove
