"""Tests for the presence engine (DESIGN.md §4, §8, §9, §10).

The engine is a pure merger: these tests drive it with synthetic sightings and
assert the resulting verdict — state, availability, in_zones, source and
hostname — for every case of §8's rule, plus its merge, ownership, subscription
and engine↔entry protocol contracts, the registry bootstrap, the Seen(D)
retirement rules of §9, and the registry surgery an ownership hand-off performs.
"""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.ubus.const import (
    CONF_ZONE,
    DOMAIN,
    SIGNAL_CLIENTS_UPDATED,
)
from homeassistant.components.ubus.coordinator import ClientPresence, ClientStamp
from homeassistant.components.ubus.engine import (
    PresenceEngine,
    PresenceVerdict,
    transfer_client_device,
)
from homeassistant.components.zone import DATA_ZONE_ENTITY_IDS
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import STATE_HOME, STATE_NOT_HOME
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.util import dt as dt_util

MAC = "aa:bb:cc:dd:ee:ff"

W180 = timedelta(seconds=180)
W600 = timedelta(seconds=600)

pytestmark = pytest.mark.usefixtures("zone_entities")


class _FakeEntry:
    """The config entry surface the engine touches."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the fake entry."""
        self.entry_id = entry_id


class _FakeCoordinator:
    """The coordinator surface the engine touches: identity and addresses."""

    def __init__(self, entry_id: str, address: str) -> None:
        """Initialize the fake coordinator."""
        self.config_entry = _FakeEntry(entry_id)
        self.router_addresses = {"sub": address}

    def async_refresh_expiry(self) -> None:
        """Accept the engine's expiry re-arm (timers are coordinator-level)."""


class _FakeController:
    """Records the engine's creation directions for one entry, in order."""

    def __init__(self, name: str, log: list[tuple[str, str, str]]) -> None:
        """Initialize the fake controller against a shared log."""
        self.name = name
        self._log = log
        self._up: set[str] = set()

    def is_up(self, mac: str) -> bool:
        """Return whether the entity for this MAC is live behind this entry."""
        return mac in self._up

    async def create(self, mac: str) -> None:
        """Record a creation direction."""
        self._up.add(mac)
        self._log.append((self.name, "create", mac))

    async def release(self, mac: str) -> None:
        """Record a release direction."""
        self._up.discard(mac)
        self._log.append((self.name, "release", mac))


class _Recorder:
    """Collects the verdicts the engine delivers to one tracker."""

    def __init__(self) -> None:
        """Initialize the recorder."""
        self.verdicts: list[PresenceVerdict] = []

    def __call__(self, verdict: PresenceVerdict) -> None:
        """Record one delivered verdict."""
        self.verdicts.append(verdict)


@pytest.fixture
def engine(hass: HomeAssistant) -> PresenceEngine:
    """Return an engine installed in hass.data, as async_setup would."""
    instance = PresenceEngine(hass)
    hass.data[DOMAIN] = instance
    return instance


def _register(
    engine: PresenceEngine,
    entry_id: str,
    zone_id: str,
    window: timedelta | None,
    address: str,
    controller: _FakeController | None = None,
) -> _FakeCoordinator:
    """Register a fake zone with the engine, optionally with a controller."""
    coordinator = _FakeCoordinator(entry_id, address)
    engine.async_register_zone(coordinator, zone_id, window)
    if controller is not None:
        engine.async_set_controller(entry_id, controller)
    return coordinator


def _listing(stamp: ClientStamp, complete: bool = True) -> ClientPresence:
    """Return a presence listing the device under subentry `sub`."""
    return ClientPresence({MAC: {"sub": stamp}}, complete)


def _not_listing(complete: bool = True) -> ClientPresence:
    """Return a presence that lists no device."""
    return ClientPresence({}, complete)


async def test_fresh_sighting_holds_through_seer_death(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A fresh sighting holds its zone through the seer's death (§8, rule 1)."""
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    now = dt_util.utcnow()
    engine.async_publish_zone(coord, _listing(ClientStamp(now, "phone")))

    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == "Work"
    assert verdict.available is True
    assert verdict.in_zones == ["zone.work"]
    assert verdict.source == "10.0.0.1"
    assert verdict.hostname == "phone"

    # The router dies with its table frozen: the claim stands while fresh.
    freezer.tick(timedelta(seconds=100))
    engine.async_publish_zone(
        coord, _listing(ClientStamp(now, "phone"), complete=False)
    )
    assert engine.async_get_verdict(MAC).state == "Work"

    # Past the window the stamp ages out and, with the router dead, no
    # absence can be attested: the device falls to unavailable.
    freezer.tick(timedelta(seconds=81))
    engine.async_publish_zone(coord, _not_listing(complete=False))
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False
    assert verdict.in_zones == []


async def test_in_zones_append_enclosing_zones(
    hass: HomeAssistant, engine: PresenceEngine
) -> None:
    """A claimed zone's enclosing zones join its in_zones, as Core's base does (§3.5).

    A device sighted inside a small zone nested in a larger one reports both,
    so automations and Person membership keyed on the enclosing zone fire for
    ubus trackers as they do for any Core scanner.
    """
    # zone.office (r=50) shares zone.work's center (r=100): work encloses it.
    hass.data[DATA_ZONE_ENTITY_IDS] = ["zone.home", "zone.work", "zone.office"]
    hass.states.async_set(
        "zone.office",
        "office",
        {
            "friendly_name": "Office",
            "latitude": 33.0,
            "longitude": -117.0,
            "radius": 50.0,
            "passive": False,
        },
    )
    coord = _register(engine, "a", "zone.office", W180, "10.0.0.1")
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))

    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == "Office"
    assert verdict.in_zones == ["zone.office", "zone.work"]


async def test_scoped_veto_stamps_not_home(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A device that leaves a complete, healthy zone is attested absent (§8)."""
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    now = dt_util.utcnow()
    engine.async_publish_zone(coord, _listing(ClientStamp(now, "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"

    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord, _not_listing())

    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == STATE_NOT_HOME
    assert verdict.available is True
    assert verdict.in_zones == []
    assert verdict.source is None
    # The hostname survives inside the window.
    assert verdict.hostname == "phone"


async def test_attestation_stickiness_uses_its_own_zone_window(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """The attestation is sticky for its own zone's window, not another's (§8)."""
    coord_a = _register(engine, "a", "zone.work", W600, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, "phone")))

    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord_a, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME

    # The attested zone's router dies: no re-stamp, but the attestation
    # (zone.work, window 600) outlives the other zone's 180s window.
    freezer.tick(timedelta(seconds=300))
    engine.async_publish_zone(coord_a, _not_listing(complete=False))
    engine.async_publish_zone(coord_b, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME

    # One second past the attestation's own window: it decays to unavailable.
    freezer.tick(timedelta(seconds=301))
    engine.async_publish_zone(coord_a, _not_listing(complete=False))
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False


async def test_superseded_fresh_stamp_does_not_delay_not_home(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """Only the active sighting's zone vetoes; a superseded fresh stamp cannot (§8)."""
    coord_l = _register(engine, "l", "zone.home", W600, "10.0.0.9")
    coord_s = _register(engine, "s", "zone.work", W180, "10.0.0.8")
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_l, _listing(ClientStamp(now, "old")))
    assert engine.async_get_verdict(MAC).state == STATE_HOME

    freezer.tick(timedelta(seconds=50))
    engine.async_publish_zone(coord_s, _listing(ClientStamp(dt_util.utcnow(), "new")))
    assert engine.async_get_verdict(MAC).state == "Work"

    # The device leaves the short-window zone; the long-window zone still
    # lists the (now superseded) stamp, fresh under its own window. The
    # attestation must not be blocked by it.
    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord_s, _not_listing())
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == STATE_NOT_HOME
    assert verdict.in_zones == []


async def test_larger_window_never_reclaims_superseded_sighting(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A superseded sighting never re-claims, however large the window (§8)."""
    coord_l = _register(engine, "l", "zone.home", W600, "10.0.0.9")
    coord_s = _register(engine, "s", "zone.work", W180, "10.0.0.8")
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_l, _listing(ClientStamp(now, "old")))
    freezer.tick(timedelta(seconds=50))
    engine.async_publish_zone(coord_s, _listing(ClientStamp(dt_util.utcnow(), "new")))
    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord_s, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME

    # Long past the short window, the long-window zone still lists its
    # superseded stamp, fresh under its own window. It must not re-claim.
    freezer.tick(timedelta(seconds=240))
    engine.async_publish_zone(coord_l, _listing(ClientStamp(now, "old")))
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == STATE_NOT_HOME
    assert verdict.in_zones == []


async def test_dead_zone_never_seen_does_not_veto(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A zone that never saw the device does not veto, dead or alive (§8)."""
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, "phone")))

    # B's router is dead from the start; B never saw the device.
    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord_b, _not_listing(complete=False))
    assert engine.async_get_verdict(MAC).state == "Work"

    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord_a, _not_listing())
    # Seen(D) = {zone.work}: B's incompleteness is out of scope, so the
    # absence is attested even with B dead.
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_dead_zone_seen_vetoes(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A zone that saw the device keeps vetoing while its router is dead (§8)."""
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, None)))
    freezer.tick(timedelta(seconds=1))
    later = dt_util.utcnow()
    engine.async_publish_zone(coord_b, _listing(ClientStamp(later, None)))
    assert engine.async_get_verdict(MAC).state == STATE_HOME

    # B's router dies with its table frozen; the fresh claim holds.
    freezer.tick(timedelta(seconds=49))
    engine.async_publish_zone(
        coord_b, _listing(ClientStamp(later, None), complete=False)
    )
    assert engine.async_get_verdict(MAC).state == STATE_HOME

    # Past every window, with B dead and in Seen(D), the veto blocks any
    # absence attestation installation-wide: unavailable, not not_home.
    freezer.tick(timedelta(seconds=150))
    engine.async_publish_zone(coord_a, _not_listing())
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False


@pytest.mark.parametrize(
    ("other_complete", "expected_state", "expected_available"),
    [
        pytest.param(True, STATE_NOT_HOME, True, id="all_complete"),
        pytest.param(False, None, False, id="dead_zone_pins_absence"),
    ],
)
async def test_fallback_scope_requires_every_loaded_zone_complete(
    engine: PresenceEngine,
    other_complete: bool,
    expected_state: str | None,
    expected_available: bool,
) -> None:
    """A never-seen device is judged against every loaded zone (§8, fallback)."""
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    recorder = _Recorder()
    # Subscribing creates the device record with an empty Seen(D).
    engine.subscribe(MAC, recorder)

    engine.async_publish_zone(coord_b, _not_listing(complete=other_complete))
    engine.async_publish_zone(coord_a, _not_listing())

    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == expected_state
    assert verdict.available is expected_available


async def test_polling_disabled_inert_window(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A polling-disabled zone's window is inert: no lapse ever elapses (§8)."""
    coord = _register(engine, "a", "zone.work", None, "10.0.0.1")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    now = dt_util.utcnow()
    engine.async_publish_zone(coord, _listing(ClientStamp(now, "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"

    freezer.tick(timedelta(seconds=10_000))
    engine.async_publish_zone(coord, _listing(ClientStamp(now, "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"

    # The device leaves; the attestation carries the inert window, so
    # not_home never decays while the zone stands.
    engine.async_publish_zone(coord, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME
    freezer.tick(timedelta(seconds=10_000))
    engine.async_publish_zone(coord, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_cross_zone_merge_carries_latest_zone(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """The merged verdict carries the latest sighting's zone and router (§8)."""
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, "phone")))
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), None)))

    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == STATE_HOME
    assert verdict.in_zones == ["zone.home"]
    assert verdict.source == "10.0.0.2"
    # The active stamp carries no hostname; the fallback reaches back to
    # the latest named sighting the loaded zones still list.
    assert verdict.hostname == "phone"


async def test_ownership_moves_with_latest_sighting(
    hass: HomeAssistant, engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """Ownership follows the latest sighting; release precedes create (§4)."""
    log: list[tuple[str, str, str]] = []
    coord_a = _register(
        engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log)
    )
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    now = dt_util.utcnow()

    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, "phone")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]

    # Re-spotting on the same entry while the entity stands: no new direction.
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord_a, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]

    # A newer sighting in the other entry moves ownership: release, then create.
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [
        ("a", "create", MAC),
        ("a", "release", MAC),
        ("b", "create", MAC),
    ]


async def test_sighted_before_controller_is_stood_up_at_registration(
    hass: HomeAssistant, engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A device sighted while the platform is coming up is owned and stood up when the controller registers.

    The eager first poll can settle before the platform does (§4, creation
    precedes reporting).
    """
    log: list[tuple[str, str, str]] = []
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    # The platform comes up late: the sighting already happened, so
    # registering the controller owns the device and stands it up.
    engine.async_set_controller("a", _FakeController("a", log))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]

    # Re-sighting it on the same entry is a no-op behind the live set.
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]


async def test_set_controller_does_not_resurrect_an_unlisted_owned_device(
    hass: HomeAssistant, engine: PresenceEngine
) -> None:
    """An unrelated reload does not stand up a device the entry owns but no longer lists.

    The bootstrap covers registered trackers and devices with an active,
    still-listed sighting (§4, registry bootstrap; R10). After the reload the
    zone lists nothing yet, so the owned device waits for its next spotting
    rather than being resurrected.
    """
    log: list[tuple[str, str, str]] = []
    coord = _register(
        engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log)
    )
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]

    # Simulate an entry reload: the zone is withdrawn and re-registered
    # without a controller, then the (new) platform registers itself.
    engine.async_unregister_zone("a")
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.async_set_controller("a", _FakeController("a", log))
    await hass.async_block_till_done()
    # The reloaded zone lists no sighting yet, so the bootstrap does not
    # re-stand the owned device — an unrelated reload must not resurrect it.
    assert log == [("a", "create", MAC)]

    # Its next sighting stands it up again (R10).
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC), ("a", "create", MAC)]


async def test_set_controller_attests_seeded_offline_trackers(
    hass: HomeAssistant, engine: PresenceEngine, entity_registry: er.EntityRegistry
) -> None:
    """Controller registration evaluates the seeded merge (§4, bootstrap).

    A registry tracker the first table never lists stands up with its absence
    attested, instead of waiting for a next evaluation that a
    polling-disabled entry never runs.
    """
    entry = MockConfigEntry(domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"})
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry
    )
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.async_publish_zone(coord, _not_listing())
    engine.async_set_controller("a", _FakeController("a", []))
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == STATE_NOT_HOME
    assert verdict.available is True


async def test_seed_updates_ownership_for_transferred_trackers(
    hass: HomeAssistant, engine: PresenceEngine, entity_registry: er.EntityRegistry
) -> None:
    """Seeding re-owns a tracker explicitly transferred to the entry (§11).

    A removal re-parented the tracker to an entry that never loaded, and a
    later consolidation moved its records to this one. The engine must not
    keep the record under its old owner: it would skip the stand-up and the
    tracker would stand as a registry ghost until a sighting or a restart.
    """
    log: list[tuple[str, str, str]] = []
    entry = MockConfigEntry(domain=DOMAIN, entry_id="to", data={CONF_ZONE: "zone.home"})
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry
    )
    _register(engine, "to", "zone.home", W180, "10.0.0.2")
    engine.subscribe(MAC, _Recorder())
    # The removal's fallback re-parented the tracker to an entry that never
    # loaded; the consolidation moved its records here; the engine still
    # names the old owner.
    engine._devices[MAC].owner_entry_id = "from"

    engine.async_set_controller("to", _FakeController("to", log))
    assert log == [("to", "create", MAC)]


async def test_fold_replaces_derived_disable_with_explicit(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """An explicit departing disable replaces the survivor's derived disable.

    The survivor's CONFIG_ENTRY disable is derived from its disabled entry,
    not a choice: the departing device's USER disable replaces it before the
    duplicate is removed, so enabling the survivor's entry does not re-enable
    a device the user disabled (§4, Ownership).
    """
    MockConfigEntry(domain=DOMAIN, entry_id="from").add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, entry_id="to", disabled_by=ConfigEntryDisabler.USER
    ).add_to_hass(hass)
    from_device = device_registry.async_get_or_create(
        config_entry_id="from",
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    to_device = device_registry.async_get_or_create(
        config_entry_id="to",
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY,
    )
    assert to_device.disabled_by == dr.DeviceEntryDisabler.CONFIG_ENTRY

    transfer_client_device(hass, MAC, "from", "to")

    kept = device_registry.async_get(to_device.id)
    assert kept is not None
    assert kept.disabled_by == dr.DeviceEntryDisabler.USER
    assert device_registry.async_get(from_device.id) is None


async def test_fold_does_not_copy_a_derived_device_disable(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A derived departing disable is not a choice and is not copied.

    The departing device is CONFIG_ENTRY-disabled because its entry is
    disabled; the survivor keeps its own enabled state instead of inheriting
    the derived disable (§4, Ownership).
    """
    MockConfigEntry(
        domain=DOMAIN, entry_id="from", disabled_by=ConfigEntryDisabler.USER
    ).add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, entry_id="to").add_to_hass(hass)
    from_device = device_registry.async_get_or_create(
        config_entry_id="from",
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY,
    )
    to_device = device_registry.async_get_or_create(
        config_entry_id="to",
        connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
    )
    assert from_device.disabled_by == dr.DeviceEntryDisabler.CONFIG_ENTRY
    assert to_device.disabled_by is None

    transfer_client_device(hass, MAC, "from", "to")

    kept = device_registry.async_get(to_device.id)
    assert kept is not None
    assert kept.disabled_by is None
    assert device_registry.async_get(from_device.id) is None


async def test_subscribe_delivers_until_age_out(
    hass: HomeAssistant, engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A tracker keeps receiving verdicts while no router sees it (§4, §12)."""
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    recorder = _Recorder()
    unsub = engine.subscribe(MAC, recorder)
    # Bootstrap: the current verdict is delivered at subscription.
    assert recorder.verdicts[0].state is None
    assert recorder.verdicts[0].available is False

    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert recorder.verdicts[-1].state == "Work"

    # Age-out still fires: the verdict moves on with no router in sight.
    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord, _not_listing())
    assert recorder.verdicts[-1].state == STATE_NOT_HOME

    unsub()
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert len(recorder.verdicts) == 3
    assert engine.async_get_verdict(MAC).state == "Work"


async def test_signal_clients_updated_carries_changed_macs(
    hass: HomeAssistant, engine: PresenceEngine
) -> None:
    """An evaluation whose verdicts changed fires the scoped signal (§4)."""
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    events: list[dict] = []

    @callback
    def _record(event: Event) -> None:
        """Record the payload of every fired signal."""
        events.append(event.data)

    # An undecorated listener classifies as an Executor job and would run on
    # a worker thread, racing the asserts below.
    hass.bus.async_listen(SIGNAL_CLIENTS_UPDATED, _record)
    stamp = ClientStamp(dt_util.utcnow(), "phone")
    engine.async_publish_zone(coord, _listing(stamp))
    assert events == [{"clients_updated": [MAC]}]

    # A re-publish that changes no verdict fires nothing.
    engine.async_publish_zone(coord, _listing(stamp))
    assert len(events) == 1


async def test_async_is_connected(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """The device-removal guard reads the live claim (§9, R8)."""
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    assert engine.async_is_connected(MAC) is False

    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert engine.async_is_connected(MAC) is True

    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord, _not_listing())
    assert engine.async_is_connected(MAC) is False


async def test_registration_replays_the_move_to_the_seeing_survivor(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The survivor that last saw the device gets it when it registers (§4).

    The deferred move is directed at controller registration — the entry of
    the most up-to-date reporter owns the tracker — and the later removal
    finds nothing to move.
    """
    entry_x = MockConfigEntry(
        domain=DOMAIN, entry_id="x", data={CONF_ZONE: "zone.work"}
    )
    entry_s = MockConfigEntry(
        domain=DOMAIN, entry_id="s", data={CONF_ZONE: "zone.home"}
    )
    entry_x.add_to_hass(hass)
    entry_s.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_x
    )
    log: list[tuple[str, str, str]] = []
    coord_x = _register(
        engine, "x", "zone.work", W180, "10.0.0.1", _FakeController("x", log)
    )
    coord_s = _register(engine, "s", "zone.home", W180, "10.0.0.2")
    engine.async_publish_zone(coord_x, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("x", "create", MAC)]

    # A newer sighting in the survivor arrives while its platform is not up
    # yet: ownership is not directed, but the survivor's zone is the active one.
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord_s, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("x", "create", MAC)]

    engine.async_set_controller("s", _FakeController("s", log))
    await hass.async_block_till_done()
    # The registration replays the deferred move: "s" holds the most
    # up-to-date sighting, so "x" releases and "s" stands the tracker up,
    # the registry entity following the tracker (§4).
    assert log == [
        ("x", "create", MAC),
        ("x", "release", MAC),
        ("s", "create", MAC),
    ]

    await engine.async_move_trackers_from("x")
    # The removal finds nothing to move: the hand-off already re-parented
    # the registry entity to "s".
    assert log == [
        ("x", "create", MAC),
        ("x", "release", MAC),
        ("s", "create", MAC),
    ]


async def test_move_trackers_any_loaded_survivor_stands_them_up(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
) -> None:
    """With no seeing survivor, any loaded survivor stands the trackers up (§4)."""
    entry_x = MockConfigEntry(
        domain=DOMAIN, entry_id="x", data={CONF_ZONE: "zone.work"}
    )
    entry_s = MockConfigEntry(
        domain=DOMAIN, entry_id="s", data={CONF_ZONE: "zone.home"}
    )
    entry_x.add_to_hass(hass)
    entry_s.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_x
    )
    log: list[tuple[str, str, str]] = []
    coord_x = _register(
        engine, "x", "zone.work", W180, "10.0.0.1", _FakeController("x", log)
    )
    _register(engine, "s", "zone.home", W180, "10.0.0.2", _FakeController("s", log))
    engine.async_publish_zone(coord_x, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    await engine.async_move_trackers_from("x")
    # The survivor never saw the device; it still stands the tracker up, and
    # the entity bootstraps the device's current (absent) verdict.
    assert log == [("x", "create", MAC), ("s", "create", MAC)]


async def test_removal_does_not_resurrect_a_deleted_tracker(
    hass: HomeAssistant, engine: PresenceEngine
) -> None:
    """A tracker the user deleted dies with its removed entry, not recreated."""
    log: list[tuple[str, str, str]] = []
    coord_x = _register(
        engine, "x", "zone.work", W180, "10.0.0.1", _FakeController("x", log)
    )
    _register(engine, "s", "zone.home", W180, "10.0.0.2", _FakeController("s", log))
    engine.async_publish_zone(coord_x, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()
    assert log == [("x", "create", MAC)]

    # No registry record for the MAC under "x" — the user deleted the tracker:
    # the removal moves nothing instead of standing the deleted entity up.
    await engine.async_move_trackers_from("x")
    assert log == [("x", "create", MAC)]


async def test_lapsed_witness_vetoes_despite_stale_complete_flag(
    hass: HomeAssistant, engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A witness that lapsed in real time vetoes through a stale flag (§8).

    The completeness flag is only as fresh as its publish: between the witness
    lapsing and the completeness publication landing, an evaluation must not
    vouch through the old ``complete`` — otherwise a false not_home is stamped
    and sticks until a newer sighting clears it.
    """
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    now = dt_util.utcnow()
    # B's sighting is the newer one, so it is the active claim; A's is older.
    engine.async_publish_zone(
        coord_a, _listing(ClientStamp(now - timedelta(seconds=1), "phone"))
    )
    engine.async_publish_zone(coord_b, _listing(ClientStamp(now, "phone")))
    await hass.async_block_till_done()

    # Both zones drop the device from their view. A stays a live witness;
    # b's witness horizon has already passed, but its flag has not been
    # republished yet — the stale-flag window §8's expiry must cover.
    engine.async_publish_zone(
        coord_a, ClientPresence({}, True, now + timedelta(seconds=300))
    )
    engine.async_publish_zone(
        coord_b, ClientPresence({}, True, now - timedelta(seconds=1))
    )
    await hass.async_block_till_done()

    # The claim has aged out with b no longer listing the device; with b
    # vetoing on its lapsed witness, nothing is attested: unavailable, not
    # a false not_home.
    assert engine.async_get_verdict(MAC).available is False

    # Even after the sighting deadline fires, b still cannot vouch: the
    # lapsed witness keeps vetoing until a newer completeness publication.
    freezer.tick(timedelta(seconds=200))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert engine.async_get_verdict(MAC).available is False


async def test_move_trackers_without_survivor_dies_with_the_entry(
    hass: HomeAssistant, engine: PresenceEngine
) -> None:
    """With no survivor, the removed entry's trackers die with it (§4)."""
    log: list[tuple[str, str, str]] = []
    coord_x = _register(
        engine, "x", "zone.work", W180, "10.0.0.1", _FakeController("x", log)
    )
    _register(engine, "y", "zone.home", W180, "10.0.0.2")  # no controller
    engine.async_publish_zone(coord_x, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    await engine.async_move_trackers_from("x")
    # Nothing was directed; a late-arriving controller stands nothing up.
    engine.async_set_controller("y", _FakeController("y", log))
    await hass.async_block_till_done()
    assert log == [("x", "create", MAC)]


# ---------------------------------------------------------------------------
# The §8 rulings (attestation clearing, recovery, removal, decay)
# ---------------------------------------------------------------------------


async def test_newer_sighting_clears_older_attestation(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A strictly newer sighting clears the prior attestation (§8, Rulings).

    Otherwise an attestation stamped before a roaming gap outlives the
    sighting that superseded it and issues a stale `not_home` in a zone that
    has since gone dark.
    """
    coord_a = _register(engine, "a", "zone.home", W600, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.work", W180, "10.0.0.2")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, "phone")))
    assert engine.async_get_verdict(MAC).state == STATE_HOME

    # The home zone goes quiet; past its 600s window the absence is attested
    # in zone.home.
    freezer.tick(timedelta(seconds=601))
    engine.async_publish_zone(coord_a, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME

    # The device roams to the work zone: the newer sighting is new
    # information and clears the older attestation.
    freezer.tick(timedelta(seconds=9))
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), None)))
    assert engine.async_get_verdict(MAC).state == "Work"

    # The work router then dies. The cleared attestation must not resurface
    # as a stale not_home through the home zone's still-open window: the
    # roaming sighting ages out with the work zone incomplete, so the device
    # is unavailable, not absent.
    freezer.tick(timedelta(seconds=185))
    engine.async_publish_zone(coord_b, _not_listing(complete=False))
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False


async def test_recovered_router_stamps_not_home_without_a_sighting(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """Recovery to `not_home` needs no sighting.

    The fixed router answers once more — even with an empty table — its zone is
    complete again, and the absence rule stamps (§8, Rulings).
    """
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    now = dt_util.utcnow()
    engine.async_publish_zone(coord, _listing(ClientStamp(now, "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"

    # The router dies: its table freezes and keeps listing the device, but
    # the zone can no longer vouch. Grace rides through the death.
    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(
        coord, _listing(ClientStamp(now, "phone"), complete=False)
    )
    assert engine.async_get_verdict(MAC).state == "Work"

    # Past the window with the router still dead: no absence can be attested.
    freezer.tick(timedelta(seconds=190))
    engine.async_publish_zone(
        coord, _listing(ClientStamp(now, "phone"), complete=False)
    )
    assert engine.async_get_verdict(MAC).state is None

    # The router is fixed and answers with an empty table: the zone is
    # complete again and the absence is stamped.
    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_zoneless_attestation_is_sticky_for_the_default_window(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """An attestation with no zone — a never-sighted device — is sticky.

    It is sticky for the fixed default window, not the zone's own (§8, Time
    constants).
    """
    coord = _register(engine, "a", "zone.work", W600, "10.0.0.1")
    engine.subscribe(MAC, _Recorder())  # the device record, empty Seen(D)
    engine.async_publish_zone(coord, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME

    # The zone goes incomplete: no re-stamp, and the zoneless attestation
    # decays at the default 180s — one second past it, not at the zone's 600.
    freezer.tick(timedelta(seconds=181))
    engine.async_publish_zone(coord, _not_listing(complete=False))
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False


async def test_empty_scope_attests_no_absence(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """An empty veto scope vouches for no absence (§8, R4).

    A never-sighted registered device whose last zone withdrew falls to
    unavailable instead of taking a vacuous not_home that would outlive the
    withdrawal: no failure state may invent a verdict.
    """
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    engine.async_publish_zone(coord, _not_listing())
    # The loaded, complete zone attests the never-sighted device's absence.
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME

    # The zone withdraws with the device never sighted: past the default
    # window the attestation decays, and the empty scope attests nothing.
    freezer.tick(timedelta(seconds=181))
    engine.async_unregister_zone("a")
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False


async def test_permanent_removal_attests_absence_for_sighted_devices(
    engine: PresenceEngine,
) -> None:
    """A permanent removal attests absence for the devices its zone sighted (§9).

    The retirement drops the zone from Seen(D); with no zone left loaded the
    removal itself vouches, so the device reports not_home instead of staying
    pinned by a veto that can never be answered.
    """
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.subscribe(MAC, _Recorder())
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"

    engine.async_unregister_zone("a")
    engine.async_forget_entry("a")
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state == STATE_NOT_HOME
    assert verdict.available is True


async def test_resighting_narrows_the_fallback_scope(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """One loaded zone with a dead router pins absence installation-wide.

    It lasts until each device is re-sighted, narrowing its scope back to its
    Seen(D) (§8, Restart behavior).
    """
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    engine.subscribe(MAC, _Recorder())

    # The home router is dead from the start: the never-seen device is
    # judged against every loaded zone and pinned unavailable.
    engine.async_publish_zone(coord_b, _not_listing(complete=False))
    engine.async_publish_zone(coord_a, _not_listing())
    assert engine.async_get_verdict(MAC).state is None

    # The device is re-sighted in the work zone: Seen(D) = {zone.work}, and
    # the dead home router drops out of the scope.
    freezer.tick(timedelta(seconds=10))
    engine.async_publish_zone(coord_a, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"

    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord_a, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_departed_unreferenced_record_is_evicted(
    engine: PresenceEngine,
) -> None:
    """A guest nobody references is reclaimed once it leaves (§8, lifecycle).

    Without the sweep the installation-wide dict grows with every MAC the
    routers ever listed, and only a restart empties it.
    """
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "guest")))
    assert MAC in engine._devices

    # The guest leaves for good: unlisted, unsubscribed, unregistered.
    engine.async_publish_zone(coord, _not_listing())
    assert MAC not in engine._devices


async def test_registered_offline_tracker_keeps_its_record(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A registered tracker's record survives the sweep after the device leaves.

    The record is what attests the absence: evicting it would drop the
    offline tracker's `not_home` to `unavailable` (§8, lifecycle).
    """
    entry = MockConfigEntry(domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"})
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry
    )
    coord = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))

    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord, _not_listing())

    assert MAC in engine._devices
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_evicted_guest_is_reborn_on_a_later_sighting(
    hass: HomeAssistant,
    engine: PresenceEngine,
) -> None:
    """A later sighting recreates an evicted record and stands the tracker up.

    The reborn record walks the cold-memory path a restart walks: no
    in-memory owner, the registry names none, the platform mints the device
    (§8, §4).
    """
    log: list[tuple[str, str, str]] = []
    coord = _register(
        engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log)
    )
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "guest")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]

    # The guest leaves: the unreferenced record is reclaimed.
    engine.async_publish_zone(coord, _not_listing())
    await hass.async_block_till_done()
    assert MAC not in engine._devices

    # It comes back: the reborn record re-claims and re-stands the tracker.
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "guest")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC), ("a", "create", MAC)]
    assert engine.async_get_verdict(MAC).state == "Work"


# ---------------------------------------------------------------------------
# §9 — withdrawal, rebind and removal vs. the Seen(D) veto
# ---------------------------------------------------------------------------


async def test_withdrawn_zone_keeps_its_seen_veto_until_reload(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A withdrawn zone is not complete and stays in Seen(D).

    It keeps its veto until it loads again and answers a poll (§9).
    """
    coord_a = _register(engine, "a", "zone.work", W180, "10.0.0.1")
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    engine.async_publish_zone(coord_a, _listing(ClientStamp(dt_util.utcnow(), "phone")))

    # The work entry stops being loaded: its sightings claim nothing.
    engine.async_unregister_zone("a")
    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord_b, _not_listing())
    # The surviving zone is complete and does not hold the device, but the
    # withdrawn zone's Seen(D) veto blocks the attestation.
    verdict = engine.async_get_verdict(MAC)
    assert verdict.state is None
    assert verdict.available is False

    # The zone loads again and answers: the veto lifts.
    engine.async_register_zone(coord_a, "zone.work", W180)
    engine.async_publish_zone(coord_a, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_withdrawn_zone_does_not_darken_a_surviving_verdict(
    hass: HomeAssistant, engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """No failure state darkens a verdict the surviving zones still stand behind.

    A failed entry contributes nothing: the survivor's fresh sighting claims
    the device, and ownership moves to the survivor's entry without waiting
    for the failed entry to load (§9).
    """
    log: list[tuple[str, str, str]] = []
    coord_a = _register(
        engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log)
    )
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    now = dt_util.utcnow()
    engine.async_publish_zone(coord_a, _listing(ClientStamp(now, "phone")))
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]

    # The work entry stops being loaded: its sightings claim nothing, and
    # the unload itself moves ownership nowhere.
    engine.async_unregister_zone("a")

    # The survivor sights the device: the verdict stands on its sighting,
    # and ownership moves to it — release precedes create.
    freezer.tick(timedelta(seconds=1))
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    verdict = engine.async_get_verdict(MAC)
    assert verdict.available is True
    assert verdict.state == STATE_HOME
    assert verdict.in_zones == ["zone.home"]
    # The withdrawn owner has no live object to release — its platform went
    # with the unload — so the handoff is a bare create on the survivor.
    assert log == [("a", "create", MAC), ("b", "create", MAC)]


async def test_rebinding_an_entry_retires_its_old_zone_from_seen(
    engine: PresenceEngine,
) -> None:
    """A rebind can never load the old zone again.

    Rebinding retires it from Seen(D) at once instead of waiting for a restart
    (§9).
    """
    coord = _FakeCoordinator("e", "10.0.0.1")
    engine.async_register_zone(coord, "zone.work", W180)
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    # The device is home in zone.work, so zone.work is in its Seen(D).
    assert engine.async_get_verdict(MAC).state == "Work"

    # The entry reconfigures to a different zone: the old zone retires from
    # every device's Seen(D) at once.
    engine.async_register_zone(coord, "zone.home", W180)

    # Permanent retirement, not withdrawal: with the new zone complete and
    # the device unlisted, the absence is attested — the retired zone does
    # not veto. (Had zone.work stayed in Seen(D), its withdrawal would keep
    # vetoing and the verdict would fall to unavailable.)
    engine.async_publish_zone(coord, _not_listing())
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


async def test_forget_entry_retires_the_removed_zone_from_seen(
    engine: PresenceEngine, freezer: FrozenDateTimeFactory
) -> None:
    """A removed entry can never load again.

    The removal hook retires its zone from Seen(D) at once (§9), unlike a
    temporary withdrawal.
    """
    coord = _FakeCoordinator("e", "10.0.0.1")
    engine.async_register_zone(coord, "zone.work", W180)
    engine.subscribe(MAC, _Recorder())  # keeps the record referenced (§8)
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    coord_b = _register(engine, "s", "zone.home", W180, "10.0.0.2")

    # Withdrawal alone keeps the veto: the entry may still load again.
    engine.async_unregister_zone("e")
    freezer.tick(timedelta(seconds=200))
    engine.async_publish_zone(coord_b, _not_listing())
    assert engine.async_get_verdict(MAC).state is None

    # The removal retires it for good: the surviving complete zone vouches,
    # so the absence is now attested. (While zone.work stayed in Seen(D), its
    # withdrawal above kept vetoing and the verdict was unavailable.)
    engine.async_forget_entry("e")
    assert engine.async_get_verdict(MAC).state == STATE_NOT_HOME


# ---------------------------------------------------------------------------
# §4 — registry bootstrap and the hand-off's registry surgery
# ---------------------------------------------------------------------------


async def test_registry_bootstrap_seeds_the_merge(
    hass: HomeAssistant, engine: PresenceEngine, entity_registry: er.EntityRegistry
) -> None:
    """A registered tracker absent from every router's first table enters the merge when the entry loads.

    It enters with empty Seen(D), this entry as owner, its entity stood up — so
    the fallback can judge it instead of leaving it unknown (§4, Bootstrapping
    from the registry).
    """
    entry = MockConfigEntry(domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"})
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry
    )
    log: list[tuple[str, str, str]] = []
    coord = _register(
        engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log)
    )
    await hass.async_block_till_done()

    # The stand-up needs no sighting: the registered MAC is known to the
    # engine and directed to its owning entry's controller.
    assert log == [("a", "create", MAC)]
    # With no evidence yet the device is judged unavailable, not unknown.
    assert engine.async_get_verdict(MAC).available is False

    # The first sighting homes it.
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"


async def test_adopt_registry_seeds_post_bootstrap_transfers(
    hass: HomeAssistant, engine: PresenceEngine, entity_registry: er.EntityRegistry
) -> None:
    """A transfer re-parenting trackers into a loaded survivor adopts them (§11).

    The migration repairs run after the survivor has bootstrapped, so without
    adoption the transferred offline MACs would stand as registry ghosts — no
    verdict, no live tracker — until re-sighted or reloaded.
    """
    entry = MockConfigEntry(domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"})
    entry.add_to_hass(hass)
    log: list[tuple[str, str, str]] = []
    coord = _register(
        engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log)
    )
    await hass.async_block_till_done()

    # The bootstrap ran before this record existed — a post-bootstrap registry
    # growth, exactly what a repair transfer re-parents into the survivor.
    entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry
    )

    engine.async_adopt_registry("a")
    await hass.async_block_till_done()

    # The stand-up is directed and the device enters the merge owned by the
    # survivor, judged on the evidence it has instead of standing unknown.
    assert log == [("a", "create", MAC)]
    assert engine._devices[MAC].owner_entry_id == "a"
    assert engine.async_get_verdict(MAC).available is False

    # The first sighting homes it, as for any bootstrapped tracker.
    engine.async_publish_zone(coord, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    assert engine.async_get_verdict(MAC).state == "Work"


async def test_adopt_registry_is_a_noop_while_the_entry_has_no_zone(
    hass: HomeAssistant, engine: PresenceEngine
) -> None:
    """The dedupe pass runs before any entry loads; its bootstrap seeds later.

    Adoption for an entry with no registered zone must neither raise nor
    invent devices (§4, §11).
    """
    log: list[tuple[str, str, str]] = []
    _register(engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log))
    await hass.async_block_till_done()

    engine.async_adopt_registry("b")

    assert engine._devices == {}
    assert log == []


async def test_handoff_reparents_the_registry_entry_before_moving_the_device(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A roam re-parents the registry entry and moves the client device to the new entry.

    The entity ID, the device link and the enablement survive (§4, Ownership).
    The registry entry goes first: moving the device first would cascade-delete
    the entity under the old entry.
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_a, device_id=device.id
    )
    log: list[tuple[str, str, str]] = []
    _register(engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log))
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()
    # The registry bootstrap stands the tracker up at registration.
    assert log == [("a", "create", MAC)]

    # A newer sighting in the other entry moves ownership.
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    assert log == [
        ("a", "create", MAC),
        ("a", "release", MAC),
        ("b", "create", MAC),
    ]
    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None  # the device move did not cascade-delete it
    assert moved.config_entry_id == "b"
    assert moved.device_id == device.id
    assert moved.disabled_by is None
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == "b"


async def test_cold_handoff_moves_the_persisted_device(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A hand-off over cold memory moves the registry's device, not a replacement.

    After a restart — or while the owner entry never loaded to seed its
    records — the engine holds no in-memory owner, yet the registry still
    names one: the device must travel with the tracker instead of being
    orphaned under the cold entry while the platform mints a replacement
    (§4, Ownership).
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_a, device_id=device.id
    )

    log: list[tuple[str, str, str]] = []
    # Entry "a" never registers with the engine: the ownership memory is
    # cold, and only the registry names its tracker.
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()

    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    # The hand-off resolved "a" from the registry: no release — "a" has no
    # live object — and the tracker and its device moved together, the same
    # device re-owned rather than a replacement minted.
    assert log == [("b", "create", MAC)]
    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None
    assert moved.config_entry_id == "b"
    assert moved.device_id == device.id
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == "b"


async def test_cold_handoff_recovers_the_owner_of_a_trackerless_device(
    hass: HomeAssistant,
    engine: PresenceEngine,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A deleted tracker still hands its device over instead of minting a second one.

    The user deleted the tracker's registry entry while entry "a"'s device
    still carries the MAC. Without recovering the owner from the device
    registry, the cold hand-off moves nothing and the reporting entry's
    platform mints a replacement, leaving the original device ID,
    customizations and automations behind (§4, Ownership).
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    # The tracker's registry entry is gone — the user deleted it.

    log: list[tuple[str, str, str]] = []
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()

    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    assert log == [("b", "create", MAC)]
    moved = device_registry.async_get(device.id)
    assert moved is not None
    assert moved.config_entry_id == "b"
    # The original device was re-owned, not duplicated.
    assert (
        len(
            device_registry.async_get_devices(
                connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
            )
        )
        == 1
    )


async def test_cold_handoff_leaves_ambiguous_device_owners_alone(
    hass: HomeAssistant,
    engine: PresenceEngine,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Two ubus entries owning the MAC's devices: no owner can be recovered.

    Legacy duplicates can each hold a device for the same MAC (§11). The
    hand-off must not pick one arbitrarily: both devices stay put while the
    platform stands the entity up under the reporting entry (§4).
    """
    for entry_id in ("a", "a2"):
        MockConfigEntry(
            domain=DOMAIN, entry_id=entry_id, data={CONF_ZONE: "zone.work"}
        ).add_to_hass(hass)
    for owner in ("a", "a2"):
        device_registry.async_get_or_create(
            config_entry_id=owner, connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
        )

    log: list[tuple[str, str, str]] = []
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()

    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    assert log == [("b", "create", MAC)]
    for owner in ("a", "a2"):
        kept = device_registry.async_get_devices(
            connections={(dr.CONNECTION_NETWORK_MAC, MAC)}, config_entry_id=owner
        )
        assert len(kept) == 1


async def test_cold_handoff_does_not_take_over_a_foreign_device(
    hass: HomeAssistant,
    engine: PresenceEngine,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A MAC device owned by another integration's entry is not ours to move.

    The owner recovery only reaches ubus entries: taking another integration's
    device would steal it from that integration (§4, Ownership).
    """
    MockConfigEntry(domain="light", entry_id="foreign").add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    ).add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id="foreign", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )

    log: list[tuple[str, str, str]] = []
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()

    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    assert log == [("b", "create", MAC)]
    kept = device_registry.async_get(device.id)
    assert kept is not None
    assert kept.config_entry_id == "foreign"


async def test_registration_replays_a_cold_owner_handoff(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A sighting before the platform registers replays through the hand-off.

    B's first sighting arrives while B's controller is still absent, so the
    ownership move is skipped; when the controller registers, the replay
    resolves the persisted owner from the registry and the device travels
    with the tracker instead of a replacement being minted (§4).
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_a, device_id=device.id
    )

    # Entry "b" registers without its controller: the platform comes up
    # after the coordinator's first publication.
    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    await hass.async_block_till_done()
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    log: list[tuple[str, str, str]] = []
    engine.async_set_controller("b", _FakeController("b", log))
    await hass.async_block_till_done()

    # The replay resolved "a" from the registry: no release — "a" has no
    # live object — and the tracker and its device moved together, the same
    # device re-owned rather than a replacement minted.
    assert log == [("b", "create", MAC)]
    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None
    assert moved.config_entry_id == "b"
    assert moved.device_id == device.id
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == "b"


async def test_registration_replays_an_unloaded_owner_handoff(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A replayed move from an unloaded owner transfers without a release.

    The owner seeded the record and then unloaded, so its zone is gone from
    the engine while the registry still names it: the replay releases
    nothing and moves the tracker and its device to the reporting entry (§4).
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_a, device_id=device.id
    )

    log_a: list[tuple[str, str, str]] = []
    _register(engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log_a))
    await hass.async_block_till_done()
    # The owner unloads: its zone withdraws and its tracker went
    # unavailable, but the record still names it as owner.
    engine.async_unregister_zone("a")
    await hass.async_block_till_done()

    coord_b = _register(engine, "b", "zone.home", W180, "10.0.0.2")
    await hass.async_block_till_done()
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    log_b: list[tuple[str, str, str]] = []
    engine.async_set_controller("b", _FakeController("b", log_b))
    await hass.async_block_till_done()

    # "a" stood its tracker up at its own registration and the replay
    # released nothing — its zone is gone — while the tracker and its
    # device moved together, re-owned rather than replaced.
    assert log_a == [("a", "create", MAC)]
    assert log_b == [("b", "create", MAC)]
    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None
    assert moved.config_entry_id == "b"
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == "b"


async def test_handoff_reconciles_a_same_mac_device_the_target_owns(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """When the target entry already owns a device for the MAC, the hand-off folds the departing device's links and user settings into it.

    It removes the duplicate — transferring would collide (§4, Ownership; §11).
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    area = area_registry.async_create("Area A")
    label_a = label_registry.async_create("Lab A")
    label_b = label_registry.async_create("Lab B")
    departing = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    device_registry.async_update_device(
        departing.id,
        name_by_user="Phone (renamed)",
        area_id=area.id,
        labels={label_a.label_id},
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_a, device_id=departing.id
    )
    surviving = device_registry.async_get_or_create(
        config_entry_id="b", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    device_registry.async_update_device(surviving.id, labels={label_b.label_id})
    log: list[tuple[str, str, str]] = []
    _register(engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log))
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()
    assert log == [("a", "create", MAC)]  # entry "b" has no registry tracker

    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    assert log == [
        ("a", "create", MAC),
        ("a", "release", MAC),
        ("b", "create", MAC),
    ]
    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None
    assert moved.config_entry_id == "b"
    assert moved.device_id == surviving.id
    # The duplicate is gone; the survivor carries its links and settings.
    assert device_registry.async_get(departing.id) is None
    folded = device_registry.async_get(surviving.id)
    assert folded is not None
    assert folded.name_by_user == "Phone (renamed)"
    assert folded.area_id == area.id
    assert folded.labels == {label_a.label_id, label_b.label_id}


async def test_handoff_preserves_the_departing_device_user_disable(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A user-disabled departing device carries its disable into the reconcile.

    When the target entry already owns an enabled device for the MAC, the
    fold must not drop the user's disable: the surviving device is disabled
    before the tracker's link changes, so the user's choice survives the
    re-link instead of being cleared (§4, Ownership).
    """
    entry_a = MockConfigEntry(
        domain=DOMAIN, entry_id="a", data={CONF_ZONE: "zone.work"}
    )
    entry_b = MockConfigEntry(
        domain=DOMAIN, entry_id="b", data={CONF_ZONE: "zone.home"}
    )
    entry_a.add_to_hass(hass)
    entry_b.add_to_hass(hass)
    departing = device_registry.async_get_or_create(
        config_entry_id="a", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    device_registry.async_update_device(
        departing.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=entry_a, device_id=departing.id
    )
    surviving = device_registry.async_get_or_create(
        config_entry_id="b", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    log: list[tuple[str, str, str]] = []
    _register(engine, "a", "zone.work", W180, "10.0.0.1", _FakeController("a", log))
    coord_b = _register(
        engine, "b", "zone.home", W180, "10.0.0.2", _FakeController("b", log)
    )
    await hass.async_block_till_done()

    # A newer sighting in the other entry moves ownership: the departing
    # device is user-disabled, the surviving one is enabled.
    engine.async_publish_zone(coord_b, _listing(ClientStamp(dt_util.utcnow(), "phone")))
    await hass.async_block_till_done()

    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None
    assert moved.config_entry_id == "b"
    assert moved.device_id == surviving.id
    assert device_registry.async_get(departing.id) is None
    carried = device_registry.async_get(surviving.id)
    assert carried is not None
    assert carried.disabled_by is dr.DeviceEntryDisabler.USER


async def test_move_trackers_falls_back_to_an_unloaded_configured_entry(
    hass: HomeAssistant,
    engine: PresenceEngine,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Records survive when every other entry is temporarily unloaded (§4).

    Removing an entry while the only other configured entry is disabled (or
    in setup error) reparents its registry records to that entry instead of
    letting the removal's purge delete them: the IDs and user settings stay
    dormant until the entry loads and seeds the merge from its registry.
    """
    departing = MockConfigEntry(
        domain=DOMAIN, entry_id="departing", data={CONF_ZONE: "zone.work"}
    )
    departing.add_to_hass(hass)
    fallback = MockConfigEntry(
        domain=DOMAIN,
        entry_id="fallback",
        data={CONF_ZONE: "zone.home"},
        disabled_by=ConfigEntryDisabler.USER,
    )
    fallback.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id="departing", connections={(dr.CONNECTION_NETWORK_MAC, MAC)}
    )
    entity = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, MAC, config_entry=departing, device_id=device.id
    )

    await engine.async_move_trackers_from("departing")

    moved = entity_registry.async_get(entity.entity_id)
    assert moved is not None
    assert moved.config_entry_id == "fallback"
    moved_device = device_registry.async_get(device.id)
    assert moved_device is not None
    assert moved_device.config_entry_id == "fallback"
