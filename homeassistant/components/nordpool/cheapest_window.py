"""Cheapest consecutive price window for the Nord Pool integration."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, override

import probatio
from pynordpool import DeliveryPeriodEntry

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.selector import ConfigEntrySelector
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonValueType

from .const import CONF_AREAS, DOMAIN
from .coordinator import NordPoolDataUpdateCoordinator
from .entity import NordpoolBaseEntity

if TYPE_CHECKING:
    from . import NordPoolConfigEntry

type PriceSegment = tuple[datetime, datetime, float]

SERVICE_GET_CHEAPEST_WINDOW = "get_cheapest_window"
ATTR_CONFIG_ENTRY = "config_entry"
ATTR_DURATION = "duration"
ATTR_HORIZON = "horizon"

MIN_HOURS = 1
MAX_HOURS = 24

# Nord Pool prices are per MWh, the integration exposes prices per kWh.
PRICE_SCALE = 1000

DATA_REQUESTS = f"{DOMAIN}_cheapest_window_requests"
SIGNAL_REQUEST_UPDATED = f"{DOMAIN}_cheapest_window_request_{{}}"

CHEAPEST_WINDOW_ENTITY = SensorEntityDescription(
    key="cheapest_window",
    translation_key="cheapest_window",
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=2,
)

SERVICE_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY): ConfigEntrySelector(
            {"integration": DOMAIN}
        ),
        probatio.Required(ATTR_DURATION): probatio.All(
            cv.positive_int, probatio.Range(min=MIN_HOURS, max=MAX_HOURS)
        ),
        probatio.Required(ATTR_HORIZON): probatio.All(
            cv.positive_int, probatio.Range(min=MIN_HOURS, max=MAX_HOURS)
        ),
    }
)


@dataclass(frozen=True)
class PriceWindow:
    """A consecutive period of prices."""

    start: datetime
    end: datetime
    average_price: float


@dataclass(frozen=True)
class WindowRequest:
    """A submitted request for the cheapest window."""

    duration: timedelta
    search_start: datetime
    search_end: datetime


def _price_segments(
    entries: Sequence[DeliveryPeriodEntry],
    area: str,
    search_start: datetime,
    search_end: datetime,
) -> list[PriceSegment]:
    """Return the prices of an area clipped to the search interval."""
    segments: list[PriceSegment] = []
    for entry in entries:
        if (price := entry.entry.get(area)) is None:
            continue
        start = max(entry.start, search_start)
        end = min(entry.end, search_end)
        if start >= end:
            continue
        segments.append((start, end, price / PRICE_SCALE))
    segments.sort()
    return segments


def _has_full_coverage(
    segments: Sequence[PriceSegment], search_start: datetime, search_end: datetime
) -> bool:
    """Return if the segments cover the search interval without gaps."""
    if not segments or segments[0][0] > search_start:
        return False
    covered_until = search_start
    for start, end, _ in segments:
        if start > covered_until:
            return False
        covered_until = max(covered_until, end)
        if covered_until >= search_end:
            return True
    return False


def _average_price(
    segments: Sequence[PriceSegment], start: datetime, end: datetime
) -> float | None:
    """Return the time weighted average price of a period."""
    total = 0.0
    covered = 0.0
    for segment_start, segment_end, price in segments:
        overlap_start = max(segment_start, start)
        overlap_end = min(segment_end, end)
        if overlap_start >= overlap_end:
            continue
        seconds = (overlap_end - overlap_start).total_seconds()
        total += price * seconds
        covered += seconds

    if covered < (end - start).total_seconds():
        return None
    return total / covered


def find_cheapest_window(
    entries: Sequence[DeliveryPeriodEntry],
    area: str,
    search_start: datetime,
    search_end: datetime,
    duration: timedelta,
) -> PriceWindow | None:
    """Return the cheapest window of the requested duration.

    Candidate windows start at the search start or at a price entry boundary
    after it. The earliest window wins if several share the lowest average.
    """
    segments = _price_segments(entries, area, search_start, search_end)
    if not _has_full_coverage(segments, search_start, search_end):
        return None

    latest_start = search_end - duration
    candidates = {search_start}
    candidates.update(
        start for start, _, _ in segments if search_start < start <= latest_start
    )

    cheapest: PriceWindow | None = None
    for start in sorted(candidates):
        if (average := _average_price(segments, start, start + duration)) is None:
            continue
        if cheapest is None or average < cheapest.average_price:
            cheapest = PriceWindow(
                start=start, end=start + duration, average_price=average
            )

    return cheapest


@callback
def async_get_request(hass: HomeAssistant, entry_id: str) -> WindowRequest | None:
    """Return the current request of a config entry."""
    requests: dict[str, WindowRequest] = hass.data.get(DATA_REQUESTS, {})
    return requests.get(entry_id)


@callback
def async_update_request(
    hass: HomeAssistant, entry_id: str, request: WindowRequest
) -> None:
    """Store a request, replacing any previous one, and update the sensors."""
    hass.data.setdefault(DATA_REQUESTS, {})[entry_id] = request
    async_dispatcher_send(hass, SIGNAL_REQUEST_UPDATED.format(entry_id))


@callback
def async_unload_cheapest_window(hass: HomeAssistant, entry_id: str) -> None:
    """Release the request of a config entry."""
    hass.data.get(DATA_REQUESTS, {}).pop(entry_id, None)


@callback
def async_setup_cheapest_window(hass: HomeAssistant) -> None:
    """Set up the action that submits a cheapest window request."""

    async def async_get_cheapest_window(call: ServiceCall) -> ServiceResponse:
        """Submit a request and return the result per area."""
        entry: NordPoolConfigEntry = service.async_get_config_entry(
            hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY]
        )
        duration = call.data[ATTR_DURATION]
        horizon = call.data[ATTR_HORIZON]
        if duration > horizon:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="window_longer_than_horizon",
            )

        search_start = dt_util.utcnow()
        request = WindowRequest(
            duration=timedelta(hours=duration),
            search_start=search_start,
            search_end=search_start + timedelta(hours=horizon),
        )
        async_update_request(hass, entry.entry_id, request)

        coordinator = entry.runtime_data
        entries = coordinator.merge_price_entries()
        currency = coordinator.get_data_current_day().currency

        response: dict[str, JsonValueType] = {}
        for area in entry.data[CONF_AREAS]:
            window = find_cheapest_window(
                entries,
                area,
                request.search_start,
                request.search_end,
                request.duration,
            )
            response[area] = (
                None
                if window is None
                else {
                    "average_price": window.average_price,
                    "currency": currency,
                    "start": window.start.isoformat(),
                    "end": window.end.isoformat(),
                    "search_start": request.search_start.isoformat(),
                    "search_end": request.search_end.isoformat(),
                }
            )

        return response

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_CHEAPEST_WINDOW,
        async_get_cheapest_window,
        schema=SERVICE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


class NordpoolCheapestWindowSensor(NordpoolBaseEntity, SensorEntity):
    """Sensor for the cheapest window of the current request."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        coordinator: NordPoolDataUpdateCoordinator,
        area: str,
        currency: str,
    ) -> None:
        """Initialize the cheapest window sensor."""
        super().__init__(coordinator, CHEAPEST_WINDOW_ENTITY, area)
        self._attr_native_unit_of_measurement = f"{currency}/kWh"

    @property
    def _entry_id(self) -> str:
        """Return the config entry id of the coordinator."""
        return self.coordinator.config_entry.entry_id

    @property
    def _window(self) -> PriceWindow | None:
        """Return the cheapest window of the current request."""
        if (request := async_get_request(self.hass, self._entry_id)) is None:
            return None
        return find_cheapest_window(
            self.coordinator.merge_price_entries(),
            self.area,
            request.search_start,
            request.search_end,
            request.duration,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to new requests."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_REQUEST_UPDATED.format(self._entry_id),
                self.async_write_ha_state,
            )
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether prices cover the current request."""
        if not super().available:
            return False

        if async_get_request(self.hass, self._entry_id) is None:
            return True

        return self._window is not None

    @property
    @override
    def native_value(self) -> float | None:
        """Return the average price of the cheapest window."""
        if (window := self._window) is None:
            return None
        return window.average_price

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the period and search interval of the current request."""
        if (window := self._window) is None:
            return None
        if (request := async_get_request(self.hass, self._entry_id)) is None:
            return None
        return {
            "start": window.start.isoformat(),
            "end": window.end.isoformat(),
            "search_start": request.search_start.isoformat(),
            "search_end": request.search_end.isoformat(),
        }
