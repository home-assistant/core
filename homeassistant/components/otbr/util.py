"""Utility functions for the OpenThread Border Router integration."""

from collections.abc import Callable, Coroutine
import dataclasses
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
    DatasetChangeRefused,
    NetworkDatasetConflict,
    active_timestamp,
    after,
    async_add_dataset,
    async_check_no_pending_dataset,
    async_check_not_stopping,
    async_drop_unless_landed,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    async_newest_elsewhere,
    async_notify_network_changed,
    async_notify_network_stored,
    async_read_back_later,
    async_read_back_network,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, WRITE_WINDOW_S

if TYPE_CHECKING:
    from .types import OTBRConfigEntry

_LOGGER = logging.getLogger(__name__)


type Dataset = dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]


def _write_may_have_landed(err: HomeAssistantError) -> bool:
    """Return whether a failed pending dataset write may have reached the router.

    A refusal, a failed connect or a timeout before the write sent nothing;
    python-otbr-api reports a timed-out write as the unknown outcome.
    """
    if isinstance(err, DatasetChangeRefused):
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


async def async_write_in_flight(data: OTBRData | None, err: HomeAssistantError) -> bool:
    """Return whether a failed pending dataset write may still propagate.

    data is None for a router unloaded since, which cannot be asked.
    """
    if not _write_may_have_landed(err):
        return False
    if data is None or isinstance(
        err.__cause__, python_otbr_api.PendingDatasetOutcomeUnknownError
    ):
        # The leader did not answer, or the router cannot be asked: it may be
        # propagating.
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


async def _async_store_if_newer(
    hass: HomeAssistant, data: OTBRData, changed: str
) -> tuple[bool, bytes | None]:
    """Store the router's active dataset if it is newer than its network's stored one.

    Whichever network the router runs, one a change moved it onto included, as
    long as the store knows it, or it is the network changed; the router's
    repair issues are judged against it either way. Return whether there is
    nothing left to read back: it was stored, or the router runs a network
    the store does not know; and the dataset stored, if any.
    """
    if (tlvs := await data.get_active_dataset_tlvs()) is None:
        return False, None
    active = parse_dataset(tlvs)
    await update_issues(hass, data, tlvs)
    if (xpan := active.get(MeshcopTLVType.EXTPANID)) is None:
        return False, None
    extended_pan_id = str(xpan).lower()
    store = await async_get_store(hass)
    newest = store.async_newest_timestamp(extended_pan_id)
    if newest is None and extended_pan_id != changed:
        return True, None
    if newest is not None and active_timestamp(active) <= newest:
        return False, None
    await async_add_dataset(hass, DOMAIN, tlvs.hex())
    await store.async_save()
    return True, tlvs


def compose_default_network_name(pan_id: int) -> str:
    """Generate a default network name."""
    return f"ha-thread-{pan_id:04x}"


def generate_random_pan_id() -> int:
    """Generate a random PAN ID."""
    # PAN ID is 2 bytes, 0xffff is reserved for broadcast
    return random.randint(0, 0xFFFE)


def new_network_dataset_tlvs(channel: int) -> bytes:
    """Return the TLVs of an active dataset for a new Thread network."""
    pan_id = generate_random_pan_id()
    dataset = tlv_parser.new_network_dataset(
        compose_default_network_name(pan_id), channel, pan_id
    )
    return bytes.fromhex(tlv_parser.encode_tlv(dataset))


def parse_dataset(dataset_tlvs: bytes) -> Dataset:
    """Parse dataset TLVs."""
    try:
        return tlv_parser.parse_tlv(dataset_tlvs.hex())
    except tlv_parser.TLVError as exc:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="router_dataset_invalid"
        ) from exc


def get_dataset_channel(dataset: Dataset) -> int | None:
    """Return the channel of a dataset, or None if it has none."""
    if (channel := dataset.get(MeshcopTLVType.CHANNEL)) is None:
        return None
    return cast(tlv_parser.Channel, channel).channel


def _handle_otbr_error[**_P, _R](
    func: Callable[Concatenate[OTBRData, _P], Coroutine[Any, Any, _R]],
) -> Callable[Concatenate[OTBRData, _P], Coroutine[Any, Any, _R]]:
    """Handle OTBR errors."""

    @wraps(func)
    async def _func(self: OTBRData, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return await func(self, *args, **kwargs)
        except python_otbr_api.PendingDatasetConflictError as exc:
            # Refused before the write was sent.
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="pending_dataset_in_place"
            ) from exc
        except python_otbr_api.PendingDatasetRejectedError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pending_dataset_rejected"
            ) from exc
        except python_otbr_api.PendingDatasetOutcomeUnknownError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="pending_dataset_unanswered"
            ) from exc
        except (
            python_otbr_api.OTBRError,
            tlv_parser.TLVError,
            aiohttp.ClientError,
            TimeoutError,
        ) as exc:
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
    # The read-back under way per network.
    _read_backs: dict[str, CALLBACK_TYPE] = dataclasses.field(
        default_factory=dict, init=False, repr=False
    )

    @callback
    def async_hand_read_backs_over(self, hass: HomeAssistant) -> None:
        """Hand the networks read back to thread, as the router unloads.

        Another router of the network may take the change: thread reads it
        back through every managed router, as after a restart.
        """
        for extended_pan_id, cancel in self._read_backs.items():
            cancel()
            hass.async_create_task(
                async_read_back_network(hass, extended_pan_id),
                "otbr read-back handed to thread",
                eager_start=True,
            )
        self._read_backs.clear()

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

    async def get_active_dataset(self) -> Dataset | None:
        """Get current active operational dataset parsed from TLVs, or None."""
        if (dataset_tlvs := await self.get_active_dataset_tlvs()) is None:
            return None
        return parse_dataset(dataset_tlvs)

    @_handle_otbr_error
    async def get_active_dataset_tlvs(self) -> bytes | None:
        """Get current active operational dataset in TLVS format, or None."""
        return await self.api.get_active_dataset_tlvs()

    @_handle_otbr_error
    async def get_pending_dataset_tlvs(self) -> bytes | None:
        """Get current pending operational dataset in TLVS format, or None."""
        return await self.api.get_pending_dataset_tlvs()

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

    @_handle_otbr_error
    async def set_channel(
        self,
        hass: HomeAssistant,
        channel: int,
        delay: float = PENDING_DATASET_DELAY_TIMER / 1000,
    ) -> None:
        """Change the channel with a pending dataset built from the active one.

        Refused while the network's window is open, a change of it awaits
        confirmation or a managed router of it holds a pending dataset, and
        through a router behind the stored dataset, with a DatasetChangeRefused,
        as before any write. The store keeps the dataset the mesh runs: what
        the router runs is read back once the window closes, also after a write
        that may have landed unanswered. Hold the dataset lock.
        """
        if not await self.api.registers_pending_dataset_with_leader():
            raise DatasetChangeRefused(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_unsupported",
            )
        # Read as TLVs: the write compares the router's dataset with these.
        if (active_dataset := await self.api.get_active_dataset_tlvs()) is None:
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="router_has_no_dataset"
            )
        try:
            dataset = parse_dataset(active_dataset)
        except HomeAssistantError as err:
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="router_dataset_invalid"
            ) from err
        if (xpan := dataset.get(MeshcopTLVType.EXTPANID)) is None:
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="router_dataset_invalid"
            )
        extended_pan_id = str(xpan).lower()
        windows = await async_get_propagation_windows(hass)
        if remaining := windows.pending_seconds_left(extended_pan_id):
            raise DatasetChangeRefused(
                translation_domain=DOMAIN,
                translation_key="dataset_propagating",
                translation_placeholders={"remaining": str(remaining)},
            )
        if windows.seconds_left(extended_pan_id):
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="network_devices_moving"
            )
        # The router may have missed a change the store has not followed yet,
        # and one built on its dataset would clash with it.
        store = await async_get_store(hass)
        changes = await async_get_unconfirmed_changes(hass)
        if changes.is_unconfirmed(extended_pan_id, store):
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="dataset_unconfirmed"
            )
        await async_check_no_pending_dataset(
            hass, extended_pan_id, checked=(DOMAIN, self.entry_id)
        )
        # A router behind the stored dataset, or at its timestamp with another
        # one, or behind another managed router of its network missed a change.
        judged = store.async_network_tlvs(extended_pan_id)
        try:
            outdated = store.async_would_discard(dataset) or (
                await async_newest_elsewhere(hass, dataset, (DOMAIN, self.entry_id))
                > active_timestamp(dataset)
            )
        except NetworkDatasetConflict as err:
            raise DatasetChangeRefused(
                translation_domain=DOMAIN,
                translation_key="router_dataset_conflict",
                translation_placeholders={"other": err.router},
            ) from err
        if outdated:
            raise DatasetChangeRefused(
                translation_domain=DOMAIN, translation_key="router_dataset_outdated"
            )
        dataset[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(channel)
        pending_dataset = tlv_parser.pending_dataset(dataset, int(delay * 1000))

        # Recorded before the change is sent. The change is built from the
        # router's own dataset, which may be ahead of the store's: confirmed
        # once the store holds one newer than both.
        previous = changes.get(extended_pan_id)
        since = max(
            store.async_newest_timestamp(extended_pan_id) or (0, 0),
            active_timestamp(dataset),
        )
        generation = await changes.async_record(
            extended_pan_id, after(since), store, writer=(DOMAIN, self.entry_id)
        )

        async def write() -> None:
            # Another controller may have changed or moved the router meanwhile.
            try:
                live = await self.get_active_dataset_tlvs()
            except HomeAssistantError as err:
                raise DatasetChangeRefused(
                    translation_domain=DOMAIN, translation_key="router_unreadable"
                ) from err
            if live != active_dataset:
                raise DatasetChangeRefused(
                    translation_domain=DOMAIN, translation_key="router_dataset_changed"
                )
            # Imports take no lock: the router was judged against these.
            if store.async_network_tlvs(extended_pan_id) != judged:
                raise DatasetChangeRefused(
                    translation_domain=DOMAIN,
                    translation_key="router_dataset_outdated",
                )
            # Unloaded or set up again during the saves: nothing would read
            # the router back.
            entry = hass.config_entries.async_get_entry(self.entry_id)
            if (
                entry is None
                or entry.state is not ConfigEntryState.LOADED
                or getattr(entry, "runtime_data", None) is not self
            ):
                raise DatasetChangeRefused(
                    translation_domain=DOMAIN, translation_key="router_reloaded"
                )
            async_check_not_stopping(hass)
            await self.set_pending_dataset_tlvs(
                bytes.fromhex(tlv_parser.encode_tlv(pending_dataset))
            )

        try:
            await windows.async_write(
                (extended_pan_id,),
                delay,
                write,
                write_timeout=WRITE_WINDOW_S,
                in_flight=partial(async_write_in_flight, self),
            )
        except HomeAssistantError:
            # A window kept is a write that may land yet; one handed back was
            # refused unsent.
            if remaining := windows.pending_seconds_left(extended_pan_id):
                await self.async_read_back_later(
                    hass, extended_pan_id, remaining, generation
                )
            else:
                await changes.async_restore(extended_pan_id, previous, store)
            raise
        await self.async_read_back_later(
            hass,
            extended_pan_id,
            windows.pending_seconds_left(extended_pan_id),
            generation,
        )

    async def async_read_back_later(
        self,
        hass: HomeAssistant,
        extended_pan_id: str,
        delay: float,
        generation: str | None,
    ) -> None:
        """Store the dataset the router runs after the delay, until unloaded.

        A router unloaded or set up again meanwhile, or unloaded later, hands
        the network to thread, which reads it back through every managed
        router as after a restart (see async_hand_read_backs_over).
        A router that could not be read is tried on while the change of the
        network awaits confirmation. One that still runs the dataset from
        before, though read, leaves thread to read every managed router of the
        network: the change holds the network off no longer unless one runs
        it, one cannot be read, or a newer change replaced it (see
        generation).
        """
        entry: OTBRConfigEntry | None = hass.config_entries.async_get_entry(
            self.entry_id
        )
        if (
            entry is None
            or entry.state
            not in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)
            or getattr(entry, "runtime_data", None) is not self
        ):
            await async_read_back_network(hass, extended_pan_id)
            return

        changes = await async_get_unconfirmed_changes(hass)
        store = await async_get_store(hass)

        async def read_back() -> bool:
            async with async_get_dataset_lock(hass):
                done, stored = await _async_store_if_newer(hass, self, extended_pan_id)
            if stored is not None:
                xpan = str(parse_dataset(stored)[MeshcopTLVType.EXTPANID]).lower()
                await async_notify_network_changed(hass, stored, {xpan})
            if generation is None:
                return done
            # A router ahead of the store may be read on its dataset from
            # before the change: done once the change is confirmed.
            if changes.is_unconfirmed(extended_pan_id, store):
                return False
            if stored is None:
                # Stored elsewhere, by an import say: the managers are told still.
                await async_notify_network_stored(hass, extended_pan_id)
            return True

        @callback
        def finished() -> None:
            if self._read_backs.get(extended_pan_id) is cancel:
                del self._read_backs[extended_pan_id]

        cancel = async_read_back_later(
            hass,
            read_back,
            delay,
            self.url,
            unconfirmed=partial(changes.is_unconfirmed, extended_pan_id, store),
            not_landed=None
            if generation is None
            else partial(async_drop_unless_landed, hass, extended_pan_id, generation),
            done=finished,
        )
        # A newer read-back of the network covers the older one.
        if (older := self._read_backs.get(extended_pan_id)) is not None:
            older()
        self._read_backs[extended_pan_id] = cancel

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

    if (channel := get_dataset_channel(dataset)) is None:
        delete_issue()
        return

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
