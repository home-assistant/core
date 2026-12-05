"""Consumer functions of the Forecast integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import DATA_COMPONENT, DATA_SUBSCRIPTIONS, DOMAIN
from .entity import ForecastProviderEntity
from .models import Forecast, ForecastPoint

_MIN_TIME = datetime.min.replace(tzinfo=UTC)
_MAX_TIME = datetime.max.replace(tzinfo=UTC)


class NoForecastError(HomeAssistantError):
    """No provider serves the sensor, or the named provider does not."""


@callback
def async_get_provider_entities(
    hass: HomeAssistant, target_entry: er.RegistryEntry
) -> list[ForecastProviderEntity[Any]]:
    """Return the providers that can forecast a sensor, its primary provider first."""
    return sorted(
        (
            provider_entity
            for provider_entity in hass.data[DATA_COMPONENT].entities
            if provider_entity.async_can_forecast(target_entry)
        ),
        key=lambda provider_entity: not provider_entity.is_primary(target_entry.id),
    )


@callback
def _async_get_provider(
    hass: HomeAssistant, entity_id: str, provider: str | None
) -> tuple[ForecastProviderEntity[Any], er.RegistryEntry]:
    """Return the first or the named provider of a sensor and its registry entry."""
    if (target_entry := er.async_get(hass).async_get(entity_id)) is not None:
        for provider_entity in async_get_provider_entities(hass, target_entry):
            if provider in (None, provider_entity.entity_id):
                return provider_entity, target_entry
    if provider is None:
        raise NoForecastError(
            translation_domain=DOMAIN,
            translation_key="no_forecast",
            translation_placeholders={"entity_id": entity_id},
        )
    raise NoForecastError(
        translation_domain=DOMAIN,
        translation_key="provider_does_not_serve",
        translation_placeholders={"entity_id": entity_id, "provider": provider},
    )


@callback
def async_get_providers(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return the entity ids of the providers serving a sensor, primary first."""
    if (target_entry := er.async_get(hass).async_get(entity_id)) is None:
        return []
    return [
        provider_entity.entity_id
        for provider_entity in async_get_provider_entities(hass, target_entry)
    ]


@callback
def async_get_targets(hass: HomeAssistant, provider: str) -> list[str]:
    """Return the entity ids of the sensors a provider serves."""
    if (provider_entity := hass.data[DATA_COMPONENT].get_entity(provider)) is None:
        return []
    entities = er.async_get(hass).entities
    return [
        target_entry.entity_id
        for target_registry_id in provider_entity.target_registry_ids
        if (target_entry := entities.get_entry(target_registry_id)) is not None
        and provider_entity.async_can_forecast(target_entry)
    ]


@callback
def async_get_forecast(
    hass: HomeAssistant,
    entity_id: str,
    *,
    provider: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> Forecast[ForecastPoint]:
    """Return the forecast of a sensor from its primary or the named provider.

    The window defaults to now until the end of the series.
    """
    provider_entity, target_entry = _async_get_provider(hass, entity_id, provider)
    return provider_entity.async_get_forecast(
        target_entry, start_time or dt_util.utcnow(), end_time or _MAX_TIME
    )


@callback
def async_subscribe(
    hass: HomeAssistant,
    entity_id: str,
    listener: Callable[[Forecast[ForecastPoint] | None], None],
    *,
    provider: str | None = None,
) -> CALLBACK_TYPE:
    """Subscribe to the forecast of a sensor from its primary or the named provider.

    The listener gets the whole series on every change, and None when the sensor
    has no forecast anymore. The subscription lasts until it is cancelled, also
    while the sensor has no forecast.
    """
    return hass.data[DATA_SUBSCRIPTIONS].async_subscribe(entity_id, listener, provider)


@dataclass(slots=True, eq=False)
class _Subscription:
    """A subscription to the forecast of a sensor."""

    entity_id: str
    provider: str | None
    listener: Callable[[Forecast[ForecastPoint] | None], None]
    # What the listener has, or would have got when subscribing
    forecast: Forecast[ForecastPoint] | None = None
    # The provider of the forecast and the entity registry id of its target
    source: tuple[ForecastProviderEntity[Any], str] | None = None


class ForecastSubscriptions:
    """The subscriptions to the forecasts of sensors, by entity id of the sensor."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the subscriptions."""
        self._hass = hass
        self._subscriptions: dict[str, list[_Subscription]] = {}
        self._unsub_state_change: dict[str, CALLBACK_TYPE] = {}

    @callback
    def async_subscribe(
        self,
        entity_id: str,
        listener: Callable[[Forecast[ForecastPoint] | None], None],
        provider: str | None,
    ) -> CALLBACK_TYPE:
        """Subscribe to the forecast of a sensor."""
        subscription = _Subscription(entity_id, provider, listener)
        if entity_id not in self._subscriptions:
            self._subscriptions[entity_id] = []
            self._unsub_state_change[entity_id] = async_track_state_change_event(
                self._hass, entity_id, self._async_handle_state_change
            )
        self._subscriptions[entity_id].append(subscription)
        self._async_resolve(subscription)

        @callback
        def _async_unsubscribe() -> None:
            subscriptions = self._subscriptions.get(entity_id, [])
            if subscription not in subscriptions:
                return
            subscriptions.remove(subscription)
            self._async_set_source(subscription, None)
            if not subscriptions:
                del self._subscriptions[entity_id]
                self._unsub_state_change.pop(entity_id)()

        return _async_unsubscribe

    @callback
    def async_update(self, entity_id: str) -> None:
        """Deliver the forecast of a sensor to the subscriptions it changed for."""
        for subscription in list(self._subscriptions.get(entity_id, ())):
            if subscription not in self._subscriptions.get(entity_id, ()):
                continue
            forecast = subscription.forecast
            self._async_resolve(subscription)
            if subscription.forecast != forecast:
                subscription.listener(subscription.forecast)

    @callback
    def async_update_all(self) -> None:
        """Deliver the forecasts of all sensors to the subscriptions they changed for."""
        for entity_id in list(self._subscriptions):
            self.async_update(entity_id)

    @callback
    def _async_resolve(self, subscription: _Subscription) -> None:
        """Set the forecast of a subscription and where it is from."""
        try:
            provider_entity, target_entry = _async_get_provider(
                self._hass, subscription.entity_id, subscription.provider
            )
        except NoForecastError:
            self._async_set_source(subscription, None)
            subscription.forecast = None
            return
        self._async_set_source(subscription, (provider_entity, target_entry.id))
        subscription.forecast = provider_entity.async_get_forecast(
            target_entry, _MIN_TIME, _MAX_TIME
        )

    @callback
    def _async_set_source(
        self,
        subscription: _Subscription,
        source: tuple[ForecastProviderEntity[Any], str] | None,
    ) -> None:
        """Tell the providers which of them a subscription gets its forecast from."""
        if source == subscription.source:
            return
        if subscription.source is not None:
            provider_entity, target_registry_id = subscription.source
            provider_entity.async_remove_subscription(target_registry_id)
        if source is not None:
            provider_entity, target_registry_id = source
            provider_entity.async_add_subscription(target_registry_id)
        subscription.source = source

    @callback
    def _async_handle_state_change(self, event: Event[EventStateChangedData]) -> None:
        """Update when a sensor is loaded or unloaded or the unit of its state changes."""
        old_state = event.data["old_state"]
        new_state = event.data["new_state"]
        if (
            old_state is None
            or new_state is None
            or old_state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            != new_state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        ):
            self.async_update(event.data["entity_id"])
