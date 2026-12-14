"""Persistently store thread datasets."""

from asyncio import Event, Task, shield, wait
import dataclasses
from datetime import datetime
from enum import StrEnum
import logging
from pprint import pformat
from typing import Any, cast, override

from propcache.api import cached_property
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.redact import REDACTED
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, ulid as ulid_util
from homeassistant.util.file import WriteError

from . import discovery
from .const import DOMAIN

BORDER_AGENT_DISCOVERY_TIMEOUT = 30
DATA_STORE = "thread.datasets"
STORAGE_KEY = "thread.datasets"
STORAGE_VERSION_MAJOR = 1
STORAGE_VERSION_MINOR = 4
SAVE_DELAY = 10

# Bit 0x08 of the first security policy flags byte is the legacy "Beacons"
# flag. It was removed from the Thread security policy in v1.2.1 (2022), so
# current Thread stacks no longer set it; datasets that still carry it were
# created by older implementations. It is ignored when comparing datasets.
SECURITY_POLICY_BEACONS_FLAG = 0x08

_LOGGER = logging.getLogger(__name__)


def _format_dataset(
    dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
) -> dict[str, str]:
    """Format a parsed Thread dataset for logging.

    Returns a human-readable dict with enum field names as keys, redacting
    NETWORKKEY and PSKC to avoid logging sensitive network credentials.
    """
    result = {}
    for key, value in dataset.items():
        name = key.name if isinstance(key, MeshcopTLVType) else str(key)
        if key in (MeshcopTLVType.NETWORKKEY, MeshcopTLVType.PSKC):
            result[name] = REDACTED
        else:
            result[name] = str(value)
    return result


def _normalize_dataset(
    dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
) -> dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]:
    """Normalize a dataset for equivalence comparison.

    Thread Border Routers may report functionally equivalent datasets without
    incrementing the active timestamp. To recognize these as equivalent, ignore
    the fields that don't affect how Home Assistant uses the dataset:
    - WAKEUP_CHANNEL: added in newer OpenThread Border Router versions, but the
      wake-up protocol isn't defined yet, so we treat it as if it were always
      present.
    - The legacy Beacons bit in the security policy flags: it was removed from
      the Thread security policy in v1.2.1, so datasets created by older
      implementations may still set it while current routers don't.
    """
    normalized = {
        key: value
        for key, value in dataset.items()
        if key != MeshcopTLVType.WAKEUP_CHANNEL
    }
    if (security_policy := normalized.get(MeshcopTLVType.SECURITYPOLICY)) and len(
        security_policy.data
    ) > 2:
        flags = bytearray(security_policy.data)
        flags[2] &= ~SECURITY_POLICY_BEACONS_FLAG
        normalized[MeshcopTLVType.SECURITYPOLICY] = tlv_parser.MeshcopTLVItem(
            security_policy.tag, bytes(flags)
        )
    return normalized


def datasets_equivalent(
    first: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
    second: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
) -> bool:
    """Return whether two datasets are the same but for what a router may change.

    See _normalize_dataset.
    """
    return _normalize_dataset(first) == _normalize_dataset(second)


def active_timestamp(
    dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem],
) -> tuple[int, int]:
    """Return the active timestamp's seconds and ticks, (0, 0) when absent."""
    item = dataset.get(MeshcopTLVType.ACTIVETIMESTAMP)
    if not isinstance(item, tlv_parser.Timestamp):
        return (0, 0)
    return (item.seconds, item.ticks)


class DatasetPreferredError(HomeAssistantError):
    """Raised when attempting to delete the preferred dataset."""


class DatasetAddResult(StrEnum):
    """The outcome of adding a dataset to the store.

    A caller that has already handed the dataset to a border router needs to
    know when Home Assistant's copy disagrees with what the mesh will run.
    """

    # The store's dataset for this extended PAN ID is the one that was passed:
    # it was written, or an equivalent one was already stored, so the stored
    # TLV may differ byte for byte. The preferred border agent is refreshed.
    STORED = "stored"

    # The dataset was not stored, because the store holds a different dataset
    # with the same or a newer active timestamp for this extended PAN ID.
    # Nothing about the entry was changed.
    DISCARDED = "discarded"


@dataclasses.dataclass(frozen=True)
class DatasetEntry:
    """Dataset store entry."""

    preferred_border_agent_id: str | None
    preferred_extended_address: str | None
    source: str
    tlv: str

    created: datetime = dataclasses.field(default_factory=dt_util.utcnow)
    id: str = dataclasses.field(default_factory=ulid_util.ulid_now)

    @property
    def channel(self) -> int | None:
        """Return channel as an integer."""
        if (channel := self.dataset.get(MeshcopTLVType.CHANNEL)) is None:
            return None
        return cast(tlv_parser.Channel, channel).channel

    @cached_property
    def dataset(self) -> dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]:
        """Return the dataset in dict format."""
        return tlv_parser.parse_tlv(self.tlv)

    @property
    def extended_pan_id(self) -> str:
        """Return extended PAN ID as a hex string."""
        return str(self.dataset[MeshcopTLVType.EXTPANID])

    @property
    def network_name(self) -> str | None:
        """Return network name as a string."""
        if (name := self.dataset.get(MeshcopTLVType.NETWORKNAME)) is None:
            return None
        return cast(tlv_parser.NetworkName, name).name

    @property
    def pan_id(self) -> str | None:
        """Return PAN ID as a hex string."""
        return str(self.dataset.get(MeshcopTLVType.PANID))

    def to_json(self) -> dict[str, Any]:
        """Return a JSON serializable representation for storage."""
        return {
            "created": self.created.isoformat(),
            "id": self.id,
            "preferred_border_agent_id": self.preferred_border_agent_id,
            "preferred_extended_address": self.preferred_extended_address,
            "source": self.source,
            "tlv": self.tlv,
        }


class DatasetStoreStore(Store):
    """Store Thread datasets."""

    @override
    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        """Migrate to the new version."""
        if old_major_version == 1:
            data = old_data
            if old_minor_version < 2:
                # Deduplicate datasets
                datasets: dict[str, DatasetEntry] = {}
                preferred_dataset = old_data["preferred_dataset"]

                for dataset in old_data["datasets"]:
                    created = cast(datetime, dt_util.parse_datetime(dataset["created"]))
                    entry = DatasetEntry(
                        created=created,
                        id=dataset["id"],
                        preferred_border_agent_id=None,
                        preferred_extended_address=None,
                        source=dataset["source"],
                        tlv=dataset["tlv"],
                    )
                    if (
                        MeshcopTLVType.EXTPANID not in entry.dataset
                        or MeshcopTLVType.ACTIVETIMESTAMP not in entry.dataset
                    ):
                        _LOGGER.warning(
                            "Dropped invalid Thread dataset:\n%s",
                            pformat(_format_dataset(entry.dataset)),
                        )
                        if entry.id == preferred_dataset:
                            preferred_dataset = None
                        continue

                    if entry.extended_pan_id in datasets:
                        if datasets[entry.extended_pan_id].id == preferred_dataset:
                            _LOGGER.warning(
                                "Dropped duplicated Thread dataset"
                                " (duplicate of preferred dataset):\n%s\nkept:\n%s",
                                pformat(_format_dataset(entry.dataset)),
                                pformat(
                                    _format_dataset(
                                        datasets[entry.extended_pan_id].dataset
                                    )
                                ),
                            )
                            continue
                        new_timestamp = cast(
                            tlv_parser.Timestamp,
                            entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP],
                        )
                        old_timestamp = cast(
                            tlv_parser.Timestamp,
                            datasets[entry.extended_pan_id].dataset[
                                MeshcopTLVType.ACTIVETIMESTAMP
                            ],
                        )
                        if (old_timestamp.seconds, old_timestamp.ticks) >= (
                            new_timestamp.seconds,
                            new_timestamp.ticks,
                        ):
                            _LOGGER.warning(
                                "Dropped duplicated Thread dataset:\n%s\nkept:\n%s",
                                pformat(_format_dataset(entry.dataset)),
                                pformat(
                                    _format_dataset(
                                        datasets[entry.extended_pan_id].dataset
                                    )
                                ),
                            )
                            continue
                        _LOGGER.warning(
                            "Dropped duplicated Thread dataset:\n%s\nkept:\n%s",
                            pformat(
                                _format_dataset(datasets[entry.extended_pan_id].dataset)
                            ),
                            pformat(_format_dataset(entry.dataset)),
                        )
                    datasets[entry.extended_pan_id] = entry
                data = {
                    "preferred_dataset": preferred_dataset,
                    "datasets": [dataset.to_json() for dataset in datasets.values()],
                }
            # Migration to version 1.3 removed, it added the ID of the preferred border
            # agent
            if old_minor_version < 4:
                # Add extended address of the preferred border agent and clear border
                # agent ID
                for dataset in data["datasets"]:
                    dataset["preferred_border_agent_id"] = None
                    dataset["preferred_extended_address"] = None

        return data


class DatasetStore:
    """Class to hold a collection of thread datasets."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the dataset store."""
        self.hass = hass
        self.datasets: dict[str, DatasetEntry] = {}
        self._preferred_dataset: str | None = None
        self._set_preferred_dataset_task: Task | None = None
        self._store: Store[dict[str, Any]] = DatasetStoreStore(
            hass,
            STORAGE_VERSION_MAJOR,
            STORAGE_KEY,
            atomic_writes=True,
            minor_version=STORAGE_VERSION_MINOR,
        )

    @callback
    def async_add(
        self,
        source: str,
        tlv: str,
        preferred_border_agent_id: str | None,
        preferred_extended_address: str | None,
    ) -> DatasetAddResult:
        """Add a dataset, report whether the store holds it afterwards.

        Datasets are keyed by extended PAN ID and ordered by active timestamp,
        the way a Thread mesh orders them itself, so a dataset that is not newer
        than the stored one for its network is discarded rather than stored.
        """
        return self._async_add(
            source, tlv, preferred_border_agent_id, preferred_extended_address, False
        )

    @callback
    def async_update(
        self,
        source: str,
        tlv: str,
        preferred_border_agent_id: str | None,
        preferred_extended_address: str | None,
    ) -> DatasetAddResult:
        """Like async_add, but only for a network the same source added.

        Any other dataset is discarded. No preferred border agent is set; the
        extended address of the one set is refreshed when its ID matches.
        """
        return self._async_add(
            source, tlv, preferred_border_agent_id, preferred_extended_address, True
        )

    @callback
    def _async_add(
        self,
        source: str,
        tlv: str,
        preferred_border_agent_id: str | None,
        preferred_extended_address: str | None,
        update_only: bool,
    ) -> DatasetAddResult:
        try:
            dataset = tlv_parser.parse_tlv(tlv)
        except tlv_parser.TLVError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_dataset_tlv",
            ) from err

        # Don't allow adding a dataset which does not have an extended pan id or
        # timestamp
        if (
            MeshcopTLVType.EXTPANID not in dataset
            or MeshcopTLVType.ACTIVETIMESTAMP not in dataset
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_dataset",
            )

        # Don't allow setting preferred border agent ID without setting
        # preferred extended address
        if preferred_border_agent_id is not None and preferred_extended_address is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="preferred_extended_address_required",
            )

        # An update touches only a network the same source added.
        entries = [
            entry
            for entry in self.datasets.values()
            if not update_only or entry.source == source
        ]

        # Bail out if the dataset already exists
        entry: DatasetEntry | None
        for entry in entries:
            if entry.dataset == dataset:
                self._async_maybe_update_preferred_border_agent(
                    entry,
                    preferred_border_agent_id,
                    preferred_extended_address,
                    refresh_only=update_only,
                )
                return DatasetAddResult.STORED

        # Update if dataset with same extended pan id exists and the timestamp
        # is newer
        if entry := next(
            (
                entry
                for entry in entries
                if entry.dataset[MeshcopTLVType.EXTPANID]
                == dataset[MeshcopTLVType.EXTPANID]
            ),
            None,
        ):
            new_timestamp = cast(
                tlv_parser.Timestamp, dataset[MeshcopTLVType.ACTIVETIMESTAMP]
            )
            old_timestamp = cast(
                tlv_parser.Timestamp,
                entry.dataset[MeshcopTLVType.ACTIVETIMESTAMP],
            )
            old_ts = (old_timestamp.seconds, old_timestamp.ticks)
            new_ts = (new_timestamp.seconds, new_timestamp.ticks)
            if old_ts >= new_ts:
                # Silently accept datasets that are functionally equivalent but
                # reported without a newer active timestamp by some OpenThread
                # Border Router versions (see _normalize_dataset).
                if old_ts > new_ts or _normalize_dataset(dataset) != _normalize_dataset(
                    entry.dataset
                ):
                    _LOGGER.warning(
                        "Got dataset with same extended PAN ID and same or older"
                        " active timestamp\nold:\n%s\nnew:\n%s",
                        pformat(_format_dataset(entry.dataset)),
                        pformat(_format_dataset(dataset)),
                    )
                    return DatasetAddResult.DISCARDED
            elif _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug(
                    "Updating dataset with same extended PAN ID and newer"
                    " active timestamp\nold:\n%s\nnew:\n%s",
                    pformat(_format_dataset(entry.dataset)),
                    pformat(_format_dataset(dataset)),
                )
            self.datasets[entry.id] = dataclasses.replace(
                self.datasets[entry.id], tlv=tlv
            )
            self.async_schedule_save()
            self._async_maybe_update_preferred_border_agent(
                entry,
                preferred_border_agent_id,
                preferred_extended_address,
                refresh_only=update_only,
            )
            return DatasetAddResult.STORED

        if update_only:
            return DatasetAddResult.DISCARDED

        entry = DatasetEntry(
            preferred_border_agent_id=preferred_border_agent_id,
            preferred_extended_address=preferred_extended_address,
            source=source,
            tlv=tlv,
        )
        self.datasets[entry.id] = entry
        self.async_schedule_save()

        # Set the new network as preferred if there is no preferred dataset and there is
        # no other router present. We only attempt this once.
        if (
            self._preferred_dataset is None
            and preferred_extended_address
            and not self._set_preferred_dataset_task
        ):
            self._set_preferred_dataset_task = self.hass.async_create_task(
                self._set_preferred_dataset_if_only_network(
                    entry.id, preferred_extended_address
                )
            )

        return DatasetAddResult.STORED

    @callback
    def async_network_tlvs(self, extended_pan_id: str) -> frozenset[str]:
        """Return the TLVs of the datasets stored for a network."""
        key = extended_pan_id.lower()
        return frozenset(
            entry.tlv
            for entry in self.datasets.values()
            if entry.extended_pan_id.lower() == key
        )

    @callback
    def async_newest_timestamp(self, extended_pan_id: str) -> tuple[int, int] | None:
        """Return the newest active timestamp stored for a network, None for none."""
        key = extended_pan_id.lower()
        return max(
            (
                active_timestamp(entry.dataset)
                for entry in self.datasets.values()
                if entry.extended_pan_id.lower() == key
            ),
            default=None,
        )

    @callback
    def async_would_discard(
        self, dataset: dict[MeshcopTLVType | int, tlv_parser.MeshcopTLVItem]
    ) -> bool:
        """Return whether async_add would discard a dataset for the one stored.

        It would when the stored dataset of the network has a newer active
        timestamp, or the same one and is not equivalent (see _normalize_dataset).
        """
        if (extended_pan_id := dataset.get(MeshcopTLVType.EXTPANID)) is None:
            return False
        timestamp = active_timestamp(dataset)
        return any(
            (stored := active_timestamp(entry.dataset)) > timestamp
            or (
                stored == timestamp
                and _normalize_dataset(entry.dataset) != _normalize_dataset(dataset)
            )
            for entry in self.datasets.values()
            if entry.dataset[MeshcopTLVType.EXTPANID] == extended_pan_id
        )

    @callback
    def async_delete(self, dataset_id: str) -> None:
        """Delete dataset."""
        if self._preferred_dataset == dataset_id:
            raise DatasetPreferredError("attempt to remove preferred dataset")
        del self.datasets[dataset_id]
        self.async_schedule_save()

    @callback
    def async_get(self, dataset_id: str) -> DatasetEntry | None:
        """Get dataset by id."""
        return self.datasets.get(dataset_id)

    @callback
    def _async_maybe_update_preferred_border_agent(
        self,
        entry: DatasetEntry,
        preferred_border_agent_id: str | None,
        preferred_extended_address: str | None,
        *,
        refresh_only: bool = False,
    ) -> None:
        """Update the preferred border agent of an existing dataset if appropriate.

        Sets the preferred border agent if it was not set yet, unless
        `refresh_only`, or refreshes the stored extended address when the border
        agent ID still matches but the extended address changed. The latter
        happens e.g. after an OTBR upgrade regenerates the extended address while
        keeping the same border agent ID.
        """
        if not preferred_extended_address:
            return
        if (entry.preferred_extended_address is None and not refresh_only) or (
            preferred_border_agent_id is not None
            and preferred_border_agent_id == entry.preferred_border_agent_id
            and preferred_extended_address != entry.preferred_extended_address
        ):
            _LOGGER.info(
                "Updating extended address of preferred border agent %s from %s to %s",
                preferred_border_agent_id,
                entry.preferred_extended_address,
                preferred_extended_address,
            )
            self.async_set_preferred_border_agent(
                entry.id, preferred_border_agent_id, preferred_extended_address
            )

    @callback
    def async_set_preferred_border_agent(
        self, dataset_id: str, border_agent_id: str | None, extended_address: str
    ) -> None:
        """Set preferred border agent id and extended address of a dataset."""
        # Don't allow setting preferred border agent ID without setting
        # preferred extended address
        if border_agent_id is not None and extended_address is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="preferred_extended_address_required",
            )

        self.datasets[dataset_id] = dataclasses.replace(
            self.datasets[dataset_id],
            preferred_border_agent_id=border_agent_id,
            preferred_extended_address=extended_address,
        )
        self.async_schedule_save()

    @property
    @callback
    def preferred_dataset(self) -> str | None:
        """Get the id of the preferred dataset."""
        return self._preferred_dataset

    @preferred_dataset.setter
    @callback
    def preferred_dataset(self, dataset_id: str) -> None:
        """Set the preferred dataset."""
        if dataset_id not in self.datasets:
            raise KeyError("unknown dataset")
        self._preferred_dataset = dataset_id
        self.async_schedule_save()

    async def _set_preferred_dataset_if_only_network(
        self, dataset_id: str, extended_address: str | None
    ) -> None:
        """Set the preferred dataset, unless there are other routers present."""
        _LOGGER.debug(
            "_set_preferred_dataset_if_only_network called for router %s",
            extended_address,
        )

        own_router_evt = Event()
        other_router_evt = Event()

        @callback
        def router_discovered(
            key: str, data: discovery.ThreadRouterDiscoveryData
        ) -> None:
            """Handle router discovered."""
            _LOGGER.debug("discovered router with ext addr %s", data.extended_address)
            if data.extended_address == extended_address:
                own_router_evt.set()
                return

            other_router_evt.set()

        # Start Thread router discovery
        thread_discovery = discovery.ThreadRouterDiscovery(
            self.hass, router_discovered, lambda key: None
        )
        await thread_discovery.async_start()

        found_own_router = self.hass.async_create_task(own_router_evt.wait())
        found_other_router = self.hass.async_create_task(other_router_evt.wait())
        pending = {found_own_router, found_other_router}
        (done, pending) = await wait(pending, timeout=BORDER_AGENT_DISCOVERY_TIMEOUT)
        if found_other_router in done:
            # We found another router on the network, don't set the dataset
            # as preferred
            _LOGGER.debug("Other router found, do not set dataset as default")

        # Note that asyncio.wait does not raise TimeoutError, it instead returns
        # the jobs which did not finish in the pending-set.
        elif found_own_router in pending:
            # Either the router is not there, or mDNS is not working. In any case,
            # don't set the router as preferred.
            _LOGGER.debug("Own router not found, do not set dataset as default")

        elif self._preferred_dataset is not None:
            # Discovery takes up to BORDER_AGENT_DISCOVERY_TIMEOUT, and a
            # preferred dataset was chosen while we were waiting. Whoever set
            # it knows the network as it is now, so leave it alone: this task
            # only exists to pick a preference when there is none.
            _LOGGER.debug("Preferred dataset already set, do not overwrite it")

        elif dataset_id not in self.datasets:
            # The dataset was deleted while discovery was running.
            _LOGGER.debug("Dataset is gone, do not set it as default")

        else:
            # We've discovered the router connected to the dataset, but we did not
            # find any other router on the network - mark the dataset as preferred.
            _LOGGER.debug("No other router found, set dataset as default")
            self.preferred_dataset = dataset_id

        for task in pending:
            task.cancel()
        await thread_discovery.async_stop()

    async def async_load(self) -> None:
        """Load the datasets."""
        data = await self._store.async_load()

        datasets: dict[str, DatasetEntry] = {}
        preferred_dataset: str | None = None

        if data is not None:
            for dataset in data["datasets"]:
                created = cast(datetime, dt_util.parse_datetime(dataset["created"]))
                datasets[dataset["id"]] = DatasetEntry(
                    created=created,
                    id=dataset["id"],
                    preferred_border_agent_id=dataset["preferred_border_agent_id"],
                    preferred_extended_address=dataset["preferred_extended_address"],
                    source=dataset["source"],
                    tlv=dataset["tlv"],
                )
            preferred_dataset = data["preferred_dataset"]

        self.datasets = datasets
        self._preferred_dataset = preferred_dataset

    @callback
    def async_schedule_save(self) -> None:
        """Schedule saving the dataset store."""
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    async def async_save(self) -> None:
        """Write the dataset store now, ahead of any scheduled save.

        One that cannot be written is scheduled again.
        """

        # Taken once the save runs, so as not to replace a newer save
        # scheduled meanwhile.
        async def save() -> None:
            try:
                await self._store.async_save(self._data_to_save())
            except WriteError:
                # The failed write called off any scheduled save.
                self.async_schedule_save()
                raise

        # A save cut off, as by calling a read-back off, would land after the
        # next one and undo it.
        await shield(save())

    @callback
    def _data_to_save(self) -> dict[str, list[dict[str, str | None]]]:
        """Return data of datasets to store in a file."""
        data: dict[str, Any] = {}
        data["datasets"] = [dataset.to_json() for dataset in self.datasets.values()]
        data["preferred_dataset"] = self._preferred_dataset
        return data


@singleton(DATA_STORE)
async def async_get_store(hass: HomeAssistant) -> DatasetStore:
    """Get the dataset store."""
    store = DatasetStore(hass)
    await store.async_load()
    return store


def dataset_extended_pan_id(dataset: bytes) -> str | None:
    """Return a dataset's extended PAN ID as lowercase hex, None without a usable one."""
    try:
        extended_pan_id = tlv_parser.parse_tlv(dataset.hex()).get(
            MeshcopTLVType.EXTPANID
        )
    except tlv_parser.TLVError:
        return None
    return None if extended_pan_id is None else str(extended_pan_id).lower()


async def async_add_dataset(
    hass: HomeAssistant,
    source: str,
    tlv: str,
    *,
    preferred_border_agent_id: str | None = None,
    preferred_extended_address: str | None = None,
) -> DatasetAddResult:
    """Add a dataset, report whether the store holds it afterwards.

    Returns STORED when the store's dataset for the network is the one that
    was passed, DISCARDED when the store kept a same-or-newer dataset for it
    and changed nothing. Raises HomeAssistantError for a dataset that cannot
    be stored.
    """
    store = await async_get_store(hass)
    return store.async_add(
        source, tlv, preferred_border_agent_id, preferred_extended_address
    )


async def async_update_dataset(
    hass: HomeAssistant,
    source: str,
    tlv: str,
    *,
    preferred_border_agent_id: str | None = None,
    preferred_extended_address: str | None = None,
) -> DatasetAddResult:
    """Update the dataset of a network the same source added; see async_add_dataset.

    A dataset of any other network is discarded, not added. No preferred
    border agent is set; the extended address of the one set is refreshed
    when its ID matches.
    """
    store = await async_get_store(hass)
    return store.async_update(
        source, tlv, preferred_border_agent_id, preferred_extended_address
    )


async def async_get_dataset_source(
    hass: HomeAssistant, extended_pan_id: str
) -> str | None:
    """Return who added a network's stored dataset, None when none is stored."""
    store = await async_get_store(hass)
    return next(
        (
            entry.source
            for entry in store.datasets.values()
            if entry.extended_pan_id.lower() == extended_pan_id.lower()
        ),
        None,
    )


async def async_get_dataset_id(hass: HomeAssistant, extended_pan_id: str) -> str | None:
    """Return the ID of a network's stored dataset, None when none is stored."""
    store = await async_get_store(hass)
    return next(
        (
            entry.id
            for entry in store.datasets.values()
            if entry.extended_pan_id.lower() == extended_pan_id.lower()
        ),
        None,
    )


async def async_get_dataset(hass: HomeAssistant, dataset_id: str) -> str | None:
    """Get a dataset."""
    store = await async_get_store(hass)
    if (entry := store.async_get(dataset_id)) is None:
        return None
    return entry.tlv


async def async_get_preferred_dataset(hass: HomeAssistant) -> str | None:
    """Get the preferred dataset."""
    store = await async_get_store(hass)
    if (preferred_dataset := store.preferred_dataset) is None or (
        entry := store.async_get(preferred_dataset)
    ) is None:
        return None
    return entry.tlv
