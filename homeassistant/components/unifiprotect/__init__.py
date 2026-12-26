"""UniFi Protect Platform."""

from datetime import timedelta
import logging
from typing import NoReturn

from aiohttp.client_exceptions import ServerDisconnectedError
from uiprotect import ProtectApiClient
from uiprotect.api import DEVICE_UPDATE_INTERVAL
from uiprotect.data import Bootstrap, ModelType
from uiprotect.data.public_devices import PublicDeviceModel, PublicNVR
from uiprotect.exceptions import BadRequest, ClientError, NotAuthorized

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.issue_registry import IssueSeverity
from homeassistant.helpers.typing import ConfigType

from .const import (
    AUTH_RETRIES,
    CONF_ALLOW_EA,
    DEFAULT_BRAND,
    DEVICES_THAT_ADOPT,
    DOMAIN,
    MIN_REQUIRED_PROTECT_V,
    PLATFORMS,
    PUBLIC_ONLY_PLATFORMS,
)
from .data import ProtectData, UFPConfigEntry
from .migrate import (
    async_migrate_data,
    async_remove_private_api_entities,
    async_remove_sense_setting_mirrors,
)
from .services import async_setup_services
from .utils import (
    _async_unifi_mac_from_hass,
    async_create_api_client,
    async_create_session_client,
    async_get_devices,
)
from .views import (
    SnapshotProxyView,
    ThumbnailProxyView,
    VideoEventProxyView,
    VideoProxyView,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=DEVICE_UPDATE_INTERVAL)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the UniFi Protect."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UFPConfigEntry) -> None:
    """Set up the UniFi Protect config entries."""

    protect = async_create_api_client(hass, entry)
    _LOGGER.debug("Connect to UniFi Protect")

    # Reuse ProtectData from previous retry or create new
    if hasattr(entry, "runtime_data"):
        data_service = entry.runtime_data
        data_service.api = protect
        # The retained object may carry the previous attempt's add-dedup
        # baseline, taken against another snapshot or another mode.
        data_service.async_reset_public_add_baseline()
    else:
        data_service = ProtectData(hass, protect, SCAN_INTERVAL, entry)
        entry.runtime_data = data_service

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, data_service.async_stop)
    )

    cloud_user_issue_id = f"cloud_user_{entry.entry_id}"
    if protect.is_public_only:
        # An entry switched to API-key-only no longer signs in as the cloud user
        ir.async_delete_issue(hass, DOMAIN, cloud_user_issue_id)
        await _async_setup_public_only_entry(hass, entry, data_service)
        return

    try:
        await protect.update()
    except NotAuthorized as err:
        data_service.auth_retries += 1
        if data_service.auth_retries > AUTH_RETRIES:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="entry_auth_failed",
            ) from err
        raise ConfigEntryNotReady from err
    except (TimeoutError, ClientError, ServerDisconnectedError) as err:
        raise ConfigEntryNotReady from err
    bootstrap = protect.bootstrap
    nvr_info = bootstrap.nvr
    auth_user = bootstrap.users.get(bootstrap.auth_user_id)

    # Check if API key is missing
    if not protect.is_api_key_set() and auth_user and nvr_info.can_write(auth_user):
        try:
            new_api_key = await protect.create_api_key(
                name=f"Home Assistant ({hass.config.location_name})"
            )
        except (NotAuthorized, BadRequest) as err:
            _LOGGER.error("Failed to create API key: %s", err)
        else:
            protect.set_api_key(new_api_key)
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_API_KEY: new_api_key}
            )

    if not protect.is_api_key_set():
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="api_key_required",
        )

    if auth_user and auth_user.cloud_account:
        ir.async_create_issue(
            hass,
            DOMAIN,
            cloud_user_issue_id,
            config_entry_id=entry.entry_id,
            is_fixable=True,
            is_persistent=False,
            learn_more_url="https://www.home-assistant.io/integrations/unifiprotect/#full-access",
            severity=IssueSeverity.ERROR,
            translation_key="cloud_user",
            data={"entry_id": entry.entry_id},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, cloud_user_issue_id)

    if nvr_info.version < MIN_REQUIRED_PROTECT_V:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="protect_version",
            translation_placeholders={
                "current_version": str(nvr_info.version),
                "min_version": str(MIN_REQUIRED_PROTECT_V),
            },
        )

    if entry.unique_id is None:
        hass.config_entries.async_update_entry(entry, unique_id=nvr_info.mac)

    await _async_setup_entry(hass, entry, data_service, bootstrap)


def _raise_buffered_public_auth_error(
    data_service: ProtectData, err: NotAuthorized
) -> NoReturn:
    """Buffer spurious 401s (console updating) like the private login path."""
    data_service.auth_retries += 1
    if data_service.auth_retries > AUTH_RETRIES:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="api_key_required",
        ) from err
    raise ConfigEntryNotReady(
        translation_domain=DOMAIN,
        translation_key="cannot_connect",
    ) from err


async def _async_setup_public_only_entry(
    hass: HomeAssistant, entry: UFPConfigEntry, data_service: ProtectData
) -> None:
    """Set up an API-key-only (public Integration API) config entry.

    The private bootstrap is never fetched: the NVR identity is resolved from
    the public API and only public-API-backed platforms are forwarded.
    """
    protect = data_service.api

    try:
        meta = await protect.get_meta_info()
    except NotAuthorized as err:
        _raise_buffered_public_auth_error(data_service, err)
    except (TimeoutError, ClientError, ServerDisconnectedError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err

    if meta.version < MIN_REQUIRED_PROTECT_V:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="protect_version",
            translation_placeholders={
                "current_version": str(meta.version),
                "min_version": str(MIN_REQUIRED_PROTECT_V),
            },
        )

    data_service.async_setup()

    try:
        await data_service.async_update_public()
    except NotAuthorized as err:
        await data_service.async_stop()
        _raise_buffered_public_auth_error(data_service, err)
    except (TimeoutError, ClientError, ServerDisconnectedError) as err:
        await data_service.async_stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="public_bootstrap_failed",
        ) from err

    nvr = protect.public_bootstrap.nvr
    if nvr is None or not nvr.mac:
        await data_service.async_stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="public_bootstrap_failed",
        )
    unifi_mac = _async_unifi_mac_from_hass(nvr.mac)

    if entry.unique_id is None:
        hass.config_entries.async_update_entry(entry, unique_id=unifi_mac)

    # Registry migrations are mode-independent; an entry flipped from full
    # access must not skip them.
    await async_migrate_data(hass, entry)

    data_service.async_subscribe_public_events()

    # Register the NVR device up front: it must exist even when no entity
    # attaches (old firmware without the alarm manager), and it carries the
    # firmware version, which no public-only entity provides. ``type`` is only
    # present on newer firmware; market name and console URL are private-only.
    device_registry = dr.async_get(hass)
    nvr_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, unifi_mac)},
        identifiers={(DOMAIN, unifi_mac)},
        manufacturer=DEFAULT_BRAND,
        name=nvr.display_name or entry.title,
        model=nvr.type,
        sw_version=str(meta.version),
    )
    data_service.nvr_device_id = nvr_device.id

    await hass.config_entries.async_forward_entry_setups(entry, PUBLIC_ONLY_PLATFORMS)
    public_bootstrap = protect.public_bootstrap
    async_remove_sense_setting_mirrors(
        hass, entry, {sensor.mac for sensor in public_bootstrap.sensors.values()}
    )
    async_remove_private_api_entities(
        hass,
        entry,
        unifi_mac,
        {
            ModelType.CAMERA: public_bootstrap.cameras.values(),
            ModelType.LIGHT: public_bootstrap.lights.values(),
            ModelType.SENSOR: public_bootstrap.sensors.values(),
            ModelType.CHIME: public_bootstrap.chimes.values(),
        },
        public_only=True,
    )


async def _async_setup_entry(
    hass: HomeAssistant,
    entry: UFPConfigEntry,
    data_service: ProtectData,
    bootstrap: Bootstrap,
) -> None:
    await async_migrate_data(hass, entry)
    data_service.async_setup()

    # Prime the public bootstrap (subscribe-then-prime, per library docs). Camera
    # streams depend on it, so a failed prime retries instead of building
    # streamless cameras.
    try:
        await data_service.async_update_public()
    except NotAuthorized as err:
        # A public 401 means a bad/revoked API key (independent of the private
        # session); route to reauth instead of retrying forever.
        await data_service.async_stop()
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="api_key_required",
        ) from err
    except (TimeoutError, ClientError, ServerDisconnectedError) as err:
        # async_setup() already subscribed the websockets and started polling;
        # tear them down so a setup retry does not leak another set.
        await data_service.async_stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="public_bootstrap_failed",
        ) from err

    # The bootstrap is primed above (a failed prime aborts setup and HA retries),
    # so the public events websocket can be subscribed here.
    data_service.async_subscribe_public_events()

    # Load PTZ patrol data before loading platforms
    await data_service.async_load_ptz_patrols()

    # Create the NVR device before loading platforms
    # This ensures via_device references work for all device entities
    nvr = bootstrap.nvr
    unifi_mac = _async_unifi_mac_from_hass(nvr.mac)
    device_registry = dr.async_get(hass)
    nvr_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, unifi_mac)},
        identifiers={(DOMAIN, unifi_mac)},
        manufacturer=DEFAULT_BRAND,
        name=nvr.display_name,
        model=nvr.market_name or nvr.type,
        model_id=nvr.type,
        sw_version=str(nvr.version),
        configuration_url=nvr.api.base_url,
    )
    data_service.nvr_device_id = nvr_device.id

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The replacement entities only exist once platforms are set
    # up, so these migrations run here rather than with the others above.
    async_remove_sense_setting_mirrors(
        hass, entry, {sensor.mac for sensor in bootstrap.sensors.values()}
    )
    async_remove_private_api_entities(
        hass,
        entry,
        nvr.mac,
        {
            ModelType.CAMERA: bootstrap.cameras.values(),
            ModelType.LIGHT: bootstrap.lights.values(),
            ModelType.VIEWPORT: bootstrap.viewers.values(),
            ModelType.SENSOR: bootstrap.sensors.values(),
            ModelType.CHIME: bootstrap.chimes.values(),
        },
    )
    hass.http.register_view(ThumbnailProxyView(hass))
    hass.http.register_view(SnapshotProxyView(hass))
    hass.http.register_view(VideoProxyView(hass))
    hass.http.register_view(VideoEventProxyView(hass))


async def async_unload_entry(hass: HomeAssistant, entry: UFPConfigEntry) -> None:
    """Unload UniFi Protect config entry."""
    platforms = (
        PUBLIC_ONLY_PLATFORMS if entry.runtime_data.api.is_public_only else PLATFORMS
    )
    await entry.runtime_data.async_stop()
    await hass.config_entries.async_unload_platforms_or_raise(entry, platforms)


async def async_remove_entry(hass: HomeAssistant, entry: UFPConfigEntry) -> None:
    """Handle removal of a config entry."""
    # Clear the stored session credentials when the integration is removed. A
    # public-only client cannot do it (no username), and an entry switched to
    # API-key-only keeps its credentials, so that case builds a full client.
    protect: ProtectApiClient | None
    if (
        entry.state is ConfigEntryState.LOADED
        and not entry.runtime_data.api.is_public_only
    ):
        protect = entry.runtime_data.api
    elif (protect := async_create_session_client(hass, entry)) is None:
        return
    try:
        await protect.clear_session()
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Failed to clear session credentials: %s", err)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: UFPConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Remove ufp config entry from a device."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    unifi_macs = {
        _async_unifi_mac_from_hass(connection[1])
        for connection in device_entry.connections
        if connection[0] == dr.CONNECTION_NETWORK_MAC
    }
    api = config_entry.runtime_data.api
    # all_devices() walks every public device family (and the NVR), including
    # the ones the private bootstrap does not have, like fobs and relays.
    if any(
        device.mac and _async_unifi_mac_from_hass(device.mac) in unifi_macs
        for device in api.public_bootstrap.all_devices(include_nvr=True)
        if isinstance(device, PublicDeviceModel | PublicNVR)
    ):
        return False
    if api.is_public_only:
        return True
    if api.bootstrap.nvr.mac in unifi_macs:
        return False
    for device in async_get_devices(api.bootstrap, DEVICES_THAT_ADOPT):
        if device.is_adopted_by_us and device.mac in unifi_macs:
            return False
    config_entry.runtime_data.async_forget_devices(unifi_macs)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: UFPConfigEntry) -> None:
    """Migrate entry."""
    _LOGGER.debug("Migrating configuration from version %s", entry.version)

    if entry.version == 1:
        options = dict(entry.options)
        if CONF_ALLOW_EA in options:
            options.pop(CONF_ALLOW_EA)
        hass.config_entries.async_update_entry(
            entry, unique_id=str(entry.unique_id), version=2, options=options
        )

    _LOGGER.debug("Migration to configuration version %s successful", entry.version)
