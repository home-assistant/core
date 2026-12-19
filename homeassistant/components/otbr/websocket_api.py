"""Websocket API for OTBR."""

from collections.abc import Callable, Coroutine
from contextlib import suppress
from functools import wraps
from typing import TYPE_CHECKING, Any, cast

import probatio
import python_otbr_api
from python_otbr_api import PENDING_DATASET_DELAY_TIMER, tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components import websocket_api
from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    is_multiprotocol_url,
)
from homeassistant.components.thread import (
    async_add_dataset,
    async_get_dataset,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    async_run_dataset_change,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.translation import async_get_exception_message

from .const import DEFAULT_CHANNEL, DOMAIN
from .util import (
    OTBRData,
    compose_default_network_name,
    generate_random_pan_id,
    get_allowed_channel,
    parse_dataset,
    update_issues,
)

if TYPE_CHECKING:
    from .types import OTBRConfigEntry


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Set up the OTBR Websocket API."""
    websocket_api.async_register_command(hass, websocket_info)
    websocket_api.async_register_command(hass, websocket_create_network)
    websocket_api.async_register_command(hass, websocket_set_channel)
    websocket_api.async_register_command(hass, websocket_set_network)


@websocket_api.websocket_command(
    {
        "type": "otbr/info",
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_info(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Get OTBR info."""
    config_entries: list[OTBRConfigEntry]
    config_entries = hass.config_entries.async_loaded_entries(DOMAIN)

    if not config_entries:
        connection.send_error(msg["id"], "not_loaded", "No OTBR API loaded")
        return

    response: dict[str, dict[str, Any]] = {}

    for config_entry in config_entries:
        data = config_entry.runtime_data
        try:
            border_agent_id = await data.get_border_agent_id()
            dataset = await data.get_active_dataset()
            dataset_tlvs = await data.get_active_dataset_tlvs()
            extended_address = (await data.get_extended_address()).hex()
        except HomeAssistantError as exc:
            connection.send_error(msg["id"], "otbr_info_failed", str(exc))
            return

        # The border agent ID is checked when the OTBR config entry is setup,
        # we can assert it's not None
        assert border_agent_id is not None

        extended_pan_id = (
            dataset.extended_pan_id.lower()
            if dataset and dataset.extended_pan_id
            else None
        )
        response[extended_address] = {
            "active_dataset_tlvs": dataset_tlvs.hex() if dataset_tlvs else None,
            "border_agent_id": border_agent_id.hex(),
            "channel": dataset.channel if dataset else None,
            "extended_address": extended_address,
            "extended_pan_id": extended_pan_id,
            "url": data.url,
        }

    connection.send_result(msg["id"], response)


def async_get_otbr_data(
    orig_func: Callable[
        [HomeAssistant, websocket_api.ActiveConnection, dict, OTBRData],
        Coroutine[Any, Any, None],
    ],
) -> Callable[
    [HomeAssistant, websocket_api.ActiveConnection, dict], Coroutine[Any, Any, None]
]:
    """Decorate function to get OTBR data."""

    @wraps(orig_func)
    async def async_check_extended_address_func(
        hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
    ) -> None:
        """Fetch OTBR data and pass to orig_func."""
        config_entries: list[OTBRConfigEntry]
        config_entries = hass.config_entries.async_loaded_entries(DOMAIN)

        if not config_entries:
            connection.send_error(msg["id"], "not_loaded", "No OTBR API loaded")
            return

        for config_entry in config_entries:
            data = config_entry.runtime_data
            try:
                extended_address = await data.get_extended_address()
            except HomeAssistantError as exc:
                connection.send_error(
                    msg["id"], "get_extended_address_failed", str(exc)
                )
                return
            if extended_address.hex() != msg["extended_address"]:
                continue

            await orig_func(hass, connection, msg, data)
            return

        connection.send_error(msg["id"], "unknown_router", "")

    return async_check_extended_address_func


@callback
def _send_refusal(
    connection: websocket_api.ActiveConnection, msg: dict, key: str, **placeholders: str
) -> None:
    """Send a refusal with its translated message."""
    connection.send_error(
        msg["id"],
        key,
        async_get_exception_message(DOMAIN, key, placeholders or None),
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _router_gone(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
    data: OTBRData,
) -> bool:
    """Refuse a router unloaded or set up again while the write waited for the lock.

    Return whether it did.
    """
    entry = hass.config_entries.async_get_entry(data.entry_id)
    if (
        entry is None
        or entry.state is not ConfigEntryState.LOADED
        or entry.runtime_data is not data
    ):
        connection.send_error(msg["id"], "not_loaded", "No OTBR API loaded")
        return True
    return False


async def _async_refused_mid_change(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
    data: OTBRData,
) -> bool:
    """Refuse a write while the mesh is mid-change; return whether it did.

    Mid-change: the router holds a pending dataset, or a window is open.
    """
    try:
        pending = await data.get_pending_dataset_tlvs()
    except HomeAssistantError as exc:
        connection.send_error(msg["id"], "get_dataset_failed", str(exc))
        return True
    if pending is not None:
        _send_refusal(connection, msg, "pending_dataset_in_place")
        return True

    try:
        active = await data.get_active_dataset()
    except HomeAssistantError as exc:
        connection.send_error(msg["id"], "get_dataset_failed", str(exc))
        return True
    if active is None:
        return False
    if not active.extended_pan_id:
        # No network to check a window for.
        _send_refusal(connection, msg, "router_dataset_invalid")
        return True
    windows = await async_get_propagation_windows(hass)
    extended_pan_id = active.extended_pan_id.lower()
    if remaining := windows.pending_seconds_left(extended_pan_id):
        _send_refusal(connection, msg, "dataset_propagating", remaining=str(remaining))
        return True
    if windows.seconds_left(extended_pan_id):
        _send_refusal(connection, msg, "network_devices_moving")
        return True
    return False


@websocket_api.websocket_command(
    {
        "type": "otbr/create_network",
        probatio.Required("extended_address"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@async_get_otbr_data
async def websocket_create_network(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
    data: OTBRData,
) -> None:
    """Create a new Thread network.

    Also mid-change: the router leaves its mesh, and a reset is the way out of
    a pending dataset that never completes. Not while devices are moved onto or
    off the router's network, which may need it to get back.
    """

    async def change() -> None:
        # The channel picked here must not race another writer's change.
        async with async_get_dataset_lock(hass):
            if _router_gone(hass, connection, msg, data):
                return
            windows = await async_get_propagation_windows(hass)
            if held := windows.held_networks():
                try:
                    tlvs = await data.get_active_dataset_tlvs()
                    xpan = (
                        None
                        if tlvs is None
                        else parse_dataset(tlvs).get(MeshcopTLVType.EXTPANID)
                    )
                except HomeAssistantError as exc:
                    connection.send_error(msg["id"], "get_dataset_failed", str(exc))
                    return
                if xpan is not None and str(xpan).lower() in held:
                    _send_refusal(connection, msg, "devices_moving")
                    return

            channel = await get_allowed_channel(hass, data.url) or DEFAULT_CHANNEL

            try:
                await data.set_enabled(False)
            except HomeAssistantError as exc:
                connection.send_error(msg["id"], "set_enabled_failed", str(exc))
                return

            try:
                await data.factory_reset(hass)
            except HomeAssistantError as exc:
                connection.send_error(msg["id"], "factory_reset_failed", str(exc))
                return

            pan_id = generate_random_pan_id()
            try:
                await data.create_active_dataset(
                    python_otbr_api.ActiveDataSet(
                        channel=channel,
                        network_name=compose_default_network_name(pan_id),
                        pan_id=pan_id,
                    )
                )
            except HomeAssistantError as exc:
                connection.send_error(
                    msg["id"], "create_active_dataset_failed", str(exc)
                )
                return

            try:
                await data.set_enabled(True)
            except HomeAssistantError as exc:
                connection.send_error(msg["id"], "set_enabled_failed", str(exc))
                return

            try:
                dataset_tlvs = await data.get_active_dataset_tlvs()
            except HomeAssistantError as exc:
                connection.send_error(
                    msg["id"], "get_active_dataset_tlvs_failed", str(exc)
                )
                return
            if not dataset_tlvs:
                connection.send_error(msg["id"], "get_active_dataset_tlvs_empty", "")
                return

            await async_add_dataset(hass, DOMAIN, dataset_tlvs.hex())

            # Update repair issues
            await update_issues(hass, data, dataset_tlvs)

            connection.send_result(msg["id"])

    await async_run_dataset_change(hass, change)


@websocket_api.websocket_command(
    {
        "type": "otbr/set_network",
        probatio.Required("extended_address"): str,
        probatio.Required("dataset_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@async_get_otbr_data
async def websocket_set_network(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
    data: OTBRData,
) -> None:
    """Set the Thread network to be used by the OTBR."""

    async def change() -> None:
        # A channel change landing between the read and the write would be undone.
        async with async_get_dataset_lock(hass):
            if _router_gone(hass, connection, msg, data):
                return
            dataset_tlv = await async_get_dataset(hass, msg["dataset_id"])

            if not dataset_tlv:
                connection.send_error(msg["id"], "unknown_dataset", "Unknown dataset")
                return
            dataset = tlv_parser.parse_tlv(dataset_tlv)
            thread_dataset_channel: int | None = None
            if channel := dataset.get(MeshcopTLVType.CHANNEL):
                thread_dataset_channel = cast(tlv_parser.Channel, channel).channel

            allowed_channel = await get_allowed_channel(hass, data.url)

            if allowed_channel and thread_dataset_channel != allowed_channel:
                connection.send_error(
                    msg["id"],
                    "channel_conflict",
                    f"Can't connect to network on channel {thread_dataset_channel}, ZHA is "
                    f"using channel {allowed_channel}",
                )
                return

            # Until its window closes, the mesh is leaving the stored dataset, and
            # until the store follows the change, the stored dataset may be the old.
            if xpan := dataset.get(MeshcopTLVType.EXTPANID):
                windows = await async_get_propagation_windows(hass)
                if remaining := windows.pending_seconds_left(str(xpan).lower()):
                    _send_refusal(
                        connection, msg, "dataset_propagating", remaining=str(remaining)
                    )
                    return
                changes = await async_get_unconfirmed_changes(hass)
                if changes.is_unconfirmed(str(xpan), await async_get_store(hass)):
                    _send_refusal(connection, msg, "dataset_unconfirmed")
                    return

            if await _async_refused_mid_change(hass, connection, msg, data):
                return

            try:
                await data.set_enabled(False)
            except HomeAssistantError as exc:
                connection.send_error(msg["id"], "set_enabled_failed", str(exc))
                return

            # Imports take no lock: the dataset may have changed meanwhile.
            if await async_get_dataset(hass, msg["dataset_id"]) != dataset_tlv:
                with suppress(HomeAssistantError):
                    await data.set_enabled(True)
                _send_refusal(connection, msg, "dataset_changed")
                return

            try:
                await data.set_active_dataset_tlvs(bytes.fromhex(dataset_tlv))
            except HomeAssistantError as exc:
                connection.send_error(
                    msg["id"], "set_active_dataset_tlvs_failed", str(exc)
                )
                return

            # One imported during the write is not joined with the dataset it
            # replaced: the router stays off, and a retry checks the new one.
            if await async_get_dataset(hass, msg["dataset_id"]) != dataset_tlv:
                _send_refusal(connection, msg, "dataset_changed_during_write")
                return

            try:
                await data.set_enabled(True)
            except HomeAssistantError as exc:
                connection.send_error(msg["id"], "set_enabled_failed", str(exc))
                return

            # Update repair issues
            await update_issues(hass, data, bytes.fromhex(dataset_tlv))

            connection.send_result(msg["id"])

    await async_run_dataset_change(hass, change)


@websocket_api.websocket_command(
    {
        "type": "otbr/set_channel",
        probatio.Required("extended_address"): str,
        probatio.Required("channel"): probatio.All(int, probatio.Range(min=11, max=26)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
@async_get_otbr_data
async def websocket_set_channel(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
    data: OTBRData,
) -> None:
    """Set current channel."""
    if is_multiprotocol_url(data.url):
        connection.send_error(
            msg["id"],
            "multiprotocol_enabled",
            "Channel change not allowed when in multiprotocol mode",
        )
        return

    channel: int = msg["channel"]
    delay: float = PENDING_DATASET_DELAY_TIMER / 1000

    async def change() -> None:
        async with async_get_dataset_lock(hass):
            if _router_gone(hass, connection, msg, data) or (
                await _async_refused_mid_change(hass, connection, msg, data)
            ):
                return

            try:
                await data.set_channel(hass, channel)
            except HomeAssistantError as exc:
                connection.send_error(msg["id"], "set_channel_failed", str(exc))
                return

            connection.send_result(msg["id"], {"delay": delay})

    await async_run_dataset_change(hass, change)
