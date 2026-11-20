"""Utility functions for the OpenThread Border Router integration."""

import asyncio
from collections.abc import Callable, Coroutine, Iterable
from contextlib import suppress
import dataclasses
from datetime import datetime
from functools import partial, wraps
import logging
import random
from typing import TYPE_CHECKING, Any, Concatenate, cast

import aiohttp
import python_otbr_api
from python_otbr_api import PENDING_DATASET_DELAY_TIMER, tlv_parser
from python_otbr_api.pskc import compute_pskc
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    MultiprotocolAddonManager,
    get_multiprotocol_addon_manager,
    is_multiprotocol_url,
)
from homeassistant.components.thread import (
    DatasetAddResult,
    DatasetEntry,
    async_add_dataset,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, WRITE_WINDOW_S

if TYPE_CHECKING:
    from .types import OTBRConfigEntry

_LOGGER = logging.getLogger(__name__)


# The one reason ot-br-posix gives for a rejected pending dataset.
_REJECTED_BY_LEADER = "rejected by leader"

# A router that cannot be read back is tried this often, this far apart.
READ_BACK_TRIES = 5
READ_BACK_RETRY_S = 60


def parse_dataset(
    tlvs: bytes,
) -> dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]:
    """Parse dataset TLVs, raising router_dataset_invalid when malformed."""
    try:
        return tlv_parser.parse_tlv(tlvs.hex())
    except tlv_parser.TLVError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="router_dataset_invalid"
        ) from err


def timestamp_parts(
    entries: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
    tag: MeshcopTLVType,
) -> tuple[int, int]:
    """Return the (seconds, ticks) of the timestamp under tag, (0, 0) when absent."""
    item = entries.get(tag)
    if isinstance(item, tlv_parser.Timestamp):
        return (item.seconds, item.ticks)
    return (0, 0)


class _Refused(HomeAssistantError):
    """A write refused before it was sent."""


def _write_may_have_landed(err: HomeAssistantError) -> bool:
    """Return whether a failed pending dataset write may have reached the router.

    A refusal, a failed connect or a timeout before the write sent nothing;
    python-otbr-api reports a timed-out write as the unknown outcome.
    """
    if isinstance(err, _Refused):
        return False
    cause = err.__cause__
    return isinstance(
        cause, python_otbr_api.PendingDatasetOutcomeUnknownError
    ) or not isinstance(
        cause,
        (python_otbr_api.OTBRError, aiohttp.ClientConnectorError, TimeoutError),
    )


async def _router_holds_a_pending_dataset(data: OTBRData) -> bool:
    """Return whether the router may be propagating a pending dataset.

    Assumed when it cannot be asked, or registers datasets with the leader
    and so holds no copy right after a write.
    """
    try:
        if await data.registers_pending_dataset_with_leader():
            return True
        return await data.get_pending_dataset_tlvs() is not None
    except HomeAssistantError:
        return True


async def async_write_in_flight(data: OTBRData, err: HomeAssistantError) -> bool:
    """Return whether a failed pending dataset write may still propagate."""
    if not _write_may_have_landed(err):
        return False
    if isinstance(err.__cause__, python_otbr_api.PendingDatasetOutcomeUnknownError):
        # The leader did not answer: it may be propagating.
        return True
    # The connection dropped: ask the router.
    return await _router_holds_a_pending_dataset(data)


INSECURE_NETWORK_KEYS = (
    # Thread web UI default
    bytes.fromhex("00112233445566778899AABBCCDDEEFF"),
)

INSECURE_PASSPHRASES = (
    # Thread web UI default
    "j01Nme",
    # Thread documentation default
    "J01NME",
)


class GetBorderAgentIdNotSupported(HomeAssistantError):
    """Raised from python_otbr_api.GetBorderAgentIdNotSupportedError."""


def _stored_tlvs(
    entries: Iterable[DatasetEntry], extended_pan_id: str
) -> frozenset[str]:
    return frozenset(
        entry.tlv
        for entry in entries
        if entry.extended_pan_id.lower() == extended_pan_id
    )


@callback
def async_read_back_later(
    hass: HomeAssistant, data: OTBRData, delay: float
) -> CALLBACK_TYPE:
    """Store the dataset a router runs once a change it may have taken is through.

    For a change the leader may have taken unanswered, one from before a
    restart too; a router that cannot be read, or runs nothing newer than
    the store yet, is tried again. Return a function that calls it off, a
    read under way included.
    """
    cancel: CALLBACK_TYPE | None = None
    task: asyncio.Task[None] | None = None
    tries = 0

    async def read_back() -> None:
        nonlocal tries
        tries += 1
        try:
            async with async_get_dataset_lock(hass):
                if await _async_store_if_newer(hass, data):
                    return
        except HomeAssistantError as err:
            _LOGGER.debug("Could not read back %s: %s", data.url, err)
        if tries < READ_BACK_TRIES:
            schedule(READ_BACK_RETRY_S)

    @callback
    def run(_now: datetime) -> None:
        nonlocal task
        task = hass.async_create_background_task(read_back(), "otbr read-back")

    @callback
    def schedule(seconds: float) -> None:
        nonlocal cancel
        cancel = async_call_later(hass, seconds, run)

    @callback
    def call_off() -> None:
        if cancel is not None:
            cancel()
        if task is not None:
            task.cancel()

    schedule(delay)
    return call_off


async def _async_store_if_newer(hass: HomeAssistant, data: OTBRData) -> bool:
    """Store the router's active dataset if it is newer than its network's stored one.

    Whichever network the router runs, one a change moved it onto included, as
    long as the store knows it. Return whether there is nothing left to read
    back: it was stored, or the store does not know the network.
    """
    if (tlvs := await data.get_active_dataset_tlvs()) is None:
        return False
    active = parse_dataset(tlvs)
    if (xpan := active.get(MeshcopTLVType.EXTPANID)) is None:
        return False
    extended_pan_id = str(xpan).lower()
    store = await async_get_store(hass)
    stored = [
        timestamp_parts(entry.dataset, MeshcopTLVType.ACTIVETIMESTAMP)
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == extended_pan_id
    ]
    if not stored:
        return True
    if timestamp_parts(active, MeshcopTLVType.ACTIVETIMESTAMP) <= max(stored):
        return False
    await async_add_dataset(hass, DOMAIN, tlvs.hex())
    await store.async_save()
    return True


def compose_default_network_name(pan_id: int) -> str:
    """Generate a default network name."""
    return f"ha-thread-{pan_id:04x}"


def generate_random_pan_id() -> int:
    """Generate a random PAN ID."""
    # PAN ID is 2 bytes, 0xffff is reserved for broadcast
    return random.randint(0, 0xFFFE)


def _handle_otbr_error[**_P, _R](
    func: Callable[Concatenate[OTBRData, _P], Coroutine[Any, Any, _R]],
) -> Callable[Concatenate[OTBRData, _P], Coroutine[Any, Any, _R]]:
    """Handle OTBR errors, each pending dataset verdict as its own error."""

    @wraps(func)
    async def _func(self: OTBRData, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return await func(self, *args, **kwargs)
        except python_otbr_api.PendingDatasetConflictError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_in_place",
            ) from exc
        except python_otbr_api.PendingDatasetRejectedError as exc:
            if exc.reason == _REJECTED_BY_LEADER:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="pending_dataset_rejected_by_leader",
                ) from exc
            # The router's own words stay in the cause, untranslated.
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pending_dataset_refused"
            ) from exc
        except python_otbr_api.PendingDatasetOutcomeUnknownError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pending_dataset_unanswered"
            ) from exc
        except (python_otbr_api.OTBRError, aiohttp.ClientError, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from exc

    return _func


@dataclasses.dataclass
class OTBRData:
    """Container for OTBR data."""

    url: str
    api: python_otbr_api.OTBR
    entry_id: str

    @_handle_otbr_error
    async def factory_reset(self, hass: HomeAssistant) -> None:
        """Reset the router."""
        try:
            await self.api.factory_reset()
        except python_otbr_api.FactoryResetNotSupportedError:
            _LOGGER.warning(
                "OTBR does not support factory reset, attempting to delete dataset"
            )
            await self.delete_active_dataset()
        await update_unique_id(
            hass,
            hass.config_entries.async_get_entry(self.entry_id),
            await self.get_border_agent_id(),
        )

    @_handle_otbr_error
    async def get_border_agent_id(self) -> bytes:
        """Get the border agent ID or None if not supported by the router."""
        try:
            return await self.api.get_border_agent_id()
        except python_otbr_api.GetBorderAgentIdNotSupportedError as exc:
            raise GetBorderAgentIdNotSupported from exc

    @_handle_otbr_error
    async def registers_pending_dataset_with_leader(self) -> bool:
        """Return whether the router registers pending datasets with the leader."""
        return await self.api.registers_pending_dataset_with_leader()

    @_handle_otbr_error
    async def set_enabled(self, enabled: bool) -> None:
        """Enable or disable the router."""
        return await self.api.set_enabled(enabled)

    @_handle_otbr_error
    async def get_active_dataset(self) -> python_otbr_api.ActiveDataSet | None:
        """Get current active operational dataset, or None."""
        return await self.api.get_active_dataset()

    @_handle_otbr_error
    async def get_active_dataset_tlvs(self) -> bytes | None:
        """Get current active operational dataset in TLVS format, or None."""
        return await self.api.get_active_dataset_tlvs()

    @_handle_otbr_error
    async def get_pending_dataset_tlvs(self) -> bytes | None:
        """Get current pending operational dataset in TLVS format, or None."""
        return await self.api.get_pending_dataset_tlvs()

    @_handle_otbr_error
    async def create_active_dataset(
        self, dataset: python_otbr_api.ActiveDataSet
    ) -> None:
        """Create an active operational dataset."""
        return await self.api.create_active_dataset(dataset)

    @_handle_otbr_error
    async def delete_active_dataset(self) -> None:
        """Delete the active operational dataset."""
        return await self.api.delete_active_dataset()

    @_handle_otbr_error
    async def set_active_dataset_tlvs(self, dataset: bytes) -> None:
        """Set current active operational dataset in TLVS format."""
        await self.api.set_active_dataset_tlvs(dataset)

    @_handle_otbr_error
    async def set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        """Set the pending operational dataset in TLVS format."""
        await self.api.set_pending_dataset_tlvs(dataset)

    async def set_channel(
        self,
        hass: HomeAssistant,
        channel: int,
        delay: float = PENDING_DATASET_DELAY_TIMER / 1000,
    ) -> None:
        """Change the channel with a pending dataset built from the active one.

        Refused while the network's window is open and through a router behind
        the stored dataset; stores the new dataset. Hold the dataset lock.
        """
        if not 11 <= channel <= 26:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_channel",
                translation_placeholders={"channel": str(channel)},
            )
        if (active_tlvs := await self.get_active_dataset_tlvs()) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="router_has_no_dataset"
            )
        active = parse_dataset(active_tlvs)
        if (xpan := active.get(MeshcopTLVType.EXTPANID)) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="router_dataset_invalid"
            )
        extended_pan_id = str(xpan).lower()
        windows = await async_get_propagation_windows(hass)
        if remaining := windows.pending_seconds_left(extended_pan_id):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="dataset_propagating",
                translation_placeholders={"remaining": str(remaining)},
            )
        if windows.seconds_left(extended_pan_id):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="network_devices_moving"
            )
        # A router behind the stored dataset missed a change.
        store = await async_get_store(hass)
        judged = _stored_tlvs(store.datasets.values(), extended_pan_id)
        running = timestamp_parts(active, MeshcopTLVType.ACTIVETIMESTAMP)
        if any(
            timestamp_parts(entry.dataset, MeshcopTLVType.ACTIVETIMESTAMP) > running
            for entry in store.datasets.values()
            if entry.extended_pan_id.lower() == extended_pan_id
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="router_dataset_outdated"
            )
        try:
            pending = tlv_parser.pending_channel_change(
                active, channel, int(delay * 1000)
            )
        except tlv_parser.TLVError as err:
            # The seconds no longer fit the wire format.
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="timestamp_exhausted"
            ) from err
        moved = {
            tag: item
            for tag, item in pending.items()
            if tag not in (MeshcopTLVType.PENDINGTIMESTAMP, MeshcopTLVType.DELAYTIMER)
        }
        pending_tlvs = bytes.fromhex(tlv_parser.encode_tlv(pending))

        async def write() -> None:
            # Imports take no lock: the router was judged against these.
            if _stored_tlvs(store.datasets.values(), extended_pan_id) != judged:
                raise _Refused(
                    translation_domain=DOMAIN,
                    translation_key="router_dataset_outdated",
                )
            await self.set_pending_dataset_tlvs(pending_tlvs)

        try:
            await windows.async_write(
                (extended_pan_id,),
                delay,
                write,
                write_timeout=WRITE_WINDOW_S,
                in_flight=partial(async_write_in_flight, self),
            )
        except HomeAssistantError as err:
            if _write_may_have_landed(err):
                stored = False
                # Report the write's error, not a failed read.
                with suppress(HomeAssistantError):
                    stored = await self._async_store_channel_change(hass, moved, False)
                if not stored and (
                    remaining := windows.pending_seconds_left(extended_pan_id)
                ):
                    # The leader may take it yet.
                    call_off = async_read_back_later(hass, self, remaining)
                    if entry := hass.config_entries.async_get_entry(self.entry_id):
                        entry.async_on_unload(call_off)
            raise
        await self._async_store_channel_change(hass, moved, True)

    async def _async_store_channel_change(
        self,
        hass: HomeAssistant,
        moved: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
        landed: bool,
    ) -> bool:
        """Store the dataset the mesh moves to and write the store to disk.

        The router's copy when it holds one, else the dataset sent once the
        router answered; return whether there was one. Raises when the store
        kept a dataset at least as new.
        """
        try:
            held = await self._async_dataset_held(moved)
        except HomeAssistantError:
            if not landed:
                raise
            # The router answered, so the write landed.
            held = None
        if held is None:
            if not landed:
                return False
            held = moved
        result = await async_add_dataset(hass, DOMAIN, tlv_parser.encode_tlv(held))
        await (await async_get_store(hass)).async_save()
        if result is DatasetAddResult.DISCARDED:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="dataset_discarded"
            )
        return True

    async def _async_dataset_held(
        self, moved: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]
    ) -> dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem] | None:
        """Return the router's copy of the change: pending, or active once applied.

        An active dataset stamped below the change is the one before it.
        """
        if (tlvs := await self.get_pending_dataset_tlvs()) is None:
            if (tlvs := await self.get_active_dataset_tlvs()) is None:
                return None
            dataset = parse_dataset(tlvs)
            if timestamp_parts(
                dataset, MeshcopTLVType.ACTIVETIMESTAMP
            ) < timestamp_parts(moved, MeshcopTLVType.ACTIVETIMESTAMP):
                return None
        else:
            dataset = parse_dataset(tlvs)
        dataset.pop(MeshcopTLVType.DELAYTIMER, None)
        dataset.pop(MeshcopTLVType.PENDINGTIMESTAMP, None)
        return dataset

    @_handle_otbr_error
    async def get_extended_address(self) -> bytes:
        """Get extended address (EUI-64)."""
        return await self.api.get_extended_address()

    @_handle_otbr_error
    async def get_coprocessor_version(self) -> str:
        """Get coprocessor firmware version."""
        return await self.api.get_coprocessor_version()


async def get_allowed_channel(hass: HomeAssistant, otbr_url: str) -> int | None:
    """Return the allowed channel, or None if there's no restriction."""
    if not is_multiprotocol_url(otbr_url):
        # The OTBR is not sharing the radio, no restriction
        return None

    multipan_manager: MultiprotocolAddonManager = await get_multiprotocol_addon_manager(
        hass
    )
    return multipan_manager.async_get_channel()


async def _warn_on_channel_collision(
    hass: HomeAssistant, otbrdata: OTBRData, dataset_tlvs: bytes
) -> None:
    """Warn user if OTBR and ZHA attempt to use different channels."""

    def delete_issue() -> None:
        ir.async_delete_issue(
            hass,
            DOMAIN,
            f"otbr_zha_channel_collision_{otbrdata.entry_id}",
        )

    if (allowed_channel := await get_allowed_channel(hass, otbrdata.url)) is None:
        delete_issue()
        return

    dataset = tlv_parser.parse_tlv(dataset_tlvs.hex())

    if (channel_s := dataset.get(MeshcopTLVType.CHANNEL)) is None:
        delete_issue()
        return
    channel = cast(tlv_parser.Channel, channel_s).channel

    if channel == allowed_channel:
        delete_issue()
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        f"otbr_zha_channel_collision_{otbrdata.entry_id}",
        config_entry_id=otbrdata.entry_id,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="otbr_zha_channel_collision",
        translation_placeholders={
            "otbr_channel": str(channel),
            "zha_channel": str(allowed_channel),
        },
    )


def _warn_on_default_network_settings(
    hass: HomeAssistant, otbrdata: OTBRData, dataset_tlvs: bytes
) -> None:
    """Warn user if insecure default network settings are used."""
    dataset = tlv_parser.parse_tlv(dataset_tlvs.hex())
    insecure = False

    if (
        network_key := dataset.get(MeshcopTLVType.NETWORKKEY)
    ) is not None and network_key.data in INSECURE_NETWORK_KEYS:
        insecure = True
    if (
        not insecure
        and MeshcopTLVType.EXTPANID in dataset
        and MeshcopTLVType.NETWORKNAME in dataset
        and MeshcopTLVType.PSKC in dataset
    ):
        ext_pan_id = dataset[MeshcopTLVType.EXTPANID]
        network_name = cast(tlv_parser.NetworkName, dataset[MeshcopTLVType.NETWORKNAME])
        pskc = dataset[MeshcopTLVType.PSKC].data
        for passphrase in INSECURE_PASSPHRASES:
            if pskc == compute_pskc(ext_pan_id.data, network_name.name, passphrase):
                insecure = True
                break

    if insecure:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"insecure_thread_network_{otbrdata.entry_id}",
            config_entry_id=otbrdata.entry_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="insecure_thread_network",
        )
    else:
        ir.async_delete_issue(
            hass,
            DOMAIN,
            f"insecure_thread_network_{otbrdata.entry_id}",
        )


async def update_issues(
    hass: HomeAssistant, otbrdata: OTBRData, dataset_tlvs: bytes
) -> None:
    """Raise or clear repair issues related to network settings."""
    await _warn_on_channel_collision(hass, otbrdata, dataset_tlvs)
    _warn_on_default_network_settings(hass, otbrdata, dataset_tlvs)


async def update_unique_id(
    hass: HomeAssistant, entry: OTBRConfigEntry | None, border_agent_id: bytes
) -> None:
    """Update the config entry's unique_id if not matching."""
    border_agent_id_hex = border_agent_id.hex()
    if entry and entry.source == SOURCE_USER and entry.unique_id != border_agent_id_hex:
        _LOGGER.debug(
            "Updating unique_id of entry %s from %s to %s",
            entry.entry_id,
            entry.unique_id,
            border_agent_id_hex,
        )
        hass.config_entries.async_update_entry(entry, unique_id=border_agent_id_hex)
