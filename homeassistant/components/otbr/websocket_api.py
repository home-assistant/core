"""Websocket API for OTBR."""

import asyncio
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import TYPE_CHECKING, Any, cast

import probatio
from python_otbr_api import PENDING_DATASET_DELAY_TIMER, tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components import websocket_api
from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    is_multiprotocol_url,
)
from homeassistant.components.thread import (
    DatasetChangeRefused,
    async_add_dataset,
    async_check_not_stopping,
    async_dataset_change_lock,
    async_get_dataset,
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
    get_allowed_channel,
    get_dataset_channel,
    new_network_dataset_tlvs,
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
            dataset_tlvs = await data.get_active_dataset_tlvs()
            dataset = parse_dataset(dataset_tlvs) if dataset_tlvs else {}
            extended_address = (await data.get_extended_address()).hex()
        except HomeAssistantError as exc:
            connection.send_error(msg["id"], "otbr_info_failed", str(exc))
            return

        # The border agent ID is checked when the OTBR config entry is setup,
        # we can assert it's not None
        assert border_agent_id is not None

        extended_pan_id = dataset.get(MeshcopTLVType.EXTPANID)
        response[extended_address] = {
            "active_dataset_tlvs": dataset_tlvs.hex() if dataset_tlvs else None,
            "border_agent_id": border_agent_id.hex(),
            "channel": get_dataset_channel(dataset),
            "extended_address": extended_address,
            "extended_pan_id": extended_pan_id.data.hex() if extended_pan_id else None,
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


class _WriteError(HomeAssistantError):
    """A websocket write's failure or refusal, sent under its error code.

    Without a cause, translated under its code; with a translated one, as it is.
    """

    def __init__(
        self, code: str, cause: Exception | str | None = None, **placeholders: str
    ) -> None:
        """Initialize with the code and what caused it."""
        if cause is None:
            super().__init__(
                translation_domain=DOMAIN,
                translation_key=code,
                translation_placeholders=placeholders or None,
            )
        elif isinstance(cause, HomeAssistantError) and cause.translation_key:
            super().__init__(
                translation_domain=cause.translation_domain,
                translation_key=cause.translation_key,
                translation_placeholders=cause.translation_placeholders,
            )
        else:
            super().__init__(str(cause))
        self.code = code


class _WriteFailed(_WriteError):
    """A websocket write failing once it wrote to the router, or tried to."""


class _WriteRefused(_WriteError, DatasetChangeRefused):
    """A websocket write refused before it wrote to the router."""


@callback
def _send_error(
    connection: websocket_api.ActiveConnection,
    msg: dict,
    err: _WriteError,
) -> None:
    """Send a write's failure or refusal to its command."""
    if err.translation_key is None:
        connection.send_error(msg["id"], err.code, str(err))
        return
    assert err.translation_domain is not None
    connection.send_error(
        msg["id"],
        err.code,
        async_get_exception_message(
            err.translation_domain, err.translation_key, err.translation_placeholders
        ),
        translation_domain=err.translation_domain,
        translation_key=err.translation_key,
        translation_placeholders=err.translation_placeholders,
    )


def _check_loaded(hass: HomeAssistant, data: OTBRData) -> None:
    """Refuse a router unloaded or set up again since the write was asked for."""
    entry = hass.config_entries.async_get_entry(data.entry_id)
    if (
        entry is None
        or entry.state is not ConfigEntryState.LOADED
        or entry.runtime_data is not data
    ):
        raise _WriteRefused("not_loaded", "No OTBR API loaded")


def _check_before_write(hass: HomeAssistant, data: OTBRData) -> None:
    """Refuse a write right before its first write to the router.

    Unloaded or set up again meanwhile, or once stopping began.
    """
    _check_loaded(hass, data)
    async_check_not_stopping(hass)


async def _async_check_not_mid_change(hass: HomeAssistant, data: OTBRData) -> None:
    """Refuse a write while the mesh is mid-change.

    Mid-change: the router holds a pending dataset, or a window is open.
    """
    try:
        pending = await data.get_pending_dataset_tlvs()
    except HomeAssistantError as exc:
        raise _WriteRefused("get_dataset_failed", exc) from exc
    if pending is not None:
        raise _WriteRefused("pending_dataset_in_place")

    try:
        active = await data.get_active_dataset()
    except HomeAssistantError as exc:
        raise _WriteRefused("get_dataset_failed", exc) from exc
    if active is None:
        return
    if (xpan := active.get(MeshcopTLVType.EXTPANID)) is None:
        # No network to check a window for.
        raise _WriteRefused("router_dataset_invalid")
    windows = await async_get_propagation_windows(hass)
    extended_pan_id = str(xpan).lower()
    if remaining := windows.pending_seconds_left(extended_pan_id):
        raise _WriteRefused("dataset_propagating", remaining=str(remaining))
    if windows.seconds_left(extended_pan_id):
        raise _WriteRefused("network_devices_moving")


async def _async_write[_R](
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
    change: Callable[[], Coroutine[Any, Any, _R]],
) -> None:
    """Run a websocket write as a dataset change and send its outcome.

    The command stops waiting once its connection closes, the write goes on:
    a failure is logged then.
    """
    waiting = asyncio.current_task()
    assert waiting is not None
    connection.subscriptions[msg["id"]] = waiting.cancel
    try:
        result = await async_run_dataset_change(hass, change)
    except _WriteError as err:
        _send_error(connection, msg, err)
        return
    finally:
        connection.subscriptions.pop(msg["id"], None)
    connection.send_result(msg["id"], result)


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
        async with async_dataset_change_lock(hass):
            _check_loaded(hass, data)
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
                    raise _WriteRefused("get_dataset_failed", exc) from exc
                if xpan is not None and str(xpan).lower() in held:
                    raise _WriteRefused("devices_moving")

            channel = await get_allowed_channel(hass, data.url) or DEFAULT_CHANNEL
            _check_before_write(hass, data)

            try:
                await data.set_enabled(False)
            except HomeAssistantError as exc:
                raise _WriteFailed("set_enabled_failed", exc) from exc

            try:
                await data.factory_reset(hass)
            except HomeAssistantError as exc:
                raise _WriteFailed("factory_reset_failed", exc) from exc

            try:
                await data.set_active_dataset_tlvs(new_network_dataset_tlvs(channel))
            except HomeAssistantError as exc:
                raise _WriteFailed("create_active_dataset_failed", exc) from exc

            try:
                await data.set_enabled(True)
            except HomeAssistantError as exc:
                raise _WriteFailed("set_enabled_failed", exc) from exc

            try:
                dataset_tlvs = await data.get_active_dataset_tlvs()
            except HomeAssistantError as exc:
                raise _WriteFailed("get_active_dataset_tlvs_failed", exc) from exc
            if not dataset_tlvs:
                raise _WriteFailed("get_active_dataset_tlvs_empty", "")

            await async_add_dataset(hass, DOMAIN, dataset_tlvs.hex())

            # Update repair issues
            await update_issues(hass, data, dataset_tlvs)

    await _async_write(hass, connection, msg, change)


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
        async with async_dataset_change_lock(hass):
            _check_loaded(hass, data)
            dataset_tlv = await async_get_dataset(hass, msg["dataset_id"])

            if not dataset_tlv:
                raise _WriteRefused("unknown_dataset", "Unknown dataset")
            dataset = tlv_parser.parse_tlv(dataset_tlv)
            thread_dataset_channel: int | None = None
            if channel := dataset.get(MeshcopTLVType.CHANNEL):
                thread_dataset_channel = cast(tlv_parser.Channel, channel).channel

            allowed_channel = await get_allowed_channel(hass, data.url)

            if allowed_channel and thread_dataset_channel != allowed_channel:
                raise _WriteRefused(
                    "channel_conflict",
                    f"Can't connect to network on channel {thread_dataset_channel}, ZHA is "
                    f"using channel {allowed_channel}",
                )

            # Until its window closes, the mesh is leaving the stored dataset, and
            # until the store follows the change, the stored dataset may be the old.
            if xpan := dataset.get(MeshcopTLVType.EXTPANID):
                windows = await async_get_propagation_windows(hass)
                if remaining := windows.pending_seconds_left(str(xpan).lower()):
                    raise _WriteRefused("dataset_propagating", remaining=str(remaining))
                changes = await async_get_unconfirmed_changes(hass)
                if changes.is_unconfirmed(str(xpan), await async_get_store(hass)):
                    raise _WriteRefused("dataset_unconfirmed")

            await _async_check_not_mid_change(hass, data)
            _check_before_write(hass, data)

            try:
                await data.set_enabled(False)
            except HomeAssistantError as exc:
                raise _WriteFailed("set_enabled_failed", exc) from exc

            # Imports take no lock: the dataset may have changed meanwhile.
            if await async_get_dataset(hass, msg["dataset_id"]) != dataset_tlv:
                try:
                    await data.set_enabled(True)
                except HomeAssistantError as exc:
                    raise _WriteFailed("set_enabled_failed", exc) from exc
                raise _WriteRefused("dataset_changed")

            try:
                await data.set_active_dataset_tlvs(bytes.fromhex(dataset_tlv))
            except HomeAssistantError as exc:
                raise _WriteFailed("set_active_dataset_tlvs_failed", exc) from exc

            # One imported during the write is not joined with the dataset it
            # replaced: the router stays off, and a retry checks the new one.
            if await async_get_dataset(hass, msg["dataset_id"]) != dataset_tlv:
                raise _WriteFailed("dataset_changed_during_write")

            try:
                await data.set_enabled(True)
            except HomeAssistantError as exc:
                raise _WriteFailed("set_enabled_failed", exc) from exc

            # Update repair issues
            await update_issues(hass, data, bytes.fromhex(dataset_tlv))

    await _async_write(hass, connection, msg, change)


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

    async def change() -> dict[str, float]:
        async with async_dataset_change_lock(hass):
            # python-otbr-api refuses a pending dataset in flight itself.
            _check_loaded(hass, data)

            try:
                await data.set_channel(hass, channel)
            except DatasetChangeRefused as exc:
                raise _WriteRefused("set_channel_failed", exc) from exc
            except HomeAssistantError as exc:
                raise _WriteFailed("set_channel_failed", exc) from exc

            return {"delay": delay}

    await _async_write(hass, connection, msg, change)
