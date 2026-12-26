"""Support for Modbus."""

from typing import Any

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_DEVICE,
    CONF_ENTITIES,
    CONF_NAME,
    CONF_UNIQUE_ID,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.frame import ReportBehavior, report_usage
from homeassistant.helpers.typing import ConfigType

from . import websocket_api
from .connection import ModbusDeviceInUseError, async_get_temporary_unit, async_get_unit
from .const import (
    CONF_ENTITY_PLATFORM,
    DATA_MODBUS_HUBS,
    DATA_YAML_HUBS,
    DOMAIN,
    PLATFORMS,
    SUBENTRY_TYPE_DEVICE,
)
from .modbus import ModbusHub, async_modbus_setup
from .schemas import CONFIG_SCHEMA
from .services import async_import_yaml_hubs, async_setup_services

__all__ = [
    "CONFIG_SCHEMA",
    "ModbusDeviceInUseError",
    "ModbusHub",
    "async_get_temporary_unit",
    "async_get_unit",
    "get_hub",
]

type ModbusConfigEntry = ConfigEntry[ModbusHub]


def get_hub(hass: HomeAssistant, name: str) -> ModbusHub:
    """Return modbus hub with name.

    Deprecated. Use `async_get_unit` instead, which builds a connection from
    credentials the integration holds rather than attaching to a hub the user
    configured in YAML under a name the integration has to be told.
    """
    report_usage(
        "calls `modbus.get_hub`, which is deprecated in favour of "
        "`modbus.async_get_unit`. Collect the connection details in your own "
        "config flow and ask for a unit on them",
        breaks_in_ha_version="2027.10",
        core_behavior=ReportBehavior.IGNORE,
        core_integration_behavior=ReportBehavior.IGNORE,
        custom_integration_behavior=ReportBehavior.LOG,
        # get_hub is defined here, so its own frame is the first one the stack
        # walk meets. Without this it reports modbus every time, and the core
        # behavior above then silences the caller it was meant to name.
        exclude_integrations={DOMAIN},
    )
    return hass.data[DATA_MODBUS_HUBS][name]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Modbus component."""
    async_setup_services(hass)
    websocket_api.async_setup(hass)

    if DOMAIN not in config:
        return True

    if not await async_modbus_setup(hass, config):
        return False

    yaml_hubs = {hub[CONF_NAME] for hub in config[DOMAIN]}
    hass.data[DATA_YAML_HUBS] = yaml_hubs
    hass.async_create_task(async_import_yaml_hubs(hass, config[DOMAIN]))

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.7.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "Modbus",
        },
    )
    return True


def async_get_platform_configs(
    entry: ModbusConfigEntry, platform: Platform, config_key: str
) -> list[tuple[str | None, dict[str, Any]]]:
    """Return the YAML-imported and UI-configured entities for a platform."""
    configs: list[tuple[str | None, dict[str, Any]]] = []
    for config in entry.data.get(config_key, []):
        unique_id = config.get(CONF_UNIQUE_ID) or (
            f"{entry.entry_id}_{platform}_{config[CONF_NAME].encode().hex()}"
        )
        device = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{unique_id}")},
            name=config[CONF_NAME],
        )
        configs.append(
            (None, {**config, CONF_UNIQUE_ID: unique_id, CONF_DEVICE: device})
        )
    for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        device = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)}, name=subentry.title
        )
        configs.extend(
            (subentry.subentry_id, {**config, CONF_DEVICE: device})
            for config in subentry.data[CONF_ENTITIES]
            if config[CONF_ENTITY_PLATFORM] == platform
        )
    return configs


def async_is_yaml_managed(hass: HomeAssistant, entry: ModbusConfigEntry) -> bool:
    """Return if the entry mirrors a hub still defined in YAML."""
    return entry.source == SOURCE_IMPORT and entry.data[CONF_NAME] in hass.data.get(
        DATA_YAML_HUBS, set()
    )


async def async_setup_entry(hass: HomeAssistant, entry: ModbusConfigEntry) -> None:
    """Set up a Modbus connection from a config entry."""
    if async_is_yaml_managed(hass, entry):
        # YAML remains authoritative until the user removes it. The imported
        # entry is ready to take over on the first restart without YAML.
        return
    hub_config = dict(entry.data)
    for platform, conf_key in PLATFORMS:
        hub_config[conf_key] = [
            config
            for _, config in async_get_platform_configs(entry, platform, conf_key)
        ]
    hub = ModbusHub(hass, hub_config)
    hub.entry_id = entry.entry_id
    if any(
        hub.name == other.name or hub.endpoint == other.endpoint
        for other in hass.data.get(DATA_MODBUS_HUBS, {}).values()
    ):
        raise ConfigEntryError(f"Hub {hub.name} conflicts with an active hub")
    if not await hub.async_setup():
        raise ConfigEntryError("Unable to initialize the Modbus connection")

    async def _async_stop(event: Event) -> None:
        """Close the hub when Home Assistant stops."""
        await hub.async_close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    entry.runtime_data = hub
    hass.data.setdefault(DATA_MODBUS_HUBS, {})[hub.name] = hub

    async def _async_cleanup_hub() -> None:
        """Close the hub and remove its registration."""
        await hub.async_close()
        hubs = hass.data.get(DATA_MODBUS_HUBS)
        if hubs is not None and hubs.get(hub.name) is hub:
            hubs.pop(hub.name)

    entry.async_on_unload(_async_cleanup_hub)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(
        entry, tuple(platform for platform, _ in PLATFORMS)
    )


async def _async_update_listener(hass: HomeAssistant, entry: ModbusConfigEntry) -> None:
    """Reload an entry when its devices change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ModbusConfigEntry) -> None:
    """Unload a Modbus config entry."""
    if not hasattr(entry, "runtime_data"):
        return
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, tuple(platform for platform, _ in PLATFORMS)
    )
    await entry.runtime_data.async_close()
    hubs = hass.data.get(DATA_MODBUS_HUBS)
    if hubs is not None and hubs.get(entry.runtime_data.name) is entry.runtime_data:
        hubs.pop(entry.runtime_data.name)
