"""Helpers to read forecasts by target sensor."""

from datetime import datetime

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DATA_COMPONENT, DOMAIN
from .entity import async_get_target_sensor
from .models import Forecast, ForecastUnavailableError, NoForecastError

_OPTION_PROVIDER_ID = "provider_id"


@callback
def _async_get_provider_entry(
    hass: HomeAssistant, entity_id: str
) -> tuple[er.RegistryEntry, er.RegistryEntry] | None:
    """Return the registry entries of a sensor and of its provider.

    The provider is the one stored on the sensor. Without one, the providers of the
    config entry of the sensor are asked, and the one found is stored. A stored
    provider is cleared when it is no longer in the registry or no longer forecasts
    the sensor.
    """
    entity_registry = er.async_get(hass)
    if (
        (target := entity_registry.async_get(entity_id)) is None
        or target.domain != SENSOR_DOMAIN
        or target.disabled
    ):
        return None

    component = hass.data[DATA_COMPONENT]
    if (options := target.options.get(DOMAIN)) is not None:
        provider_entry = entity_registry.async_get(options[_OPTION_PROVIDER_ID])
        if provider_entry is not None:
            if provider_entry.disabled:
                return None
            provider = component.get_entity(provider_entry.entity_id)
            if provider is None or provider.has_forecast(target):
                return target, provider_entry
        target = entity_registry.async_update_entity_options(entity_id, DOMAIN, None)

    if target.config_entry_id is None or async_get_target_sensor(hass, target) is None:
        return None
    for entry in er.async_entries_for_config_entry(
        entity_registry, target.config_entry_id
    ):
        if (
            entry.domain == DOMAIN
            and (provider := component.get_entity(entry.entity_id)) is not None
            and provider.has_forecast(target)
        ):
            target = entity_registry.async_update_entity_options(
                entity_id, DOMAIN, {_OPTION_PROVIDER_ID: entry.id}
            )
            return target, entry
    return None


@callback
def async_has_forecast(hass: HomeAssistant, entity_id: str) -> bool:
    """Return if a provider forecasts the sensor, without building points.

    This is also true when the provider of the sensor is not loaded.
    """
    return _async_get_provider_entry(hass, entity_id) is not None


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
    if (found := _async_get_provider_entry(hass, entity_id)) is None:
        raise NoForecastError(entity_id)
    target, provider_entry = found
    provider = hass.data[DATA_COMPONENT].get_entity(provider_entry.entity_id)
    if provider is None:
        raise ForecastUnavailableError(entity_id)
    return await provider.async_internal_get_forecast(
        target, start_time or dt_util.utcnow(), end_time
    )
