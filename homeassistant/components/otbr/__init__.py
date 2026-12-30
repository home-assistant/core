"""The OpenThread Border Router integration."""

import logging

import aiohttp
import python_otbr_api

from homeassistant.components.homeassistant_hardware.helpers import (
    async_notify_firmware_info,
    async_register_firmware_info_provider,
)
from homeassistant.components.thread import (
    async_add_dataset,
    async_register_border_router,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from . import homeassistant_hardware, websocket_api
from .border_router import OTBRBorderRouter
from .const import DOMAIN
from .types import OTBRConfigEntry
from .util import (
    GetBorderAgentIdNotSupported,
    OTBRData,
    update_issues,
    update_unique_id,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the OpenThread Border Router component."""
    websocket_api.async_setup(hass)

    async_register_firmware_info_provider(hass, DOMAIN, homeassistant_hardware)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Set up an OpenThread Border Router config entry."""
    api = python_otbr_api.OTBR(entry.data["url"], async_get_clientsession(hass), 10)

    otbrdata = OTBRData(entry.data["url"], api, entry.entry_id)
    try:
        border_agent_id = await otbrdata.get_border_agent_id()
        dataset_tlvs = await otbrdata.get_active_dataset_tlvs()
        extended_address = await otbrdata.get_extended_address()
    except GetBorderAgentIdNotSupported as err:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"get_border_agent_id_unsupported_{otbrdata.entry_id}",
            config_entry_id=otbrdata.entry_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="get_border_agent_id_unsupported",
        )
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="border_agent_id_unsupported",
        ) from err
    except (
        HomeAssistantError,
        aiohttp.ClientError,
        TimeoutError,
    ) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    try:
        otbrdata.ephemeral_key_supported = await otbrdata.get_ephemeral_key_supported()
    except HomeAssistantError:
        # Optional feature, it is probed again when the Thread panel asks for it
        _LOGGER.debug("Could not probe %s for ephemeral key support", otbrdata.url)
    await update_unique_id(hass, entry, border_agent_id)
    if dataset_tlvs:
        await update_issues(hass, otbrdata, dataset_tlvs)
        await async_add_dataset(
            hass,
            DOMAIN,
            dataset_tlvs.hex(),
            preferred_border_agent_id=border_agent_id.hex(),
            preferred_extended_address=extended_address.hex(),
        )

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    entry.runtime_data = otbrdata

    if fw_info := await homeassistant_hardware.async_get_firmware_info(hass, entry):
        await async_notify_firmware_info(hass, DOMAIN, fw_info)

    entry.async_on_unload(
        async_register_border_router(hass, DOMAIN, OTBRBorderRouter(otbrdata))
    )


async def async_unload_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Unload a config entry."""
    otbrdata = entry.runtime_data
    otbrdata.unloading = True
    # The key outlives this entry's memory of it, so revoke it rather than
    # leaving the credential active until it expires
    try:
        await otbrdata.deactivate_ephemeral_key(only_if_active=True)
    except HomeAssistantError:
        _LOGGER.warning("Could not deactivate the ephemeral key on %s", otbrdata.url)


async def async_reload_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Handle an options update."""
    await hass.config_entries.async_reload(entry.entry_id)
