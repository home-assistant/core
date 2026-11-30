"""Support for (EMEA/EU-based) Honeywell TCC systems.

Such systems provide heating/cooling and DHW and include Evohome, Round Thermostat, and
others.

Note that the API used by this integration's client does not support cooling.
"""

from datetime import timedelta
import logging
from typing import Final

import evohomeasync as ec1
import evohomeasync2 as ec2
import probatio

from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_LOCATION_IDX,
    DOMAIN,
    SCAN_INTERVAL_DEFAULT,
    SCAN_INTERVAL_MINIMUM,
    STORAGE_KEY,
    STORAGE_VER,
)
from .coordinator import (
    EvoAccountCoordinator,
    EvoConfigEntry,
    EvoData,
    EvoLocationCoordinator,
)
from .services import async_setup_services
from .storage import TokenManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS: Final = [Platform.BUTTON, Platform.CLIMATE, Platform.WATER_HEATER]

CONFIG_SCHEMA: Final = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            {
                probatio.Required(CONF_USERNAME): cv.string,
                probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
                probatio.Optional(CONF_LOCATION_IDX, default=0): cv.positive_int,
                probatio.Optional(
                    CONF_SCAN_INTERVAL, default=SCAN_INTERVAL_DEFAULT
                ): probatio.All(
                    cv.time_period, probatio.Range(min=SCAN_INTERVAL_MINIMUM)
                ),
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Evohome integration."""

    # Remove any (persistent) repair issues for deprecations that have been completed
    for issue_id in (
        "deprecated_clear_zone_override_service",  # Remove in 2027.5.0
        "deprecated_preset_reset",  # Remove in 2027.5.0
        "deprecated_refresh_system_service",  # Remove in 2027.7.0
        "deprecated_reset_system_service",  # Remove in 2027.5.0
        "deprecated_set_system_mode_service",  # Remove in 2027.5.0
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id)

    async_setup_services(hass)

    if DOMAIN not in config:
        return True

    conf = config[DOMAIN]
    data = {
        CONF_USERNAME: conf[CONF_USERNAME],
        CONF_PASSWORD: conf[CONF_PASSWORD],
        CONF_LOCATION_IDX: conf[CONF_LOCATION_IDX],
        CONF_SCAN_INTERVAL: int(conf[CONF_SCAN_INTERVAL].total_seconds()),
    }

    # the import logs in, so only import a new or changed configuration
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries or entries[0].data != data:
        hass.async_create_task(_async_import_yaml(hass, data))

    return True


async def _async_import_yaml(hass: HomeAssistant, data: ConfigType) -> None:
    """Import the YAML configuration, and raise an issue if that failed."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=data
    )

    if (
        result["type"] is FlowResultType.ABORT
        and result["reason"] != "already_configured"
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"yaml_import_failed_{result['reason']}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key=f"yaml_import_failed_{result['reason']}",
        )


async def async_setup_entry(hass: HomeAssistant, entry: EvoConfigEntry) -> None:
    """Set up evohome from a config entry."""

    token_manager = TokenManager(
        hass,
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        async_get_clientsession(hass),
    )
    account_coord = EvoAccountCoordinator(
        hass,
        _LOGGER,
        entry,
        ec2.EvohomeClient(token_manager),
        name=f"{DOMAIN}_account_coordinator",
        update_interval=SCAN_INTERVAL_DEFAULT,
        client_v1=ec1.EvohomeClient(token_manager),
    )
    await account_coord.async_config_entry_first_refresh()

    locations = account_coord.client.locations
    loc_idx = entry.data[CONF_LOCATION_IDX]

    if loc_idx >= len(locations):
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="location_idx_invalid",
            translation_placeholders={
                "location_idx": str(loc_idx),
                "max_idx": str(len(locations) - 1),
            },
        )

    location = locations[loc_idx]
    if location.tcs is None:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="location_has_no_system",
            translation_placeholders={"location_id": location.id},
        )

    location_coord = EvoLocationCoordinator(
        hass,
        _LOGGER,
        entry,
        account_coord,
        location,
        name=f"{DOMAIN}_location_coordinator_{location.id}",
        update_interval=timedelta(seconds=entry.data[CONF_SCAN_INTERVAL]),
    )
    await location_coord.async_config_entry_first_refresh()

    entry.runtime_data = EvoData(account=account_coord, locations=[location_coord])

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: EvoConfigEntry) -> None:
    """Unload an evohome config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: EvoConfigEntry) -> None:
    """Remove the cached tokens of a deleted evohome config entry."""
    await Store(hass, STORAGE_VER, STORAGE_KEY).async_remove()
