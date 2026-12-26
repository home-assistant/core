"""The Grandstream Home integration."""

import asyncio
from collections.abc import Awaitable, Callable
from enum import StrEnum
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
    CONF_WEBHOOK_ID,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.network import NoURLAvailableError

from .const import CONF_SW_VERSION, DOMAIN
from .coordinator import (
    GrandstreamConfigEntry,
    GrandstreamCoordinator,
    GrandstreamRuntimeData,
)
from .receiver import async_setup_receiver

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.EVENT, Platform.SENSOR]


class PushUrlRegistration(StrEnum):
    """The result of a push URL registration on the device."""

    SUCCESS = "success"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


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
    hass: HomeAssistant,
    api: GDSPhoneAPI,
    status_url: str,
    ha_instance_id: str | None,
    *,
    log_failure: bool = True,
) -> PushUrlRegistration:
    """Write the event push URLs on the device; an offline device must not block setup."""
    try:
        # The firmware only starts pushing events when the command URL is set too
        result = await hass.async_add_executor_job(
            api.register_ha_urls, status_url, status_url, ha_instance_id
        )
    except RuntimeError as err:
        # the library only raises when it knows the device cannot be reached
        if log_failure:
            _LOGGER.warning("Failed to update the device push URLs: %s", err)
        return PushUrlRegistration.FAILED

    if result.get("response") != "success":
        # the library swallows transport errors and reports them as an error reply,
        # so only its online flag separates an unreachable device from a rejection
        if not api.is_online:
            if log_failure:
                _LOGGER.warning(
                    "Device unreachable while updating the push URLs: %s", result
                )
            return PushUrlRegistration.FAILED
        if log_failure:
            _LOGGER.warning("Device rejected the push URL update: %s", result)
        return PushUrlRegistration.UNSUPPORTED

    return PushUrlRegistration.SUCCESS


def _async_register_push_url_retry(
    hass: HomeAssistant,
    entry: GrandstreamConfigEntry,
    coordinator: GrandstreamCoordinator,
    api: GDSPhoneAPI,
    push_url: str,
) -> Callable[[], Awaitable[None]]:
    """Retry the push URL registration while the device is unreachable.

    Return a callable that stops the retries and waits for a registration that is
    already running, so that a slow device cannot answer after the URLs are cleared.
    """
    unsubscribe: Callable[[], None] | None = None
    task: asyncio.Task[None] | None = None

    @callback
    def _async_stop_scheduling() -> None:
        """Stop scheduling retries, the coordinator must not poll for them only."""
        nonlocal unsubscribe
        if unsubscribe is not None:
            unsubscribe()
            unsubscribe = None

    async def _async_retry_push_urls() -> None:
        registration = await _async_set_device_push_urls(
            hass, api, push_url, entry.entry_id, log_failure=False
        )
        if registration is PushUrlRegistration.FAILED:
            return
        # the device either accepted the URLs or does not support them at all
        _async_stop_scheduling()
        if registration is PushUrlRegistration.UNSUPPORTED:
            _LOGGER.debug("The device does not support event notifications")
        else:
            entry.runtime_data.push_url_registered = True
            _LOGGER.debug("Registered the device push URLs on the device")

    @callback
    def _async_schedule_retry() -> None:
        nonlocal task
        if task is not None and not task.done():
            return
        task = entry.async_create_background_task(
            hass, _async_retry_push_urls(), "grandstream_home_push_url_retry"
        )

    async def _async_stop_retry() -> None:
        nonlocal task
        _async_stop_scheduling()
        if task is not None:
            await task
            task = None

    unsubscribe = coordinator.async_add_listener(_async_schedule_retry)
    entry.async_on_unload(_async_stop_scheduling)

    return _async_stop_retry


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: GrandstreamConfigEntry
) -> None:
    """Migrate a config entry to the current version."""
    if config_entry.minor_version < 2:
        # entries added before the webhook receiver have no notification webhook
        hass.config_entries.async_update_entry(
            config_entry,
            data={**config_entry.data, CONF_WEBHOOK_ID: webhook.async_generate_id()},
            minor_version=2,
        )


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

    webhook_id = entry.data[CONF_WEBHOOK_ID]

    entry.async_on_unload(async_setup_receiver(hass, entry.entry_id, webhook_id))

    # The event entities must listen for the notifications before the device
    # starts pushing them, otherwise the first notifications are lost
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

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
        registration = await _async_set_device_push_urls(
            hass, api, push_url, entry.entry_id
        )
        entry.runtime_data.push_url_registered = (
            registration is PushUrlRegistration.SUCCESS
        )
        if registration is PushUrlRegistration.FAILED:
            entry.runtime_data.push_url_retry = _async_register_push_url_retry(
                hass, entry, coordinator, api, push_url
            )

    _LOGGER.debug("Integration setup completed for %s", entry.title)


async def async_unload_entry(
    hass: HomeAssistant, entry: GrandstreamConfigEntry
) -> None:
    """Unload config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    runtime_data = entry.runtime_data
    if runtime_data.push_url_retry is not None:
        # a registration still running would answer after the clear and restore the URL
        await runtime_data.push_url_retry()

    if runtime_data.push_url_registered:
        # an entry that never wrote a URL must not wipe the configuration of the device
        await _async_set_device_push_urls(hass, runtime_data.api, "", None)
