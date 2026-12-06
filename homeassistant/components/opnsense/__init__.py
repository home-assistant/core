"""Support for OPNsense Routers."""

from aiohttp import ClientError, ClientResponseError
from aiopnsense import (
    OPNsenseBelowMinFirmware,
    OPNsenseClient,
    OPNsenseConnectionError,
    OPNsenseInvalidAuth,
    OPNsenseInvalidURL,
    OPNsensePrivilegeMissing,
    OPNsenseSSLError,
    OPNsenseTimeoutError,
    OPNsenseUnknownFirmware,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import homeassistant.helpers.config_validation as cv

from .const import (
    CONF_API_SECRET,
    CONF_TRACKER_INTERFACES,
    DOMAIN,
    get_firmware_privilege_issue_id,
)
from .coordinator import OPNsenseFirmwareCoordinator
from .types import OPNsenseConfigEntry, OPNsenseRuntimeData

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [Platform.DEVICE_TRACKER, Platform.UPDATE]


async def async_setup_entry(
    hass: HomeAssistant, config_entry: OPNsenseConfigEntry
) -> None:
    """Set up the OPNsense component from a config entry."""
    url = config_entry.data[CONF_URL]
    session = async_get_clientsession(
        hass, verify_ssl=config_entry.data[CONF_VERIFY_SSL]
    )
    client = OPNsenseClient(
        url,
        config_entry.data[CONF_API_KEY],
        config_entry.data[CONF_API_SECRET],
        session,
        opts={"verify_ssl": config_entry.data[CONF_VERIFY_SSL]},
        throw_errors=True,
    )
    tracker_interfaces = config_entry.data.get(CONF_TRACKER_INTERFACES, [])
    firmware_privilege_missing = False
    try:
        try:
            await client.validate(require_device_id=False)
        except OPNsensePrivilegeMissing:
            firmware_privilege_missing = True
        if tracker_interfaces:
            interfaces_resp = await client.get_interfaces()
    except OPNsenseUnknownFirmware as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unknown_firmware",
            translation_placeholders={"url": url},
        ) from err
    except OPNsenseBelowMinFirmware as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="firmware_too_old",
            translation_placeholders={"url": url},
        ) from err
    except OPNsenseInvalidURL as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_url",
            translation_placeholders={"url": url},
        ) from err
    except OPNsenseTimeoutError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="timeout_connecting",
            translation_placeholders={"url": url},
        ) from err
    except OPNsenseSSLError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="ssl_error",
            translation_placeholders={"url": url},
        ) from err
    except OPNsenseInvalidAuth as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
            translation_placeholders={"url": url},
        ) from err
    except (OPNsensePrivilegeMissing, ClientResponseError) as err:
        if isinstance(err, ClientResponseError) and err.status != 403:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"url": url},
            ) from err
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="privilege_missing",
            translation_placeholders={"url": url},
        ) from err
    except (OPNsenseConnectionError, ClientError, TimeoutError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"url": url},
        ) from err

    if tracker_interfaces:
        if interfaces_resp is None:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"url": url},
            )
        # Verify that specified tracker interfaces are valid
        known_interfaces = [
            name for ifinfo in interfaces_resp.values() if (name := ifinfo.get("name"))
        ]
        for intf_description in tracker_interfaces:
            if intf_description not in known_interfaces:
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="tracker_interface_not_found",
                    translation_placeholders={
                        "interface": intf_description,
                        "known": ", ".join(known_interfaces),
                    },
                )

    config_entry.runtime_data = OPNsenseRuntimeData(
        client=client,
        tracker_interfaces=tracker_interfaces,
        firmware_privilege_missing=firmware_privilege_missing,
    )

    coordinator = OPNsenseFirmwareCoordinator(hass, config_entry, client)
    config_entry.runtime_data.update_coordinator = coordinator
    await coordinator.async_refresh()
    if not coordinator.last_update_success:
        coordinator.data = {}

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: OPNsenseConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)
    ir.async_delete_issue(
        hass,
        DOMAIN,
        get_firmware_privilege_issue_id(config_entry.entry_id),
    )


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: OPNsenseConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow removing a client device while the client is not connected."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    if config_entry.state is not ConfigEntryState.LOADED:
        return True
    runtime_data = config_entry.runtime_data
    connected = (
        coordinator.data
        if (coordinator := runtime_data.tracker_coordinator) and coordinator.data
        else {}
    )
    device_macs = {
        mac
        for connection_type, mac in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    }
    if not device_macs.isdisjoint(connected):
        return False
    # Forget the client, so it is added again when it reconnects
    runtime_data.tracked_devices -= device_macs
    return True
