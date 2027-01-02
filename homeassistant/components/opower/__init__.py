"""The Opower integration."""

from opower import select_utility

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import issue_registry as ir

from .const import CONF_UTILITY, DOMAIN
from .coordinator import (
    OpowerConfigEntry,
    OpowerCoordinator,
    OpowerRuntimeData,
    OpowerStatisticsCoordinator,
)

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: OpowerConfigEntry) -> None:
    """Set up Opower from a config entry."""
    utility_name = entry.data[CONF_UTILITY]
    try:
        select_utility(utility_name)
    except ValueError as err:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"unsupported_utility_{entry.entry_id}",
            config_entry_id=entry.entry_id,
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key="unsupported_utility",
            translation_placeholders={"utility": utility_name},
            data={
                "entry_id": entry.entry_id,
                "utility": utility_name,
                "title": entry.title,
            },
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_utility",
            translation_placeholders={"utility": utility_name},
        ) from err

    coordinator = OpowerCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    statistics_coordinator = OpowerStatisticsCoordinator(hass, entry, coordinator.api)
    entry.runtime_data = OpowerRuntimeData(
        coordinator=coordinator,
        statistics_coordinator=statistics_coordinator,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(
        hass,
        statistics_coordinator.async_refresh(),
        f"{DOMAIN}_{entry.entry_id}_statistics",
    )


async def async_unload_entry(hass: HomeAssistant, entry: OpowerConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
