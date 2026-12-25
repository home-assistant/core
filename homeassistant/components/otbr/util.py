"""Utility functions for the OpenThread Border Router integration."""

import asyncio
from collections.abc import Callable, Coroutine
import contextlib
import dataclasses
from functools import wraps
import logging
import random
from time import monotonic
from typing import TYPE_CHECKING, Any, Concatenate, cast

import aiohttp
import python_otbr_api
from python_otbr_api import PENDING_DATASET_DELAY_TIMER, tlv_parser
from python_otbr_api.models import EphemeralKeyState
from python_otbr_api.pskc import compute_pskc
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    MultiprotocolAddonManager,
    get_multiprotocol_addon_manager,
    is_multiprotocol_url,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

if TYPE_CHECKING:
    from .types import OTBRConfigEntry

_LOGGER = logging.getLogger(__name__)


type Dataset = dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]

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


class EphemeralKeyNotSupported(HomeAssistantError):
    """Raised when the router does not expose ephemeral key mode."""


class EphemeralKeyInUse(HomeAssistantError):
    """Raised when an ephemeral key is already active."""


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
            raise HomeAssistantError(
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
    # None until the router has been probed successfully
    ephemeral_key_supported: bool | None = None
    active_ephemeral_key: str | None = None
    # In monotonic time, so a wall clock correction can't expire an active key
    active_ephemeral_key_expires: float | None = None
    unloading: bool = False
    ephemeral_key_lock: asyncio.Lock = dataclasses.field(
        default_factory=asyncio.Lock, repr=False
    )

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
    async def set_channel(
        self, channel: int, delay: float = PENDING_DATASET_DELAY_TIMER / 1000
    ) -> None:
        """Set current channel."""
        if not await self.api.registers_pending_dataset_with_leader():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pending_dataset_unsupported",
            )
        if (dataset := await self.get_active_dataset()) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="router_has_no_dataset"
            )
        dataset[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(channel)
        pending_dataset = tlv_parser.pending_dataset(dataset, int(delay * 1000))
        await self.api.set_pending_dataset_tlvs(
            bytes.fromhex(tlv_parser.encode_tlv(pending_dataset))
        )

    @_handle_otbr_error
    async def get_extended_address(self) -> bytes:
        """Get extended address (EUI-64)."""
        return await self.api.get_extended_address()

    @_handle_otbr_error
    async def get_coprocessor_version(self) -> str:
        """Get coprocessor firmware version."""
        return await self.api.get_coprocessor_version()

    @_handle_otbr_error
    async def get_ephemeral_key_supported(self) -> bool:
        """Return whether the router supports ephemeral key mode."""
        try:
            await self.api.get_ephemeral_key_enabled()
        except python_otbr_api.EphemeralKeyNotSupportedError:
            return False
        return True

    @_handle_otbr_error
    async def activate_ephemeral_key(self, lifetime: int) -> tuple[str, int, float]:
        """Activate ephemeral key mode, returning the passcode, port and expiry.

        The lifetime is in milliseconds, as the OpenThread border agent API
        takes it. The expiry is in monotonic time.
        """
        async with self.ephemeral_key_lock:
            try:
                return await self._activate_ephemeral_key(lifetime)
            except python_otbr_api.EphemeralKeyNotSupportedError as exc:
                raise EphemeralKeyNotSupported from exc

    async def _activate_ephemeral_key(self, lifetime: int) -> tuple[str, int, float]:
        """Activate ephemeral key mode while holding the lock."""
        if self.unloading:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unloading"
            )
        # A key handed out by this instance may still be shown in a dialog, so
        # don't silently replace it for a second caller
        if self.active_ephemeral_key is not None:
            # The router drops a key once it has been used, not only on expiry
            status = await self.api.get_ephemeral_key_status()
            if status.state not in (
                EphemeralKeyState.DISABLED,
                EphemeralKeyState.STOPPED,
            ):
                raise EphemeralKeyInUse
            # Another controller may activate the next key, which closing the old
            # dialog must not revoke
            self.active_ephemeral_key = None
            self.active_ephemeral_key_expires = None

        # The feature has to be enabled before a key can be activated
        await self.api.set_ephemeral_key_enabled(True)
        # The router starts the lifetime when it activates the key, so count it
        # from the request to never consider the key active after it expired
        expires = monotonic() + lifetime / 1000
        try:
            activation = await self.api.activate_ephemeral_key(lifetime)
        except python_otbr_api.EphemeralKeyConflictError as err:
            # The active key may be shown elsewhere, so leave it to expire or
            # be revoked by whoever created it
            raise EphemeralKeyInUse from err
        except python_otbr_api.EphemeralKeyNotSupportedError:
            raise
        except python_otbr_api.OTBRError, aiohttp.ClientError, TimeoutError:
            # The router may have activated a key whose passcode never reached
            # us, which nothing else could revoke
            with contextlib.suppress(
                python_otbr_api.OTBRError, aiohttp.ClientError, TimeoutError
            ):
                await self.api.deactivate_ephemeral_key()
            raise
        self.active_ephemeral_key = activation.tap
        self.active_ephemeral_key_expires = expires
        return activation.tap, activation.port, expires

    @_handle_otbr_error
    async def deactivate_ephemeral_key(
        self,
        ephemeral_key: str | None = None,
        only_if_active: bool = False,
    ) -> bool:
        """Deactivate the active ephemeral key, returning whether one was deleted.

        With a key given, only that key is deactivated, so a stale request
        cannot revoke a key handed out after it.
        """
        async with self.ephemeral_key_lock:
            # Only the cleanup on unload may still run, a late request could revoke
            # a key created through the reloaded entry
            if self.unloading and not only_if_active:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="unloading"
                )
            # The router dropped an expired key on its own; deleting now could
            # revoke a key another controller activated since
            if (
                self.active_ephemeral_key_expires is not None
                and self.active_ephemeral_key_expires <= monotonic()
            ):
                self.active_ephemeral_key = None
                self.active_ephemeral_key_expires = None
            if only_if_active and self.active_ephemeral_key is None:
                return False
            if ephemeral_key is not None and ephemeral_key != self.active_ephemeral_key:
                return False
            try:
                await self.api.deactivate_ephemeral_key()
            except python_otbr_api.EphemeralKeyNotSupportedError as exc:
                raise EphemeralKeyNotSupported from exc
            # Only forget the key once the router confirmed it is gone
            self.active_ephemeral_key = None
            self.active_ephemeral_key_expires = None
            return True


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
