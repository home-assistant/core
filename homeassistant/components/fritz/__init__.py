"""Support for AVM Fritz!Box functions."""

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_FEATURE_DEVICE_TRACKING,
    DEFAULT_CONF_FEATURE_DEVICE_TRACKING,
    DEFAULT_SSL,
    DOMAIN,
    FRITZ_AUTH_EXCEPTIONS,
    FRITZ_SETUP_EXCEPTIONS,
    LOGGER,
    PLATFORMS,
)
from .coordinator import FRITZ_DATA_KEY, AvmWrapper, FritzConfigEntry, FritzData
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up fritzboxtools integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FritzConfigEntry) -> None:
    """Set up fritzboxtools from config entry."""
    LOGGER.debug("Setting up FRITZ!Box Tools component")

    if entry.data.get(CONF_SSL) is None:
        LOGGER.info("Set missing ssl option to config entry %s", entry.title)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_SSL: DEFAULT_SSL}
        )

    avm_wrapper = AvmWrapper(
        hass=hass,
        config_entry=entry,
        host=entry.data[CONF_HOST],
        port=entry.data[CONF_PORT],
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        use_tls=entry.data[CONF_SSL],
        device_discovery_enabled=entry.options.get(
            CONF_FEATURE_DEVICE_TRACKING, DEFAULT_CONF_FEATURE_DEVICE_TRACKING
        ),
    )

    hass.data.setdefault(FRITZ_DATA_KEY, FritzData())

    try:
        await avm_wrapper.async_setup(entry.options)
        upnp_disabled = "X_AVM-DE_UPnP1" in avm_wrapper.connection.services and (
            not (await avm_wrapper.async_get_upnp_configuration()).get("NewEnable")
        )
    except FRITZ_AUTH_EXCEPTIONS as ex:
        raise ConfigEntryAuthFailed from ex
    except FRITZ_SETUP_EXCEPTIONS as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="error_connecting",
            translation_placeholders={"error": str(ex)},
        ) from ex

    if upnp_disabled:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="error_upnp_disabled",
        )

    # A booting box may not serve igddesc.xml yet while tr64desc.xml already
    # works. fritzconnection then drops the UPnP IGD services without an error,
    # but in router mode the sensor and binary_sensor platforms need WANIPConn1
    # to set up, so wait for it.
    if (
        avm_wrapper.device_is_router
        and "WANIPConn1" not in avm_wrapper.connection.services
    ):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="error_igd_services_missing",
        )

    await avm_wrapper.async_config_entry_first_refresh()

    entry.runtime_data = avm_wrapper

    # Load the other platforms like switch
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: FritzConfigEntry) -> None:
    """Unload FRITZ!Box Tools config entry."""
    avm_wrapper = entry.runtime_data

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    fritz_data = hass.data[FRITZ_DATA_KEY]

    if avm_wrapper.unique_id in fritz_data.tracked:
        fritz_data.link_sensors.pop(avm_wrapper.unique_id)
        fritz_data.tracked.pop(avm_wrapper.unique_id)
        fritz_data.profile_switches.pop(avm_wrapper.unique_id)
        fritz_data.profile_selects.pop(avm_wrapper.unique_id)
        fritz_data.wol_buttons.pop(avm_wrapper.unique_id)

    if not bool(fritz_data.tracked):
        hass.data.pop(FRITZ_DATA_KEY)
