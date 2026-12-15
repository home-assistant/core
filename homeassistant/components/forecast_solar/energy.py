"""Energy platform."""

from homeassistant.core import HomeAssistant

from .coordinator import ForecastSolarDataUpdateCoordinator, energy_by_period_start


async def async_get_solar_forecast(
    hass: HomeAssistant, config_entry_id: str
) -> dict[str, dict[str, float | int]] | None:
    """Get solar forecast for a config entry ID."""
    entry = hass.config_entries.async_get_entry(config_entry_id)
    if entry is None or not isinstance(
        coordinator := getattr(entry, "runtime_data", None),
        ForecastSolarDataUpdateCoordinator,
    ):
        return None

    return {
        "wh_hours": {
            timestamp.isoformat(): val
            for timestamp, val in energy_by_period_start(
                coordinator.data.wh_period
            ).items()
        }
    }
