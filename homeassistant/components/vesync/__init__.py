"""VeSync integration."""

from datetime import datetime, timedelta
import logging

from pyvesync import VeSync
from pyvesync.utils.errors import (
    VeSyncAPIResponseError,
    VeSyncAPIStatusCodeError,
    VeSyncError,
    VeSyncLoginError,
    VeSyncRateLimitError,
    VeSyncServerError,
    VeSyncTokenError,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_ACCOUNT_ID,
    CONF_COUNTRY_CODE,
    CONF_CURRENT_REGION,
    CONF_SESSION_TOKEN,
    DOMAIN,
    UPDATE_INTERVAL_DEVICES,
)
from .coordinator import VesyncConfigEntry, VeSyncDataCoordinator, async_add_new_devices
from .services import async_setup_services
from .session import persist_session

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.FAN,
    Platform.HUMIDIFIER,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up my integration."""

    async_setup_services(hass)

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: VesyncConfigEntry
) -> None:
    """Set up Vesync as config entry."""
    username = config_entry.data[CONF_USERNAME]
    password = config_entry.data[CONF_PASSWORD]

    time_zone = str(hass.config.time_zone)

    manager = VeSync(
        username=username,
        password=password,
        time_zone=time_zone,
        session=async_get_clientsession(hass),
    )
    try:
        token = config_entry.data.get(CONF_SESSION_TOKEN)
        account_id = config_entry.data.get(CONF_ACCOUNT_ID)
        country_code = config_entry.data.get(CONF_COUNTRY_CODE)
        region = config_entry.data.get(CONF_CURRENT_REGION)
        if (
            isinstance(token, str)
            and token
            and isinstance(account_id, str)
            and account_id
            and isinstance(country_code, str)
            and country_code
            and region in ("US", "EU")
        ):
            manager.set_credentials(token, account_id, country_code, region)
        else:
            await manager.login()
        await manager.update()
        await manager.check_firmware()
        persist_session(hass, config_entry, manager)
    except VeSyncLoginError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except (
        VeSyncAPIStatusCodeError,
        VeSyncRateLimitError,
        VeSyncServerError,
        VeSyncTokenError,
    ) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="server_error"
        ) from err
    except VeSyncAPIResponseError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="api_response_error"
        ) from err

    config_entry.runtime_data = VeSyncDataCoordinator(hass, config_entry, manager)

    # Complete version migration now that we have the account_id
    if config_entry.minor_version == 2:
        hass.config_entries.async_update_entry(
            config_entry,
            unique_id=manager.account_id,
            minor_version=3,
        )

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    async def _async_check_devices() -> None:
        """Add devices that are new in the VeSync account."""
        try:
            await async_add_new_devices(hass, config_entry)
        except VeSyncLoginError:
            if config_entry.state is ConfigEntryState.LOADED:
                config_entry.async_start_reauth(hass)
        except VeSyncError as err:
            _LOGGER.debug("Error fetching the VeSync device list: %s", err)

    @callback
    def _async_schedule_device_check(_now: datetime) -> None:
        """Check the device list, unless polling is disabled for the entry."""
        if config_entry.pref_disable_polling:
            return
        # A background task of the entry is cancelled when the entry unloads
        config_entry.async_create_background_task(
            hass, _async_check_devices(), "vesync device list"
        )

    # Its own timer: the coordinator only polls while entities listen to it
    config_entry.async_on_unload(
        async_track_time_interval(
            hass,
            _async_schedule_device_check,
            timedelta(seconds=UPDATE_INTERVAL_DEVICES),
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: VesyncConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: VesyncConfigEntry
) -> None:
    """Migrate old entry."""
    _LOGGER.debug(
        "Migrating VeSync config entry: %s minor version: %s",
        config_entry.version,
        config_entry.minor_version,
    )
    if config_entry.minor_version == 1:
        # Migrate switch/outlets entity to a new unique ID
        _LOGGER.debug("Migrating VeSync config entry from version 1 to version 2")
        entity_registry = er.async_get(hass)
        registry_entries = er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        for reg_entry in registry_entries:
            if "-" not in reg_entry.unique_id and reg_entry.entity_id.startswith(
                Platform.SWITCH
            ):
                _LOGGER.debug(
                    "Migrating switch/outlet entity"
                    " from unique_id: %s to unique_id: %s",
                    reg_entry.unique_id,
                    reg_entry.unique_id + "-device_status",
                )
                entity_registry.async_update_entity(
                    reg_entry.entity_id,
                    new_unique_id=reg_entry.unique_id + "-device_status",
                )
            else:
                _LOGGER.debug("Skipping entity with unique_id: %s", reg_entry.unique_id)
        hass.config_entries.async_update_entry(config_entry, minor_version=2)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: VesyncConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Remove a config entry from a device."""
    manager = config_entry.runtime_data.manager
    await manager.get_devices()
    for dev in manager.devices:
        if isinstance(dev.sub_device_no, int):
            device_id = f"{dev.cid}{dev.sub_device_no!s}"
        else:
            device_id = dev.cid
        identifier = next(iter(device_entry.identifiers), None)
        if identifier and device_id == identifier[1]:
            return False

    return True
