"""The yolink integration."""

import asyncio
from datetime import timedelta
from typing import Any

from yolink.const import ATTR_DEVICE_SMART_REMOTER, ATTR_DEVICE_SWITCH
from yolink.device import YoLinkDevice
from yolink.exception import YoLinkAuthFailError, YoLinkClientError
from yolink.home_manager import YoLinkHome, async_get_home_info
from yolink.message_listener import MessageListener
from yolink.uac_auth_mgr import YoLinkUACAuthMgr

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    aiohttp_client,
    config_validation as cv,
    device_registry as dr,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from . import api
from .const import (
    ATTR_LORA_INFO,
    AUTH_TYPE_UAC,
    CONF_AUTH_TYPE,
    CONF_HOME_ID,
    CONF_SECRET_KEY,
    CONF_UAID,
    DOMAIN,
    SUPPORTED_REMOTERS,
    YOLINK_EVENT,
)
from .coordinator import YoLinkConfigEntry, YoLinkCoordinator, YoLinkHomeStore
from .device_trigger import CONF_LONG_PRESS, CONF_SHORT_PRESS
from .services import async_setup_services

SCAN_INTERVAL = timedelta(minutes=5)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.VALVE,
]


class YoLinkHomeMessageListener(MessageListener):
    """YoLink home message listener."""

    def __init__(self, hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
        """Init YoLink home message listener."""
        self._hass = hass
        self._entry = entry

    def on_message(self, device: YoLinkDevice, msg_data: dict[str, Any]) -> None:
        """On YoLink home message received."""
        if self._entry.state is not ConfigEntryState.LOADED or not (
            device_coordinator := self._entry.runtime_data.device_coordinators.get(
                device.device_id
            )
        ):
            return

        device_coordinator.dev_online = True
        if (lora_info := msg_data.get(ATTR_LORA_INFO)) is not None:
            device_coordinator.dev_net_type = lora_info.get("devNetType")
        device_coordinator.async_set_updated_data(msg_data)
        # handling events
        if (
            device_coordinator.device.device_type
            in [ATTR_DEVICE_SMART_REMOTER, ATTR_DEVICE_SWITCH]
            and msg_data.get("event") is not None
        ):
            device_registry = dr.async_get(self._hass)
            device_entry = device_registry.async_get_device_by_identifier(
                (DOMAIN, device_coordinator.device.device_id), self._entry.entry_id
            )
            if device_entry is None:
                return
            key_press_type = None
            if msg_data["event"]["type"] == "Press":
                key_press_type = CONF_SHORT_PRESS
            else:
                key_press_type = CONF_LONG_PRESS
            button_idx = msg_data["event"]["keyMask"]
            event_data = {
                "type": f"button_{button_idx}_{key_press_type}",
                "device_id": device_entry.id,
            }
            self._hass.bus.async_fire(YOLINK_EVENT, event_data)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up YoLink."""

    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
    """Set up yolink from a config entry."""
    if entry.data.get(CONF_AUTH_TYPE) == AUTH_TYPE_UAC:
        auth_mgr = YoLinkUACAuthMgr(
            aiohttp_client.async_get_clientsession(hass),
            entry.data[CONF_UAID],
            entry.data[CONF_SECRET_KEY],
        )
    else:
        auth_mgr = await _async_get_oauth_auth_mgr(hass, entry)

    yolink_home = YoLinkHome()
    try:
        async with asyncio.timeout(10):
            await yolink_home.async_setup(
                auth_mgr, YoLinkHomeMessageListener(hass, entry)
            )
    except YoLinkAuthFailError as yl_auth_err:
        raise ConfigEntryAuthFailed from yl_auth_err
    except (YoLinkClientError, TimeoutError) as err:
        raise ConfigEntryNotReady from err

    device_coordinators = {}

    # revese mapping
    device_pairing_mapping = {}
    for device in yolink_home.get_devices():
        if (parent_id := device.get_paired_device_id()) is not None:
            device_pairing_mapping[parent_id] = device.device_id

    for device in yolink_home.get_devices():
        if (
            device.device_type == ATTR_DEVICE_SMART_REMOTER
            and device.device_model_name not in SUPPORTED_REMOTERS
        ):
            continue
        paried_device: YoLinkDevice | None = None
        if (
            paried_device_id := device_pairing_mapping.get(device.device_id)
        ) is not None:
            paried_device = yolink_home.get_device(paried_device_id)
        device_coordinator = YoLinkCoordinator(hass, entry, device, paried_device)
        try:
            await device_coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady:
            # Not failure by fetching device state
            device_coordinator.data = {}
        device_coordinators[device.device_id] = device_coordinator
    entry.runtime_data = YoLinkHomeStore(yolink_home, device_coordinators)

    # Clean up yolink devices which are not associated to the account anymore.
    device_registry = dr.async_get(hass)
    device_entries = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    for device_entry in device_entries:
        for identifier in device_entry.identifiers:
            if (
                identifier[0] == DOMAIN
                and device_coordinators.get(identifier[1]) is None
            ):
                device_registry.async_remove_device(device_entry.id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def async_yolink_unload(event) -> None:
        """Unload yolink."""
        await yolink_home.async_unload()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_yolink_unload)
    )


async def async_unload_entry(hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.home_instance.async_unload()


async def _async_get_oauth_auth_mgr(
    hass: HomeAssistant, entry: YoLinkConfigEntry
) -> api.ConfigEntryAuth:
    """Return the authentication manager of an OAuth2 entry."""
    implementation = await async_get_config_entry_implementation(hass, entry)
    return api.ConfigEntryAuth(
        hass,
        aiohttp_client.async_get_clientsession(hass),
        OAuth2Session(hass, entry, implementation),
    )


async def _async_get_home_id(hass: HomeAssistant, entry: YoLinkConfigEntry) -> str:
    """Look up the id of the home of an OAuth2 entry."""
    try:
        auth_mgr = await _async_get_oauth_auth_mgr(hass, entry)
        async with asyncio.timeout(10):
            home_info = await async_get_home_info(auth_mgr)
    except (ConfigEntryAuthFailed, YoLinkAuthFailError) as err:
        # Core starts no reauth for a migration error, and a retry keeps the entry
        # reloadable for the reauth that records the home id.
        entry.async_start_reauth(hass)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="home_lookup_auth_failed"
        ) from err
    except (YoLinkClientError, TimeoutError) as err:
        # A refused refresh token starts a reauth in the OAuth session and arrives
        # here as a client error. The retries end once the reauth records the home id.
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="home_lookup_failed"
        ) from err
    return home_info.id


async def async_migrate_entry(hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
    """Migrate a config entry to the current version."""
    if entry.version == 1 and entry.minor_version < 2:
        # A reauthentication may already have recorded the home id.
        home_id = entry.data.get(CONF_HOME_ID) or await _async_get_home_id(hass, entry)
        # The lookup can refresh the token, so the data is read after it.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOME_ID: home_id}, minor_version=2
        )
