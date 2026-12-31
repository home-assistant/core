"""The ENGIE Belgium integration."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from aioengiebelgium import (
    BusinessAgreement,
    EngieBeAuthenticationError,
    EngieBeClient,
    EngieBeError,
    bare_ean,
    ean_with_delivery_point_suffix,
)

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_REFRESH_TOKEN, CONTRACTS_RETRY_INTERVAL, DOMAIN, LOGGER
from .coordinator import (
    EngieBeEpexCoordinator,
    EngieBeHappyHoursCoordinator,
    EngieBePeaksCoordinator,
    EngieBePricesCoordinator,
    EngieBeRelationsCoordinator,
    EngieBeSolarSurplusCoordinator,
    EngieBeTouCoordinator,
    invalid_auth_error,
    mask_identifier,
    normalized_energy_type,
)

_PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

_DIVISION_TRANSLATION_KEYS = {
    "ELECTRICITY": "ean_electricity",
    "GAS": "ean_gas",
}


def _ean_device_translation_key(division: str | None) -> str:
    """Return the device name translation key for a division."""
    return _DIVISION_TRANSLATION_KEYS.get(division or "", "ean_unknown")


def ensure_ean_suffix(ean: str) -> str:
    """Return the EAN with a delivery-point suffix, adding the default when bare."""
    return ean if "_" in ean else ean_with_delivery_point_suffix(ean)


@dataclass
class EngieBeHouseholdCoordinators:
    """Per-household coordinators and tariff state."""

    prices: EngieBePricesCoordinator
    peaks: EngieBePeaksCoordinator
    happy_hours: EngieBeHappyHoursCoordinator
    solar_surplus: EngieBeSolarSurplusCoordinator
    is_dynamic: bool | None
    ban_device_id: str
    canonical_eans: dict[str, set[str]] | None = None
    ean_divisions: dict[str, str] = field(default_factory=dict)
    tou: EngieBeTouCoordinator | None = None
    ambiguous_eans_warned: set[str] = field(default_factory=set)

    @property
    def coordinators(self) -> tuple[DataUpdateCoordinator[Any], ...]:
        """Return the coordinators the household runs."""
        return tuple(
            coordinator
            for coordinator in (
                self.prices,
                self.peaks,
                self.happy_hours,
                self.solar_surplus,
                self.tou,
            )
            if coordinator is not None
        )

    @property
    def ban_device_info(self) -> dr.DeviceInfo:
        """Return the device info of the BAN parent device."""
        return self.prices.device_info

    def canonical_ean(self, ean: str) -> str | None:
        """Return the canonical EAN for device identification, or None when ambiguous.

        Maps a bare or suffixed EAN to the authoritative form from the service
        points endpoint, preventing duplicate child devices. A bare EAN matching
        multiple service points is ambiguous. Without a fetched mapping, a bare
        EAN gets the default delivery-point suffix.
        """
        if self.canonical_eans is None:
            return ensure_ean_suffix(ean)
        forms = self.canonical_eans.get(bare_ean(ean))
        if forms is None:
            return ensure_ean_suffix(ean)
        if ean in forms:
            return ean
        if len(forms) == 1:
            return next(iter(forms))
        return None

    @callback
    def warn_ambiguous_ean(self, ean: str) -> None:
        """Log once that an EAN matches multiple service points."""
        bare = bare_ean(ean)
        if bare in self.ambiguous_eans_warned:
            return
        self.ambiguous_eans_warned.add(bare)
        if self.canonical_eans is None:
            return
        LOGGER.warning(
            "Data for %s matches multiple service points (%s), skipping it",
            mask_identifier(bare),
            ", ".join(
                mask_identifier(form) for form in sorted(self.canonical_eans[bare])
            ),
        )

    def has_service_point(self, ean: str) -> bool:
        """Return whether the EAN is on the last fetched service-point list.

        True when no list has been fetched yet, so an unavailable endpoint
        does not suppress sensors. A suffixed EAN must match a fetched form
        exactly, so stale data for a removed suffix is rejected. A bare EAN
        matches when its bare form is known.
        """
        if self.canonical_eans is None:
            return True
        forms = self.canonical_eans.get(bare_ean(ean))
        if forms is None:
            return False
        if "_" in ean:
            return ean in forms
        return True

    def update_service_points(self, fetched: _CurrentServicePoints) -> None:
        """Update the service point state from a fresh fetch."""
        self.canonical_eans = fetched.canonical_eans
        self.ean_divisions = fetched.divisions
        self.solar_surplus.eans = tuple(
            sorted(
                ean
                for bare, forms in fetched.canonical_eans.items()
                if normalized_energy_type(
                    fetched.divisions.get(bare)
                    or self.prices.ean_energy_types.get(bare)
                )
                == "ELECTRICITY"
                for ean in forms
            )
        )

    def ean_device_info(self, canonical_ean: str) -> dr.ChildDeviceInfo:
        """Return the child device info for a canonical EAN."""
        bare = bare_ean(canonical_ean)
        return dr.ChildDeviceInfo(
            identifiers={(DOMAIN, canonical_ean)},
            translation_key=_ean_device_translation_key(self.ean_divisions.get(bare)),
            translation_placeholders={"ean": mask_identifier(bare)},
            parent_device_id=self.ban_device_id,
        )


class _ListenerCollection[_T]:
    """Manage a collection of listeners."""

    def __init__(self) -> None:
        self._listeners: list[Callable[[_T], None]] = []

    @callback
    def add(self, listener: Callable[[_T], None]) -> Callable[[], None]:
        """Add a listener and return an unsubscribe callable."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def notify(self, arg: _T) -> None:
        """Notify all listeners with the given argument."""
        for listener in self._listeners:
            listener(arg)


@dataclass
class EngieBeRuntimeData:
    """Runtime data for the ENGIE Belgium integration."""

    client: EngieBeClient
    relations: EngieBeRelationsCoordinator
    epex: EngieBeEpexCoordinator | None
    households: dict[str, EngieBeHouseholdCoordinators]
    _households_changed: _ListenerCollection[None] = field(
        default_factory=_ListenerCollection
    )
    _ean_device_changed: _ListenerCollection[str] = field(
        default_factory=_ListenerCollection
    )
    _ean_device_removed: _ListenerCollection[str] = field(
        default_factory=_ListenerCollection
    )
    household_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_tariff_retry: Callable[[], None] | None = None

    @property
    def tariff_retry_active(self) -> bool:
        """Return whether the tariff lookup is being retried."""
        return self.cancel_tariff_retry is not None

    @callback
    def async_notify_households_changed(self) -> None:
        """Tell the platforms that households or their tariffs changed."""
        self._households_changed.notify(None)

    @callback
    def async_add_households_changed_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Add a listener for household changes and return an unsubscribe callable."""
        return self._households_changed.add(lambda _: listener())

    @callback
    def async_notify_ean_device_changed(self, ean: str) -> None:
        """Tell the platforms that the child device of an EAN was created or recreated."""
        self._ean_device_changed.notify(ean)

    @callback
    def async_add_ean_device_changed_listener(
        self, listener: Callable[[str], None]
    ) -> Callable[[], None]:
        """Add a listener for EAN device changes and return an unsubscribe callable."""
        return self._ean_device_changed.add(listener)

    @callback
    def async_notify_ean_device_removed(self, ean: str) -> None:
        """Tell the platforms that the child device of an EAN was removed."""
        self._ean_device_removed.notify(ean)

    @callback
    def async_add_ean_device_removed_listener(
        self, listener: Callable[[str], None]
    ) -> Callable[[], None]:
        """Add a listener for EAN device removals and return an unsubscribe callable."""
        return self._ean_device_removed.add(listener)

    @callback
    def async_add_household_entities(
        self, add_entities: Callable[[list[str]], None]
    ) -> Callable[[], None]:
        """Add entities for the households now and whenever more are found."""
        return self._async_add_entities_for_new_bans(
            lambda: list(self.households), add_entities
        )

    @callback
    def async_add_epex_entities(
        self, add_entities: Callable[[EngieBeEpexCoordinator, list[str]], None]
    ) -> Callable[[], None]:
        """Add EPEX entities for the dynamic households now and whenever more are found."""

        def _dynamic_bans() -> list[str]:
            """Return the households with a dynamic tariff."""
            return [
                ban
                for ban, household in self.households.items()
                if household.is_dynamic
            ]

        @callback
        def _async_add_epex_entities(bans: list[str]) -> None:
            """Pass the EPEX coordinator along with the new dynamic households."""
            if TYPE_CHECKING:
                assert self.epex is not None
            add_entities(self.epex, bans)

        return self._async_add_entities_for_new_bans(
            _dynamic_bans, _async_add_epex_entities
        )

    @callback
    def async_add_tou_entities(
        self, add_entities: Callable[[list[str]], None]
    ) -> Callable[[], None]:
        """Add time-of-use entities for the fixed-tariff households now and whenever more are found."""

        def _tou_bans() -> list[str]:
            """Return the households with a time-of-use coordinator."""
            return [
                ban
                for ban, household in self.households.items()
                if household.tou is not None
            ]

        return self._async_add_entities_for_new_bans(_tou_bans, add_entities)

    @callback
    def async_add_happy_hours_entities(
        self,
        platform: Platform,
        keys: tuple[str, ...],
        add_entities: Callable[[list[str]], None],
    ) -> Callable[[], None]:
        """Add Happy Hours entities when a household enrolls and remove them when it leaves."""
        enrolled_bans: set[str] = set()
        unsubs: list[Callable[[], None]] = []

        @callback
        def _async_update_households() -> None:
            """Add or remove the entities of each household to match its last fetch."""
            enrolled_bans.intersection_update(self.households)
            new_bans: list[str] = []
            for ban, household in self.households.items():
                coordinator = household.happy_hours
                if not coordinator.last_update_success:
                    continue
                if coordinator.data.enrolled:
                    if ban not in enrolled_bans:
                        new_bans.append(ban)
                    continue
                enrolled_bans.discard(ban)
                coordinator.async_remove_entities(platform, keys)
            if new_bans:
                enrolled_bans.update(new_bans)
                add_entities(new_bans)

        @callback
        def _async_follow_households(bans: list[str]) -> None:
            """Follow the Happy Hours of new households."""
            enrolled_bans.difference_update(bans)
            unsubs.extend(
                self.households[ban].happy_hours.async_add_listener(
                    _async_update_households
                )
                for ban in bans
            )
            _async_update_households()

        unsubs.append(self.async_add_household_entities(_async_follow_households))

        @callback
        def _async_unsubscribe() -> None:
            """Stop following the households and their Happy Hours."""
            for unsub in unsubs:
                unsub()

        return _async_unsubscribe

    @callback
    def _async_add_entities_for_new_bans(
        self,
        select_bans: Callable[[], list[str]],
        add_entities: Callable[[list[str]], None],
    ) -> Callable[[], None]:
        """Pass each selected household to add_entities once while it is tracked."""
        known_bans: set[str] = set()

        @callback
        def _async_add_new_bans() -> None:
            """Forget the removed households and pass the new ones to add_entities."""
            known_bans.intersection_update(self.households)
            new_bans = [ban for ban in select_bans() if ban not in known_bans]
            if not new_bans:
                return
            known_bans.update(new_bans)
            add_entities(new_bans)

        unsub = self.async_add_households_changed_listener(_async_add_new_bans)
        _async_add_new_bans()
        return unsub


type EngieBeConfigEntry = ConfigEntry[EngieBeRuntimeData]


def _is_loaded(entry: EngieBeConfigEntry) -> bool:
    """Return whether the entry is loaded."""
    return entry.state is ConfigEntryState.LOADED


def _needs_epex(households: Iterable[EngieBeHouseholdCoordinators]) -> bool:
    """Return whether any of the households has or might have a dynamic tariff."""
    return any(household.is_dynamic is not False for household in households)


def _domain_identifiers(device_entry: dr.AnyDeviceEntry) -> set[str]:
    """Return the ENGIE identifiers of a device."""
    return {
        identifier
        for domain, identifier in device_entry.identifiers
        if domain == DOMAIN
    }


async def _async_fetch_or_none[_T](
    ban: str,
    description: str,
    call: Callable[[], Awaitable[_T]],
) -> _T | None:
    """Fetch from the API, raising on auth errors and returning None on communication errors."""
    try:
        return await call()
    except EngieBeAuthenticationError as err:
        raise invalid_auth_error() from err
    except EngieBeError as err:
        LOGGER.debug(
            "Fetching %s for %s failed: %s",
            description,
            mask_identifier(ban),
            err,
        )
        return None


async def _async_is_dynamic(client: EngieBeClient, ban: str) -> bool | None:
    """Return whether one business agreement has a dynamic electricity tariff."""
    contracts = await _async_fetch_or_none(
        ban,
        "energy contracts",
        lambda: client.async_get_energy_contracts(ban),
    )
    return contracts.is_dynamic() if contracts is not None else None


def _new_tou_coordinator(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    client: EngieBeClient,
    ban: str,
    is_dynamic: bool | None,
) -> EngieBeTouCoordinator | None:
    """Return a time-of-use coordinator for a fixed-tariff household, or None."""
    return (
        EngieBeTouCoordinator(hass, entry, client, ban) if is_dynamic is False else None
    )


async def _async_create_households(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    client: EngieBeClient,
    agreements: Mapping[str, BusinessAgreement],
) -> dict[str, EngieBeHouseholdCoordinators]:
    """Look up the tariffs, register the devices and refresh the coordinators of the agreements."""
    dynamic_flags = await asyncio.gather(
        *(_async_is_dynamic(client, ban) for ban in agreements)
    )
    device_registry = dr.async_get(hass)
    households: dict[str, EngieBeHouseholdCoordinators] = {}
    for (ban, agreement), is_dynamic in zip(
        agreements.items(), dynamic_flags, strict=True
    ):
        prices = EngieBePricesCoordinator(hass, entry, client, ban, agreement)
        ban_device = device_registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=prices.device_info
        )
        household = EngieBeHouseholdCoordinators(
            prices=prices,
            peaks=EngieBePeaksCoordinator(hass, entry, client, ban),
            happy_hours=EngieBeHappyHoursCoordinator(hass, entry, client, ban),
            solar_surplus=EngieBeSolarSurplusCoordinator(hass, entry, client, ban),
            is_dynamic=is_dynamic,
            ban_device_id=ban_device.id,
            tou=_new_tou_coordinator(hass, entry, client, ban, is_dynamic),
        )
        households[ban] = household
    await asyncio.gather(
        *(
            coordinator.async_refresh()
            for household in households.values()
            for coordinator in household.coordinators
            if coordinator is not household.solar_surplus
        )
    )
    reconcile_results = await asyncio.gather(
        *(
            _async_reconcile_ean_devices(hass, entry, client, ban, household)
            for ban, household in households.items()
        ),
        return_exceptions=True,
    )
    for result in reconcile_results:
        if isinstance(result, ConfigEntryAuthFailed):
            entry.async_start_reauth(hass)
        elif isinstance(result, BaseException):
            raise result
    await asyncio.gather(
        *(household.solar_surplus.async_refresh() for household in households.values())
    )
    return households


class _CurrentServicePoints(NamedTuple):
    """The service points currently on a business agreement."""

    canonical_eans: dict[str, set[str]]
    divisions: dict[str, str]


class _EanReconcileResult(NamedTuple):
    """Result of reconciling EAN child devices with service points."""

    created: set[str]
    removed: set[str]


async def _async_fetch_current_eans(
    client: EngieBeClient, ban: str
) -> _CurrentServicePoints:
    """Fetch the service points currently on a business agreement.

    Returns a mapping from bare EAN to its canonical forms for device
    identifier consistency across endpoints, and the division per bare EAN
    for device naming. A service point without a suffixed EAN gets the
    default delivery-point suffix, matching the form the other endpoints
    return. Multiple service points can share a bare EAN with different
    suffixes and all their forms are kept.
    """
    service_points = await client.async_get_service_points(ban)
    canonical_eans: dict[str, set[str]] = {}
    divisions: dict[str, str] = {}
    for sp in service_points.items:
        canonical = ensure_ean_suffix(sp.ean_with_suffix or sp.ean)
        bare = bare_ean(canonical)
        forms = canonical_eans.setdefault(bare, set())
        if forms and canonical not in forms:
            LOGGER.warning(
                "Service points of %s share bare EAN %s with different suffixes: %s",
                mask_identifier(ban),
                mask_identifier(bare),
                ", ".join(
                    mask_identifier(form) for form in sorted(forms | {canonical})
                ),
            )
        forms.add(canonical)
        if sp.division is not None:
            divisions[bare] = sp.division
    return _CurrentServicePoints(canonical_eans, divisions)


async def _async_reconcile_ean_devices(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    client: EngieBeClient,
    ban: str,
    household: EngieBeHouseholdCoordinators,
) -> _EanReconcileResult:
    """Sync the EAN child devices of a household with its current service points."""
    fetched = await _async_fetch_or_none(
        ban,
        "service points",
        lambda: _async_fetch_current_eans(client, ban),
    )
    if fetched is None:
        return _EanReconcileResult(set(), set())
    household.update_service_points(fetched)
    device_registry = dr.async_get(hass)
    all_eans = {form for forms in fetched.canonical_eans.values() for form in forms}
    created_eans: set[str] = set()
    removed_eans: set[str] = set()
    for ean in all_eans:
        existing = device_registry.async_get_child_device_by_identifier(
            (DOMAIN, ean), entry.entry_id
        )
        if existing is None:
            created_eans.add(ean)
        elif existing.parent_device_id != household.ban_device_id:
            device_registry.async_remove_device(existing.id)
            removed_eans.add(ean)
            created_eans.add(ean)
        device_registry.async_get_or_create_child_from_info(
            config_entry_id=entry.entry_id,
            device_info=household.ean_device_info(ean),
        )
    current_identifiers = {(DOMAIN, ean) for ean in all_eans}
    for child_entry in dr.async_child_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        if child_entry.parent_device_id != household.ban_device_id:
            continue
        if not child_entry.identifiers.isdisjoint(current_identifiers):
            continue
        removed_eans.update(
            identifier
            for domain, identifier in child_entry.identifiers
            if domain == DOMAIN
        )
        device_registry.async_remove_device(child_entry.id)
    return _EanReconcileResult(created_eans, removed_eans)


@callback
def _async_remove_stale_devices(
    device_registry: dr.DeviceRegistry, entry: EngieBeConfigEntry, bans: set[str]
) -> None:
    """Remove the devices of business agreements the account no longer lists."""
    identifiers = {(DOMAIN, ban) for ban in bans}
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        if device_entry.identifiers.isdisjoint(identifiers):
            device_registry.async_remove_device(device_entry.id)


async def async_setup_entry(hass: HomeAssistant, entry: EngieBeConfigEntry) -> None:
    """Set up ENGIE Belgium from a config entry."""

    async def _persist_tokens(access_token: str, refresh_token: str) -> None:
        """Persist rotated tokens to the config entry."""
        if (
            entry.data[CONF_ACCESS_TOKEN] == access_token
            and entry.data[CONF_REFRESH_TOKEN] == refresh_token
        ):
            return
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_ACCESS_TOKEN: access_token,
                CONF_REFRESH_TOKEN: refresh_token,
            },
        )

    client = EngieBeClient(
        session=async_get_clientsession(hass),
        access_token=entry.data[CONF_ACCESS_TOKEN],
        refresh_token=entry.data[CONF_REFRESH_TOKEN],
        on_token_refresh=_persist_tokens,
    )

    relations = EngieBeRelationsCoordinator(hass, entry, client)
    await relations.async_config_entry_first_refresh()

    if relations.any_agreements:
        _async_remove_stale_devices(dr.async_get(hass), entry, set(relations.data))

    households = await _async_create_households(hass, entry, client, relations.data)

    epex: EngieBeEpexCoordinator | None = None
    if _needs_epex(households.values()):
        epex = EngieBeEpexCoordinator(hass, entry, client)
        try:
            await epex.async_config_entry_first_refresh()
        except ConfigEntryNotReady as err:
            LOGGER.warning("EPEX prices unavailable at setup: %s", err.__cause__)

    entry.runtime_data = EngieBeRuntimeData(
        client=client,
        relations=relations,
        epex=epex,
        households=households,
    )
    entry.async_on_unload(partial(_async_stop_tariff_retry, entry.runtime_data))

    if epex is not None and any(
        household.is_dynamic is None for household in households.values()
    ):
        LOGGER.warning("Tariff lookup failed, EPEX entities wait for a retry")
        _async_start_tariff_retry(hass, entry)

    @callback
    def _async_schedule_household_sync() -> None:
        """Run a household sync as a task that stops when the entry unloads."""
        entry.async_create_background_task(
            hass, _async_sync_households(hass, entry), "engie_be household sync"
        )

    entry.async_on_unload(relations.async_add_listener(_async_schedule_household_sync))

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)


async def _async_sync_households(
    hass: HomeAssistant, entry: EngieBeConfigEntry
) -> None:
    """Add and remove households and devices to match the business agreements of the account."""
    runtime_data = entry.runtime_data
    async with runtime_data.household_lock:
        if not runtime_data.relations.any_agreements:
            return
        agreements = dict(runtime_data.relations.data)
        if removed_bans := runtime_data.households.keys() - agreements.keys():
            await _async_remove_households(runtime_data, removed_bans)
        _async_remove_stale_devices(dr.async_get(hass), entry, set(agreements))
        previous_solar_eans = {
            ban: household.solar_surplus.eans
            for ban, household in runtime_data.households.items()
        }
        results = await asyncio.gather(
            *(
                _async_reconcile_ean_devices(
                    hass, entry, runtime_data.client, ban, household
                )
                for ban, household in runtime_data.households.items()
            ),
            return_exceptions=True,
        )
        all_created: set[str] = set()
        all_removed: set[str] = set()
        for result in results:
            if isinstance(result, ConfigEntryAuthFailed):
                entry.async_start_reauth(hass)
            elif isinstance(result, BaseException):
                raise result
            else:
                all_created.update(result.created)
                all_removed.update(result.removed)
        for ean in all_removed:
            runtime_data.async_notify_ean_device_removed(ean)
        for ean in all_created:
            runtime_data.async_notify_ean_device_changed(ean)
        await asyncio.gather(
            *(
                household.solar_surplus.async_refresh()
                for ban, household in runtime_data.households.items()
                if household.solar_surplus.eans != previous_solar_eans[ban]
            )
        )
        if new_agreements := {
            ban: agreement
            for ban, agreement in agreements.items()
            if ban not in runtime_data.households
        }:
            await _async_add_households(hass, entry, new_agreements)


async def _async_remove_households(
    runtime_data: EngieBeRuntimeData, bans: set[str]
) -> None:
    """Stop tracking the households and shut down their coordinators."""
    removed = [runtime_data.households.pop(ban) for ban in bans]
    runtime_data.async_notify_households_changed()
    await asyncio.gather(
        *(
            coordinator.async_shutdown()
            for household in removed
            for coordinator in household.coordinators
        )
    )


async def _async_add_households(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    agreements: dict[str, BusinessAgreement],
) -> None:
    """Create the households of new agreements and tell the platforms."""
    runtime_data = entry.runtime_data
    try:
        households = await _async_create_households(
            hass, entry, runtime_data.client, agreements
        )
    except ConfigEntryAuthFailed:
        entry.async_start_reauth(hass)
        return
    if not _is_loaded(entry):
        return
    if _needs_epex(households.values()):
        epex = runtime_data.epex or EngieBeEpexCoordinator(
            hass, entry, runtime_data.client
        )
        await epex.async_refresh()
        if not _is_loaded(entry):
            return
        runtime_data.epex = epex
    runtime_data.households.update(households)
    runtime_data.async_notify_households_changed()
    if any(household.is_dynamic is None for household in households.values()):
        _async_start_tariff_retry(hass, entry)


@callback
def _async_stop_tariff_retry(runtime_data: EngieBeRuntimeData) -> None:
    """Stop retrying the tariff lookup."""
    if runtime_data.cancel_tariff_retry is not None:
        runtime_data.cancel_tariff_retry()
        runtime_data.cancel_tariff_retry = None


@callback
def _async_start_tariff_retry(hass: HomeAssistant, entry: EngieBeConfigEntry) -> None:
    """Retry the tariff lookup of the households whose lookup failed."""
    runtime_data = entry.runtime_data
    if runtime_data.tariff_retry_active:
        return
    households = runtime_data.households

    async def _async_retry_classification() -> None:
        """Classify the pending households, create their time-of-use coordinators and stop once none is left."""
        async with runtime_data.household_lock:
            if not runtime_data.tariff_retry_active:
                return
            pending = [
                ban
                for ban, household in households.items()
                if household.is_dynamic is None
            ]
            try:
                results = await asyncio.gather(
                    *(_async_is_dynamic(runtime_data.client, ban) for ban in pending)
                )
            except ConfigEntryAuthFailed:
                _async_stop_tariff_retry(runtime_data)
                entry.async_start_reauth(hass)
                return
            if not _is_loaded(entry):
                return
            epex = runtime_data.epex
            if TYPE_CHECKING:
                assert epex is not None
            for ban, is_dynamic in zip(pending, results, strict=True):
                households[ban].is_dynamic = is_dynamic
                households[ban].tou = _new_tou_coordinator(
                    hass, entry, runtime_data.client, ban, is_dynamic
                )
            refreshes = [
                tou.async_refresh()
                for ban in pending
                if (tou := households[ban].tou) is not None
            ]
            if any(results):
                refreshes.append(epex.async_request_refresh())
            if refreshes:
                await asyncio.gather(*refreshes)
                if not _is_loaded(entry):
                    return
                runtime_data.async_notify_households_changed()
            if any(household.is_dynamic is None for household in households.values()):
                return
            _async_stop_tariff_retry(runtime_data)
            if not any(household.is_dynamic for household in households.values()):
                await epex.async_shutdown()
                runtime_data.epex = None

    @callback
    def _start_retry_classification(_now: datetime) -> None:
        """Run a tariff retry as a task that stops when the entry unloads."""
        entry.async_create_background_task(
            hass, _async_retry_classification(), "engie_be tariff retry"
        )

    runtime_data.cancel_tariff_retry = async_track_time_interval(
        hass, _start_retry_classification, CONTRACTS_RETRY_INTERVAL
    )


def _raise_if_removal_not_allowed(entry: EngieBeConfigEntry) -> None:
    """Refuse a device removal while the entry is not loaded."""
    if not _is_loaded(entry):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="remove_device_not_loaded"
        )


async def _async_remove_ean_device(
    hass: HomeAssistant,
    entry: EngieBeConfigEntry,
    device_entry: dr.ChildDeviceEntry,
) -> bool:
    """Allow removing an EAN child device that is no longer part of the account."""
    runtime_data = entry.runtime_data
    async with runtime_data.household_lock:
        _raise_if_removal_not_allowed(entry)
        device_registry = dr.async_get(hass)
        current_child = device_registry.async_get(device_entry.id)
        if current_child is None:
            return True
        if not isinstance(current_child, dr.ChildDeviceEntry):
            return True
        parent = device_registry.async_get(current_child.parent_device_id)
        if parent is None:
            return True
        bans = _domain_identifiers(parent)
        if not bans:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="remove_device_unverifiable"
            )
        eans = _domain_identifiers(current_child)
        for ban in bans:
            household = runtime_data.households.get(ban)
            if household is None:
                continue
            for ean in eans:
                if household.has_service_point(ean):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="remove_device_active_service_point",
                    )
        for ean in eans:
            runtime_data.async_notify_ean_device_removed(ean)
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: EngieBeConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Allow removing devices that are no longer part of the account."""
    _raise_if_removal_not_allowed(entry)
    runtime_data = entry.runtime_data
    if isinstance(device_entry, dr.ChildDeviceEntry):
        return await _async_remove_ean_device(hass, entry, device_entry)
    bans = _domain_identifiers(device_entry)
    async with runtime_data.household_lock:
        _raise_if_removal_not_allowed(entry)
        if not bans.isdisjoint(runtime_data.relations.data):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="remove_device_active_agreement",
            )
        if tracked_bans := bans & runtime_data.households.keys():
            await _async_remove_households(runtime_data, tracked_bans)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EngieBeConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)
