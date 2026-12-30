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
    async_follow_pending_dataset,
    async_get_dataset_changes,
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


async def _async_import_dataset(
    hass: HomeAssistant, entry: OTBRConfigEntry, otbrdata: OTBRData
) -> None:
    """Store the dataset of the border router, and its ID in the config entry."""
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


async def async_setup_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Set up an OpenThread Border Router config entry."""
    api = python_otbr_api.OTBR(entry.data["url"], async_get_clientsession(hass), 10)

    otbrdata = OTBRData(entry.data["url"], api, entry.entry_id)
    # A reset can reload the entry while the router is still being changed
    async with async_get_dataset_changes(hass).lock:
        await _async_import_dataset(hass, entry, otbrdata)
    # A restart ends the wait for a change which has not taken effect yet
    try:
        pending_dataset_tlvs = await otbrdata.get_pending_dataset_tlvs()
    except HomeAssistantError as err:
        _LOGGER.debug("Failed to read the pending dataset: %s", err)
    else:
        if pending_dataset_tlvs:
            async_follow_pending_dataset(hass, pending_dataset_tlvs)

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    entry.runtime_data = otbrdata

    if fw_info := await homeassistant_hardware.async_get_firmware_info(hass, entry):
        await async_notify_firmware_info(hass, DOMAIN, fw_info)

    entry.async_on_unload(
        async_register_border_router(hass, DOMAIN, OTBRBorderRouter(hass, otbrdata))
    )


async def async_unload_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Unload a config entry."""


async def async_reload_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Handle an options update."""
    await hass.config_entries.async_reload(entry.entry_id)
