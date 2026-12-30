"""The Repetier-Server integration."""

from typing import Any

import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_MONITORED_CONDITIONS,
    CONF_NAME,
    CONF_PORT,
    CONF_SENSORS,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify as util_slugify

from .const import DEFAULT_PORT, DOMAIN
from .coordinator import RepetierConfigEntry, RepetierDataUpdateCoordinator

DEFAULT_NAME = "RepetierServer"
INTEGRATION_TITLE = "Repetier-Server"
MANUFACTURER = "Repetier"
YAML_BREAKS_IN_VERSION = "2027.7.0"
IMPORT_ERROR_REASONS = frozenset({"cannot_connect", "invalid_auth", "unknown"})

PLATFORMS: list[Platform] = [Platform.SENSOR]

LEGACY_MONITORED_CONDITIONS = (
    "bed_temperature",
    "extruder_temperature",
    "chamber_temperature",
    "current_state",
    "current_job",
    "job_end",
    "job_start",
)


def _has_all_unique_names(value: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate that YAML entries have unique names."""
    names = [util_slugify(printer[CONF_NAME]) for printer in value]
    probatio.Schema(probatio.Unique())(names)
    return value


SENSOR_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            CONF_MONITORED_CONDITIONS, default=list(LEGACY_MONITORED_CONDITIONS)
        ): probatio.All(
            probatio.EnsureList(), [probatio.In(LEGACY_MONITORED_CONDITIONS)]
        ),
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)

CONFIG_SCHEMA = probatio.Schema(
    {
        probatio.Optional(DOMAIN): probatio.All(
            probatio.EnsureList(),
            [
                probatio.Schema(
                    {
                        probatio.Required(probatio.Secret(CONF_API_KEY)): cv.string,
                        probatio.Required(CONF_HOST): cv.string,
                        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): (
                            probatio.Port()
                        ),
                        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
                        probatio.Optional(CONF_SENSORS, default={}): SENSOR_SCHEMA,
                    }
                )
            ],
            _has_all_unique_names,
        )
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Repetier-Server from legacy YAML configuration."""
    if (conf := config.get(DOMAIN)) is None:
        return True
    hass.async_create_task(_async_import_yaml(hass, conf))
    return True


async def _async_import_yaml(
    hass: HomeAssistant, import_data: list[dict[str, Any]]
) -> None:
    """Import legacy YAML servers into config entries."""
    # Run sequentially so duplicate YAML entries abort with already_configured.
    results = [
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=data
        )
        for data in import_data
    ]
    abort_reasons = {
        result["reason"]
        for result in results
        if result["type"] is FlowResultType.ABORT
        and result["reason"] != "already_configured"
    }
    for reason in abort_reasons & IMPORT_ERROR_REASONS:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_{reason}",
            breaks_in_ha_version=YAML_BREAKS_IN_VERSION,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"deprecated_yaml_import_issue_{reason}",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": INTEGRATION_TITLE,
            },
        )
    # Only tell users to remove all YAML when every configured server imported.
    if abort_reasons:
        return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version=YAML_BREAKS_IN_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )


async def async_setup_entry(hass: HomeAssistant, entry: RepetierConfigEntry) -> None:
    """Set up Repetier-Server from a config entry."""
    coordinator = RepetierDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    device_registry = dr.async_get(hass)
    server = coordinator.data.server
    hub_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, server.server_uuid)},
        manufacturer=MANUFACTURER,
        model=server.name or INTEGRATION_TITLE,
        name=server.server_name or server.name or INTEGRATION_TITLE,
        sw_version=server.version or None,
        entry_type=dr.DeviceEntryType.SERVICE,
        configuration_url=coordinator.configuration_url,
    )
    coordinator.hub_device_id = hub_device.id

    @callback
    def _async_sync_devices() -> None:
        """Sync hub/printer device metadata and remove stale printer devices."""
        if not coordinator.last_update_success:
            return
        current_server = coordinator.data.server
        server_uuid = current_server.server_uuid
        hub_identifier = (DOMAIN, server_uuid)
        printer_identifiers = {
            (DOMAIN, f"{server_uuid}_{slug}"): printer
            for slug, printer in coordinator.data.printers.items()
        }
        active_identifiers = {hub_identifier, *printer_identifiers}
        for device in dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        ):
            if not (device.identifiers & active_identifiers):
                device_registry.async_remove_device(device.id)
                continue
            if hub_identifier in device.identifiers:
                hub_updates: dict[str, Any] = {}
                hub_name = (
                    current_server.server_name
                    or current_server.name
                    or INTEGRATION_TITLE
                )
                hub_version = current_server.version or None
                if device.name != hub_name:
                    hub_updates["name"] = hub_name
                if device.sw_version != hub_version:
                    hub_updates["sw_version"] = hub_version
                if hub_updates:
                    device_registry.async_update_device(device.id, **hub_updates)
                continue
            for identifier in device.identifiers:
                if (printer := printer_identifiers.get(identifier)) is not None:
                    updates: dict[str, Any] = {}
                    if device.name != printer.name:
                        updates["name"] = printer.name
                    if (
                        printer.firmware is not None
                        and device.sw_version != printer.firmware
                    ):
                        updates["sw_version"] = printer.firmware
                    if updates:
                        device_registry.async_update_device(device.id, **updates)
                    break

    _async_sync_devices()
    entry.async_on_unload(coordinator.async_add_listener(_async_sync_devices))

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_listening()


async def async_unload_entry(hass: HomeAssistant, entry: RepetierConfigEntry) -> None:
    """Unload a Repetier-Server config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: RepetierConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow manual removal of a printer device no longer present on the server."""
    if config_entry.state is not ConfigEntryState.LOADED:
        return False
    coordinator = config_entry.runtime_data
    server_uuid = coordinator.data.server.server_uuid
    active_identifiers = {
        (DOMAIN, server_uuid),
        *((DOMAIN, f"{server_uuid}_{slug}") for slug in coordinator.data.printers),
    }
    return not (device_entry.identifiers & active_identifiers)
