"""The Grandstream Home integration."""

import logging

from grandstream_home_api import GDSPhoneAPI, attempt_login, create_device_api_instance

from homeassistant.components import webhook
from homeassistant.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_TYPE,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.network import NoURLAvailableError

from .const import CONF_SW_VERSION, CONF_WEBHOOK_ID, DOMAIN
from .coordinator import (
    GrandstreamConfigEntry,
    GrandstreamCoordinator,
    GrandstreamRuntimeData,
)
from .receiver import async_setup_receiver, async_unload_receiver

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.EVENT, Platform.SENSOR]


def _create_device_info(
    unique_id: str,
    device_model: str,
    product_model: str | None,
    mac_address: str | None,
    firmware_version: str | None,
) -> DeviceInfo:
    """Create device info for Home Assistant."""
    connections: set[tuple[str, str]] = set()
    if mac_address:
        connections.add((dr.CONNECTION_NETWORK_MAC, mac_address))

    return DeviceInfo(
        identifiers={(DOMAIN, unique_id)},
        manufacturer="Grandstream",
        model=product_model or device_model,
        sw_version=firmware_version,
        connections=connections,
    )


async def _setup_api(hass: HomeAssistant, entry: GrandstreamConfigEntry) -> GDSPhoneAPI:
    """Set up and initialize API with error handling."""
    host = entry.data[CONF_HOST]
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    port = entry.data[CONF_PORT]
    verify_ssl = entry.data[CONF_VERIFY_SSL]
    device_model = entry.data[CONF_TYPE]

    api = create_device_api_instance(
        device_type=device_model,
        host=host,
        username=username,
        password=password,
        port=port,
        verify_ssl=verify_ssl,
    )

    try:
        success, error_type = await hass.async_add_executor_job(attempt_login, api)
    except TimeoutError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_timeout",
        ) from err
    except OSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_error",
        ) from err
    except RuntimeError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="api_setup_failed",
        ) from err

    if success:
        return api

    if error_type == "offline":
        _LOGGER.debug("Device is offline or unreachable")
        return api

    if error_type == "ha_control_disabled":
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="ha_control_disabled",
        )

    if error_type == "account_locked":
        _LOGGER.debug("Account is temporarily locked, integration will retry later")
        return api

    raise ConfigEntryNotReady(
        translation_domain=DOMAIN,
        translation_key="invalid_auth",
    )


async def _async_set_device_push_urls(
    hass: HomeAssistant, api: GDSPhoneAPI, status_url: str, ha_instance_id: str | None
) -> None:
    """Write the event push URLs on the device; an offline device must not block setup."""
    try:
        # The firmware only starts pushing events when the command URL is set too
        result = await hass.async_add_executor_job(
            api.register_ha_urls, status_url, status_url, ha_instance_id
        )
    except (OSError, RuntimeError, ValueError) as err:
        _LOGGER.warning("Failed to update the device push URLs: %s", err)
        return

    if result.get("response") != "success":
        _LOGGER.warning("Device rejected the push URL update: %s", result)


async def _async_get_webhook_id(
    hass: HomeAssistant, entry: GrandstreamConfigEntry
) -> str:
    """Return the webhook id of the entry and generate one for older entries."""
    if webhook_id := entry.data.get(CONF_WEBHOOK_ID):
        return webhook_id

    webhook_id = webhook.async_generate_id()
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_WEBHOOK_ID: webhook_id}
    )
    _LOGGER.debug("Generated a webhook id for entry %s", entry.entry_id)
    return webhook_id


async def async_setup_entry(hass: HomeAssistant, entry: GrandstreamConfigEntry) -> None:
    """Set up Grandstream Home integration."""
    _LOGGER.debug("Starting integration initialization: %s", entry.entry_id)

    device_model = entry.data[CONF_TYPE]
    product_model = entry.data.get(CONF_MODEL)

    api = await _setup_api(hass, entry)

    # unique_id is only set when the device MAC is known; the entry id
    # keeps the device identity stable otherwise
    device_unique_id = entry.unique_id or entry.entry_id

    mac_address = api.device_mac
    discovery_version = entry.data.get(CONF_SW_VERSION)

    device_info = _create_device_info(
        unique_id=device_unique_id,
        device_model=device_model,
        product_model=product_model,
        mac_address=mac_address,
        firmware_version=discovery_version,
    )

    coordinator = GrandstreamCoordinator(hass, entry, api, discovery_version)

    # The runtime data must exist before the first refresh
    entry.runtime_data = GrandstreamRuntimeData(
        api=api,
        coordinator=coordinator,
        device_info=device_info,
        device_model=device_model,
        product_model=product_model,
        unique_id=device_unique_id,
    )

    await coordinator.async_config_entry_first_refresh()

    webhook_id = await _async_get_webhook_id(hass, entry)

    entry.async_on_unload(await async_setup_receiver(hass, entry.entry_id, webhook_id))

    try:
        push_url = webhook.async_generate_url(
            hass,
            webhook_id,
            allow_external=False,
            prefer_external=False,
        )
    except NoURLAvailableError as err:
        _LOGGER.warning(
            "Cannot reach the device with notifications: %s. The device will not "
            "report events until an internal URL is configured",
            err,
        )
    else:
        await _async_set_device_push_urls(hass, api, push_url, entry.entry_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _LOGGER.debug("Integration setup completed for %s", entry.title)


async def async_unload_entry(
    hass: HomeAssistant, entry: GrandstreamConfigEntry
) -> None:
    """Unload config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await _async_set_device_push_urls(hass, entry.runtime_data.api, "", None)
    async_unload_receiver(hass, entry.data[CONF_WEBHOOK_ID])
