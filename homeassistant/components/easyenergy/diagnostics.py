"""Diagnostics support for easyEnergy."""

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import EasyEnergyConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EasyEnergyConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator_data = entry.runtime_data.data
    energy_today = coordinator_data.energy_today
    gas_today = coordinator_data.gas_today

    return {
        "entry": {
            "title": entry.title,
        },
        "energy_usage": {
            "current_hour_price": energy_today.current_price,
            "next_hour_price": coordinator_data.next_hour_energy_price(),
            "average_price": energy_today.average_price,
            "max_price": energy_today.extreme_prices[1],
            "min_price": energy_today.extreme_prices[0],
            "highest_price_time": energy_today.highest_price_time,
            "lowest_price_time": energy_today.lowest_price_time,
            "percentage_of_max": energy_today.pct_of_max,
        },
        "energy_return": {
            "current_hour_price": energy_today.current_return_price,
            "next_hour_price": coordinator_data.next_hour_energy_price(
                return_price=True
            ),
            "average_price": energy_today.average_return_price,
            "max_price": energy_today.extreme_return_prices[1],
            "min_price": energy_today.extreme_return_prices[0],
            "highest_price_time": energy_today.highest_return_price_time,
            "lowest_price_time": energy_today.lowest_return_price_time,
            "percentage_of_max": energy_today.pct_of_max_return,
        },
        "gas": {
            "current_hour_price": gas_today.current_price if gas_today else None,
            "next_hour_price": coordinator_data.next_hour_gas_price,
        },
    }
