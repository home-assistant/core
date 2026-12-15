"""Which product each device is bound to, and the registry that follows from it.

The binding is a config entry option: product id, source, and the hash of the
content chosen. The store holds that content, so the device keeps resolving
against what the user confirmed whatever happens to the file. What a binding
and a kept record are is the library's (``aioespweaver.profiles.selection``,
``aioespweaver.profiles.kept``); here they meet the config entry and
``.storage``.
"""

import logging
from typing import TYPE_CHECKING, Any, Final

from aioespweaver.profiles import (
    KeptProfiles,
    ProductCandidate,
    ProfileBinding,
    ProfileRegistry,
    RegistryCache,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_NODE_ID, DOMAIN
from .data import domain_data

if TYPE_CHECKING:
    from .coordinator import ESPConfigEntry

_LOGGER = logging.getLogger(__name__)

# The config entry option that holds the binding.
OPTION_PROFILE: Final = "profile"

STORAGE_KEY: Final = f"{DOMAIN}.profiles"
STORAGE_VERSION: Final = 1


class ProfileMissingError(ConfigEntryError):
    """The content a device is bound to cannot be produced.

    A ConfigEntryError: the entry fails outright rather than resolving against
    some other file. The way out is to remove the device and add it again.
    """

    def __init__(self, entry: ESPConfigEntry, binding: ProfileBinding | None) -> None:
        """Describe the entry and what it was bound to, if anything."""
        if binding is None:
            key = "profile_unbound"
            placeholders = {"device": entry.title}
        else:
            key = "profile_missing"
            placeholders = {
                "device": entry.title,
                "product": binding.id,
                "hash": binding.hash,
            }
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders=placeholders,
        )
        self.binding = binding


def binding_of(entry: ESPConfigEntry) -> ProfileBinding | None:
    """Read the binding off an entry, or None if it has no usable one."""
    return ProfileBinding.from_stored(entry.options.get(OPTION_PROFILE))


def options_with_binding(
    options: dict[str, Any] | None, binding: ProfileBinding
) -> dict[str, Any]:
    """Return the entry options with this binding in place of any earlier one."""
    return {**(options or {}), OPTION_PROFILE: binding.as_stored()}


class ProfileStore:
    """The profiles devices are bound to, persisted under ``.storage``."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Wrap Home Assistant's store without reading it yet."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._kept = KeptProfiles()
        self._loaded = False

    async def async_load(self) -> None:
        """Read the store, once; a record today's schema refuses is not offered."""
        if self._loaded:
            return
        self._kept.load(await self._store.async_load())
        self._loaded = True

    def get(self, product_id: str, content_hash: str) -> ProductCandidate | None:
        """Return the stored profile for this product and content, or None."""
        return self._kept.get(product_id, content_hash)

    async def async_put(self, candidate: ProductCandidate) -> None:
        """Keep a candidate's content by product id and hash; existing keys stay."""
        if self._kept.put(candidate, dt_util.utcnow()):
            await self._store.async_save(self._kept.snapshot())

    async def async_prune(self, keep: set[tuple[str, str]]) -> None:
        """Drop every stored profile not among the ``(product id, hash)`` pairs given."""
        if self._kept.prune(keep, dt_util.utcnow()):
            await self._store.async_save(self._kept.snapshot())


async def async_get_store(hass: HomeAssistant) -> ProfileStore:
    """Return the shared store, reading it on first use."""
    data = domain_data(hass)
    if data.store is None:
        data.store = ProfileStore(hass)
    await data.store.async_load()
    return data.store


async def async_registry_for_candidate(
    hass: HomeAssistant, candidate: ProductCandidate
) -> ProfileRegistry:
    """Return the registry a device bound to this candidate resolves against.

    Raises:
        ValueError: The candidate has not been fetched.
    """
    data = domain_data(hass)
    if data.registries is None:
        # Reads the service layer that ships with the library.
        data.registries = await hass.async_add_executor_job(RegistryCache.shipped)
    return data.registries.for_candidate(candidate)


async def async_stored_product_for_entry(
    hass: HomeAssistant, entry: ESPConfigEntry
) -> ProductCandidate:
    """Return the product an entry is bound to, exactly as the store holds it.

    No other file is substituted; what the user confirmed is what runs.

    Raises:
        ProfileMissingError: The entry has no binding, or the store no longer
            holds the content it is bound to.
    """
    binding = binding_of(entry)
    if binding is None:
        _LOGGER.error(
            "Node %s was added before products were chosen per device and has "
            "no binding; remove it and add it again",
            entry.data.get(CONF_NODE_ID),
        )
        raise ProfileMissingError(entry, None)

    store = await async_get_store(hass)
    stored = store.get(binding.id, binding.hash)
    if stored is None:
        _LOGGER.error(
            "Node %s is bound to %s at %s, which is no longer stored; remove "
            "the device and add it again",
            entry.data.get(CONF_NODE_ID),
            binding.id,
            binding.hash,
        )
        raise ProfileMissingError(entry, binding)
    return stored


async def async_registry_for_entry(
    hass: HomeAssistant, entry: ESPConfigEntry
) -> ProfileRegistry:
    """Return the registry this entry's device resolves against.

    Raises:
        ProfileMissingError: The entry has no binding, or the store no longer
            holds the content it is bound to.
    """
    stored = await async_stored_product_for_entry(hass, entry)
    return await async_registry_for_candidate(hass, stored)


async def async_keep(
    hass: HomeAssistant, candidate: ProductCandidate
) -> ProfileBinding:
    """Keep a candidate's content and return the binding that names it.

    The store is always written before the binding exists.
    """
    store = await async_get_store(hass)
    await store.async_put(candidate)
    return ProfileBinding.for_candidate(candidate)


async def async_prune_store(hass: HomeAssistant) -> None:
    """Drop stored content no entry is bound to."""
    keep = {
        (binding.id, binding.hash)
        for entry in hass.config_entries.async_entries(DOMAIN)
        if (binding := binding_of(entry)) is not None
    }
    store = await async_get_store(hass)
    await store.async_prune(keep)
