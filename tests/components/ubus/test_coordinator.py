"""Tests for the zone data coordinator (DESIGN.md §4, §6, §8, §9).

The coordinator owns one zone's routers, computes the zone's ``ClientPresence``
and publishes it to the engine, runs rounds (reconcile + submit + publish),
serves both expiry deadlines, and owns the poll repairs. These tests drive it
with a mocked aioubus client and assert rounds, guards, expiry, live
reconfiguration and repairs — the client is the only mocked surface.

Expiry deadlines are armed as real point-in-time timers, so the tick-timeline
tests fire them by advancing the clock. A test that drives its rounds by hand
uses ``_manual_rounds_only`` to drop the keep-alive listener (§4) that would
otherwise keep the coordinators' 30-second interval armed, so the elapsed time
runs only the deadline under test and never a stray round.
"""

import asyncio
from collections.abc import Callable, Coroutine
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aioubus import (
    CapabilityReason,
    Presence,
    PresenceSource,
    UbusAuthenticationError,
    UbusConnectionError,
    UbusError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.ubus.const import (
    CONF_CONSIDER_HOME,
    CONF_ZONE,
    DEFAULT_CONSIDER_HOME,
    DOMAIN,
    ISSUE_INVALID_AUTH,
    ISSUE_ROUTER_NO_INTERFACES,
    ISSUE_ROUTER_UNREACHABLE,
    MIN_CONSIDER_HOME,
    POLL_INTERVAL,
    ROUTER_UNREACHABLE_THRESHOLD,
    SUBENTRY_TYPE_ROUTER,
)
from homeassistant.components.ubus.coordinator import (
    UbusZoneCoordinator,
    async_create_client,
    normalize_router_address,
    read_window,
)
from homeassistant.components.ubus.engine import PresenceEngine, PresenceVerdict
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_VERIFY_SSL,
    STATE_HOME,
    STATE_NOT_HOME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .conftest import (
    MAC_GUEST,
    MAC_LAPTOP,
    MAC_PHONE,
    MOCK_CONFIG,
    MOCK_HOST,
    router_subentry,
    wifi_presence,
)

PHONE_TABLE = {MAC_PHONE: "my-phone"}


class _Gate:
    """A poll whose completion the test controls."""

    def __init__(self, clients: dict[str, str | None]) -> None:
        """Initialize the gate with the client table it answers with."""
        self.event = asyncio.Event()
        self.clients = clients

    def as_side_effect(self) -> Callable[..., Coroutine[Any, Any, Presence]]:
        """Return the async side effect to install on the client.

        It must be a real coroutine function: ``AsyncMock`` only awaits its
        side effect when ``iscoroutinefunction`` accepts it, and a callable
        object would be returned unawaited.
        """

        async def side_effect(**kwargs: object) -> Presence:
            """Wait for the test to release, then answer with the table."""
            await self.event.wait()
            return wifi_presence(self.clients)

        return side_effect


@pytest.fixture
def engine(hass: HomeAssistant) -> PresenceEngine:
    """Return an engine installed in hass.data, as async_setup would."""
    instance = PresenceEngine(hass)
    hass.data[DOMAIN] = instance
    return instance


def _entry(
    hass: HomeAssistant,
    zone_id: str = "zone.home",
    host: str = MOCK_HOST,
    pref_disable_polling: bool = False,
    **options: object,
) -> MockConfigEntry:
    """Return a CEV 3 zone entry with one router subentry, added to hass.

    The bound zone entity is stood up too: production guarantees it (zone.home
    always exists, a non-home binding is validated at setup), so the
    coordinator's reconcile zone-existence backstop (§3.1) must not fire for a
    live entry. A test exercising that backstop removes the zone again.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={CONF_ZONE: zone_id},
        title=zone_id.partition(".")[2].title() or zone_id,
        subentries_data=[router_subentry(**{CONF_HOST: host})],
        options=options,
        pref_disable_polling=pref_disable_polling,
    )
    entry.add_to_hass(hass)
    name = zone_id.partition(".")[2].title() or zone_id
    hass.states.async_set(
        zone_id,
        name,
        {
            "friendly_name": name,
            "latitude": 32.776,
            "longitude": -117.071,
            "radius": 100.0,
            "passive": False,
        },
    )
    return entry


def _coordinator(
    hass: HomeAssistant, engine: PresenceEngine, entry: MockConfigEntry
) -> UbusZoneCoordinator:
    """Build the entry's coordinator, as entry setup would."""
    return UbusZoneCoordinator(hass, entry)


def _subentry(entry: MockConfigEntry) -> ConfigSubentry:
    """Return the entry's first router subentry."""
    return next(iter(entry.subentries.values()))


def _manual_rounds_only(coordinator: UbusZoneCoordinator) -> None:
    """Remove the keep-alive listener so no interval tick runs.

    Tick-timeline tests drive every round manually: a stray interval poll
    would re-witness the zone and mask the deadline under test. The interval
    itself is pinned by test_keep_alive_listener_keeps_the_interval_alive.
    """
    assert coordinator._keep_alive_unsub is not None
    coordinator._keep_alive_unsub()
    coordinator._keep_alive_unsub = None


async def _settle(hass: HomeAssistant) -> None:
    """Let background polls run to completion."""
    await hass.async_block_till_done(wait_background_tasks=True)


async def _interval_round(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Advance one poll interval and let the round it runs settle."""
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await _settle(hass)


async def _interval_round_answers_pending(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Advance one poll interval while the round's answer is still gated.

    The round submits and returns; the held poll stays in flight, so the wait
    must not drain background tasks.
    """
    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _follow_up_round(
    hass: HomeAssistant, coordinator: UbusZoneCoordinator
) -> None:
    """Run one round through the follow-up trigger and let it settle."""
    coordinator.async_schedule_follow_up()
    async_fire_time_changed(hass)
    await _settle(hass)


async def _follow_up_round_answers_pending(
    hass: HomeAssistant, coordinator: UbusZoneCoordinator
) -> None:
    """Run one round through the follow-up trigger while its answer is gated.

    The round submits and returns; the held poll stays in flight, so the wait
    must not drain background tasks.
    """
    coordinator.async_schedule_follow_up()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# Rounds: publish what is known, apply each answer on arrival (§6)
# ---------------------------------------------------------------------------


async def test_round_publishes_known_then_answers(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A round publishes the current presence without waiting for answers.

    Each answer is applied and published the moment it lands (§6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    gate = _Gate({MAC_PHONE: "my-phone", MAC_LAPTOP: "my-laptop"})
    mock_ubus_client.return_value.get_presence.side_effect = gate.as_side_effect()
    await _interval_round_answers_pending(hass, freezer)
    # The round published what was known: no router has answered yet, so no
    # device is sighted.
    assert engine.async_get_verdict(MAC_PHONE).available is False
    assert engine.async_get_verdict(MAC_LAPTOP).available is False

    gate.event.set()
    await _settle(hass)
    # The answers landed: both devices are sighted and home.
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME
    assert engine.async_get_verdict(MAC_PHONE).hostname == "my-phone"
    assert engine.async_get_verdict(MAC_LAPTOP).state == STATE_HOME


async def test_keep_alive_listener_keeps_the_interval_alive(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The no-op listener keeps Core's interval armed (§4).

    With no CoordinatorEntity in the zone model, the interval would otherwise
    die after the first refresh and only that refresh would ever run.
    """
    entry = _entry(hass)
    # The first refresh is entry-setup's call, made while the entry is
    # being set up; the interval mechanics under test start from there.
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    coordinator = _coordinator(hass, engine, entry)
    await coordinator.async_config_entry_first_refresh()
    await _settle(hass)
    client = mock_ubus_client.return_value
    # One presence read, one round.
    assert client.get_presence.call_count == 1

    # Each interval tick must run another round. The overshoot covers the
    # coordinator's 0.05..0.5s refresh jitter.
    for rounds in range(2, 5):
        freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
        async_fire_time_changed(hass)
        await _settle(hass)
        assert client.get_presence.call_count == rounds


async def test_listed_clients_are_sighted_with_their_hostnames(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every client the read lists is sighted with its hostname (§4, _UbusHost).

    The conftest fixture lists the phone and the laptop over Wi-Fi, each with
    its hostname; the guest, which no read lists, is never sighted. One read
    stamps every listed client at the same moment.
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    await _interval_round(hass, freezer)

    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME
    assert engine.async_get_verdict(MAC_PHONE).hostname == "my-phone"
    assert engine.async_get_verdict(MAC_LAPTOP).state == STATE_HOME
    assert engine.async_get_verdict(MAC_LAPTOP).hostname == "my-laptop"
    assert engine.async_get_verdict(MAC_GUEST).available is False
    # One read stamps every listed client at the same moment.
    assert (
        engine._devices[MAC_PHONE].active.time
        == engine._devices[MAC_LAPTOP].active.time
    )


async def test_each_round_reads_presence_once(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Each round reads each router's presence exactly once (§1, §4).

    One ``get_presence`` read aggregates the association tables and the lease
    stores into a single per-router poll; the read requests Wi-Fi presence
    only.
    """
    entry = _entry(hass)
    # The first refresh is entry-setup's call, made while the entry is being
    # set up; the interval mechanics under test start from there.
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    coordinator = _coordinator(hass, engine, entry)
    await coordinator.async_config_entry_first_refresh()
    await _settle(hass)
    client = mock_ubus_client.return_value
    # First round: one presence read, requesting Wi-Fi presence only.
    assert client.get_presence.call_count == 1
    client.get_presence.assert_called_with(sources={PresenceSource.WIFI})

    freezer.tick(timedelta(seconds=POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await _settle(hass)

    # Later rounds read again: one read per router per round.
    assert client.get_presence.call_count == 2


async def test_round_is_a_request_not_a_wait(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A round is submit-only: the request returns at once.

    The poll is still in flight when the round returns, and the answer is
    published the moment it lands (§6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    gate = _Gate(PHONE_TABLE)
    mock_ubus_client.return_value.get_presence.side_effect = gate.as_side_effect()

    await _interval_round_answers_pending(hass, freezer)
    # Returned with no answer in hand: the poll is still running.
    assert engine.poll_queue.in_flight(MOCK_HOST)
    assert engine.async_get_verdict(MAC_PHONE).available is False

    gate.event.set()
    await _settle(hass)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME


# ---------------------------------------------------------------------------
# Reconciliation: removal, rehost, settings change (§6 step 2, R5)
# ---------------------------------------------------------------------------


async def test_removed_subentry_drops_stamps_closes_repairs_and_attests_absence(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Removing a router drops its stamps and closes its repairs at once.

    The zone no longer waits on it: a device last seen on it attests absence —
    removal leads to not_home, never home (§6 step 2, §8 Rulings).
    """
    entry = _entry(hass)
    # A registered tracker keeps its engine record alive (§8).
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry
    )
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    await _interval_round(hass, freezer)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # The router's credentials break: the repair is raised while the frozen
    # table still claims the phone.
    subentry = _subentry(entry)
    issue_id = f"{ISSUE_INVALID_AUTH}_{subentry.subentry_id}"
    client.get_presence.side_effect = UbusAuthenticationError("nope")
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # The subentry is removed: the reconcile drops the router, closes its
    # repairs and republishes — the zone is vacuously complete and the
    # absence is attested.
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    # The zone no longer waits on the removed router: it lists no device and
    # is vacuously complete, so the phone's absence is attested.
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_NOT_HOME


async def test_apply_discards_outcomes_for_removed_or_reconfigured_subentries(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An outcome settling before the reconcile is checked against the live subentry (§6).

    A poll can settle after the user reconfigured or removed its subentry but
    before the deferred reconcile adopts the change: the cached host still
    matches it, so the live subentry's existence and signature are the
    authority — an obsolete failure must not raise a repair for a router the
    entry no longer configures in that shape.
    """
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    await _interval_round(hass, freezer)
    subentry_id = _subentry(entry).subentry_id
    state = coordinator._routers[subentry_id]
    host = state.host
    issue_id = f"{ISSUE_INVALID_AUTH}_{subentry_id}"

    # The reconfigure in flight: the cached host keeps the old fingerprint
    # while the live data has changed — the obsolete failure is discarded.
    hass.config_entries.async_update_subentry(
        entry,
        _subentry(entry),
        data={**MOCK_CONFIG, CONF_PASSWORD: "newpass"},
    )
    coordinator._async_apply(
        subentry_id, host, host.signature, UbusAuthenticationError("nope")
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # The removal in flight: the subentry is gone from the live entry — the
    # obsolete failure is discarded against its absence.
    hass.config_entries.async_remove_subentry(entry, subentry_id)
    coordinator._async_apply(
        subentry_id, host, host.signature, UbusAuthenticationError("nope")
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_address_change_clears_the_retained_table(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A changed address starts a fresh session and clears the retained table.

    The old address's sightings are not evidence for the new one (§6 step 2, §12).
    """
    entry = _entry(hass)
    # A registered tracker keeps its engine record alive (§8).
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry
    )
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    await _interval_round(hass, freezer)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # The router is rehosted and the new address answers with an empty table.
    subentry = _subentry(entry)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**MOCK_CONFIG, CONF_HOST: "10.9.9.9"}
    )
    client.get_presence.return_value = wifi_presence({})
    await _interval_round(hass, freezer)

    # The frozen stamps are gone, the zone vouches again, and the absence is
    # attested — not carried by the old address's table.
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_NOT_HOME
    assert mock_ubus_client.call_count == 2  # a fresh session


async def test_notation_only_address_change_keeps_the_retained_table(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A settings-only change on a bracketed address keeps the retained table.

    The stored ``[fd00::1]`` and its canonical form are one router (§3.1): a
    credentials-only reconfigure must not read as a rehost — the retained
    sightings and witness history survive until the next poll answers, even
    when that poll fails.
    """
    entry = _entry(hass, host="[fd00::1]")
    _coordinator(hass, engine, entry)
    await _interval_round(hass, freezer)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # A credentials-only change, router dark afterwards: had the reconcile
    # read the unchanged address as a rehost, the cleared table would leave
    # the phone without a claim; retained, its fresh sighting holds.
    hass.config_entries.async_update_subentry(
        entry,
        _subentry(entry),
        data={**MOCK_CONFIG, CONF_HOST: "[fd00::1]", CONF_PASSWORD: "newpass"},
    )
    mock_ubus_client.return_value.get_presence.side_effect = UbusConnectionError("boom")
    await _interval_round(hass, freezer)

    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME


async def test_same_address_settings_change_keeps_the_table(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A same-address settings change keeps the retained table.

    It lasts until the next poll answers under the new settings: the old
    sightings are still the best available evidence for one tick (§12).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    await _interval_round(hass, freezer)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # Reconfigure the same address; the next poll is held open.
    gate = _Gate({MAC_LAPTOP: "my-laptop"})
    client.get_presence.side_effect = gate.as_side_effect()
    subentry = _subentry(entry)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**MOCK_CONFIG, CONF_PASSWORD: "newpass"}
    )
    await _interval_round_answers_pending(hass, freezer)
    # The table is kept: the phone is still listed while the new poll runs.
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    gate.event.set()
    await _settle(hass)
    # The new answer merges in; the kept stamp survives the merge, so both
    # the phone and the laptop are sighted.
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME
    assert engine.async_get_verdict(MAC_LAPTOP).state == STATE_HOME


async def test_subentries_changed_detects_router_changes(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The update listener's routing predicate.

    Router subentry changes are detected against the routers the coordinator
    knows (§4, wiring).
    """
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    await _interval_round(hass, freezer)
    assert coordinator.subentries_changed(entry) is False

    added = ConfigSubentry(
        data={**MOCK_CONFIG, CONF_HOST: "10.0.0.2"},
        subentry_type=SUBENTRY_TYPE_ROUTER,
        title="10.0.0.2",
        unique_id="10.0.0.2",
    )
    hass.config_entries.async_add_subentry(entry, added)
    assert coordinator.subentries_changed(entry) is True

    subentry = _subentry(entry)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, CONF_PASSWORD: "newpass"}
    )
    assert coordinator.subentries_changed(entry) is True

    # The reconcile adopts the changes; nothing is left to detect.
    await _interval_round(hass, freezer)
    assert coordinator.subentries_changed(entry) is False

    hass.config_entries.async_remove_subentry(entry, added.subentry_id)
    assert coordinator.subentries_changed(entry) is True


# ---------------------------------------------------------------------------
# The signature guard and the settle chase (§4 PollQueue, bug 11)
# ---------------------------------------------------------------------------


async def test_reconfigure_mid_poll_discards_stale_result_and_chases(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A submit skipped past an in-flight poll is answered with the running poll's result.

    That answer arrives under the superseded settings. The signature guard
    discards it and chases, re-submitting now that the address has freed up, so
    live reconfiguration does not wait for the next interval round (§4,
    PollQueue; R5).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value

    # Poll 1 runs under the original settings and is held open.
    gate = _Gate(PHONE_TABLE)
    client.get_presence.side_effect = gate.as_side_effect()
    await _interval_round_answers_pending(hass, freezer)
    assert engine.poll_queue.in_flight(MOCK_HOST)

    # The router is reconfigured mid-poll and the next round submits past
    # the in-flight poll — the submit is skipped and recorded.
    client.get_presence.side_effect = None
    client.get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    subentry = _subentry(entry)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**MOCK_CONFIG, CONF_PASSWORD: "newpass"}
    )
    await _interval_round_answers_pending(hass, freezer)
    assert engine.poll_queue.was_skipped(MOCK_HOST)

    # The running poll settles with the old-settings result: the replaced
    # router discards it, and the skipped submit's answer carries the stale
    # signature — discarded and chased, re-submitting under the new settings.
    gate.event.set()
    # The settle creates the chase timer; run the due timer, then let the
    # chased poll run and settle.
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await _settle(hass)

    assert engine.async_get_verdict(MAC_LAPTOP).state == STATE_HOME
    assert engine.async_get_verdict(MAC_PHONE).available is False
    # The replaced router built a fresh client, and exactly two polls ran:
    # the held one and the chased one.
    assert mock_ubus_client.call_count == 2
    assert client.get_presence.call_count == 2


async def test_polling_disabled_recovers_a_skipped_reconfigure(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
) -> None:
    """With polling off there is no next round.

    The queue's skip record and its settle are the only recovery — the missed
    reconfigure is chased and applied under the new settings (§8, Polling
    disabled).
    """
    entry = _entry(hass, pref_disable_polling=True)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    gate = _Gate(PHONE_TABLE)
    client.get_presence.side_effect = gate.as_side_effect()

    await _follow_up_round_answers_pending(hass, coordinator)
    assert engine.poll_queue.in_flight(MOCK_HOST)

    # Reconfigure while the poll is in flight; the next round's submit is
    # skipped past it.
    client.get_presence.side_effect = None
    client.get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    subentry = _subentry(entry)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**MOCK_CONFIG, CONF_PASSWORD: "newpass"}
    )
    await _follow_up_round_answers_pending(hass, coordinator)

    # The settle answers the skipped submit with the stale result; the guard
    # discards it and chases — the re-submit runs under the new settings.
    gate.event.set()
    # The settle creates the chase timer; run the due timer, then let the
    # chased poll run and settle.
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await _settle(hass)

    assert not engine.poll_queue.was_skipped(MOCK_HOST)
    assert engine.async_get_verdict(MAC_LAPTOP).state == STATE_HOME
    assert engine.async_get_verdict(MAC_PHONE).available is False
    # Two polls ran: the held one and the chased one.
    assert client.get_presence.call_count == 2


# ---------------------------------------------------------------------------
# Live option changes (R5)
# ---------------------------------------------------------------------------


async def test_window_change_recomputes_the_zone_live(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An option change recomputes that zone's presence immediately.

    It runs against the new options — no poll, no reload (R5).
    """
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    _manual_rounds_only(coordinator)
    client = mock_ubus_client.return_value
    await _follow_up_round(hass, coordinator)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME
    polls = client.get_presence.call_count

    freezer.tick(timedelta(seconds=100))
    coordinator.async_set_window(timedelta(seconds=60))
    await hass.async_block_till_done()

    # Under the new 60s window the 100s-old stamp is aged out; the witness
    # lapsed with it, so the zone no longer vouches: unavailable, not home.
    verdict = engine.async_get_verdict(MAC_PHONE)
    assert verdict.state is None
    assert verdict.available is False
    assert client.get_presence.call_count == polls


async def test_window_enlargement_does_not_revive_an_aged_out_read(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An enlarged window does not restore completeness from an aged-out read.

    The stamps a read produced age out under the window in effect at the
    read; reviving its witness under a wider window would attest an absence
    the evidence no longer stands behind (§8, one window, one trust horizon).
    """
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    _manual_rounds_only(coordinator)
    await _follow_up_round(hass, coordinator)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # Narrow the window, then let the router go quiet: the stamp ages out at
    # 60s and its witness lapses with it — the zone stops vouching and the
    # device falls to unavailable.
    coordinator.async_set_window(timedelta(seconds=60))
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=70))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert engine.async_get_verdict(MAC_PHONE).available is False

    # Enlarging the window past the read's own horizon must not revive it:
    # no poll answered since, and the read's stamps are already gone.
    coordinator.async_set_window(timedelta(seconds=180))
    await hass.async_block_till_done()
    verdict = engine.async_get_verdict(MAC_PHONE)
    assert verdict.state is None
    assert verdict.available is False


async def test_polling_disabled_replaces_the_table(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
) -> None:
    """With polling disabled each completed poll replaces the router's table.

    It does not merge into it: a client the latest poll did not see must not
    count as in the zone on a stale sighting (§8, Polling disabled).
    """
    entry = _entry(hass, pref_disable_polling=True)
    # A registered tracker keeps its engine record alive (§8).
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry
    )
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _follow_up_round(hass, coordinator)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # The next poll answers without the phone: it drops at once. The inert
    # window never decays the attested absence.
    client.get_presence.return_value = wifi_presence({MAC_LAPTOP: "my-laptop"})
    await _follow_up_round(hass, coordinator)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_NOT_HOME
    assert engine.async_get_verdict(MAC_LAPTOP).state == STATE_HOME


async def test_polling_disabled_arms_no_timer_and_never_prunes(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The inert window never elapses.

    Nothing ages out on a timer and no expiry is armed while polling is
    disabled (§8, Polling disabled).
    """
    entry = _entry(hass, pref_disable_polling=True)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _follow_up_round(hass, coordinator)

    freezer.tick(timedelta(seconds=10_000))
    # Any publication leaves the old stamp in place: the inert window never
    # ages the phone out, so it is still home.
    coordinator.async_set_window(coordinator.window)
    await hass.async_block_till_done()
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME


# ---------------------------------------------------------------------------
# The expiry timer: its deadline kinds (§8, Expiry without polls)
# ---------------------------------------------------------------------------


async def test_zoneless_attestation_lapses_without_polling(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A zoneless attestation lapses even with polling disabled (§8, Time constants).

    Its 180-second stickiness is fixed independently of tuning. An added
    router that never answers takes the zone's vouching away, so the
    attestation is never refreshed; its deadline still gets a timer, where
    no poll and no witness deadline would ever fire, and past it the tracker
    is republished unavailable.
    """
    entry = _entry(hass, pref_disable_polling=True)
    # A registered tracker keeps its engine record alive (§8).
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry
    )
    coordinator = _coordinator(hass, engine, entry)
    verdicts: list[PresenceVerdict] = []
    engine.subscribe(MAC_PHONE, verdicts.append)

    # The first router answers with an empty table: the complete zone
    # attests the never-sighted device's absence.
    client = mock_ubus_client.return_value
    client.get_presence.return_value = wifi_presence({})
    await _follow_up_round(hass, coordinator)
    assert verdicts[-1].state == STATE_NOT_HOME

    # An added router never answers: the zone stops vouching, so the
    # attestation is never refreshed and its 180-second deadline runs out.
    dead_client = MagicMock()
    dead_client.close = AsyncMock()
    dead_client.get_presence = AsyncMock(
        side_effect=UbusConnectionError("the router is down")
    )
    mock_ubus_client.side_effect = lambda *args, **kwargs: (
        dead_client if args[0] == "10.77.0.1" else client
    )
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={**MOCK_CONFIG, CONF_HOST: "10.77.0.1"},
            subentry_type=SUBENTRY_TYPE_ROUTER,
            title="10.77.0.1",
            unique_id="10.77.0.1",
        ),
    )
    # The setup wiring chases a subentry change with a round; drive it here
    # as the coordinator-level test stands in for the entry's listener.
    await _follow_up_round(hass, coordinator)

    freezer.tick(timedelta(seconds=181))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert verdicts[-1].state is None
    assert verdicts[-1].available is False


async def test_withdrawn_zone_finite_attestation_rearms_survivor(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A withdrawn zone's inert attestation becomes finite for the survivor (§9).

    An attestation's window follows its zone: inert while the zone is
    loaded, so it arms no timer. The withdrawal makes it finite at the
    default window — a deadline the survivor holding the tracker must arm,
    or the tracker stays not_home indefinitely: a polling-disabled survivor
    runs no round that would notice.
    """
    entry_seen = _entry(
        hass, zone_id="zone.home", host="10.0.0.1", pref_disable_polling=True
    )
    entry_hold = _entry(
        hass, zone_id="zone.work", host="10.0.0.2", pref_disable_polling=True
    )
    # The survivor holds the tracker across the withdrawal.
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry_hold
    )
    coordinator_hold = _coordinator(hass, engine, entry_hold)
    verdicts: list[PresenceVerdict] = []
    engine.subscribe(MAC_PHONE, verdicts.append)

    ok_client = mock_ubus_client.return_value
    dead_client = MagicMock()
    dead_client.close = AsyncMock()
    dead_client.get_presence = AsyncMock(
        side_effect=UbusConnectionError("the router is down")
    )
    mock_ubus_client.side_effect = lambda *args, **kwargs: (
        dead_client if args[0] == "10.0.0.2" else ok_client
    )

    # The sighting zone's router answers twice: a sighting, then a replaced
    # table attesting the absence under the sighting's zone — inert while
    # the zone is loaded.
    coordinator_seen = _coordinator(hass, engine, entry_seen)
    ok_client.get_presence.return_value = wifi_presence({MAC_PHONE: None})
    await _follow_up_round(hass, coordinator_seen)
    assert verdicts[-1].state == STATE_HOME
    ok_client.get_presence.return_value = wifi_presence({})
    await _follow_up_round(hass, coordinator_seen)
    assert verdicts[-1].state == STATE_NOT_HOME

    # The survivor's zone never answers: it holds no deadline of its own.
    await _follow_up_round(hass, coordinator_hold)

    await coordinator_seen.async_shutdown()

    # The withdrawal makes the attestation finite at the default window.
    freezer.tick(timedelta(seconds=181))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert verdicts[-1].state is None
    assert verdicts[-1].available is False


async def test_sighting_expiry_ages_out_without_a_poll(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The sighting deadline fires with no poll in flight.

    The stamp ages out, the zone republishes and the absence is attested —
    home → not_home arrives on time while nothing is being polled (§8).
    """
    entry = _entry(hass)
    # A registered tracker keeps its engine record alive (§8).
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry
    )
    coordinator = _coordinator(hass, engine, entry)
    _manual_rounds_only(coordinator)
    client = mock_ubus_client.return_value
    await _follow_up_round(hass, coordinator)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # Re-witness the zone with an empty read at T170, so only the sighting
    # deadline (the frozen T0 stamp, due at T180) is pending at the expiry.
    freezer.tick(timedelta(seconds=170))
    client.get_presence.return_value = wifi_presence({})
    await _follow_up_round(hass, coordinator)
    polls = client.get_presence.call_count

    # The stamp reaches its deadline: the armed expiry timer fires on the
    # elapsed time, recomputes and republishes — no poll in flight.
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_NOT_HOME
    assert client.get_presence.call_count == polls


async def test_witness_deadline_forces_completeness_publication(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The expiry timer serves the witness deadline too (§8).

    An empty-table read leaves no sighting deadline, and the publication that
    fires on the lapsed witness republishes ``complete`` false — before another
    zone's expiry can attest absence through the stale flag.
    """
    entry_a = _entry(hass)
    entry_b = _entry(hass, zone_id="zone.work", host="10.0.0.2")
    coord_a = _coordinator(hass, engine, entry_a)
    coord_b = _coordinator(hass, engine, entry_b)
    _manual_rounds_only(coord_a)
    _manual_rounds_only(coord_b)
    client = mock_ubus_client.return_value

    # T0: both zones see the phone.
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _follow_up_round(hass, coord_a)
    await _follow_up_round(hass, coord_b)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME

    # T10: B reads an empty table. Its frozen T0 stamp keeps the sighting
    # deadline pending; its witness now lapses at T190.
    freezer.tick(timedelta(seconds=10))
    client.get_presence.return_value = wifi_presence({})
    await _follow_up_round(hass, coord_b)

    # T20: A re-confirms the phone; A's stamp and witness now run to T200.
    freezer.tick(timedelta(seconds=10))
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _follow_up_round(hass, coord_a)

    # T180: B's sighting deadline fires: the frozen stamp is pruned and the
    # table is empty — the timer re-arms on the witness deadline T190 alone.
    # Sighting-only arming would leave nothing armed here.
    freezer.tick(timedelta(seconds=160))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # T190: the witness deadline fires — the completeness publication. B
    # republishes complete=false, and a lapsed witness is not re-armed.
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # T195: A reads an empty table; its frozen T20 stamp prunes at T200.
    freezer.tick(timedelta(seconds=5))
    client.get_presence.return_value = wifi_presence({})
    await _follow_up_round(hass, coord_a)

    # T200: A's sighting deadline fires with no claim left. Without the
    # completeness publication above, B's stale complete=true would let A's
    # expiry attest a false not_home; with it, B vetoes and the device is
    # unavailable.
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    verdict = engine.async_get_verdict(MAC_PHONE)
    assert verdict.state is None
    assert verdict.available is False


async def test_reconcile_reloads_when_the_bound_zone_is_gone(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A zone deleted during the setup window is caught by the reconcile's backstop.

    The removal listener registers only after the platform forward, so it never
    saw this one. The zone-existence backstop reloads the entry so its
    validation fails with the deleted-zone repair instead of leaving the entry
    LOADED on a dead zone with every device silent (§3.1).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    hass.states.async_remove(entry.data[CONF_ZONE])

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        await _interval_round(hass, freezer)

    mock_reload.assert_called_once_with(entry.entry_id)


async def test_window_shrink_rejudges_retained_views_at_once(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A shrunken keep-home window re-judges retained views immediately (§4).

    The sighting 100 s old stops claiming home the moment the window shrinks
    to 60 s: the claim falls at the window change itself, and the router's
    table still listing the phone vetoes the attestation — the device goes
    unavailable instead of holding a stale home until the next poll (§8).
    """
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    await _interval_round(hass, freezer)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_HOME
    # No further interval polls: the retained view must be re-judged by the
    # window change alone.
    _manual_rounds_only(coordinator)

    freezer.tick(timedelta(seconds=100))
    coordinator.async_set_window(timedelta(seconds=60))
    await hass.async_block_till_done()

    # The sighting aged out under the new window; the zone still lists the
    # phone, so no absence is attested either: unavailable, not stale home.
    assert engine.async_get_verdict(MAC_PHONE).available is False


async def test_window_shrink_does_not_attest_through_a_lapsed_witness(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A window shrink judges against the recomputed completeness (§8).

    The last successful poll 100 s ago leaves the zone's witness lapsed under
    the new 60 s window. The completeness publication that accompanies the
    window change must land before the engine evaluates: against the old
    ``complete`` flag the zone would vouch and stamp a fresh absence the new
    window no longer supports, extending ``not_home`` past what the evidence
    holds.
    """
    entry = _entry(hass)
    # A registered tracker keeps its engine record alive (§8).
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC_PHONE, config_entry=entry
    )
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value

    # The first round sights the phone; the next rounds read empty tables,
    # and the stamp ages out of the view under the window — the zone attests
    # the absence on the last empty round, and the router goes dark from there.
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _interval_round(hass, freezer)
    client.get_presence.return_value = wifi_presence({})
    for _ in range(6):
        await _interval_round(hass, freezer)
    assert engine.async_get_verdict(MAC_PHONE).state == STATE_NOT_HOME
    _manual_rounds_only(coordinator)

    # 100 s after the last success, the window shrinks to 60 s: the witness
    # (last success + window) has lapsed under the new window.
    freezer.tick(timedelta(seconds=100))
    coordinator.async_set_window(timedelta(seconds=60))
    await hass.async_block_till_done()

    # The stale complete flag must not vouch: the old attestation ages out
    # under the new window and nothing replaces it — unavailable, not a fresh
    # not_home.
    assert engine.async_get_verdict(MAC_PHONE).available is False


@pytest.mark.parametrize(
    ("given", "canonical"),
    [
        ("fd00::1", "fd00::1"),
        ("[fd00::1]", "fd00::1"),
        ("0:0:0:0:0:0:0:1", "::1"),
        ("  [FD00::1]  ", "fd00::1"),
        ("10.0.0.1", "10.0.0.1"),
        ("Router.Local", "router.local"),
        ("[fd00::1]:8080", "[fd00::1]:8080"),
        ("[fd00:0:0:0:0:0:0:1]:8080", "[fd00::1]:8080"),
        ("[FD00::1]:80", "[fd00::1]:80"),
        ("10.0.0.1:8080", "10.0.0.1:8080"),
        ("Router.Local:8080", "router.local:8080"),
    ],
)
def test_normalize_router_address(given: str, canonical: str) -> None:
    """Addresses compare and key in canonical form (§3.1)."""
    assert normalize_router_address(given) == canonical


async def test_host_address_is_stored_canonical(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A bracketed IPv6 literal enters the host as its canonical form (§3.1)."""
    entry = _entry(hass, host="[fd00::1]")
    coordinator = _coordinator(hass, engine, entry)
    await _interval_round(hass, freezer)
    assert coordinator.router_addresses == {_subentry(entry).subentry_id: "fd00::1"}


async def test_rehost_restarts_the_never_answered_clock(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rehost starts the never-answered clock anew.

    The entry comes to know the new address at the reconcile that adopts it,
    not at the old address's discovery, so the unreachable repair is measured
    from the rehost (§9, R6).
    """
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    _manual_rounds_only(coordinator)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusConnectionError("boom")
    subentry = _subentry(entry)
    issue_id = f"{ISSUE_ROUTER_UNREACHABLE}_{subentry.subentry_id}"

    # The entry comes to know the address; the router never answers.
    await _follow_up_round(hass, coordinator)

    # Past the unreachable threshold the repair is raised, measured from when
    # the entry came to know the address.
    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _follow_up_round(hass, coordinator)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # The rehost starts the never-answered clock anew: the reconcile adopts
    # the new address and restarts the clock, so the repair — measured from
    # the rehost, not the old address's discovery — is withdrawn.
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**MOCK_CONFIG, CONF_HOST: "10.9.9.9"}
    )
    await _follow_up_round(hass, coordinator)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_rehost_clears_the_error_log_dedup(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rehost clears the last-error class too.

    The new address's first failure logs again even when it repeats the old
    address's error class: the old address's last error is not evidence for
    the new one (§9, R6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusConnectionError("boom")
    caplog.set_level("WARNING")
    await _interval_round(hass, freezer)
    logged = [record.getMessage() for record in caplog.records]
    # The old address's first failure logged and set last_error_class.
    assert any(
        "Error querying ubus" in message and MOCK_HOST in message for message in logged
    )

    hass.config_entries.async_update_subentry(
        entry, _subentry(entry), data={**MOCK_CONFIG, CONF_HOST: "10.9.9.9"}
    )
    await _interval_round(hass, freezer)
    logged = [record.getMessage() for record in caplog.records]
    # The rehost cleared last_error_class, so the new address's first failure —
    # the same class as the old one's — logs again instead of being deduped.
    assert any(
        "Error querying ubus" in message and "10.9.9.9" in message for message in logged
    )


async def test_rehost_closes_the_old_address_repairs(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rehost closes the old address's repairs with its discarded evidence.

    The invalid-auth repair describes the old address's credentials; a
    replacement failing with a connection error must not leave it pointing
    the user at a password for a router the entry no longer configures
    (§6 step 2, §9 R6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    subentry = _subentry(entry)
    issue_id = f"{ISSUE_INVALID_AUTH}_{subentry.subentry_id}"

    # The old address rejects the credentials: the repair points at them.
    client.get_presence.side_effect = UbusAuthenticationError("nope")
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # The rehost discards the old address's evidence, repairs included; the
    # replacement fails with a connection error, not credentials, so nothing
    # re-raises the invalid-auth repair.
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**MOCK_CONFIG, CONF_HOST: "10.9.9.9"}
    )
    client.get_presence.side_effect = UbusConnectionError("boom")
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    ("side_effect", "expected_exc_type"),
    [
        pytest.param(ValueError, ValueError, id="unexpected_keeps_the_traceback"),
        pytest.param(UbusConnectionError, None, id="expected_stays_one_line"),
    ],
)
async def test_poll_error_logging_keeps_tracebacks_only_for_unexpected(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    side_effect: type[UbusError | ValueError],
    expected_exc_type: type | None,
) -> None:
    """The first failure of a class keeps its traceback only when unexpected.

    A programming error surfacing through the poll must stay diagnosable;
    an expected network failure stays a one-line warning. The record must
    carry the exception's type: the queue settles outside its except block,
    so exc_info=True would find no active exception and log NoneType: None.
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    mock_ubus_client.return_value.get_presence.side_effect = side_effect("boom")
    caplog.set_level("WARNING")

    await _interval_round(hass, freezer)

    logged = [
        record
        for record in caplog.records
        if "Error querying ubus" in record.getMessage()
    ]
    assert len(logged) == 1
    exc_info = logged[0].exc_info
    assert (exc_info[0] if exc_info is not None else None) is expected_exc_type


# ---------------------------------------------------------------------------
# Repairs (§9, R6, R8)
# ---------------------------------------------------------------------------


async def test_unreachable_repair_raises_at_the_threshold_and_clears(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router that has not answered for more than 10 minutes raises the unreachable repair.

    It is measured from when the entry came to know it; a successful poll
    deletes it (§9, R6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusConnectionError("boom")
    await _interval_round(hass, freezer)
    issue_id = f"{ISSUE_ROUTER_UNREACHABLE}_{_subentry(entry).subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _interval_round(hass, freezer)
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    # Anchored to the entry and the router's subentry, so clearing the entry's
    # issues or removing the subentry clears it too (§9, R8).
    assert issue.config_entry_id == entry.entry_id
    assert issue.config_subentry_id == _subentry(entry).subentry_id

    client.get_presence.side_effect = None
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_invalid_auth_repair_raises_and_clears(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Persistently rejected credentials raise their own repair.

    It is bound to the subentry; a successful poll deletes it (§9, R6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusAuthenticationError("login rejected")
    await _interval_round(hass, freezer)
    issue_id = f"{ISSUE_INVALID_AUTH}_{_subentry(entry).subentry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"router": MOCK_HOST}
    # Anchored to the entry and the router's subentry, so clearing the entry's
    # issues or removing the subentry clears it too (§9, R8).
    assert issue.config_entry_id == entry.entry_id
    assert issue.config_subentry_id == _subentry(entry).subentry_id

    client.get_presence.side_effect = None
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_a_router_with_no_radio_raises_the_no_interfaces_repair(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router that reports no enabled Wi-Fi access point raises its own repair.

    The read answers not-applicable: a distinct no-interfaces state, reached
    while the router stays reachable. The clock runs the same, but the repair
    it raises is worded for that reachable-with-no-radio state, never as
    unreachability (§4, _UbusHost); a successful poll deletes it (§9, R6).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    subentry_id = _subentry(entry).subentry_id

    # The router answers, radios and all.
    await _interval_round(hass, freezer)

    # The radio is removed or disabled: the read answers not-applicable.
    client.get_presence.return_value = wifi_presence(
        {}, reason=CapabilityReason.NOT_APPLICABLE
    )
    await _interval_round(hass, freezer)

    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _interval_round(hass, freezer)

    issue_id = f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"router": MOCK_HOST}
    # Anchored to the entry and the router's subentry, so clearing the entry's
    # issues or removing the subentry clears it too (§9, R8).
    assert issue.config_entry_id == entry.entry_id
    assert issue.config_subentry_id == subentry_id
    # The router is reachable: the unreachable repair is never raised for it.
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
        )
        is None
    )

    # The radio comes back: the successful poll deletes the repair (§9, R6).
    client.get_presence.return_value = wifi_presence({MAC_PHONE: "my-phone"})
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_unreachable_repair_retires_the_no_interfaces_repair(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The two poll repairs are mutually exclusive.

    Once the no-interfaces repair is up and the router then stops answering
    altogether, the clock's unreachable repair replaces it instead of leaving
    the stale wording beside it (§4, _UbusHost).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.return_value = wifi_presence(
        {}, reason=CapabilityReason.NOT_APPLICABLE
    )
    subentry_id = _subentry(entry).subentry_id
    no_interfaces_id = f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"

    await _interval_round(hass, freezer)
    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, no_interfaces_id) is not None

    # The router stops answering altogether: the next clock round words the
    # repair for unreachability and retires the no-interfaces one.
    client.get_presence.side_effect = UbusConnectionError("boom")
    await _interval_round(hass, freezer)
    unreachable_id = f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is not None
    assert issue_registry.async_get_issue(DOMAIN, no_interfaces_id) is None


async def test_polling_disabled_raises_unreachable_at_once(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A triggered poll that fails on a polling-disabled entry raises the unreachable repair at once.

    There is no background retry that might heal the router (§9, Non-polling
    entries).
    """
    entry = _entry(hass, pref_disable_polling=True)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusConnectionError("boom")
    await _follow_up_round(hass, coordinator)
    issue_id = f"{ISSUE_ROUTER_UNREACHABLE}_{_subentry(entry).subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


async def test_polling_disabled_raises_no_interfaces_at_once(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A triggered poll that finds no radio on a polling-disabled entry raises the no-interfaces repair at once.

    It is worded for a reachable router with no radio — never as
    unreachability (§4, _UbusHost; §9, Non-polling entries).
    """
    entry = _entry(hass, pref_disable_polling=True)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.return_value = wifi_presence(
        {}, reason=CapabilityReason.NOT_APPLICABLE
    )
    await _follow_up_round(hass, coordinator)
    subentry_id = _subentry(entry).subentry_id
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
        )
        is not None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
        )
        is None
    )


async def test_polling_disabled_auth_failure_raises_only_the_credentials_repair(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A rejected login on a polling-disabled entry raises only the credentials repair.

    The router answers ubus — it rejects the credentials — so the unreachable
    repair, which words a router that does not answer, must not raise beside
    it (§4, _UbusHost).
    """
    entry = _entry(hass, pref_disable_polling=True)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusAuthenticationError("login rejected")
    await _follow_up_round(hass, coordinator)
    subentry_id = _subentry(entry).subentry_id
    assert (
        issue_registry.async_get_issue(DOMAIN, f"{ISSUE_INVALID_AUTH}_{subentry_id}")
        is not None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
        )
        is None
    )


async def test_the_unreachable_clock_skips_a_router_that_rejects_the_login(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The 10-minute clock does not word a rejecting router as unreachable.

    The router answers — it rejects the credentials — and the credentials
    repair raised at the first failure owns the state; ten minutes of
    rejections do not add an unreachable repair beside it (§4, _UbusHost).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusAuthenticationError("login rejected")
    await _interval_round(hass, freezer)
    subentry_id = _subentry(entry).subentry_id
    unreachable_id = f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is None

    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is None
    assert (
        issue_registry.async_get_issue(DOMAIN, f"{ISSUE_INVALID_AUTH}_{subentry_id}")
        is not None
    )


async def test_a_rejected_login_retires_a_stale_unreachable_repair(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The credentials repair retires the unreachable repair it contradicts.

    A router that stops answering and then starts rejecting the login answers
    ubus after all: the unreachable wording is obsolete the moment the
    credentials repair raises (§4, _UbusHost).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusConnectionError("boom")
    await _interval_round(hass, freezer)
    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _interval_round(hass, freezer)
    subentry_id = _subentry(entry).subentry_id
    unreachable_id = f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is not None

    # The router starts answering — and rejecting the credentials.
    client.get_presence.side_effect = UbusAuthenticationError("login rejected")
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is None
    assert (
        issue_registry.async_get_issue(DOMAIN, f"{ISSUE_INVALID_AUTH}_{subentry_id}")
        is not None
    )


async def test_an_acl_denied_read_raises_the_credentials_repair_and_retires_the_stale_ones(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refused read raises the credentials repair and retires the stale ones.

    The router answers ubus but its account may not read the Wi-Fi clients:
    the read answers acl-denied, which words the state as rejected
    credentials, retiring the unreachable and no-interfaces repairs it
    contradicts (§4, _UbusHost).
    """
    entry = _entry(hass)
    _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    subentry_id = _subentry(entry).subentry_id
    unreachable_id = f"{ISSUE_ROUTER_UNREACHABLE}_{subentry_id}"
    no_interfaces_id = f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
    invalid_auth_id = f"{ISSUE_INVALID_AUTH}_{subentry_id}"

    # The router stops answering: the clock raises the unreachable repair.
    client.get_presence.side_effect = UbusConnectionError("boom")
    await _interval_round(hass, freezer)
    freezer.tick(ROUTER_UNREACHABLE_THRESHOLD + timedelta(seconds=1))
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is not None

    # The router answers again but reports no radio: the no-interfaces repair
    # takes over.
    client.get_presence.side_effect = None
    client.get_presence.return_value = wifi_presence(
        {}, reason=CapabilityReason.NOT_APPLICABLE
    )
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, no_interfaces_id) is not None
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is None

    # The read is refused: the credentials repair raises and retires both.
    client.get_presence.return_value = wifi_presence(
        {}, reason=CapabilityReason.ACL_DENIED
    )
    await _interval_round(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, invalid_auth_id) is not None
    assert issue_registry.async_get_issue(DOMAIN, unreachable_id) is None
    assert issue_registry.async_get_issue(DOMAIN, no_interfaces_id) is None


async def test_the_no_interfaces_repair_retires_a_stale_credentials_repair(
    hass: HomeAssistant,
    engine: PresenceEngine,
    mock_ubus_client: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The no-interfaces repair retires the credentials repair it contradicts.

    A router that lists no radio has authenticated: the credentials repair
    raised by an earlier failure is obsolete the moment the no-interfaces
    repair raises (§4, _UbusHost).
    """
    entry = _entry(hass, pref_disable_polling=True)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value
    client.get_presence.side_effect = UbusAuthenticationError("login rejected")
    await _follow_up_round(hass, coordinator)
    subentry_id = _subentry(entry).subentry_id
    invalid_auth_id = f"{ISSUE_INVALID_AUTH}_{subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, invalid_auth_id) is not None

    # The credentials recover: the login succeeds, the router reports no radio.
    client.get_presence.side_effect = None
    client.get_presence.return_value = wifi_presence(
        {}, reason=CapabilityReason.NOT_APPLICABLE
    )
    await _follow_up_round(hass, coordinator)

    no_interfaces_id = f"{ISSUE_ROUTER_NO_INTERFACES}_{subentry_id}"
    assert issue_registry.async_get_issue(DOMAIN, no_interfaces_id) is not None
    assert issue_registry.async_get_issue(DOMAIN, invalid_auth_id) is None


# ---------------------------------------------------------------------------
# Follow-up (§4)
# ---------------------------------------------------------------------------


async def test_follow_up_coalesces_into_one_task(
    hass: HomeAssistant, engine: PresenceEngine, mock_ubus_client: MagicMock
) -> None:
    """Further changes coalesce into the one pending follow-up task (§4)."""
    entry = _entry(hass)
    coordinator = _coordinator(hass, engine, entry)
    client = mock_ubus_client.return_value

    for _ in range(3):
        coordinator.async_schedule_follow_up()
    await hass.async_block_till_done()
    await _settle(hass)
    # One round ran: one read, not three.
    assert client.get_presence.call_count == 1


# ---------------------------------------------------------------------------
# Client construction and the window floor (§4, R2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "expected_host", "expected_port"),
    [
        pytest.param("192.168.1.1", "192.168.1.1", None, id="ipv4"),
        pytest.param("router.lan", "router.lan", None, id="hostname"),
        pytest.param("192.168.1.1:8080", "192.168.1.1", 8080, id="ipv4_port"),
        pytest.param("fd00::1", "fd00::1", None, id="ipv6"),
        pytest.param("[fd00::1]", "fd00::1", None, id="ipv6_brackets"),
        pytest.param("[fd00::1]:8080", "fd00::1", 8080, id="ipv6_port"),
    ],
)
async def test_host_formats(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    host: str,
    expected_host: str,
    expected_port: int | None,
) -> None:
    """A stored host with a port or bracketed IPv6 address still connects."""
    async_create_client(hass, {**MOCK_CONFIG, CONF_HOST: host})
    assert mock_ubus_client.call_args.args[0] == expected_host
    assert mock_ubus_client.call_args.kwargs["port"] == expected_port


@pytest.mark.parametrize(
    ("ssl", "verify_ssl", "expected_scheme", "expected_verify_ssl"),
    [
        pytest.param(False, True, "http", True, id="http"),
        pytest.param(False, False, "http", False, id="http_unverified"),
        pytest.param(True, False, "https", False, id="https"),
        pytest.param(True, True, "https", True, id="https_verified"),
    ],
)
async def test_client_construction_uses_configured_scheme(
    hass: HomeAssistant,
    mock_ubus_client: MagicMock,
    ssl: bool,
    verify_ssl: bool,
    expected_scheme: str,
    expected_verify_ssl: bool,
) -> None:
    """The client uses the configured scheme and verification."""
    async_create_client(
        hass, {**MOCK_CONFIG, CONF_SSL: ssl, CONF_VERIFY_SSL: verify_ssl}
    )
    assert mock_ubus_client.call_args.args == (MOCK_HOST, "root", "password")
    assert mock_ubus_client.call_args.kwargs["scheme"] == expected_scheme
    assert mock_ubus_client.call_args.kwargs["verify_ssl"] is expected_verify_ssl


async def test_client_defaults_without_ssl_options(
    hass: HomeAssistant, mock_ubus_client: MagicMock
) -> None:
    """An entry without the SSL options uses HTTP with verification."""
    data = {**MOCK_CONFIG}
    del data[CONF_SSL]
    del data[CONF_VERIFY_SSL]
    async_create_client(hass, data)
    assert mock_ubus_client.call_args.kwargs["scheme"] == "http"
    assert mock_ubus_client.call_args.kwargs["verify_ssl"] is True


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param({}, DEFAULT_CONSIDER_HOME, id="default"),
        pytest.param({CONF_CONSIDER_HOME: 10}, MIN_CONSIDER_HOME, id="floor"),
        pytest.param({CONF_CONSIDER_HOME: 300}, 300, id="no_ceiling"),
    ],
)
def test_read_window_floor(
    hass: HomeAssistant, options: dict[str, object], expected: int
) -> None:
    """The keep-home window has a floor and no ceiling.

    The floor is twice the poll interval (§4, R2).
    """
    entry = MockConfigEntry(domain=DOMAIN, version=3, options=options)
    assert read_window(entry) == timedelta(seconds=expected)
