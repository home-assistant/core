"""The OpenThread Border Router integration."""

from functools import partial
import logging

import aiohttp
import python_otbr_api
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.homeassistant_hardware.helpers import (
    async_notify_firmware_info,
    async_register_firmware_info_provider,
)
from homeassistant.components.thread import (
    async_add_dataset,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    async_register_border_router_manager,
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
from .border_router_manager import OTBRBorderRouterManager
from .const import API_TIMEOUT, DOMAIN
from .types import OTBRConfigEntry
from .util import (
    GetBorderAgentIdNotSupported,
    OTBRData,
    parse_dataset,
    update_issues,
    update_unique_id,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the OpenThread Border Router component."""
    websocket_api.async_setup(hass)
    async_register_border_router_manager(hass, OTBRBorderRouterManager(hass))

    async_register_firmware_info_provider(hass, DOMAIN, homeassistant_hardware)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Set up an OpenThread Border Router config entry."""
    api = python_otbr_api.OTBR(
        entry.data["url"], async_get_clientsession(hass), API_TIMEOUT
    )

    otbrdata = OTBRData(entry.data["url"], api, entry.entry_id)
    try:
        border_agent_id = await otbrdata.get_border_agent_id()
        extended_address = await otbrdata.get_extended_address()
    except GetBorderAgentIdNotSupported as err:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"get_get_border_agent_id_unsupported_{otbrdata.entry_id}",
            config_entry_id=otbrdata.entry_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="get_get_border_agent_id_unsupported",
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
    # No other writer may land between the dataset read and the store write;
    # the reads above stay outside, so an unreachable router holds no one up.
    async with async_get_dataset_lock(hass):
        try:
            dataset_tlvs = await otbrdata.get_active_dataset_tlvs()
        except (
            HomeAssistantError,
            aiohttp.ClientError,
            TimeoutError,
        ) as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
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
    entry.async_on_unload(partial(otbrdata.async_hand_read_backs_over, hass))

    # A change of the network, one written before a restart too, may still
    # be spreading: the router runs it once the window closes. One through
    # but not yet followed by the store is read back at once. Whether it
    # landed, thread tells from every managed router of the network.
    if dataset_tlvs and (
        xpan := parse_dataset(dataset_tlvs).get(MeshcopTLVType.EXTPANID)
    ):
        extended_pan_id = str(xpan).lower()
        windows = await async_get_propagation_windows(hass)
        changes = await async_get_unconfirmed_changes(hass)
        change = changes.get(extended_pan_id)
        generation = None if change is None else change.generation
        if remaining := windows.pending_seconds_left(extended_pan_id):
            await otbrdata.async_read_back_later(
                hass, extended_pan_id, remaining, generation
            )
        elif changes.is_unconfirmed(extended_pan_id, await async_get_store(hass)):
            await otbrdata.async_read_back_later(hass, extended_pan_id, 0, generation)

    if fw_info := await homeassistant_hardware.async_get_firmware_info(hass, entry):
        await async_notify_firmware_info(hass, DOMAIN, fw_info)


async def async_unload_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Unload a config entry."""


async def async_reload_entry(hass: HomeAssistant, entry: OTBRConfigEntry) -> None:
    """Handle an options update."""
    await hass.config_entries.async_reload(entry.entry_id)
