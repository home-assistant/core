"""HAVEN IAQ local API integration."""

from haveniaq import (
    HavenApiError,
    HavenClient,
    HavenUnsupportedApiVersionError,
    HavenUnsupportedProductError,
    ProductType,
)

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .coordinator import (
    HavenConfigEntry,
    HavenControllerCoordinator,
    HavenMonitorCoordinator,
)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: HavenConfigEntry) -> None:
    """Set up HAVEN IAQ from a config entry."""
    host = entry.data[CONF_HOST]
    client = HavenClient(host, session=async_get_clientsession(hass))
    try:
        info = await client.get_info()
    except HavenUnsupportedApiVersionError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_api_version",
        ) from err
    except HavenUnsupportedProductError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_product",
        ) from err
    except HavenApiError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="update_error",
        ) from err

    if info.serial_number != entry.unique_id:
        # Wait for rediscovery if DHCP assigned the address to another device.
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="unexpected_device",
            translation_placeholders={
                "host": host,
                "expected_serial": str(entry.unique_id),
                "actual_serial": info.serial_number,
            },
        )

    coordinator: HavenMonitorCoordinator | HavenControllerCoordinator
    if info.product_type == ProductType.CENTRAL_AIR_CONTROLLER:
        coordinator = HavenControllerCoordinator(hass, entry, client, info)
    else:
        coordinator = HavenMonitorCoordinator(hass, entry, client, info)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: HavenConfigEntry) -> None:
    """Unload a HAVEN IAQ config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
