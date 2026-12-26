"""Support for (EMEA/EU-based) Honeywell TCC systems.

Such systems provide heating/cooling and DHW and include Evohome, Round Thermostat, and
others.

Note that the API used by this integration's client does not support cooling.
"""

import logging
from typing import TYPE_CHECKING, Final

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
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_LOCATION_IDX,
    DOMAIN,
    MANUFACTURER,
    SCAN_INTERVAL_DEFAULT,
    SCAN_INTERVAL_MINIMUM,
    STORAGE_VER,
)
from .coordinator import (
    EvoAccountCoordinator,
    EvoConfigEntry,
    EvoData,
    EvoLocationCoordinator,
)
from .helpers import as_camel_case
from .services import async_setup_services
from .storage import TokenManager, token_store

_LOGGER = logging.getLogger(__name__)

PLATFORMS: Final = [Platform.BUTTON, Platform.CLIMATE, Platform.WATER_HEATER]

_YAML_BREAKS_IN_HA_VERSION: Final = "2027.7.0"

_ISSUE_SHARED_LOCATION: Final = "shared_location"

# the entry that provides each TCS, as accounts can share a location
_TCS_PROVIDERS: HassKey[dict[str, str]] = HassKey(f"{DOMAIN}_tcs_providers")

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
    # (drop this in 2027.5.0, except refresh_system: 2027.7.0)
    for issue_id in (
        "deprecated_clear_zone_override_service",
        "deprecated_preset_reset",
        "deprecated_refresh_system_service",
        "deprecated_reset_system_service",
        "deprecated_set_system_mode_service",
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id)

    # Remove the token cache that was shared by every account (drop this in 2027.7.0)
    await Store(hass, STORAGE_VER, DOMAIN).async_remove()

    async_setup_services(hass)

    if DOMAIN not in config:
        return True

    conf = config[DOMAIN]
    data = {CONF_USERNAME: conf[CONF_USERNAME], CONF_PASSWORD: conf[CONF_PASSWORD]}
    hass.async_create_task(_async_import_yaml(hass, data))

    return True


async def _async_import_yaml(hass: HomeAssistant, data: ConfigType) -> None:
    """Import the YAML configuration, and raise the repair issues it needs."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=data
    )

    if result["type"] is FlowResultType.ABORT and result["reason"] not in (
        "already_configured",
        "already_in_progress",  # a UI flow for the account is creating its entry
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{result['reason']}",
            breaks_in_ha_version=_YAML_BREAKS_IN_HA_VERSION,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{result['reason']}",
        )
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_yaml",
        breaks_in_ha_version=_YAML_BREAKS_IN_HA_VERSION,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
    )


async def async_setup_entry(hass: HomeAssistant, entry: EvoConfigEntry) -> None:
    """Set up evohome from a config entry."""

    if TYPE_CHECKING:
        assert entry.unique_id is not None

    token_manager = TokenManager(
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        async_get_clientsession(hass),
        store=token_store(hass, entry.unique_id),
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

    if not any(loc.tcs for loc in account_coord.client.locations):
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="no_systems")

    _async_delete_shared_location_issues(hass, entry)

    providers = hass.data.setdefault(_TCS_PROVIDERS, {})

    @callback
    def _async_release_tcs() -> None:
        for tcs_id, entry_id in list(providers.items()):
            if entry_id == entry.entry_id:
                del providers[tcs_id]

    entry.async_on_unload(_async_release_tcs)

    location_coords: list[EvoLocationCoordinator] = []
    for location in account_coord.client.locations:
        if location.tcs is None:
            _LOGGER.debug("Ignoring location %s, as it has no TCS", location.id)
            continue

        # entity unique IDs are shared by every account with access to the location
        provider_id = providers.setdefault(location.tcs.id, entry.entry_id)
        if provider_id != entry.entry_id:
            other = hass.config_entries.async_get_entry(provider_id)
            if TYPE_CHECKING:
                assert other is not None
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"{_ISSUE_SHARED_LOCATION}_{entry.entry_id}_{location.tcs.id}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=_ISSUE_SHARED_LOCATION,
                translation_placeholders={
                    "location": location.name,
                    "account": entry.title,
                    "other_account": other.title,
                },
            )
            continue

        # the controller's device must exist before its zones/DHW are linked to it
        dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, location.tcs.id)},
            manufacturer=MANUFACTURER,
            model=as_camel_case(location.tcs.model),
            name=location.tcs.name,
        )

        location_coord = EvoLocationCoordinator(
            hass,
            _LOGGER,
            entry,
            account_coord,
            location,
            name=f"{DOMAIN}_location_coordinator_{location.id}",
            update_interval=SCAN_INTERVAL_DEFAULT,
        )
        await location_coord.async_config_entry_first_refresh()
        location_coords.append(location_coord)

    entry.runtime_data = EvoData(account=account_coord, locations=location_coords)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


@callback
def _async_delete_shared_location_issues(
    hass: HomeAssistant, entry: EvoConfigEntry
) -> None:
    """Delete the shared-location issues of an evohome entry."""
    prefix = f"{_ISSUE_SHARED_LOCATION}_{entry.entry_id}_"
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(prefix):
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_unload_entry(hass: HomeAssistant, entry: EvoConfigEntry) -> None:
    """Unload an evohome config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: EvoConfigEntry) -> None:
    """Remove the cached tokens and repair issues of a deleted evohome config entry."""
    if TYPE_CHECKING:
        assert entry.unique_id is not None
    await token_store(hass, entry.unique_id).async_remove()
    _async_delete_shared_location_issues(hass, entry)
