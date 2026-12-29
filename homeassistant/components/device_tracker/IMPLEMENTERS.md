# Implementers — how an integration uses the presence module

**Status.** Draft companion to `PRESENCE_DESIGN.md`. The API described here is **not in
Core yet** — this document narrates the target integration contract so integrators can
build against it; where the design remains open it says so (§11). Names (settled,
`PRESENCE_DESIGN.md` §10): the class is
`MergedPresence`, the module `device_tracker/merged_presence.py`.

The rule this document exists to enforce: **you own collecting evidence, the module owns
deciding presence.** Polling, authentication, discovery, your `consider_home` schema and
your entity identity stay exactly as they are. The grace check, the state decision, the
zone aggregation and the provenance bookkeeping move to the module — and you must not
re-implement them beside it.

---

## 1. The contract at a glance

```mermaid
flowchart TD
  subgraph LIFE["Entity lifecycle — the config entry owns this, not the module"]
    CE["config entry setup"] --> CREATE["create the device + tracker entity<br/>a PresenceScannerEntity subclass"]
    CREATE --> SUB["the entity subscribes to MergedPresence<br/>for its tracked_device_id"]
  end
  subgraph POLL["Poll round — the integration collects its own evidence"]
    P["poll the sightseer<br/>a DataUpdateCoordinator round, or a bespoke scan loop"] --> RES{"round succeeded?"}
    RES -->|yes| PUB["publish entry / zone / sightseer / at / window / sightings"]
    RES -->|no| FAIL["failure entry / zone / sightseer"]
  end
  subgraph MOD["MergedPresence — decides presence, and owns the clock"]
    DECIDE["record the sightings, re-adjudicate,<br/>build a verdict per changed device"]
    TIMER["its own one-shot timer fires when a<br/>sighting ages out of its window"]
  end
  subgraph REN["Deliver + render — module to entity, then Core writes"]
    CB["fire the subscriber callback<br/>_handle_verdict verdict"]
    STORE["the entity stores the verdict and calls<br/>async_write_ha_state"]
    CALC["Core reads available / state and assembles<br/>state_attributes — @final base + _dynamic_attributes()"]
    SM["the state machine writes the new state and<br/>stamps last_changed / last_updated / last_reported"]
  end
  SUB -.->|awaits verdicts| CB
  PUB --> DECIDE
  FAIL --> DECIDE
  TIMER -.->|age-out| DECIDE
  DECIDE --> CB
  CB --> STORE
  STORE --> CALC
  CALC --> SM
  SM --> DONE(["the entity now has its new state + attributes"])
```

Five rules of the road:

1. Call `publish` **once per successful poll round**, after the round completes.
2. Call `failure` when a poll round **fails** — it saw nothing, so it carries no devices.
3. **Never adjudicate yourself**: no `consider_home` comparisons, no deciding
   `home`/`not_home`/`unavailable`, no per-device expiry math.
4. **One module per integration**, in `hass.data[<domain>]`.
5. Every publish names **entry, sightseer, timestamp, window, sightings** — plus **zone**
   when the integration is zone-aware (omit it when zone-less, §2). The module aggregates a
   zone from the latest report of *each* of its sightseers, so one sightseer's view is never
   mistaken for the zone's.

---

## 2. Setup — once per integration

```python
presence = MergedPresence(
    hass,
    on_tracked_device_transfer=...,  # a potential transfer — hint; you decide
    is_referenced=...,  # your eviction predicate
)
hass.data[DOMAIN]["presence"] = presence
```

**Zone handling is optional — most integrations skip it.** There is no zone to register:
a sightseer's zone is whatever its `publish` names. Publish without a `zone_id` (§3.1) and
the integration is *zone-less* — the module adjudicates presence but names no zone, and each
`PresenceScannerEntity` renders its users' per-entity zone choice itself (§5, §7). Only
integrations that adjudicate presence per zone — several routers serving named zones —
publish with a `zone_id` on every call.

The two callbacks are the **only** calls the module makes into you; the table is a quick
reference, and each is detailed below.

| Seam | You do |
|---|---|
| `on_tracked_device_transfer(transfer)` | `transfer.new_config_entry_id` is the config entry now reporting the device (`None` = release); fires when a different entry reports — resolve the current owner from your entity registry, then create / re-parent / no-op / release |
| `is_referenced(tracked_device_id) -> bool` | your half of eviction — a record drops only when no sighting is still fresh (all lapsed) **and** unsubscribed (the module's conditions) **and** you return `False` (your half: registry entry, hand-off in flight) |

### `on_tracked_device_transfer(transfer: TrackedDeviceTransfer)`

**Arguments.** One frozen dataclass, `TrackedDeviceTransfer` — two named fields, no
unpacking. `transfer.tracked_device_id` is the device — the opaque string you publish with.
`transfer.new_config_entry_id` is the **config-entry id** now reporting the device — the same `entry_id` you
publish with — or `None` when withdraw/forget left it reported by no entry
(release). It is not an entity id, device-registry id, or `tracked_device_id`. There is no
`old`: the module does not tell you the previous entry, because your **entity registry is the
owner of record** — you resolve the current owner there, not from a callback argument.

**When it fires.** When a *different* entry reports the device than the one the module last
retained for it. The module keeps that retained entry internally, so you get one event per
*change*, never one per re-evaluation — and a departure and a return by the same entry fire
nothing. Release (`new_config_entry_id=None`) fires only when a withdraw/forget leaves the device reported by
no entry, never on expiry or omission.
The registry shows entity ownership, not evidence freshness, and only the module adjudicates
cross-entry claims — so `None` is an orphan signal you cannot derive yourself: it frees
ownership bookkeeping and resolves pending hand-offs, whereas silence means a surviving entry
absorbed the device.

**What it means.** A hint, not a command: the device is now reported by `transfer.new_config_entry_id`
(or by no entry, `transfer.new_config_entry_id=None`). The module reports that fact; it never touches your entity or device
registry, and cannot see registry state, hand-offs, or which entries are loaded. Whether to
act is yours, and *where the entity is now* is something only your registry knows.

**What you must do.** On every callback, resolve the entity's **current owner from the
entity registry** — look it up by `transfer.tracked_device_id` (your tracker's `unique_id`),
never assume it from the callback. Then act on `transfer.new_config_entry_id`:

1. **`transfer.new_config_entry_id=None`** → release: drop the record, or keep it per your registry policy.
2. **entity absent everywhere** → create it under `transfer.new_config_entry_id` (`async_add_entities`). The
   module is RAM-only and cannot see your registries, so *absence here means absent in the
   registry*, not 'the module has never seen this device' — after a restart it fires with
   `transfer.new_config_entry_id` for a device whose entity may already exist, so this branch must genuinely
   check.
3. **entity under another entry** → re-parent (transfer) it to `transfer.new_config_entry_id` (ubus:
   `transfer_client_device`); do **not** `async_add_entities` a duplicate.
4. **entity already under `transfer.new_config_entry_id`** → no-op.

Never call `async_add_entities` unconditionally on `transfer.new_config_entry_id`: the entity may already
exist under `transfer.new_config_entry_id` or another entry. You may decline, or park your entities in their
original entry and ignore the callback entirely.

**Edge cases.** Declining does not re-fire — the module fires on the *reported entry*
changing, not on you agreeing. The entity registry is the owner of record: your registry and
the module's retained entry can disagree (you declined, or your rules differ), and the
registry wins on your side — so read the registry for the current owner, never
`reporter.config_entry_id` (which is the fresh claim, `None` while the device is away) and
never a callback argument. ubus declines when the target entry is not loaded, or when a
re-spot changes no sighting (`_direct_ownership`, `engine.py:897-927`).

```python
def _on_tracked_device_transfer(self, transfer: TrackedDeviceTransfer) -> None:
    device_id = transfer.tracked_device_id  # local shorthand for this example
    if (
        transfer.new_config_entry_id is None
    ):  # withdraw/forget left it unreported — release
        self._release(device_id)
        return
    owner = self._registry_owner(
        device_id
    )  # resolve the CURRENT owner from the registry
    if owner is None:  # absent everywhere — create under transfer.new_config_entry_id
        self._create(transfer.new_config_entry_id, device_id)
    elif (
        owner != transfer.new_config_entry_id
    ):  # under another entry — re-parent, never duplicate
        self._reparent(
            device_id, transfer.new_config_entry_id
        )  # ubus: transfer_client_device
    # owner == transfer.new_config_entry_id — already there, no-op
```

### `is_referenced(tracked_device_id) -> bool`

**When it's consulted.** At each re-evaluation, for a record the module is considering evicting.

**What it means.** Your half of the eviction predicate. Return `True` to keep the record,
`False` to allow it to be dropped.

**What you do.** Return whether the device is still referenced by *your* state — typically: an
entity-registry entry exists, or a hand-off is in flight.

**Edge cases.** A record is dropped only when all three hold: no sighting of it is still fresh
(every sighting lapsed — a newer short-window sighting lapsing does not drop a device an older
long-window one still holds home), it has no subscriber (both the module's — only it can see
them), and your `is_referenced` returns `False`. A lapsed, unsubscribed record you still
reference survives. Express
hand-off-in-flight yourself (the module cannot see it): return `True` while a hand-off is
pending.

```python
def _is_referenced(self, device_id: str) -> bool:
    return self._owns_registry_entry(device_id) or self._handoff_in_flight(device_id)
```

**The constructor is pinned in `PRESENCE_DESIGN.md` §6.2** — `hass` plus these two keyword
seams; the example above matches it.

---

## 3. Per poll — the two recurring calls

### 3.1 `publish` — after each successful poll

```python
presence.publish(
    entry_id=self._entry_id,
    zone_id=self._zone_id,  # omit (or pass None) when zone-less (§2)
    sightseer=self._router_id,  # opaque id — by convention the address; must be stable
    at=dt_util.utcnow(),  # ONE tz-aware UTC timestamp: the end of the poll
    window=self._consider_home,  # your effective consider_home, as timedelta
    sightings=[
        Sighting(tracked_device_id=mac, attributes={"host_name": hostname}),
        ...,
    ],
)
```

| Field | What you pass | What the module does with it |
|---|---|---|
| `entry_id`, `zone_id` | which config entry; and which zone — pass `None`, or omit, when zone-less (§2) | routes the report into the zone's view, or the zone-less view when `None` |
| `sightseer` | an **opaque** string whose meaning only you know — by convention the address of what saw (ubus: router host/port/url); it must be **stable**: the same string across every publish and failure from that sightseer | tells routers apart within the zone; the failure signal names it |
| `at` | the end-of-poll timestamp — one per round, not per device | stamps every sighting in the round |
| `window` | your effective `consider_home` as a `timedelta` — computed exactly the way your schema computes it today — or `PERSISTENT` when polling is disabled | applied **verbatim**: no re-validation, no floor, no ceiling (§6.3 of the design doc) |
| `sightings` | only the devices you saw this round, each with optional JSON-serializable `attributes` (host_name, last_time_reachable, …) — carried and rendered by the module, never interpreted | each becomes a sighting valid until `at + window` (polling-enabled) or until the next report (persistent); its attributes ride the verdict until a newer sighting supersedes them |

**The value you hand `publish` is your declaration — make it one the rule can honor.** The
module applies it verbatim and promises nothing about a value it never interprets. A zero
window never becomes fresh (a sighting is valid until `at + 0`), so a device published with
zero resolves `unavailable` even in the round that saw it — an integration whose behavior
depends on a zero window (FRITZ!Box reads `consider_home=0` as "the router's current report
is the connection state") either does not adopt or keeps its schema and changes the value it
passes at publish time. A window shorter than your poll interval is honored as declared —
the sighting lapses between rounds — and if that is not what you want, raise the value you
pass. The stored option, the schema and the validation stay yours in every case.

**A changed window takes effect from the next `publish`** — each sighting is judged by the
deadline computed when it was stamped, so already-recorded sightings keep theirs; there is
no separate live-apply call to make.

**Omission is safe, and mode decides what it means.** In polling-enabled mode an omitted
device stays home until its last sighting expires — the window absorbs the gap, so you do
*not* signal absence by omission. In persistent mode (`PERSISTENT`) a fresh report omitting
a device *is* the absence signal — but only after per-zone aggregation: another router in
the same zone still listing it keeps it home (§5).

**A completed round that saw nothing is still a successful `publish`** — pass `sightings=[]`.
Absence of devices is a measurement, not a broken poll; `failure` is reserved for a poll that
could not collect the measurement at all (§3.2), and ping's no-reply round is the canonical
empty publish (`ping/helpers.py:78-82`: "No replies is still a measurement"). The distinction
decides the verdict: a healthy sightseer's empty publish after a device's last sighting
vouches for its absence — `not_home` at expiry — while `failure` marks the sightseer unhealthy
and resolves the device `unavailable` instead.

### 3.2 `failure` — when a poll fails

```python
presence.failure(
    entry_id=self._entry_id, zone_id=self._zone_id, sightseer=self._router_id
)
```

No devices: a failed poll saw nothing. The effect is that the sightseer is marked
**unhealthy**, read at evaluation time: a seer that failed after its last publish is
unhealthy now, and its earlier omissions vouch for nothing however healthy it was when it
made them. In polling-enabled mode that health is consumed at expiry, per device across the
zone: when a device's last fresh sighting expires, let `L` be the device's latest sighting
time in the zone. The device resolves `not_home` if any *healthy* sightseer of the zone has
published successfully for the zone at an `at` strictly after `L` **and has itself recorded a
sighting of the device** — such a publish necessarily omitted the device, so the seer looked
after the last evidence it was present and did not see it, which vouches for the absence; a
seer that never recorded the device has no view of it, so its omission vouches for nothing.
Otherwise `unavailable` (no source vouches). A silent source vouches for nothing, and a seer that stopped publishing before `L`
cannot vouch for the absence as of `L` either. The next successful `publish` from it clears
the mark. In persistent mode nothing consumes the health mark and no timer expires, so
`failure` has no observable effect — call it for uniformity; the last successful report
stands on its own, which is also what makes a failed *manual* poll
(`homeassistant.update_entity`) harmless.

### 3.3 Choosing your mode

| Your polling | `window` you pass | Presence is | Timer |
|---|---|---|---|
| Enabled | your `consider_home` as `timedelta` | **time-governed**: home while any sightseer's sighting is within the window | the module arms its own (§6) |
| Disabled | `PERSISTENT` | **report-governed**: home while any sightseer's latest report lists it | nothing to arm |

Your polling schedule, interval and retry behavior are entirely yours — the module never
sees an interval.

**Mixing modes.** Mode is per publish, not per zone: entries sharing a zone may run
different modes, and the zone is the union either way — a device is home while any sightseer
vouches, a timed one through a fresh sighting, a persistent one through its latest report
listing it. The module arms its timer only from timed deadlines. When your polling option
flips for a sightseer, the first publish in the new mode supersedes that sightseer's earlier
evidence wholesale (§6.1 of the design doc): a timed sighting outstanding at the flip stops
vouching, so an omitting report after a flip to `PERSISTENT` resolves absence at once rather
than waiting out a dropped deadline; a standing persistent report is likewise replaced by
the first timed publish, so no deadline-free sighting outlives its regime.

### 3.4 Where the poll round comes from

The module is agnostic to how you collect evidence — it only ever sees `publish`/`failure`.
Two shapes exist in-tree today:

- **A `DataUpdateCoordinator` round.** ping, fritz, netgear, unifi, tplink_omada, mikrotik and
  vodafone_station already poll through a coordinator, often shared with their sensors. Call
  `publish`/`failure` from the round — inside `_async_update_data`, or from a coordinator
  listener; the listener shape carries two obligations, below.
- **A bespoke scan loop.** nmap_tracker, asuswrt and keenetic_ndms2 have no coordinator;
  they scan on their own schedule. Call `publish`/`failure` from the scan.

Adopting on a coordinator-driven integration changes what the coordinator feeds, not whether it
polls — with one obligation. The coordinator refreshes periodically only while it has a
listener: the first `async_add_listener` arms the interval (`update_coordinator.py:225-231`),
and each completed refresh reschedules the next only while listeners remain (`:665-666`). Your
tracker entity stops being a `CoordinatorEntity` and becomes a `PresenceScannerEntity` that
renders verdicts by `subscribe`, and the manual grace comparison it used to do disappears into
the module — but a `CoordinatorEntity`'s listener dies with the entity (`:898-905`), so an
integration whose tracker was its only listener loses its polling loop. Keep one alive:
register an entry-scoped listener with unload cleanup,
`entry.async_on_unload(coordinator.async_add_listener(...))`.

Feed the module from that listener or from inside `_async_update_data`. The default
`always_update=True` notifies listeners on every completed refresh; a coordinator built with
`always_update=False` notifies only when the data changed (`:673-678`), so a listener-fed
publish on such a coordinator silently skips unchanged successful polls — publish inside
`_async_update_data` there, which runs on every poll. Otherwise the polling role is untouched —
it still owns the interval and runs the round; only its output re-points, from "the tracker
entity's data source" to "the module's evidence feed." Other platforms sharing the coordinator
(your sensors) keep reading `coordinator.data` unchanged, and their entities' listeners hold
the loop open too. The module never sees the interval; the coordinator never sees the module.

---

## 4. What you stop writing

Adopting the module retires, per integration:

- the grace check — every `now - last_seen < window` comparison and its state-machine glue;
- the state decision — `home` / `not_home` / `unavailable` falls out of the verdict;
- `in_zones` maintenance, the `reporter` provenance attribute, and per-sighting attribute
  rendering (a fritz-style `last_time_reachable`) — the verdict carries all of it;
- expiry bookkeeping — the module computes deadlines and arms its own timer; you never touch a clock.

**You also stop *calling* for state.** `PresenceScannerEntity` writes the entity whenever
the module delivers a changed verdict — you never write presence state by hand (§7). The module owns the expiry
clock (§6); your polling and your zone-watching stay yours. What remains is exactly the trigger
calls, and they are all you make:

- `publish` / `failure` after each poll round — your one call per round, replacing the old
  state write;
- `reevaluate()` on a zone rename (§8) — the module watches no zone entities;
- `async_update` — serves `homeassistant.update_entity` by requesting a fresh poll.

Everything between those calls and the entity's state is the module and
`PresenceScannerEntity`.

You keep: your poll loop and its failures; your options schema, default and floor; entity
identity (`unique_id`, device info, naming); `async_update`; and the decision of *when* to
poll.

---

## 5. Zone shapes — single-target to multi-router

The module aggregates **per zone, across sightseers**. A device is home while *any* sightseer
of the zone vouches for it, and leaves home only when none does. You get this for free as
long as you:

- give each router its own **stable** `sightseer` id;
- publish each router's round **separately** — never merge rounds before publishing;
- call `failure` **per router**, not per entry.

Worked example, persistent mode, two routers in one zone: R1 reports `{A, B, C}`, R2
reports `{B, C}` → all three are home (zone view is the union). R1's next report drops `A`
while R2 still reports `{B, C}` → `A` is `not_home` immediately: no router in the zone
lists it. Had R2 still listed `A`, `A` stays home — that is the roaming case, and the module
handles it without you writing anything.

### The single-target case (ping-style)

The degenerate case is the normal case for single-target scanners — no zone, one
sightseer, finite window. It is also the module's default shape and the one that asks
the least of you: ping has no zone config, so it does no zone handling at all.

- the integration is zone-less (§2) — no zone is named;
- each probe round calls `publish` with `sightseer` set to the integration's own stable id
  (any stable string works — it just must not change between rounds), `window` set to the
  integration's `consider_home`, and the target listed in `sightings` when the probe got a
  reply — and no `zone_id` (omit it, or pass `None`). A completed round with no reply is a
  valid empty measurement — `publish` it with the target omitted, never `failure` (§3.1);
- `failure` is for a round that could not collect the measurement at all — the update
  raised, the target could not be resolved;
- the module arms its own expiry timer — you arm nothing, as in any polling-enabled
  integration (§6).

Zone attribution happens at the entity, not here: the module's verdict says `STATE_HOME`
(present) and names no zone, and `PresenceScannerEntity` renders it as the tracker's own
`associated_zone` option's friendly name — or `STATE_HOME` when that option *is* the home
zone (§7). So a user who assigned the tracker to a different zone keeps seeing that zone,
and no migration of zone options is needed because none is retired. The target stays home
until the window elapses without a sighting, then `not_home` — or `unavailable` while its
sightseer is unhealthy, since an unhealthy sightseer vouches for nothing (§3.2). An ordinary
departure is the first case: no reply is absence, not a broken probe. That is legacy
platform-level `consider_home`, produced by the same engine as the two-router case above; no
ubus concept (routers, subentries, completeness) is imported.

---

## 6. Time and timers — the module owns the clock

Verdicts must change with no new data: a sighting ages out of its window. The module records
each sighting's absolute deadline and **arms its own one-shot timer** at the earliest; when it
fires the module re-adjudicates, delivers the changed verdicts to the entities' subscriptions,
and re-arms. You never arm a timer, never re-arm one, and never hear a deadline change —
`earliest_deadline` exists only so tests can read the deadline. Fire-time and arrival-time
evaluation run the
same lapse code, so the timer and the event paths cannot drift apart. **Persistent mode arms no
timer** — nothing expires on the clock; its verdicts move only on a new `publish` or `failure`.

---

## 7. Rendering the verdict — `PresenceScannerEntity`

Subclass it instead of wiring state by hand:

```python
class MyTrackerEntity(PresenceScannerEntity):
    """State, in_zones, reporter and availability come from the verdict."""
```

`PresenceScannerEntity` gives you: `state`, `in_zones`, the `reporter` attribute (a nested
dict — the record verbatim, wire format in `PRESENCE_DESIGN.md` §6.5), availability, and
the verdict's `attributes` rendered onto the entity (last_time_reachable, whatever you tied
to the sighting). It assumes nothing about your device mapping — MAC-keyed for ubus, scan
target for a ping-style integration, adapter for Bluetooth. Device naming stays yours —
`PresenceScannerEntity` writes no name — but identity is verdict-driven, not hand-wired: an
`ip` or `host_name` key in the verdict's attributes overwrites the entity's
`_attr_ip_address` / `_attr_hostname` (`PRESENCE_DESIGN.md` §6.4) — the inherited cached
properties pick up the write automatically, so you don't override the `hostname` property
the way ubus's current subclass does; the base's fallback naming follows the verdict.

**Zone-less entities render their own zone.** If your integration publishes no `zone_id` (§2),
the verdict names none: `state` is `STATE_HOME`/`STATE_NOT_HOME` and `in_zones` is empty.
`PresenceScannerEntity` still renders correctly — it drives `is_connected` from the verdict
and lets the base's existing option-based machinery (`entity.py:512-556`) render `state` and
`in_zones` from the entity's own `associated_zone` option. So `STATE_HOME` presents as the
configured zone's friendly name — or stays `STATE_HOME` when the configured zone *is* the
home zone — and a user's per-entity zone choice is honored with zero zone work from you.
This is the default path, and the one a ping-style integration takes. Zone-aware entities —
the ones that publish a `zone_id` — instead render `verdict.state` / `verdict.in_zones`
verbatim, and the per-entity option stays inert.

**Nobody writes the verdict surface by hand.** `PresenceScannerEntity` subscribes in
`async_added_to_hass` and its verdict callback writes the entity each time the module
delivers a changed verdict;
`subscribe` bootstraps, so the initial state is reported at add time with nothing from you.
Before subscribing, during `async_prepare_to_add_to_hass`, the base fetches the current
verdict — a side-effect-free read that writes no state — and copies `ip` / `host_name`
onto the entity, because Core's scanner preparation reads them for fallback device naming
and connected-device registration (`PRESENCE_DESIGN.md` §6.4). A device with no record
fetches an `unavailable` verdict and degrades to registry-or-MAC naming, as it should.
On removal the base unwinds itself: the `subscribe` unsubscribler is registered with
`async_on_remove`, so it runs on entry reload and even on an aborted add — no lifecycle
override for you to write, the module never calls a removed entity's callback, and the
record's "no subscriber" eviction condition is not blocked (§6.4).
You never set `state`, `in_zones`, `reporter`, availability or the sighting attributes,
and never call `async_write_ha_state` or a schedule-update for them. The module's API is device-keyed
throughout — it holds no entity reference and only calls subscriber callbacks.

What stays with you: `unique_id` / device-info mapping, entity creation, `async_update`,
and naming.

`presence.get_verdict(tracked_device_id)` returns the current `PresenceVerdict`
side-effect free — for deciding whether to poll, guarding a script, or any read outside
the verdict callback; the base itself uses it for the preparation-time fetch above.

**Settled:** the `_dynamic_attributes()` assembly contract is fixed
(`PRESENCE_DESIGN.md` §6.4) — the base consults it **before** the
`super().state_attributes` fold and the `is_connected` early return, merging its dict in
place of the static `associated_zone` derivation; base-rendered keys (`source_type`,
`battery_level`) win where the base has a value, `in_zones` is verdict-owned for zone-aware
entities (zone-less ones render it from the entity's option, above). Enforcement
ships with it: an `__init_subclass__` warning flags any subclass outside
`homeassistant.components` that defines `_dynamic_attributes()` (`entity.py:92-113` pattern).

---

## 8. Lifecycle

- **Entry reload / unload** → `withdraw_entry(entry_id)`: the entry's sightseers retire;
  their devices fall back to the remaining sightseers of the zone — a zone shared with
  another entry survives — or to `not_home`/`unavailable` if none remain.
- **One sightseer removed (a router sub-entry under a live entry)** →
  `withdraw_sightseer(entry_id, sightseer)`: that sightseer's reports and anchors go; the
  entry's other sightseers and their evidence stand; affected devices
  re-evaluate against the survivors. `withdraw_entry` cannot serve this case — it would
  discard the survivors' evidence too — and doing nothing is worse in persistent mode: the
  removed sightseer's last report stands forever, holding its devices home. A re-added
  router needs nothing: its next `publish` re-establishes it.

  **When to call it:** the moment the integration learns a sightseer will never publish
  again under its id — the config entry's sub-entry for that router is deleted, its scanner
  is disabled, or the integration otherwise drops it. Call it in the same config-update
  path that removes the sightseer, not on a later poll. **When not to call it:** a
  sightseer that is merely unreachable or failing still exists — do not withdraw it. Its
  devices then age honestly: sightings expire through the module's timer and the tie-break
  decides (polling-enabled), or the last report stands and a returning router simply
  publishes again (persistent). Withdrawing on silence discards a reporter that may yet
  report again — the same evidence loss `withdraw_entry` causes, one sightseer at a time.
- **Entry removed for good** → `forget_entry(entry_id)`.
- **Zone renamed** → verdicts embed the zone's friendly name, and the module watches nothing:
  listen for zone-entity changes yourself and call `presence.reevaluate()` (ubus does this with
  a zone-entity bus listener and a per-entry zone tracker).
- **Restart** → the module is RAM-only; every sightseer is re-established by its next
  `publish`, zones included — nothing to re-register.
  Reconcile your known-device entities from the registries yourself — the module seeds nothing
  and renders `unavailable` for a device it holds no sighting of until a `publish` lists it.

---

## 9. Misuse patterns — the ones that will bite

1. **Pre-filtering sightings by `consider_home`.** Pass everything you saw this round. The
   window is applied by the module at stamp time; if you filter, you are adjudicating.
2. **Per-device timestamps.** `at` is one end-of-poll timestamp per round. Do not stamp
   devices individually.
3. **Merging routers before publishing.** One `publish` per sightseer per round, or the
   module cannot aggregate per zone, attribute failures, or render roaming correctly.
4. **Using `failure` for partial success.** A round that saw devices and succeeded is a
   `publish`. `failure` is for polls that saw nothing *because they failed*.
5. **Signalling absence by omission in polling-enabled mode.** The window absorbs the
   gap. (In persistent mode omission *is* the signal — know which mode you are in.)
6. **Expecting the module to validate `consider_home`.** It does not, by design — your
   schema, default and floor stay yours, unchanged by adoption.
7. **Unstable `sightseer` ids.** If the id changes between reports, the module treats it as a
   new sightseer: the old one's reports go stale under a phantom, and a `failure` naming
   the old id marks nobody. Same string, forever, per sightseer — publishes and failures
   alike.
8. **Waiting for a deadline callback.** There is none — the module owns the expiry clock and
   arms its own timer (§6). A verdict simply arrives by subscription when a sighting ages out;
   you are never told a deadline moved.
9. **One module per entry.** One module per *integration*, in `hass.data[<domain>]` — entries
   are zones within it, not modules beside it.
10. **Writing entity state by hand.** If you find yourself setting `state` or calling
    `async_write_ha_state` for the verdict surface, you are wiring it the old way —
    `PresenceScannerEntity` writes the entity when the module delivers a changed verdict
    (§4, §7).

---

## 10. Worked example — skeleton (illustrative, not API-final)

This is the **zone-aware** path (multi-router): `zone_id` on every publish/failure. A
**zone-less** integration (§2, §5) omits it — no `zone_id` — and its entity renders the
per-entity zone on its own (§7).

```python
class MyRouterTracker:
    async def async_setup_entry(self, entry):
        # one engine per integration (§2): first entry creates, rest reuse —
        # a per-entry engine strands observations and subscriptions (§9.9)
        if DOMAIN not in hass.data:
            hass.data[DOMAIN] = {"presence": MergedPresence(self.hass, ...)}
        self._presence = hass.data[DOMAIN]["presence"]

    async def _async_poll(self):
        try:
            devices = await self._router.associated_clients()  # your code
        except RouterAuthError:
            self._presence.failure(
                entry_id=self._entry_id,
                zone_id=self._zone_id,
                sightseer=self._router_id,
            )
            return
        self._presence.publish(
            entry_id=self._entry_id,
            zone_id=self._zone_id,
            sightseer=self._router_id,
            at=dt_util.utcnow(),  # end of the poll — stamped after the await (§3.1)
            window=self._consider_home,  # timedelta from your own schema
            sightings=[
                Sighting(
                    tracked_device_id=client.mac,
                    attributes={"host_name": client.hostname},
                )
                for client in devices
            ],
        )


class MyTrackerEntity(PresenceScannerEntity):
    """Rendered by PresenceScannerEntity: state, in_zones, reporter, availability."""
```

---

## 11. What is not settled yet

- **The reference implementation** — ubus (PR #199757) is the first target consumer; its
  migration table in `PRESENCE_DESIGN.md` §7 is this guide worked through on a real
  integration.