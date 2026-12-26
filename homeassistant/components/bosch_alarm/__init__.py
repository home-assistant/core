"""The Bosch Alarm integration."""

from ssl import SSLError

from bosch_alarm_mode2 import Panel
from bosch_alarm_mode2.const import PANEL_FAMILY
from yarl import URL

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PASSWORD, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from homeassistant.helpers.typing import ConfigType

from .const import CONF_INSTALLER_CODE, CONF_USER_CODE, DOMAIN
from .coordinator import FIRMWARE_COORDINATOR_KEY, BoschAlarmFirmwareCoordinator
from .entity import network_module_unique_id, network_module_unique_id_prefix
from .services import async_setup_services
from .types import BoschAlarmConfigEntry

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up bosch alarm services."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BoschAlarmConfigEntry) -> None:
    """Set up Bosch Alarm from a config entry."""

    panel = Panel(
        host=entry.data[CONF_HOST],
        port=entry.data[CONF_PORT],
        automation_code=entry.data.get(CONF_PASSWORD),
        installer_or_user_code=entry.data.get(
            CONF_INSTALLER_CODE, entry.data.get(CONF_USER_CODE)
        ),
    )
    try:
        await panel.connect(
            Panel.LOAD_EXTENDED_INFO | Panel.LOAD_ENTITIES | Panel.LOAD_STATUS
        )
    except (PermissionError, ValueError) as err:
        await panel.disconnect()
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="authentication_failed"
        ) from err
    except (TimeoutError, OSError, ConnectionRefusedError, SSLError) as err:
        await panel.disconnect()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err

    entry.runtime_data = panel

    device_registry = dr.async_get(hass)

    mac = entry.data.get(CONF_MAC)

    # B and G series panels have no web interface.
    configuration_url = (
        None
        if panel.model.family in (PANEL_FAMILY.B_SERIES, PANEL_FAMILY.G_SERIES)
        else URL.build(scheme="https", host=entry.data[CONF_HOST])
    )

    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        configuration_url=configuration_url,
        connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        name=f"Bosch {panel.model.name}",
        manufacturer="Bosch Security Systems",
        model=panel.model.name,
        sw_version=panel.firmware_version,
    )

    coordinator = hass.data.get(FIRMWARE_COORDINATOR_KEY)
    # Unloading cancels the pending retry, so retry when set up again.
    if coordinator is None or not coordinator.last_update_success:
        if coordinator is None:
            coordinator = BoschAlarmFirmwareCoordinator(hass)
            hass.data[FIRMWARE_COORDINATOR_KEY] = coordinator
        # Not tied to the entry, as unloading it would cancel the fetch for all panels.
        hass.async_create_background_task(
            coordinator.async_refresh(), "bosch_alarm firmware catalog refresh"
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: BoschAlarmConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.disconnect()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: BoschAlarmConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Allow removing the device of a network module the panel no longer reports."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    unique_id = entry.unique_id or entry.entry_id
    fitted = {
        network_module_unique_id(unique_id, module.index)
        for module in entry.runtime_data.network_modules
    }
    prefix = network_module_unique_id_prefix(unique_id)
    return any(
        domain == DOMAIN and identifier.startswith(prefix) and identifier not in fitted
        for domain, identifier in device_entry.identifiers
    )
