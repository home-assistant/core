"""Helpers to read forecasts by target sensor."""

from datetime import datetime

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DATA_COMPONENT, DOMAIN
from .entity import ForecastProviderEntity, async_get_target_sensor
from .models import Forecast


class NoForecastError(HomeAssistantError):
    """No provider forecasts the sensor."""

    def __init__(self, entity_id: str) -> None:
        """Initialize the error."""
        super().__init__(
            translation_domain=DOMAIN,
            translation_key="no_forecast",
            translation_placeholders={"entity_id": entity_id},
        )


@callback
def _async_get_provider(
    hass: HomeAssistant, entity_id: str
) -> tuple[ForecastProviderEntity, er.RegistryEntry] | None:
    """Return the provider of a sensor with the registry entry of the sensor."""
    entity_registry = er.async_get(hass)
    if (
        (target := entity_registry.async_get(entity_id)) is None
        or target.config_entry_id is None
        or async_get_target_sensor(hass, target) is None
    ):
        return None
    component = hass.data[DATA_COMPONENT]
    for entry in er.async_entries_for_config_entry(
        entity_registry, target.config_entry_id
    ):
        if (
            entry.domain == DOMAIN
            and (provider := component.get_entity(entry.entity_id)) is not None
            and provider.has_forecast(target)
        ):
            return provider, target
    return None


@callback
def async_has_forecast(hass: HomeAssistant, entity_id: str) -> bool:
    """Return if a provider forecasts the sensor, without building points."""
    return _async_get_provider(hass, entity_id) is not None


async def async_get_forecast(
    hass: HomeAssistant,
    entity_id: str,
    *,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> Forecast:
    """Return the forecast of a sensor.

    The forecast has the points at or after start_time, which defaults to now, and
    before end_time, which defaults to the end of the series.
    """
    if (found := _async_get_provider(hass, entity_id)) is None:
        raise NoForecastError(entity_id)
    provider, target = found
    forecast = await provider.async_internal_get_forecast(
        target, start_time or dt_util.utcnow(), end_time
    )
    if forecast is None:
        raise NoForecastError(entity_id)
    return forecast
