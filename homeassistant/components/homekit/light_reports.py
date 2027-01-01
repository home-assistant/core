"""Distinguish HomeKit light reports from manual colour selections."""

from collections import deque
from collections.abc import Callable, Mapping
from enum import Enum, auto
from typing import Any

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ENTITY_MATCH_ALL,
    EVENT_CALL_SERVICE,
    STATE_ON,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventCallServiceData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import target as target_helpers
from homeassistant.util import color as color_util
from homeassistant.util.hass_dict import HassKey

_COLOURS = {
    ColorMode.COLOR_TEMP: LightEntityStateAttribute.COLOR_TEMP_KELVIN,
    ColorMode.RGBWW: LightEntityStateAttribute.RGBWW_COLOR,
    ColorMode.RGBW: LightEntityStateAttribute.RGBW_COLOR,
    ColorMode.RGB: LightEntityStateAttribute.RGB_COLOR,
    ColorMode.HS: LightEntityStateAttribute.HS_COLOR,
    ColorMode.XY: LightEntityStateAttribute.XY_COLOR,
}
_COLOUR_KEYS = {
    *_COLOURS.values(),
    LightServiceArgument.COLOR_NAME,
    LightServiceArgument.WHITE,
}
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
    if first is None:
        return False
    previous_key, old = first
    if previous_key != key:
        # The light service converts warm RGB targets to the bulb's native mode.
        if previous_key != LightEntityStateAttribute.RGB_COLOR:
            return False
        if key == LightEntityStateAttribute.HS_COLOR:
            hue, saturation = color_util.color_RGB_to_hs(*old)
            return bool(
                abs((value[0] - hue + 180) % 360 - 180) <= 1
                and abs(value[1] - saturation) <= 1
            )
        if key == LightEntityStateAttribute.XY_COLOR:
            x, y = color_util.color_RGB_to_xy(*old)
            return bool(abs(value[0] - x) <= 0.001 and abs(value[1] - y) <= 0.001)
        return False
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

    def __init__(self, stop_curves: Callable[[], None]) -> None:
        """Keep active calls and a bounded history of delayed reports."""
        self._active: dict[str, _Colour | None] = {}
        self._recent: deque[tuple[str, _Colour | None]] = deque(maxlen=16)
        self._stop_curves = stop_curves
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
        """A colour request can leave the reported state unchanged."""
        if not self._is_bridge_context(context):
            self._expected = None
            self._stop_curves()

    def _is_bridge_context(self, context: Context) -> bool:
        ids = (context.id, context.parent_id)
        return any(key in self._active for key in ids) or any(
            key in ids for key, _ in self._recent
        )

    def classify(self, old: State, new: State) -> ReportSource:
        """Identify explicit colour requests before interpreting device reports."""
        ids = (new.context.id, new.context.parent_id)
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
            and data["service"] in (LightService.TURN_ON, LightService.TOGGLE)
            and not _COLOUR_KEYS.isdisjoint(data["service_data"])
        )

    @callback
    def handle(event: Event[EventCallServiceData]) -> None:
        data = event.data["service_data"]
        selection = target_helpers.TargetSelection(data)
        if data.get(ATTR_ENTITY_ID) == ENTITY_MATCH_ALL:
            targets = (
                listeners.keys()
                - target_helpers.async_extract_excluded_entity_ids(hass, selection)
            )
        else:
            selected = target_helpers.async_extract_referenced_entity_ids(
                hass, selection
            )
            targets = selected.referenced | selected.indirectly_referenced
        for target in targets & listeners.keys():
            if event.data["service"] == LightService.TOGGLE and hass.states.is_state(
                target, STATE_ON
            ):
                continue
            listeners[target][0].manual(event.context)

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
