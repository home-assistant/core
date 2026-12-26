# Design — the OpenWrt (ubus) integration

This document explains the integration as the **zone model** leaves it once
implemented: what the component must do, the main building blocks, who owns
what, and why each piece works the way it does. It is written for a Home
Assistant developer who has not seen the integration or its review history.

**Status.** This document is the specification: where it and the current code
disagree, this document is the target. The integration talks to the router
through the `aioubus` library, which owns the transport, the ubus session,
response parsing, and MAC normalization.

## 1. What the integration does

OpenWrt is the Linux distribution many home routers run. It exposes a small
remote-control interface called **ubus**: a logged-in client can ask a router

- which devices are currently associated with its WiFi (the *client table* —
  `iwinfo`'s association list, or hostapd's clients where iwinfo is
  unavailable), and
- which devices hold DHCP leases (from whichever lease store the router
  runs: dnsmasq or odhcpd — auto-detected at read time, not configured).

`aioubus` answers both in a single presence read (``get_presence``), and
every client it lists carries its hostname from the lease stores with it.
The client table is the presence evidence: a router *sees* a device while its
WiFi association is listed there. The lease store maps MAC addresses to
hostnames — the tracker's name — but is not presence evidence: a lease is a
time-bound address assignment that outlives disconnection, so it cannot show a
device has left. The integration polls every configured router on an interval
(30 seconds) and turns the answers into **device tracker** entities: one tracker
per client device, installation-wide.

The defining idea is the **zone**. Each config entry represents one *zone* —
a place (`home`, `vacation_home`, `shed`) — and a device's tracker reports
*which zone the device is in* as its state. A device is associated with exactly
one Wi-Fi network at a time, so a phone roaming the house is seen by different
routers in one or more zones as it moves (in the common case, just one, but
this is an end-user choice); the integration keeps exactly one tracker for
that phone and reports the zone of the most recent sighting (along with the
`source` attribute of the router that produced the sighting). Merging the
routers' observations is the whole point — but the routers now live as
config subentries in per-zone entries, and a global presence engine merges their
observations into one installation-wide verdict — each device's `home`,
`not_home`, or `unavailable` (§8) — instead of two or more DataUpdateCoordinator
potentially faultily reporting non-unique entity IDs.

This makes the trackers usable as zone and presence detectors by the
**Person** integration, which is the consumer that matters (§3). The old
design — one config entry per router, one tracker per (entry, device) pair —
created two trackers for a phone seen by two routers, fighting over one entity
ID (core issue #190563, the bug that motivated this rewrite) and splitting
Person's zone attribution between duplicates. The zone model proposed here
fixes both: one tracker per device, and a state that names the zone.

In the common case that works properly today nothing
changes: a single router which sees a device marks that device as `home`
when the router has seen it, and `not_home` when the router has not seen
it.

On enabled-ness ubus follows Core: scanned trackers are born disabled (Core's
device-tracker base default since the 2026-10 “always create a device”
refactor), and ubus inherits that rather than overriding it. Every newly
spotted client gets a tracker in the registry, disabled, and the user enables
the ones they want to use (R10). Trackers that already exist keep whatever
enabled state they have.

A further improvement (adopted already by other `device_tracker`-using
components, and one that used to be available in the `ubus` component)
provides for a *grace period* (the `consider_home` interval) which ensures
that (on config entries configured to poll, as is the default) a temporary
absence (router reboot, roam between routers) does not immediately turn into
a costly `not_home` state — a fresh sighting holds its zone even while the
router that produced it is down (§8).

## 2. Requirements

The integration must satisfy the following. They are numbered so the rest of
this document and the code comments can refer to them.

**R1 — One tracker per device, with stable identity.** Every client device
gets exactly one device tracker for the whole installation, fed by every zone
entry that can see it. The unique ID keeps deriving exclusively from the
lowercased MAC address — `aioubus` normalizes every MAC the router reports to
that form at parse time — so the tracker stays pinned to the device and
existing Persons, scripts, and entity automations keep working untouched (a
device automation tied to a duplicate device that consolidation folds away is
the one exception — §11). The lease
hostname is the device's name — and the tracker's `hostname` attribute — but
has never been a source of identity.
Ownership is mobile: the config entry that owns the tracker is the one whose
routers saw the device latest, and ownership moves as the device is seen by
another entry's routers (§4, Ownership). The tracker exists in the registry
from the first sighting; it is born disabled (Core's scanner default) and
the user enables the ones they use (R10).

**R2 — Entries are zones; routers are subentries.** Each config entry is
associated with exactly one zone. Creating an entry requires the user to pick
a zone, or accepts the default `home`. No two entries may report for the same
zone. Users add, reconfigure, and remove routers as subentries on their zone
entry. The keep-home window (`consider_home`, default 180 seconds) is an
entry-level option with a floor and no ceiling: it can be shortened — the
floor is twice the polling interval, so a device is never declared away
between two of its router's polls — or lengthened without bound, a deliberate
trade because the grace, the absence stickiness, and the router's witness
horizon all scale with it (§8) — and is applied live. Different entries may
carry different windows; the engine judges each sighting under the keep-home
window of the zone that produced it (§8).

**R3 — Migration assigns zones.** Existing installations (one entry per
router, plus YAML-era leftovers) are migrated at startup with entity IDs
unchanged. The first enabled entry — the lowest ID among them — keeps the
`home` zone. Every second, third, fourth, and so-forth entry's migration
**refuses to complete** until the user acts: the entry stays at its legacy version in
`MIGRATION_ERROR`, and a **repair issue** is raised for the user to either
consolidate it into the `home` entry or select a unique zone to link to it
(§11). The migration never edits automations,
scripts, or Persons.

**R4 — Presence is evidence-based.** `home`, a zone, and `not_home` are
claims, and a claim is made only when the routers' answers back it;
`unavailable` means “cannot be determined from current evidence”. A device's
state is the zone of its most recent sighting — whatever that router's current
health — and `in_zones` carries that zone plus the zones enclosing it (§3.5). A
short per-entry grace window absorbs brief gaps (roaming, re-authentication,
reboots) before absence is declared, and absence is claimed only when every
zone that has recently seen the device confirms it. A poll that read nothing
confirms nothing: it publishes no presence and stamps no absence.
The full rule and the reasoning behind every case: §8.

**R5 — Live reconfiguration, no reloads.** Adding, changing, or removing a
router subentry takes effect immediately: a removed router's stale presence is
dropped and republished at once, a changed router is polled again right away
and its answer is applied and republished the moment it arrives, and an option
change recomputes that zone's presence against the new options. A poll that was
already running when its router's settings changed is recognized by a
fingerprint of those settings (its *signature*) and discarded instead of
applied — the next round polls under the new settings.

**R6 — Polling is bounded and robust.**

- A router is never polled twice at the same time.
- A poll is pure async I/O — `aioubus` speaks JSON-RPC over an `aiohttp`
  session — so polls never touch a Python executor and cannot starve other
  integrations' executor tasks. The cap is still worth having for a different
  reason: it bounds the concurrent connections, event-loop tasks, and
  simultaneous requests one installation fires at routers that may be modest
  hardware. So ubus caps itself at a maximum of eight polls running at once,
  across *all* ubus config entries (in effect, a single authority must decide
  which polls to submit and how many).
- A slow or dead router never delays another router's result: every answer is
  applied and published the moment it arrives.
- Polls are never cancelled. They always finish; their results are applied if
  they are valid (although they might be outdated compared to other routers'
  observations) or discarded in the case of error.
- A router that dropped its session (a reboot, typically) is logged into once
  more and the call retried within the same poll — `aioubus`'s client owns
  the session and re-authenticates transparently.
- Credentials the router rejects raise a repair issue bound to that router's
  subentry on the first rejection — no grace window: unlike a network blip,
  a rejected credential is definitive; a successful poll deletes it.
- A router that has not answered a poll successfully for more than 10 minutes
  raises a repair issue bound to that router's subentry; a successful poll
  deletes it. A router that never answered is measured from when the entry
  came to know it — and a rehost starts that clock anew, because the entry
  comes to know the new address at the reconcile that adopts it, not at the
  old address's discovery.
- With polling disabled for the entry, presence moves only when a poll
  completes, and the keep-home (`consider_home`) window is inert — there is
  no interval tick to anchor it (§8) — as the user must have consciously
  decided that he wants to manually poll using his own schedule.

**R7 — Manual refresh is a request, not a wait.**
`homeassistant.update_entity` on a ubus tracker requests a fresh round of
polls and returns at once: a ubus round only submits its routers to the
queue (§6), so even the refresh the standard debouncer runs inline when it
is free finishes with no answer in hand. The request is debounced — bursts
of calls coalesce into the one pending refresh, and a call that lands while
a refresh is running or a cooldown is pending schedules that follow-up
instead of starting another round (§7). Because the tracker is
installation-wide, the request spans every zone that feeds it. The caller
is not promised fresh presence at return: answers are published the moment
they land (§6) and the interval re-polls every 30 seconds. The
device-tracker bases leave the refresh hook alone; ubus mirrors
`CoordinatorEntity`'s shape with the wait taken out by the submit-only
round — a ubus-specific property, not a Core contract (§7).

**R8 — Faithful state and responsibility.** The module that discovers a
problem is responsible for its repair: it raises the issue when the
problem appears and clears it once the problem is resolved.
Zone-assignment and missing-zone issues belong to the migration and
load-time validation, invalid-credentials and router-unreachable
issues to the zone coordinator, legacy-YAML import issues to the
device-tracker platform. Repairs are anchored to config entries
rather than modules: each issue is linked to the entry or subentry
whose state produced it, and the config-entry hooks are what
ultimately create or delete it. One deliberate cross-module
exception: the reconfigure flow deletes the collision repair — the repair
raised when two entries claim one zone — when it resolves the conflict.
Trackers expose `source` (the router whose sighting is being used to
determine zone), and `in_zones`.
A client's device can be removed only while the client is not currently
connected.

**R9 — Responsible statekeeping.** To reduce the risk of bugs and
malfunctions, and increase maintainability, all non-derivable runtime
state needs to (1) be singly-owned (2) be structurally race-free
(3) have clear ownership rules (4) minimized.  Hacks like duplicating
state for expediency reasons are explicitly rejected in this design.
It is a code smell when two different objects edit the same state.
Prefer accessors that provide the required state and shape to consumers
of that state over directly reaching into state managed by other objects.
When a state is complex, always use proper classes with types and names
that describe their contents or purpose, instead of falling to compounds
of basic types.  Prefer solid-state approaches.

**R10 — user preferences respected.** Core's `ScannerEntity` creates
scanned trackers disabled by default — “most scanned network clients are
not worth tracking” (`device_tracker/entity.py`) — and ubus inherits that
default rather than overriding it. Every newly spotted client gets a
tracker in the entity registry, born disabled; the user enables the ones
they want to use. The entry's “Enable newly added entities” setting is
not the lever: the platform derives `disabled_by` from the entity's own
default and passes it explicitly, so the registry never consults the
setting — ubus simply does what every other scanner integration does.
The engine tracks every client regardless, so enabling a tracker reloads
the entry and its subscribe bootstrap feeds the current presence at once.
Users who leave trackers disabled should not expect presence tracking to
work for them.  Trackers will be
reparented as they are spotted by different routers (possibly belonging
to a different config entry, even). Disablement made explicitly — by the
user, or by the integration's born-disabled default deciding enablement once
when a tracker is first created — survives reparenting untouched. Disablement inherited from the owner does not: Core re-derives
`disabled_by` from the new owner entry's and device's disabled state when
ownership or device changes (`entity_registry.py`), so a tracker disabled
only because its old entry was disabled can be re-enabled by a move to a
healthy owner. Reparenting therefore leaves enablement untouched for the
explicit case and not the inherited one.  This applies to trackers that still exist
in the entity registry — a tracker the user has deleted is created again the
next time the device is spotted, in the enabled state it had when it was
deleted: Core's registry remembers deletions persistently and restores the
tombstone's `disabled_by`, which wins over the disabled state a fresh
tracker would get (`entity_registry.py`), so a deleted enabled tracker
returns enabled and a deleted disabled tracker returns disabled.
There might be concerns that certain
use cases (guest networks) may cause an excessive amount of entities
to be added to HA — we will tackle these concerns *in the future*
(this means *certainly not in this design*) possibly by letting the
user configure a router config subentry such that certain wireless
networks are always ignored during scanner entity discovery.

## 3. Zones, state, and the Person contract

This section is the heart of the redesign; everything else is mechanics that
serve it.

### 3.1 An entry is a zone

A config entry is not “a router” and not “the hub” — one
central manager merging every router's observations in one place. It is a
**zone** — a place the user names
(`home` by default, or `vacation_home`, `shed`, …). Each entry
owns the routers (as subentries) that live in its zone, and it reports
presence *for its zone*. The user picks the zone when creating the entry, or
accepts the default `home`. There is no no-zone fallback — migration
guarantees an entry either carries a zone or fails to migrate (§11). No two
entries may bind to the same zone: two entries claiming
`home` would make “the device is at home” ambiguous about *which* home, and
would re-create the very duplication the zone model exists to remove.

The binding is enforced at load time: an entry with no zone, one whose
zone entity no longer exists, or one whose zone another *loaded* entry
already holds, fails to load with `SETUP_ERROR` — no automatic retry, and a
reload picks the entry up once the defect is healed. That check reads zone
entities, so ubus declares `zone` as a manifest dependency, exactly as
`device_tracker` does: Core sets up the zone component and its entities
before any ubus entry loads, and validating a binding against a zone that
is not loaded yet would otherwise report a valid non-home zone as missing.
The reconfigure flow
rejects a zone any other entry holds — loaded or not, enabled or disabled:
Core sets a domain's entries up concurrently at startup and an entry becomes
LOADED only at the very end of its own setup, so a loaded-only check would
let two entries bind the same zone and both pass validation when they set up
side by side, violating R2's absolute uniqueness. The load-time check above
stays as the sequential backstop, and the repair flows that heal a failed
entry end in that same reload. The entry's own setup removes its
repair issues once it loads cleanly, and Core removes them when the entry is
deleted, so a repair never outlives the defect.

Router addresses are canonicalized the same way MACs are: brackets around
IPv6 literals stripped, IPs in canonical form, hostnames lowercased, as they
enter the system and on both sides of every comparison — cross-entry and
subentry uniqueness, queue keys — so an address entered two ways is one
router.

Binding to a zone means binding to a real Home Assistant **zone** entity
(`zone.home`, `zone.vacation_home`, …) — the thing the rest of Home Assistant
already reasons about in terms of latitude, longitude, and radius. The zone is
not a free-text label; it is the platform's own zone, so `in_zones` can carry
real zone entity IDs and Person's zone counting works natively.

A binding is only as durable as the zone it names. When the zone entity an
entry is bound to stops existing, the entry fails persistently instead of
being disabled: Core hides every repair bound to a *disabled* entry, so a
disable would strand the user with an unreachable fix. Core fires
`EVENT_STATE_CHANGED` with no new state when a zone entity is removed — the
notification `BaseScannerEntity` already uses to track its own associated
zone — so the entry notices a deletion immediately: it tracks its bound
zone's state changes the same way (`zone.home` always exists, so only a
non-home binding can be deleted out from under an entry) and re-checks a
removal before acting on it: a YAML zone reload removes and re-adds the zone
entity within a blink, and reloading into that gap would fail validation
with the zone missing and strand a healthy entry in `SETUP_ERROR`. The
reload — and its repair — fires only when the zone is still gone at the
re-check. The same listener serves the verdicts: they cache the bound
zone's properties — the state of a device in a non-home zone is that
zone's friendly name, and `in_zones` leads with the zone and appends the
zones enclosing it (§3.5) — so a rename, a geometry edit, or a
re-addition after deletion re-evaluates instead of leaving verdicts
describing a zone that no longer has those properties; with polling
disabled nothing else re-evaluates on its own, so the listener is the
trigger. Enclosing zones' own geometry edits reach the verdicts through a
second, installation-wide listener: it watches every zone entity and
re-evaluates on any change, so an enclosing zone's rename, geometry edit,
addition, or removal updates `in_zones` membership at once instead of
leaving it stale until the next evidence. The reconcile's
zone-existence check stays as a
backstop for a removal the entry never saw: it runs on the poll interval for
a polling entry and on each follow-up for a polling-disabled one, so the
state-change listener above remains the immediate detector, and a deletion in
the narrow window before that listener attaches is caught by the next
reconcile rather than missed. Either way the reload's
validation fails, and a repair raised alongside the failure stays visible
until it addresses the issue. The repair offers the two ways out: take the
user through the reconfigure flow to select a new zone (the healing reload
loads the entry cleanly, and the entry's own setup removes the repair), or
disable the entry for them.
While the repair is open the failed entry contributes nothing: its routers
do not poll, the engine withdraws its zone, and the devices only it saw go
`unavailable` — unless a surviving zone still sees them, in which case the
engine moves them to that zone's owner. The installation keeps running on
its surviving zones.

### 3.2 The state is the zone

A tracker's **state is the zone the device is in**, not a bare `home`. This is
Core's existing device-tracker contract, not a new invention:

- `ScannerEntity.state` (`device_tracker/entity.py`) already returns the
  zone's identity: connected and associated with `zone.home` → `STATE_HOME`;
  connected to any other zone → that zone's name; disconnected →
  `STATE_NOT_HOME`; configured zone removed → unknown.
- The **`in_zones`** attribute is Core's too
  (`DeviceTrackerEntityStateAttribute.IN_ZONES`, `device_tracker/const.py`),
  emitted by the tracker base.
- ubus trackers already report `tracking_type = connection` and
  `source_type = router` — the two capability attributes Person keys on.

So the zone model is a **strict superset** of current behavior for the common
case: a home-only install maps the `home` zone to `STATE_HOME`, a disconnected
device to `STATE_NOT_HOME`, and an undetermined device to `unavailable` — the
exact states today. Zone-name states appear only for users who explicitly bind
an entry to a non-home zone.

What ubus must *add* is the dynamic part. Core's base derives the state from a
**static** per-entity `associated_zone` option, and its `state_attributes`
builds `in_zones` as `[associated_zone, *enclosing_zones]` — a static list,
empty only while the device is disconnected or its bound zone no longer
exists (`device_tracker/entity.py`). The ubus tracker overrides that: it
computes the state and `in_zones` **dynamically** from the global engine's
merged verdict — the zone of the latest sighting becomes the state, and
`in_zones` carries that zone plus the zones enclosing it (§3.5). Because
the engine, not the option, names the zone, ubus retires the inherited
`associated_zone` option and its missing-zone repair alongside the override.
ubus stops reading the option — it overrides the base's private
`_async_read_entity_options` with a no-op — so the setting goes inert and the
missing-zone repair is suppressed, and a deleted `associated_zone` cannot
raise an issue for a tracker that no longer reads it. (Whether the frontend
still lists the option in the entity-options panel is Core's device_tracker
surface, not something ubus controls; if it remains, setting it does nothing.)
Both the option no-op and the attribute override are reach-ins into Core's
base, and a deliberate trade. `state_attributes` is `@final` on Core's base —
a reservation whose comment scopes it to keeping *external* subclasses from
tampering, naming `ScannerEntity` as the one in-tree extender — so ubus
redeclares it `@final` with a `type: ignore[misc]` to emit dynamic attributes;
the clean fix is a supported base-class hook for a dynamic `in_zones`, a Core
change worth proposing, but until then ubus stacks the redeclaration rather
than fork the attribute logic. Like Core's scanners, the verdict's `in_zones`
reports the claimed zone alongside the zones *enclosing* it, so an automation
that checks membership in a zone enclosing the bound zone fires for ubus
trackers as it does for any Core scanner (§3.5).

### 3.3 Why Person requires one entity per device

The Person integration is the reason the distinct-per-zone-entity alternative
was rejected. Person scans its configured trackers and picks a presence signal
in precedence order (`person/entity.py`):

1. **`latest_connected`** — trackers reporting `tracking_type = connection`
   *and* a non-empty `in_zones`. Person's own comment calls this “the most
   reliable presence signal, so it takes precedence over everything else”.
2. Legacy `home`/`not_home` scans, then GPS — legacy beats GPS: the chain is
   `latest_connected or latest_legacy_home or latest_gps or latest_not_home`
   (`person/entity.py`).

Person then adopts the winning tracker's **state and `in_zones` as its own**.
Two trackers for one phone therefore *split* Person's `latest_connected`
selection: Person picks one “latest” and the zone attribution becomes a race
between duplicates. One entity per device carrying a zone state is precisely
what Person's precedence logic is built to consume — which is why the shared
`device_tracker.MAC` unique ID is not a convenience but a requirement (R1).
A Person consuming a ubus tracker should be sure the tracker is enabled — a
disabled tracker publishes no state (R10).

### 3.4 The registry already gives one entity per MAC

The shared identity is not new machinery — it is the entity registry's default
behavior, preserved by *not* letting multiple entries each create their own
tracker for the same MAC:

- The registry keys entities by `(domain, platform, unique_id)` with no entry
  scoping (`entity_registry.py`), so `device_tracker.<mac>` is one entity per
  device regardless of which entry feeds it.
- `async_get_or_create` returns the *existing* entity when the unique ID
  matches and reassigns its `config_entry_id`, keeping entity ID and unique
  ID — the cross-entry “seizure” that core issue #190563 exposed as an
  uncontrolled race. The zone model ends the
  race by having the engine *route* creation (§4): exactly one owning entry
  stands each MAC's entity up at a time, and an ownership move is a directed
  hand-off — the old owner's live object is retired first, then the new owner's
  create seizes the registry entry on purpose — not every entry racing to
  create it.
- Seizure moves the entry's `config_entry_id`. Disabling made explicitly —
  `USER`, or `INTEGRATION` (the platform's own born-disabled default, applied
  when a tracker is first created) — is preserved: `disabled_by` “disables the
  entity if it gets created, does not affect an existing entity”
  (`entity_registry.py`). Inherited disabling is the exception: when the owner
  or device changes Core re-derives `disabled_by` from the new owning entry's
  and device's disabled state, so a tracker disabled only because its old
  entry was disabled (`CONFIG_ENTRY`) or its device was disabled (`DEVICE`)
  is re-enabled under a healthy owner (R10). A disabled tracker has no live
  entity behind it: reparenting it
  is registry reuse only — no lifecycle events, and a release direction
  against it is a no-op.
- Deletion is not protected: a tracker the user deletes is created again when
  the device is next spotted — and in the enabled state it had when deleted,
  not the born-disabled state a fresh tracker would get. Core remembers
  deletions persistently (`deleted_entities`, saved in the registry store),
  and `async_get_or_create` restores the tombstone's `disabled_by` over the
  integration's born-disabled default (`entity_registry.py`) — so
  the user's at-deletion choice survives, across restarts too, with no ubus
  work. Suppressing recreation altogether would leave no UI path to bring the
  entity back. A user who wants a client tracked but quiet disables its
  tracker instead — a disabled tracker survives reparenting and being
  spotted again untouched (R10).
- `aioubus` normalizes every MAC the router reports — association lists
  and both lease stores — to a canonical lowercase, colon-separated form at parse
  time, and the base `ScannerEntity.unique_id` is that MAC address, so the
  identity scheme is unchanged — only *which entry* creates the entity is now
  decided, from “whichever entry happens to create it” to “the single entry the
  engine directs”.

### 3.5 The state contract

- **Time-based; `in_zones` is the claimed zone plus its enclosing zones.** A
  device's zone is the zone of its *latest* sighting — never a smallest-radius
  choice. Core's `TrackerEntity` sorts `in_zones` by radius and takes the
  smallest non-passive zone; ubus does not — a router reports a sighting, not
  a radius, so the zone is the latest sighting's. `in_zones` leads with that
  zone's entity ID and appends the zones enclosing it
  (`zone.async_get_enclosing_zones`, as Core's scanner base does), so
  nested-zone automations and Person membership see the device in the larger
  zones too. The list is **empty whenever there is no fresh sighting**: it
  names the zones only while the device is `home`, and is empty for `not_home`
  and `unavailable`. A stale `in_zones` on a `not_home` tracker would be
  adopted by Person's `latest_connected` path and attribute the person to a
  zone they have left, so the emptiness is load-bearing, not cosmetic.
  Nothing more: every loaded entry carries a zone (§3.1).
- **The state is the zone's friendly name; home is `STATE_HOME`.** In a
  non-home zone the state is that zone's friendly name (“Vacation Home”) —
  what Core's `ScannerEntity` returns and Person copies verbatim, so
  name-matching automations see one consistent string. The home zone is the
  fixed exception: its state is `STATE_HOME` (`home`, lowercase) exactly as in
  Core, and its `in_zones` entry is `zone.home`.

## 4. The main players

```
   hass.data (outlives every config entry): PollQueue + presence engine.
   Each zone entry's runtime_data: its zone data coordinator.

   zone config entry
        │  runtime_data
        ▼
   zone data coordinator ◄──► PollQueue
        │                      (shared, global; sole owner of in-flight
        │                      polls and of the deferred FIFO; skipped
        │                      submits are spent here on settle)
        │
        │  publishes the zone's ClientPresence
        ▼
   presence engine
        (global; merges the zones; directs creation and movement)
        │
        │  scoped verdicts (changed clients)
        ▼
   UbusScannerEntity
        (device_tracker.py — one per device, installation-wide)
```

### PollQueue — the only place that knows what is in flight, and what waits

A singleton per Home Assistant instance, created lazily on first use and never
replaced; it is stored in `hass.data`, so it outlives every config entry and
every coordinator. It owns three structures and nothing else: the in-flight
polls, the **deferred FIFO** of submits the cap turned down, and the **skip
record** of address-already-in-flight skips (below). It knows no
routers, no presence, no coordinators, no deadlines. Its interface is
“start a poll for this address with this callback”, “which poll, if any, is
running for this address”, “which polls are running”, and the settle
notification that wakes a skipped submitter — the drain below is
internal to the queue.

Its rules: at most one poll per router address (addresses keyed in canonical
form, §3.1; a second concurrent poll of
the same router would only duplicate work the running poll already answers),
at most `MAX_CONCURRENT_POLLS` (8) polls in flight installation-wide, and
at most one deferred entry per address. An address belongs to exactly one
entry installation-wide (§6, `RouterSubentryFlow`), so an in-flight skip can
never starve a *different* zone's coordinator — but the second submitter is
not always that same coordinator's next round: after a reload or a
reconfigure the running poll answers the *old* coordinator, whose callback
discards the result, while the *replacement* coordinator's submit of that
address was skipped past the in-flight poll. That submission is not answered
by the running poll's result, so the settle chase below re-submits it even
with polling enabled, rather than delaying live reconfiguration until the
next interval round. The settle answers the recorded submitter only with an
outcome that belongs to *its* settings: when the skipped submit was made
under a different signature than the running poll, the settle hands it a
stale marker instead of the running poll's result or exception — a
superseded poll's failure must never be applied to the new settings, which
have not been polled — so the stale marker is discarded and chased like any
stale result. Every skipped submit is logged with the reason: a
cap-reached skip joins the FIFO; an address-already-in-flight skip needs no
FIFO entry, but it is *recorded* — address, submitter, time — and the settle
of that address notifies the recorded submitter *before* the record is
dropped. The record is what makes the follow-up chase possible (§4,
coordinator; §8): a round whose re-submit was skipped past an in-flight poll
re-submits on that notification. With polling enabled the next 30-second
round would also recover a miss, but the settle chase is what keeps a reload
or reconfigure prompt; with polling off it is the only recovery, so the chase
is built on the record and the settle, not on hope.

A cap-rejected submit joins the FIFO's tail — *arrival order*: the order
skips entered the queue, and arrival order is the waiting order, across every
zone. No dupes, one entry per address: an equal re-submit keeps the existing
entry's slot, now carrying the new submit's callback; a re-submit under a
different signature — the router was reconfigured while deferred — costs the
existing entry its spot, and the new entry joins at the tail, since the wait
belonged to work that no longer exists. An address sits in at most one of the
two structures — starting a poll drops the address's deferred entry — so they
can never contradict each other, and one drain spends each freed slot on the
FIFO's head, the longest-waiting submit.

When a poll finishes — it *settles* — the queue drops the address from its
in-flight set, hands the result (or the error) to the callback of whoever
submitted it, and then spends the freed slot itself: it pops the FIFO's head
and starts that router's poll. One entry per settle, longest-waiting first.
Because the drain hangs off the queue and not off any coordinator, a slot
freed by a poll whose coordinator has since shut down — a result nobody
applies — is still spent on deferred work.

The queue knows no routers, so it cannot know when a deferred router is gone
or changed: a subentry removed, a coordinator shut down, a router rehosted or
reconfigured while its entry waits in the FIFO. The entry drains like any
other — the poll runs, and the submitter's callback guards discard the
result (§6). The waste is bounded: one poll per stale entry, each
drained exactly once. That
is the price of a queue that stays router-agnostic.

Why shared and long-lived: polls survive entry unload and reload, and the cap
is global across *all* zone entries. Deferred work lives here for the same
reason — the queue outlives every coordinator, so a freed slot always goes to
the FIFO's head, the installation's longest-waiting submit, whoever submitted
the poll that freed it.

### The zone data coordinator — per-entry presence

One per zone config entry, kept as the entry's runtime data; a standard
`DataUpdateCoordinator` with a 30-second interval. It is the successor to the
old hub coordinator, scoped to a single zone. It owns:

- **Its routers** — one `_RouterState` per subentry (§4, next), holding the
  retained client table, health, and last success/failure.
- **Its zone's presence** — it computes *this zone's* `ClientPresence` — the
  zone's merged client views (which clients the zone sees, and when), pruned
  to *this entry's* `consider_home` window, plus the zone's `complete` flag —
  and publishes it to the engine at every answer and every reconcile. It
  deliberately does not go through `async_set_updated_data`, which would
  re-arm the interval on every answer, deferring the next fleet poll
  instead of letting it land on schedule.
- **Rounds** — each refresh (interval tick, manual refresh, or follow-up) is
  one *round*: reconcile, submit every router to the queue. The ones the cap
  turns down join the queue's deferred FIFO, and the queue's drain spends
  them on freed slots (§4). Nothing waits on a round (§7), so a round keeps
  no record of the polls it started.
- **The expiry timer** — re-armed at every publication; it fires at the
  *earliest* pending deadline of two kinds and re-arms after each expiry for
  the next one. The **sighting deadline** (`stamp + W`) is the next stamp to
  age out of the keep-home window, so every stamp's claim ends at its own
  deadline and a tracker can change state with no poll in flight. The
  **witness deadline** (`last_success + W`, oldest router first) is the moment
  the zone's `complete` flag lapses — the first router to leave the witness
  horizon ends the zone's ability to vouch for absence — so the publication
  that fires on it recomputes and publishes `complete` (a *completeness
  publication*) instead of leaving a lapsed witness vouching through a stale
  flag. The witness deadline is what covers a successful *empty-table* read:
  the zone is `complete` but retains no sighting, so no sighting deadline
  would arm the timer, and nothing else would force the republish that flips
  `complete` false when that read's witness later lapses (§8, Expiry without
  polls).
- **The follow-up refresh** — one pending task that runs a round right away
  after a subentry change; with polling disabled it also runs the first
  refresh and chases any change a poll's skip missed, through the queue's
  skip record (§4, PollQueue; §8). Further changes coalesce into the one
  pending task.

It owns none of: in-flight polls, the deferred FIFO and the drain (all the
queue's), the merged cross-zone verdict (the engine), entity state writes
(the entities, on signal).

One listener it does keep: Core's `DataUpdateCoordinator` schedules and re-arms
its interval only while `self._listeners` is non-empty (`update_coordinator.py`
arms it on the first `async_add_listener` and re-arms in the refresh's finally
block only `if self._listeners`), and the zone model has no `CoordinatorEntity`
to register one — so, left alone, only the first refresh would ever run. Each
zone coordinator therefore keeps a no-op listener registered for as long as its
entry is loaded, purely to keep the 30-second interval alive; entity state
updates still flow only through the engine's per-client subscription, never through it.

### `_RouterState` and `_UbusHost` — per-router bookkeeping

`_RouterState` is the record the coordinator keeps for one router:

- `host` — the `_UbusHost` (below);
- `view` — the retained client table (MAC → most recent sighting), which
  the zone's presence is computed from; `None` until the router's first
  poll answers, and again after a rehost, because the old address's
  sightings are not evidence for the new one;
- `healthy` — whether the last poll under the current settings succeeded; a
  new or rehosted router starts unhealthy;
- `last_success` / `last_failure` — when the router's table was last read
  successfully, and the class of the last error (failures are logged again
  only when the class changes). A rehost clears that class too, for the
  reason `view` is cleared: the old address's last error is not evidence for
  the new one, so the new address's first failure logs again even when it
  repeats the class. `last_success` is anchored to the poll's
  read-window start, not its completion, so the witness never outlives the
  stamps its own read produced (below).

`_UbusHost` is the presence state of one router address: the `aioubus`
client (per-request timeout of 30 seconds), the hostnames retained across
polls, and `poll()` — one ``get_presence`` read of the router's Wi-Fi. The
library aggregates the association lists and the lease stores itself, lists
only clients that are associated *and* authorized — an unauthorized client
is not yet confirmed presence — and reports what it could not read as a
status rather than raising: a router that answers ubus but has no enabled
access point, an account the router will not let read the client table, and
a read that failed each yield an unusable status, and the poll raises the
matching state — no-interfaces, refused credentials, read failure —
publishing nothing, because total read failure is not evidence of absence:
the devices keep their last honest state until real evidence returns. R6's
clock still runs, but the repair it raises must be worded for a reachable
router with no radio, never as the router being unreachable. The client owns
the ubus session: it logs in lazily, and when the session lapses or the
router rejects it (a reboot, typically) it logs in once more and retries the
call — `poll()` never handles authentication itself. Every client the read
lists is stamped at the read-window start, and carries its hostname from the
lease stores; the host retains the last hostname seen per MAC, because a
lease can expire while its client stays connected and a lapsed lease must
not blank the name. A hostname is not a sighting — a lease outlives
disconnection and would otherwise hold the device `home` for the whole
remaining lease time. The host also carries the *signature*:
a fingerprint of the subentry's data, title, and unique ID, so a result that
arrives after the subentry was reconfigured can be recognized and discarded.

Views are merged across polls (per MAC, the later sighting wins) and pruned to
the keep-home window. A router's retained view feeds presence whether or not
the router is healthy right now — a router whose last poll failed still holds
its frozen table, and a sighting on it stays fresh and keeps claiming its zone
until it ages out (§8). Health decides something else: a router counts toward
its zone's `complete` — its ability to vouch for absence — only while
`last_success` is within the window. Anchoring that clock to the read and
not to the completion is what keeps the attestation honest: the stamps a
poll produces are read at the start of its window and age out from that
moment, so a witness anchored to completion would outlive them by the
poll's duration — long enough for the zone to attest `not_home` in a gap
where its newest observation still showed the device present (§8).

### The data model — stamps, views, presence

- `ClientStamp` — one router's most recent sighting of one MAC: the time and
  the hostname.
- `ClientView` — one router's whole table (MAC → stamp), with the merge and
  prune operations above.
- `ClientPresence` — one zone's published map: MAC → subentry → stamp, every
  router's fresh view merged over its retained sightings. A router that has
  never polled contributes nothing; a router whose last poll failed still
  contributes its frozen table, because the engine needs a dead router's last
  sighting to know where the device was. One extra field carries the rule
  machinery: `complete` (every configured router in the zone has read its
  client table successfully within the window, the clock anchored to the
  read — the zone can vouch for absence). A zone with zero
  configured routers satisfies this vacuously — it lists no devices, so it
  never blocks an absence claim — which matches the removal ruling: deleting
  routers stops tracking through them rather than freezing their devices. The
  per-client rule machinery — the active sighting, the last absence
  attestation, and `Seen(D)` — lives in the engine, not here (§8).

The engine consumes each zone's `ClientPresence` and applies the §8 rule: the
active sighting — the globally latest stamp, whatever its router's health —
names the device's zone, `in_zones` carries that zone plus its enclosing zones,
and the attestation and scoped-veto machinery decides `not_home` and
`unavailable`.

### The presence engine — the global merger

One per installation, stored in `hass.data` so it outlives every zone entry —
the zone model needs one global merger because presence is an
installation-wide fact that outlives any single entry. It:

- **Subscribes** to every zone coordinator's published `ClientPresence`.
- **Merges** the per-zone evidence into one installation-wide presence map and
  applies the §8 rule: for each MAC, the zone of the most recent sighting —
  whatever its router's health — is that device's zone, and `in_zones` carries
  that zone plus the zones enclosing it (§3.5). The engine keeps the per-client
  rule machinery the rule needs — the active sighting, the last absence
  attestation, and `Seen(D)` — and evaluates `home`, `not_home`, `unavailable`
  from them.
- **Directs entity creation and ownership** — the engine has no platform of its own,
  so it cannot create an entity; instead, when the merge produces a MAC with
  no entity behind it, or a MAC whose latest sighting has moved to
  another zone, the engine *directs the owning config entry* to create or
  re-parent the entity (Ownership, below). Removing a zone entry withdraws
  that zone's contribution; the engine moves the trackers that entry owned
  to a surviving entry, so nothing orphans while at least one zone entry
  remains.
- **Publishes** the merged verdict on a scoped “clients updated” signal
  carrying the MACs whose state changed, exactly as the old hub coordinator
  did.

**Why the rule lives in Core, not `aioubus`.** The boundary is deliberate:
`aioubus` owns the OpenWrt protocol — transport, session, response parsing,
MAC normalization — and nothing above it. The §8 rule machinery (the active
sighting, the attestation, the scoped veto, the windows) is not protocol
logic but Home Assistant product logic: zone semantics, the Person contract,
and a state machine wired into config entries, the entity registry, and the
entity lifecycle. It could be extracted as a standalone presence API in
`aioubus`, but that would encode HA's product decisions into a protocol
library for a single consumer, and the engine's real weight is HA glue —
creation directions, ownership hand-off, registry bootstrap — not the
adjudication core itself. Keeping it in Core puts the protocol in the library
and the product in the integration; if a second consumer ever appears, the
adjudication can be lifted into `aioubus` then.

**Bootstrapping from the registry.** The merge is built from sightings, so a
registered tracker whose MAC is absent from every router's first table would
never enter it — and the §8 never-seen and post-restart fallback (a device
with an empty `Seen(D)` is judged against every loaded zone) would have
nothing to judge. So when an entry loads, the engine seeds its awareness from
that entry's registry trackers: each registered MAC enters the merge with an
empty `Seen(D)`, its entity stands up and subscribes, and the fallback can
attest its absence — or `home` it on the first sighting — instead of leaving
it unknown until it is re-sighted. The stand-up that accompanies this seeding
covers the entry's registered trackers and the devices it currently holds an
active, still-listed sighting of. A device the entry owns whose registry
entry is gone and whose sighting is no longer listed is not stood up: R10
recreates a tracker the user deleted on the device's *next spotting*, and an
unrelated reload — enabling another tracker, a reconfigure — must not
resurrect it. A transfer that re-parents records into an already-bootstrapped
survivor re-runs this seeding as adoption (§11), so transferred offline
trackers stand up and attest their absence instead of standing as registry
ghosts until re-sighted.

The engine deliberately does not poll, does not own in-flight state (the
queue), does not create or own entities, and does not write entry structure.
It is a pure merger: it holds the per-device provenance — `Seen(D)`, which
entry's routers have seen each MAC since the last start, and the active
sighting, which saw it last — so it is the only actor that can answer “which
entry owns this device,” and it routes creation and movement to the owning
entry.

**Engine host stored in `hass.data[DOMAIN]`.** The engine is
component-scoped state: it lives in the component's `hass.data` mapping and
is never the runtime data of a config entry. Entry-scoped storage
(`entry.runtime_data`, `hass.data[entry_id]`) dies with the entry, and the
requirement is fixed: the engine — the merged presence map and the routing
that depends on it — must survive the removal of any zone entry while at
least one zone entry remains, so it can move the trackers the removed entry
owned. A synthetic never-removed “zone manager” entry was considered and
rejected — it would surface in the UI's integrations list, ride along in
configuration backups, and stay user-deletable, so “never removed” would be
a convention, not an enforcement.

### The engine↔entry protocol

The split above forces a bidirectional interface, so both directions are
named explicitly — a protocol, not an ad-hoc back-and-forth.

**Downlink — engine to entries.** Two messages: a *creation direction*
("create and own MAC X"; "release MAC X") and the *presence publication* (the
per-client verdict delivery; the changed MACs also go out on the scoped
"clients updated" signal). The engine reaches an entry through the
coordinator reference it holds from the `ClientPresence` subscription —
`coordinator.config_entry` is the entry — but Core has no cross-entry “create
an entity” call: an entity is added only by `async_add_entities`
(`AddConfigEntryEntitiesCallback`), a callback scoped to that entry's own
`async_setup_entry`, and removed only by that entry's platform. So each entry
carries a small controller — ubus code, not Core — wrapping
`async_add_entities` and `EntityPlatform.async_remove_entity`; a creation
direction is a direct call into it, `controller.create(mac)` /
`controller.release(mac)`.

**Uplink — entity to engine.** The engine is a singleton in
`hass.data[DOMAIN]`, and an entity reaches it there — Core's `ScannerEntity`
has no registration hook (the real `UbusScannerEntity` only reads
`self.coordinator.data`). So ubus wires the uplink itself: the entity calls
`engine.subscribe(mac)` on `async_added_to_hass` and `engine.unsubscribe(mac)`
on `async_will_remove_from_hass`. `subscribe` is also the bootstrap — the
engine hands the entity its current merged presence for that MAC at once, so
a fresh entity does not wait for the next publication. These are ubus methods,
not Core APIs; the entity unsubscribes when its device is gone for good.

**Creation precedes reporting.** An entity can only report presence that
already exists, so the order is fixed: the engine directs creation, the entry
creates the entity, the entity registers and bootstraps, and only then does a
publication reach it. Publishing before the entity exists would give the
verdict delivery no recipient and lose the first sighting; the bootstrap pull is
what closes that gap.

### `UbusScannerEntity` — the device tracker

One per client device, created by the entry that owns it and directed by the
engine from the merged presence — so a device that roams between routers and
zones keeps a single tracker. It reports
the state and availability rules of §8, exposes `source` (the host of the
subentry with the freshest usable sighting), `hostname` (from that stamp,
with a fallback to the most recent known hostname inside the window), and
`in_zones`
(the zone holding the device plus its enclosing zones, §3.5). It overrides Core's static
`associated_zone` / empty-`in_zones` behavior with the dynamic, engine-fed
values of §3.2.

**Enabled-ness.** `UbusScannerEntity` does not override Core's
`ScannerEntity` default, so trackers are born disabled — like every other
scanned-network client (“most scanned network clients are not worth
tracking”, `device_tracker/entity.py`). A newly spotted client gets its
tracker created in the registry, with its device, but disabled: no state,
and no `async_added_to_hass`, so no subscription either, because a disabled
entity is never added to the platform. The entry’s “Enable newly added
entities” setting is inert for ubus trackers — the platform derives
`disabled_by` from the entity's own default and passes it explicitly
(`entity_platform.py`), while the registry consults the setting only when
the platform passed nothing (`entity_registry.py`). Enabling a tracker is a
per-entity action in the UI, after which Core reloads the entry (§9); the
tracker is added, and the subscribe bootstrap below hands over the current
merged presence, so a present client is fed immediately. Engine-side nothing
changes: presence, provenance, and §8 verdicts exist for every client; a
disabled tracker simply has no publisher.

**Ownership.** Each tracker is owned, in the entity registry, by the config
entry of the most up-to-date reporter that has seen the device — the entry
whose zone `in_zones` names (§3.5). Ownership is the engine's to move: when a
router from another entry reports the device, the engine directs the current
owner to release its live object and then the new owner to stand the entity
up, seizing the registry entry by the shared MAC unique_id. The release
completes before the create — Core rejects a create that overlaps the old
owner's live object — and a tracker never keeps a live object on a platform
that no longer owns it. A move asks only that the *reporting* entry be
loaded: when the current owner is not loaded there is no live object to
release — its trackers went unavailable with the unload — so the new owner
stands the entity up directly (§9). A sighting that arrives before the
reporting entry's platform registers defers the move; its controller
registration replays deferred moves through the same hand-off, so the
device travels with the tracker rather than being assigned directly. The
owner's identity outlives the
engine's memory: after a restart — or while the owner entry never loaded to
seed its records — the engine holds no in-memory owner, yet the registry
still names one; a hand-off over cold memory resolves the persisted owner
from the entity registry — or, when the user deleted the tracker, from
the unique ubus owner of a device still carrying the MAC — before it
moves anything, so the client device travels with the tracker (or folds
into the new owner's same-MAC device) instead of being orphaned under the
cold entry while the platform mints a replacement. The hand-off order is
load-bearing. Release the
live object, re-parent the registry entry to the new entry, transfer the
client device to the new entry — reconciling any same-MAC device the new
entry already owns by folding the old one's links and user settings into it,
so the transfer cannot collide (the fold removes the departing device, so a
device automation tied to it must be re-pointed; §11) — and only then let the
new owner's platform
add stand the entity up. The registry entry goes first because moving a
device cascade-deletes the entity entries linked to it under the old entry;
the device transfer must precede the platform add because `EntityPlatform`
resolves the destination device *before* it seizes the registry entry, and
device lookup is scoped to the creating entry — add first and the platform
mints a *second* device for the MAC, which the device transfer then collides
with. The tracker keeps its entity ID and unique ID — the registry
entry is seized, not replaced — but reads `unavailable` across the hand-off;
Core offers no zero-gap move, and that brief flicker, roaming or removal
alike, is the honest cost. When a config entry is deleted, the engine moves
the trackers that entry owned, directing a surviving entry to stand each one
up; the transfer list is the departing entry's registry records, so a tracker
the user deleted is not resurrected (R10) and one the engine never sighted
still moves; the move runs in the entry-removal hook and awaits the survivor's
registry seizure completing there, before the deletion's registry cleanup
purges the removed entry's entities — else the purge wins and the survivor
is left with a new entity ID. The move also transfers each client device to
the survivor — re-owning it, or folding it into a same-MAC device the
survivor already owns, exactly as the roam hand-off does — before the
survivor's platform add resolves it: device lookup is scoped to the creating
entry, so without the transfer the survivor mints a fresh device and the
purge takes the old one's id, name, labels, and area with it, breaking
device automations and user customizations. When no *loaded* survivor
remains, the records still move — to the lowest-ID other configured,
non-ignored entry — dormant until that entry loads and seeds the merge
from its registry; only when no other configured entry remains at all do
the last entry's trackers die with it, the normal fate of any entity of a
deleted entry.

Delivery is per client: the engine hands the tracker its own verdicts, and it
rewrites its state only for them. It registers and unregisters with
the engine through `hass.data[DOMAIN]` — `engine.subscribe(mac)` on
`async_added_to_hass`, `engine.unsubscribe(mac)` on
`async_will_remove_from_hass` (ubus code; Core's `ScannerEntity` has no such
hook) — so a device no router currently sees still receives its state
changes, for example when its sighting ages out. `subscribe` is also the
bootstrap: the engine hands the entity its current merged presence for its MAC
at registration, so it reports the present verdict immediately rather than
waiting for the next publication (the engine↔entry protocol, above).

Its `_attr_should_poll = False` disables entity-platform polling while
keeping `async_update` available for `homeassistant.update_entity`. The
reversal is load-bearing because the zone model drops the old entity's
`CoordinatorEntity` base — whose `should_poll` was what kept the platform off
it — and `ScannerEntity` itself inherits Core's polling default: the
device-tracker platform would poll every tracker on its 12-second interval
and call this hook, a refresh request for every zone coordinator that feeds
it, on that schedule instead of the 30-second coordinator round (§6, §7).
The hook is the thin request described in §7: it requests the refresh of
every zone coordinator that feeds it and returns at once, the round being
submit-only (§6). The platform module also
carries the legacy YAML import path (importing a pre-config-entry YAML setup
into the entry) and the repair issues that belong to it.

### The config flows

- `UbusConfigFlow` — creates a zone entry, and reconfigures an existing
  entry's zone (`SOURCE_RECONFIGURE`), so users can move an entry to a
  different zone. The flow requires the user to pick the entry's zone
  (defaulting to `home` when creating, to the entry's current zone when
  reconfiguring) and rejects a zone already bound to another entry — creation
  aborts with `zone_already_bound`, reconfigure re-shows its form with the
  same error.
- `RouterSubentryFlow` — adds or reconfigures a router as a subentry of the
  zone entry; validates the connection on submit; one router per address
  within the entry is enforced by core's subentry uniqueness, and the flow
  rejects an address another entry already configures — an address lives in
  exactly one entry installation-wide, so the queue's one-poll-per-address
  rule never has to choose between two zones' submitters (§4, PollQueue).
- `UbusOptionsFlow` — the keep-home window option for the zone.

### The wiring (`__init__.py`)

Entry setup gives the zone entry: its data coordinator (which polls its own
routers and publishes the zone's ClientPresence to the engine); the
device-tracker platform; a first refresh — or, with polling disabled, a
follow-up task that runs the first refresh and chases any change a poll's
skip missed (§4, PollQueue); and the entry's update listener, which routes
router changes to an immediate reconcile plus re-poll, and option-only
changes to an immediate recompute-and-publish of that zone. Entity updates
are not driven by the coordinator's own listeners at all — they are driven by
the engine's scoped presence signal (§4). Entry removal withdraws the zone's
contribution from the engine; the engine keeps the merged presence map and
moves the trackers the removed entry owned to a survivor, while each
tracker stays owned by its own entry. A client device may be removed only
while the client is not currently connected.

## 5. Ownership at a glance

| Thing | Owner | Notes |
|---|---|---|
| In-flight polls: which address, which poll, when it settles | `PollQueue` | sole owner; submitters learn results through their callbacks |
| Per-router state: retained table, health | zone coordinator | one `_RouterState` per subentry, reconciled live |
| Per-zone presence computation and publication | zone coordinator | published to the engine at every answer, every reconcile, every expiry |
| Deferred FIFO: cap-rejected submits, in arrival order | `PollQueue` | the queue's drain pops the head on every settle (§6); nothing waits on a round, so there is no round record |
| Skip record: address, submitter, and time of an address-already-in-flight skip | `PollQueue` | the settle notifies the recorded submitter to re-submit, then drops the record — the chase behind live reconfiguration and polling-off recovery (§4, PollQueue) |
| Cross-zone merge, §8 verdict computation, creation routing, `in_zones` | presence engine | one per installation; outlives every zone entry; holds `Seen(D)`, the last attestation and its zone; directs which entry stands each entity up |
| Entity/device creation and registry ownership | the owning config entry | created, re-parented, and released as the engine directs; the engine never owns them; re-parenting never changes enablement (R10) — a release against a disabled tracker (no live entity behind it) is a no-op |
| Zone binding: which zone an entry is — picker, reconfigure, defaults | the config flows | creation defaults to `home`, reconfigure to the entry's current zone; both reject a zone another entry holds — creation aborts, reconfigure re-shows the form with an error |
| Zone-uniqueness enforcement | load-time validation + migration repairs | no-zone, dead-zone, or contested zone fails to load (`SETUP_ERROR`); migration refuses to complete without a zone decision (`MIGRATION_ERROR`) |
| Subentry and option data | the config flows | effects (re-poll, stamp invalidation) are the coordinator's to handle |
| Entity state writes | each `UbusScannerEntity` | only on the verdicts their subscription delivers, only for their own client |
| Repair issues | the module that produced the state | credentials, router-unreachable, no-interfaces → coordinator; zone assignment → migration; missing zone → migration + load-time validation; YAML import → platform; the reconfigure flow alone deletes across modules — the collision repair, on resolving it |
| Slots freed by any poll's settle | `PollQueue` | its own drain spends each on the FIFO head — the longest-waiting submit, installation-wide |

## 6. A polling round, step by step

A round is a zone coordinator's pass over its own routers. Every zone
coordinator runs rounds the same way; the queue is shared.

1. **A round starts** — on the 30-second interval, on a manual refresh (§7),
   or on a follow-up after a subentry change.
2. **Reconcile** — the routers align with the entry's subentries: a removed
   subentry's router is dropped (its stamps go with it, its
   repair issue closes); a new subentry appears (unpolled, unhealthy); a
   reconfigured subentry is replaced — a changed address starts a fresh
   session, clears the retained table, and closes the old address's repair
   issues along with the evidence that raised them, since an issue about the
   old address says nothing about the new one and a failing new address
   raises its own afresh; a same-address settings change keeps the table
   until the next poll answers under the new settings.
3. **Submit** — every router goes to the queue. The queue starts the poll
   unless the global cap is full — the submit joins the deferred FIFO,
   arrival order, no dupes (§4) — or unless a poll for that address is
   already in flight, in which case the submit is skipped and recorded, and
   the running poll answers for the router (§4, PollQueue).
4. **Publish what is known** — the round publishes the current zone
   presence to the engine immediately; it does not wait for answers.
5. **Each poll settles on the event loop**:
   - the queue frees the address and hands the result to the coordinator's
     callback;
   - the callback discards the result if the coordinator has shut down, if the
     router's subentry was removed, or if the signature is stale (the router
     was reconfigured mid-poll); otherwise it applies it — merges the fresh
     table into the retained one (or replaces it outright when polling is
     disabled), marks the router healthy or not, opens or closes the
     credentials, no-interfaces and router-unreachable repairs — then prunes,
     recomputes the zone's presence, publishes it to the engine, signals the
     changed clients, and re-arms the expiry;
   - the queue's drain spends the freed slot: it pops the deferred FIFO's
     head — the longest-waiting submit — and starts that router's poll;
     one entry per settle.
6. **The expiry timer fires** at the earliest pending deadline — a sighting
   leaving the keep-home window, the oldest router witness lapsing
   (`last_success + W`), the latter a *completeness publication* that
   recomputes and publishes the zone's `complete` flag, or the entry's window
   changing under a live options update — and re-arms for the next; the zone's presence is recomputed and published with no poll in
   flight, which is how a tracker's state changes on schedule and how a lapsed
   witness stops vouching for absence without waiting for the next round.

Why it is shaped this way:

- **One owner of in-flight state.** The predecessor design's four owners raced
  (see §4, PollQueue). The queue's interface is too small to race with.
- **Publish per answer.** A slow router must not delay the others, so there is
  no tick deadline and no waiting for the fleet's slowest answer; a slow
  router simply holds its slot until it answers. The 30-second per-request
  timeout bounds each ubus call, not the whole poll: `aioubus` applies its
  timeout per request, with no total-I/O deadline across a poll's calls —
  one would be a follow-up in the library — so a hung router's slot frees
  only when its requests time out one by one.
- **Never cancel.** A cancelled poll wastes the work already done and forces
  every owner to handle a half-finished world; results are applied or
  discarded instead, and the guards in the callback make discarding safe.
- **One drain, on the queue.** The cap is installation-wide, so freed slots
  are installation-wide property: a single drain on the queue spends every
  one — including slots freed by a shut-down coordinator's polls whose
  results nobody applies — and spends each deterministically, on the
  longest-waiting submit. Per-zone spenders over one global cap would let
  each freed slot go to whichever drain fires first; one queue-owned drain
  removes the race.
- **Arrival order is the fairness.** The submit that waited longest takes the
  freed slot, so skips rotate instead of concentrating. The key is the
  queue's own arrival record — one queue, one order, nothing to compare
  across zones — and an equal re-submit keeps its place, so the order a
  round submits in does not matter.

## 7. The manual refresh

`homeassistant.update_entity` calls the tracker's `async_update`, which
requests a refresh and returns. It does not wait for the round's answers.

The service is thin: `homeassistant.update_entity` rewrites the entity's state
with `force_refresh`, which first calls the `async_update` hook when the
entity has one, then writes the state from whatever data the entity holds.
Core's standard implementation of that hook — `CoordinatorEntity.async_update`
— is `await coordinator.async_request_refresh()`, and what the debouncer
behind it does with the request is not "drop it": with the debouncer free
(its 10-second cooldown clear, no refresh running) the immediate debouncer
runs the refresh inline and the caller awaits it; a call that lands while a
refresh is running or a cooldown timer is pending schedules at most one
follow-up run at the end of the cooldown, and a follow-up whose timer
expires while a refresh is still running is dropped, the running refresh
being the fresh one. The hook therefore holds its caller for one refresh,
and serializes against interval ticks through the debouncer's lock. The
device-tracker bases (`TrackerEntity`, `ScannerEntity`, `BaseScannerEntity`)
never override the hook — the classic "really fetch fresh data in
`async_update`" pattern lives in the sensor world (executor `_update`
entities), not here.

ubus keeps that shape and takes the wait out of it. The tracker belongs to
one entry but spans every zone, so it is not a `CoordinatorEntity` and
cannot inherit the standard hook; it keeps its own thin `async_update` that
mirrors it — requesting the refresh of every zone coordinator that feeds
the tracker — and returns at once, because a ubus round is submit-only (§6):
even the inline run the debouncer performs when free finishes with the
round's submits handed to the queue and no answer in hand, and the answers
are published the moment they land. A burst of calls, or a call while a
round is running, coalesces into the one pending follow-up; the queue's
one-poll-per-address rule keeps overlapping rounds from double-polling a
router. The return-at-once is thus a ubus-specific property of the
submit-only round — not a non-blocking contract Core's debouncer provides —
and the freshness trade below is ubus's own, stated as such.

The trade, stated plainly: an automation that calls `update_entity` and
immediately reads the tracker can still see the previous round's values.
Freshness arrives by publication, not by a wait contract — every answer is
applied and published the moment it lands (§6), the drain spends freed slots
on deferred routers, and the interval re-polls every 30 seconds. Other
coordinator-backed integrations do not make this trade: their awaited inline
refresh fetches, so the caller returns with fresh data in hand. ubus gains
nothing by being the one device_tracker that blocks — and its submit-only
round is what lets the request return without it.

## 8. How presence is decided

The rule R4 promises, and the reasoning behind every case. A device is
associated with exactly one Wi-Fi network at a time — it cannot sit on two
routers at once — so its sightings form a trajectory (home at t0, then
vacation at t30 after it roams) and only the most recent sighting describes
where it is now. That single fact drives the whole rule: presence is the
latest sighting, absence is what every router that has recently seen the
device confirms, and everything else is `unavailable`.

**Time constants.** W = `consider_home` (default 180 seconds, R2); the poll
interval is 30 seconds. W is the single time constant for three things:
sighting freshness, absence stickiness, and router liveness. The keep-home
window is what “recently” means: it absorbs the gaps that are not absence — a
phone that roamed to another router between two polls, a client that
re-authenticated, a router that rebooted — so a temporary absence does not
immediately become a costly `not_home`. The window is read live: an options
change recomputes that zone and republishes against it, and re-arms the expiry
timer on the new deadlines. Windows are per entry — the `home` entry may carry
180 seconds and the `vacation_home` entry 60 — and the engine applies each
zone's own window when it judges that zone's sightings, so per-zone presence
tuning is preserved, not lost. Absence stickiness is the attestation's own
zone's W: the attestation carries the zone it was attested in, and a
`not_home` holds for that zone's window after its last attestation — the same
departure lasts 180 seconds under the home entry and 60 under the vacation
entry. An attestation with no zone — stamped for a device with no active
sighting, never sighted or not yet re-sighted after a restart — is sticky for
the default window (180 seconds), the one window value the design fixes
independently of tuning. Router liveness also uses W: a router
is a valid witness — its zone counts as `complete` — only while its last
successful read of the client table is within W, and that clock is anchored
to the read's start, not the poll's completion, so a witness never outlives
the stamps its own read produced: the zone cannot attest an absence in a
gap where its newest observation still showed the device present. So a zone
with a longer `consider_home` keeps a router that has gone quiet counted as
a witness longer, exactly as it keeps that zone's sightings fresh longer —
one window, one trust horizon. The
router-unreachable repair threshold (~10 minutes, R6) is a separate clock that
only raises the repair; it never feeds completeness and never writes a router
off. Because completeness fails at W and the repair waits for ~10 minutes, a
zone can sit `incomplete` — stalling absence claims and leaving affected
devices `unavailable` — for several minutes before any repair appears. That gap
is deliberate: the repair is a user-notification clock, not a verdict input,
and it does land.

**Evidence kept per device.** The engine keeps exactly three things per MAC.
The *active sighting*: the most recent `(router, time)` pair across all
routers — a sighting is a WiFi association in the router's client table (§1). A
newer sighting supersedes the old one, and a superseded sighting never
re-claims the device. The *last absence attestation*: the timestamp of the
most recent attestation **and the zone it was attested in** — the zone named
by the active sighting at the moment it was stamped — or none.
And `Seen(D)`: the set of zones that have sighted the device since the last
Home Assistant start, held only in RAM, cleared on restart, and never
persisted.

**The record lifecycle.** Evidence is kept while a device is referenced, not
forever. A record dies when nothing references it anymore: no registry entry
names the MAC — loaded or not, so a registered offline tracker keeps its
evidence — no tracker subscribes to its verdicts, no hand-off is in flight, no
loaded zone lists it, and its `Seen(D)` holds no withdrawn zone's pending veto
(§9). The sweep runs at the end of every evaluation, keeping the
installation-wide dict proportional to referenced MACs instead of growing with
every guest the routers ever listed. Every condition a later sighting or a
reload restores: the reborn record walks the cold-memory path a restart
already walks, and the evidence a dead record held had no consumer — a newer
sighting clears an attestation anyway — so its loss changes no verdict anyone
can observe.

**The state.** Evaluated at every poll and expiry, in priority order:

1. `home` — the active sighting exists, its zone still lists the device, and
   `now − t` is within the keep-home window of the zone the sighting came
   from. The state is that zone (§3.5), `source` names that router. The
   router's current health is irrelevant: a fresh sighting holds its zone
   through the seer's death. Still listing is load-bearing: a replaced table
   — a polling-disabled poll that no longer sees the device, or a rehost —
   drops the claim at once, while a stamp simply ages out under its own
   window (Polling disabled, below).
2. `not_home` — otherwise, an attestation exists and `now − attestation` is
   within the keep-home window of the attestation's zone — the default 180
   seconds when the attestation carries no zone.
3. `unavailable` — otherwise.

**Attestation and the scoped veto.** The engine stamps or refreshes the
attestation — its timestamp and the zone named by the active sighting at that
moment — at a poll or expiry event where (a) no fresh active sighting claims
the device — it has aged out, or the device has not been re-sighted since a
restart, and a superseded stamp, however fresh under its own zone's window,
does not claim — and (b) every zone in the device's veto scope is `complete`
and does not hold the device's active sighting. A zone that holds only
superseded stamps does not hold the device: the superseded sighting is a
memory, not a location, and carries no veto (Most-recent-wins below), which
is what keeps a long-window zone from delaying the `not_home` of a device
that has already left it. The veto scope is `Seen(D)` when the device has
been seen since the last start; when it has not — a never-seen device, or one
not yet re-sighted after a restart — the scope is every *loaded* zone, the
conservative fallback, because there is no recent history to scope with. A
zone outside the scope is ignored even when its router is dead: a router that
has never seen the device carries no veto. This is the rule's heart, and it
has an honest cost — a phone that first roams onto an unreachable router's
network leaves no sighting there, stays out of `Seen(D)`, and can be attested
`not_home` while sitting in that zone. Pulling never-seen but unreachable
zones into scope would avoid that, but it would freeze every device's absence
claim whenever any router is down, the exact pathology this rule prevents;
R6's unreachable repair is the signal, and a recovered router's fresh sighting
re-homes the device. A dead router only vetoes *new* absence for devices it
has actually seen; it cannot freeze a device it never saw, and it cannot erase
an absence it attested before it died. For a device with no recent history —
never seen, or not yet re-sighted after a restart — the fallback flips to
conservative: the scope widens to every loaded zone and the tracker says
`unavailable`, because a false `not_home` that breaks Persons, “everybody
away” automations, and security logic is never worth guessing at.

**Rulings.**

- *Most-recent-wins across zones.* The globally latest sighting is the active
  one; a larger window on an older sighting never re-claims it. The device
  physically left, so the older sighting is a memory, not a location.
- *A fresh sighting claims `home` regardless of router health.* Grace rides
  through the seer's death.
- *A dead router vetoes new absence, not old absence.* An attestation already
  stamped stays sticky for W even after the router dies.
- *A newer sighting clears an older attestation.* Stickiness protects a
  stamped attestation from a router's death — that is no new information —
  but a strictly newer sighting *is* new information: it clears any prior
  attestation, so `not_home` can only issue from an attestation that
  postdates the device's last sighting. Otherwise an attestation stamped
  before a roaming gap would outlive the sighting that superseded it and
  issue a stale `not_home` in a zone that has since gone dark.
- *No write-off.* A dead router blocks completeness until the user fixes or
  removes it — that is what the repair is for. The algorithm never decides a
  router is irrelevant on its own.
- *Recovery to a zone is always a fresh sighting* — the device roams
  to a live router or zone, or a peer sees it. There is no path that restores
  a superseded sighting. Recovery to `not_home` does not require seeing the
  device again: a router that recovers answers once more — even with an empty
  table — its zone is `complete` again, and if every zone in the device's
  veto scope is complete the absence rule stamps `not_home`.
- *Removal leads to `not_home`, never `home`.* Removing a router drops its
  stamps, and its zone's completeness no longer waits on it, so a device last
  seen on it attests absence. Removal means “stop tracking through this
  router”, not “this device is home”.

**Restart behavior.** `Seen(D)` lives only in RAM, so a restart forgets which
zones hosted each device. Until current-uptime sightings rebuild it, every
device has an empty `Seen(D)` and the veto scope falls back to every *loaded*
zone — "loaded" meaning a live coordinator, because the engine merges only
loaded zones (§9); a withdrawn zone is out of the fallback scope, and its
`Seen(D)` veto — RAM — dies with the restart. The fallback is a *wider*
scope, not a retired veto: it is a superset of any `Seen(D)`, so it can only
add vetoing zones, never remove one. A restart therefore does not free a
device from a dead router's veto — it re-scopes it, and installation-wide at
that: one loaded zone with a dead router is not `complete`, and its
incompleteness vetoes *every* device's absence until each device is re-sighted
(narrowing its scope back to its `Seen(D)`) or the router is fixed or
removed. Within a single uptime the stale-visit veto is narrower but just as
real, and the spec owns it: `Seen(D)` only ever grows during an uptime — a
permanently removed zone is retired from it (§9) — so a device that
visited the vacation zone once keeps `vacation_home` in its `Seen(D)` until
the next restart, and a vacation router that dies afterward vetoes that
device's absence for the rest of the uptime. The honest alternatives are
worse: persisting `Seen(D)` would carry a stale visit across restarts into a
permanent, unescapable veto — `Seen(D)` never shrinks, so a visit from years
ago would pin the device through that zone's dead router forever — and
bounding `Seen(D)` by a multiple of W would reintroduce the very time
parameter the single-W design exists to avoid. RAM-only keeps the veto
escapable by re-sighting and costs no storage lifecycle; its price is the
post-restart slowdown, which is conservative — `unavailable`, never a wrong
`not_home` — and named by the router-unreachable repair (R6).

**Expiry without polls.** Every publication re-arms a timer for the earliest
pending deadline — a retained sighting about to leave the keep-home window, or
the oldest router witness about to lapse (`last_success + W`) — and each
firing re-arms for the next, so no stamp outlives its own claim and no lapsed
witness keeps vouching. A sighting deadline recomputes and publishes the zone's
presence and stamps an attestation if the veto is satisfied — so `home →
not_home` arrives on time even when nothing is being polled. A witness
deadline fires a *completeness publication*: it recomputes `complete`, because
the router that left the witness horizon ends the zone's ability to vouch for
absence. An evaluation re-checks that horizon live against the current clock:
the published `complete` flag is only as fresh as its publish, and a witness
that has lapsed in real time vetoes even while a stale flag has not yet been
republished. That deadline is load-bearing for an empty-table read — `complete` is
true but no sighting is retained, so no sighting deadline arms the timer — and
for the gap between a router going dark and its failed polls republishing:
without it another zone's expiry could attest `not_home` through a stale
`complete` after the witness lapsed, the one false-absence path the veto rule
exists to prevent. The reverse decay is not
on this timer: a `not_home` attestation ages into `unavailable` when the next
settle re-evaluates it — and every poll settles, success or failure alike
(§6), so with polling on the decay lands within one poll cycle even when
every router is dark, because a dark router makes polls fail, not stop. Only
a polling-disabled entry holds its last attested `not_home` across dark
routers: the inert window never elapses, so even a triggered poll
re-evaluates against it without decay, and the attestation holds until the
device is re-sighted or Home Assistant restarts.

**Provenance.** There is no separate trajectory list. The engine's active
sighting *is* the provenance — it names the router, its zone, and the hostname
the device last reported — and `Seen(D)` records which zones have seen the
device since the last Home Assistant start. The latest sighting is the
trajectory's current point; everything older is superseded and kept nowhere.

**Polling disabled.** With the entry's polling preference off there is no
interval tick to anchor a window, so the window is inert — an “indefinite”
sentinel makes every lapse check read a window that never elapses, and nothing
ages out on a timer. Presence moves only when a poll completes, and each
completed poll *replaces* the router's table instead of merging into it: the
latest answer is the current truth, and a client the latest poll did not see
must not count as in the zone on a stale sighting. Because the inert window
never prunes, the zone's last table keeps holding every device it saw — but
holding a stamp is not listing: a zone vetoes absence only by being
incomplete or by holding the device's *active* sighting (§8, attestation),
and a superseded stamp in an unpruned table is neither. So a polling-disabled
zone cannot freeze the absence of a device whose active sighting lives
elsewhere; it holds its own devices until its next poll replaces the table.
The follow-up refresh chases any change a poll's skip missed through the
queue's skip record (§4, PollQueue), re-submitting each missed address once
the in-flight poll it skipped past has settled and a free slot is available,
so the chase neither spins nor waits on unrelated slow routers.

**Attributes.** `source` is the host of the subentry with the freshest
sighting — "usable" here means *fresh* (within the window), not "from a healthy
router": a fresh stamp from a dead router still claims `home` and still names
its router, per the Rulings above. It disappears with the stamp. `hostname`
comes from that stamp, falling back to the most recent hostname known inside
the window — that fallback is read from the zone's retained `ClientView`, which
holds the router's stamps and their hostnames pruned to the window. `in_zones`
is the zone recorded in that stamp plus the zones enclosing it, and is empty whenever there is no
fresh sighting (§3.5).

**Publishing.** A verdict reaches the state machine only through a live
tracker: state updates publish only when the entity is enabled, its device
has not been disabled, and its config entry has not been disabled. The
engine decides presence for every client regardless — a client whose
tracker is disabled or absent simply has no publisher (R10).

## 9. Error handling

The fact that ties every failure behavior together: **an entry that is not
loaded informs the global presence with nothing.** A disabled entry, an entry
waiting on a setup retry, one that failed to load (`SETUP_ERROR`), and one
whose migration refused to complete (`MIGRATION_ERROR`, §11) have no
coordinator, poll no routers, and publish no verdict; the engine merges only
the loaded zones (§8). When a loaded entry stops being loaded, the engine
withdraws its zone: its routers publish nothing, and its trackers — live
objects on the unloaded entry's platform — go unavailable. The withdrawn
entry keeps registry ownership of its trackers: the unload itself moves
nothing; ownership moves on any latest-sighting change whose reporting entry
is loaded (§4, Ownership) — the unloaded owner has no live object to hand
off to and its trackers have already gone unavailable with the unload, so
holding ownership there would let a failed entry suppress a surviving zone's
verdict — or on permanent removal (§4). A reload cycle that changes no
sighting still moves nothing, so Core's own reload cycles (enabling a
tracker reloads the entry, below) restore the same ownership on reload
instead of churning every device installation-wide; the churn a down-owner
window allows is bounded to the devices a surviving zone actually sights
during it — the same flicker cost a roaming device pays. A device whose only
witnesses were in the failed zone has no loaded evidence behind it and goes
`unavailable`; a device a surviving zone also sees moves to that zone's
owner on its next latest-sighting change and publishes from there, without
waiting for the failed entry to load. The withdrawn zone also stays in the `Seen(D)` of the devices it
sighted: `Seen(D)` is a historical record, and a withdrawn zone is not
`complete` — it may still be holding the device — so it keeps vetoing new
absence claims for those devices until the zone loads again and answers a
poll. That is the *temporary* withdrawal case — a disabled or failed entry
can load again, so its veto waits for it. A *permanent* removal is
different: an entry deleted, or rebound to another zone, can never load that
zone again, so the engine retires the removed zone from the `Seen(D)` of the
devices it sighted at once; leaving it would veto those devices' absence
until a restart instead of until a reload. A restart retires the withdrawn zone's veto twice over: its `Seen(D)`
entries are RAM and cleared, and the post-restart fallback covers loaded
zones only, so the withdrawn zone is out of scope until it loads again (§8,
Restart behavior) — a loaded zone with a dead router is the opposite case:
restart widens its veto rather than retiring it. No failure state may invent
a verdict (R4), and no failure state may darken a verdict the surviving zones
still stand behind.

- **A persistently failing router raises a repair, not just a log.** Logging
  a failed poll is requisite but not sufficient — a log line is not
  discoverable. A router that has not answered a poll successfully for more
  than 10 minutes raises the router-unreachable repair bound to its
  subentry; a successful poll deletes it; a router that never answered is
  measured from when the entry came to know it. Rejected credentials — or an
  account the router will not let read its Wi-Fi clients — raise their own
  repair on the first rejection, also deleted by a successful
  poll — the two repairs have deliberately different lifecycles: the
  unreachable clock waits out a network blip, while a rejected credential is
  definitive from the first failure (R6). The zone coordinator owns both
  issues (R8).
- **Non-polling entries are the peculiar case.** With polling disabled there
  is no interval tick (§8), so the 10-minute clock has nothing to run
  against: an entry the user polls on his own schedule can legitimately go
  hours without a poll, and that is not a failure. There, failure is only
  observable on a triggered poll — a manual refresh (§7) or a follow-up chase
  after a subentry change (§6) — so a triggered poll that fails raises its
  repair at once, with no grace window: the credentials repair for a refused
  account, the no-interfaces state for a router that answers with no enabled
  access point, the router-unreachable repair otherwise — there is no
  background retry that might heal the router on its own, and the user is
  standing right at the trigger. The next successful triggered poll deletes
  it.
- **Entry-level failures keep their own repairs.** The zone-binding repairs
  (no zone, dead zone, contested zone) are raised alongside the load or
  migration failure that produced them and stay visible until resolved
  (§3.1, §11); the entry's own setup deletes them once it loads cleanly, and
  Core deletes them with the entry. No failure state above is silent: each
  one has a repair or a visible entry state behind it.

**Enabling a tracker reloads its entry.** Core requires it — the registry
update handler's own comment: “Enabling an entity requires a config entry
reload, or HA restart” (`components/config/entity_registry.py`). The reload
is Core-side and automatic: `EntityRegistryDisabledHandler`
(`config_entries.py`) hears registry updates that change an entity's
`disabled_by`, skips entities that are still disabled, and schedules a
batched reload of the entry after `RELOAD_AFTER_UPDATE_DELAY` (30 seconds)
for the ones just enabled — a user clicking through several entities gets
one reload at the end. ubus supports unload (`async_unload_entry`), so the
reload path applies — never a restart. On reload the platform recreates the
entry's trackers; the one just enabled is added, and its subscribe bootstrap
hands over current merged presence. While the entry reloads it is, briefly,
an unloaded entry: the rules above apply for those seconds, and devices only
it witnessed may read `unavailable` until the bootstraps restore them.
Ownership is unchanged by the cycle — the same entry, the same sightings.

## 10. Test plan

The design's claims are only as good as the tests that pin them. At the very
least, the rewrite's suite must establish:

- **The five revision regressions, provably.** A poll whose router answers
  with an unreadable Wi-Fi state publishes nothing and raises the matching
  repair; a shrunken
  keep-home window re-judges retained views at once and attests nothing from
  expired evidence; a lapsed witness vetoes through a stale `complete` flag;
  a YAML zone blink stands down the zone-removal re-check; and an address
  entered bracketed is refused as the same router.
- **Every case of §8's rule, provably.** Unit tests for the
  presence engine drive synthetic sightings and assert the resulting state,
  `in_zones`, `source`, and `hostname` for each case — a fresh sighting holding
  its zone through the seer's death; a scoped veto stamping `not_home`;
  attestation stickiness holding `not_home` for the attestation's zone's W
  after the router dies, then decaying to `unavailable`, measured under two
  entries with different windows (the attestation carries its zone); a
  superseded-but-fresh stamp in a longer-window zone delaying no `not_home`
  (only the active sighting vetoes); a zone that has never seen the device
  failing to veto even while its router is dead, while a zone that has seen it
  does veto; the never-seen and post-restart fallbacks requiring every
  *loaded* zone to be complete, and one loaded zone with a dead router
  pinning absence installation-wide until each device is re-sighted; a
  larger window never re-claiming a superseded sighting; and
  the polling-disabled variant — so no case rests on inspection alone. The
  cases are the spec; an untested case can rot silently.
- **The engine's merge and ownership rules:** cross-zone merge carries the
  latest sighting's zone, ownership moves with the latest sighting,
  and `engine.subscribe` keeps a device publishing its state while no router
  sees it (age-out still fires).
- **The engine↔entry protocol (§4):** creation is routed to the owning entry
  (the engine directs, the entry creates and owns), an entity bootstraps its
  current state on `engine.subscribe` at `async_added_to_hass`, creation
  precedes reporting, and an owner failure moves its devices to a surviving
  zone that still sees them or leaves them `unavailable`.
- **The poll queue:** the global cap, the deferred FIFO's arrival order, the
  no-dupe rules, mutual exclusion between in-flight and deferred, and
  settle-drains-FIFO (§4, §6); an in-flight skip is recorded, and the chase
  re-submits the missed address on the settle; the subentry flow rejects an
  address another entry configures.
- **Live reconfiguration and manual refresh (R5, R7):** the signature guard
  discards an in-flight poll under old settings, a change re-polls right
  away, and `homeassistant.update_entity` requests the rounds through the
  debounced refresh and returns without waiting for answers.
- **Error handling (§9):** a failed entry contributes nothing while a
  surviving zone's verdict stands; the 10-minute repair raises at the
  threshold and deletes on success; the non-polling immediate-repair rule.
- **Migration (§11):** first-enabled-entry keeps `home`; the first-entry
  slot is held permanently — a non-home first entry does not free `zone.home`
  for a later one; the zone inference
  counts a tracker with no `associated_zone` option as reporting for
  `zone.home`, so a named zone mixed with an unnamed tracker refuses;
  subsequent entries refuse to complete and land in `MIGRATION_ERROR`; a
  legacy entry arriving after a CEV 3 entry already holds `zone.home`
  refuses instead of contesting the binding; dedupe-first removes identical
  duplicates; transfers adopt the survivor's engine when it has already
  bootstrapped; the repair flows'
  consolidate and zone-assignment paths — including `async_retry_migration`
  completing the migration, the first production use of that API (§13, item
  2); the YAML path still creating config entry version (CEV) 1 entries that
  the legacy-entry machinery migrates at once, on the same startup.
- **Flows and repairs:** zone-picker defaults and uniqueness abort;
  reconfigure rejection; load-time validation (no-zone, dead-zone, contested
  → `SETUP_ERROR`); the deleted-zone repair's two ways out; the entry's own
  setup clearing its repairs on a clean load.
- **The state contract (§3.5):** time-based zones, the claimed-zone-plus-enclosing
  `in_zones`, the friendly-name state, and the `STATE_HOME` exception.
- **Enabled-ness (R10):** a newly spotted client gets its tracker created
  disabled by default — registry entry and device exist, no state, no
  subscription — while the engine still tracks the client; enabling it
  reloads the entry and the bootstrap feeds current presence; a user-disabled
  tracker survives reparenting still disabled; a user-deleted tracker is
  recreated when spotted again, in the enabled state it had at deletion — an
  enabled one returns enabled, a disabled one returns disabled; migrated
  trackers keep their enabled state.

## 11. How the migration works

There are two migrations we must support:

* The existing path of migrating YAML to config entry version (CEV) 1 —
  kept, but not literally as-is: `ConfigFlow.async_create_entry` stamps the
  result with the flow's `VERSION`, now CEV 3, so the import flow sets the
  result's version back to CEV 1 before the entry is created. The import
  flow that `device_tracker.py`'s `async_setup_scanner` triggers therefore
  still creates one CEV 1 entry per YAML router, carrying legacy router data.
* The new path of migrating the legacy flat entries — CEV 1 and CEV 2 — to
  CEV 3: machinery we add. It runs at integration load and again whenever
  the YAML import creates an entry: the import stamps each one CEV 1, and
  the version mismatch with this handler's CEV 3 triggers the standard
  `async_migrate_entry` on the same startup — no separate hand-off. The
  machinery migrates every legacy entry, including the ones the import
  created. This is the tricky one, and we describe it here at length.

### Migrating the legacy entries to CEV 3

The zone schema is CEV 3, not CEV 2: the released integration already writes
flat version-2 entries (that release dropped the ``dhcp_software`` key), so
version 2 is a legacy shape — every legacy entry, CEV 1 or CEV 2, migrates to
CEV 3. At component startup — before any entry is set up, the migration needs
to assign a zone to a config entry, then deal with the rest of the config:

- **The first enabled entry keeps `home`.** The migration sorts the entries
  by ID and takes the lowest enabled one: it becomes the `home` zone and keeps
  its title; its router becomes its only subentry at entry schema version 3.
  The legacy ``dhcp_software`` key does not carry over into the subentry —
  names come from the router's leases whatever the DHCP software is.
  During migration, this entry gains a `CONF_ZONE` equal to `zone.home` —
  unless its existing trackers' `associated_zone` options already name a single
  existing zone, in which case the entry takes that zone instead, so a router
  the user had tied to, say, `vacation_home` does not silently become `home`.
  A tracker whose options name no zone reports for `zone.home` by default, and
  those inherited defaults count alongside the named ones — reporting for a
  zone is absolute, whether explicitly bound or inherited, just as no two
  config entries may report for a zone whether explicitly configured or
  inheriting `zone.home` by default. Two different named zones, or a named
  zone mixed with the inherited `zone.home`, are mixed assignments and leave
  the zone decision to the repair, as they do for subsequent entries. The
  pass also respects zones already bound: `zone.home` is offered to the
  entry only while no other entry — a CEV 3 zone entry — holds it; when a
  CEV 3 entry already bound `zone.home`, the entry does not take `home` and
  follows the subsequent-entry rule instead — refuse, `MIGRATION_ERROR`,
  repair — never a contested binding that §3.1's load-time validation would
  reject. The first-entry slot is held permanently: an entry that reached
  CEV 3 keeps it, so a later entry never auto-takes a zone by fall-through — not
  even when the first entry took a non-home zone and `zone.home` is free.
  A later entry takes a zone only through its repair, whose options include
  the free `zone.home`.
  `aioubus` normalizes every MAC the router reports to a canonical lowercase,
  colon-separated form at parse time, and the tracker's unique ID *is* that
  MAC address — Core's `ScannerEntity.unique_id` is the MAC address — so one
  MAC resolves to one tracker entity across entries via the registry's
  seizure. The entity ID is Core's slugified form of it (underscores as
  separators). Both forms are already in place when this migration runs: the
  normalization shipped with `aioubus` before any CEV 3 entry exists, so the
  migration adds no identity step. The device registry lowercases MAC
  connections too, but that is value normalization, not cross-entry dedup:
  connections are unique *per config entry*, so two legacy entries can each
  hold a device for the same MAC (a seizure can leave the old one orphaned).
  Where the migration consolidates entries it must reconcile those duplicates
  to one device — folding the departing entry's links and user settings into
  the device the survivor already has — because transferring a second
  same-MAC device into an entry that already owns one raises
  `DeviceConnectionCollisionError`. Entity IDs stay exactly as they were, so
  Persons, scripts, and entity automations keep working; the migration never
  edits them. The fold does remove the departing device, though: a device
  automation tied to it (an enters/leaves trigger, say) fails validation
  until the user re-points it at the survivor — the one reference
  consolidation cannot preserve, since Core allows one device per MAC per
  entry and the departing entry is deleted with its devices.
- **Subsequent config entries are not migrated.**
  Each additional entry's migration **refuses to complete**: the migration
  handler raises the repair and then fails the migration by raising
  `ConfigEntryError` without writing anything, so the entry stays at
  its legacy version with its data untouched and lands in Core's
  `MIGRATION_ERROR` —
  the non-recoverable state for entries whose migration cannot finish.  The
  exception is patterned on Cookidoo's migration
  (`cookidoo/__init__.py`): carry `translation_domain`, `translation_key`,
  and `translation_placeholders`, and return nothing — `None` is success,
  and a core integration must not return a boolean from
  `async_migrate_entry`; for a built-in integration Core turns that into a
  bug-report `RuntimeError` instead (`config_entries.py`, architecture
  discussion #1463).  Alongside the failure, we raise a **repair issue**
  for the user to either (a) **consolidate** this config entry into the
  first config
  entry assigned to `zone.home` (move its router into the first config entry
  and delete this one — Core deletes the repair with the entry), or (b)
  **select a unique zone** for it: the repair flow writes `CONF_ZONE` into
  the entry's data and calls `async_retry_migration`, which re-runs the
  migration — it now sees a zone, completes at version 3 (its router converts
  into a subentry, `CONF_ZONE` is set), the entry loads, and its own setup
  deletes the repair.  Until the user resolves the repair, the failed entry
  contributes nothing: its routers do not poll and it publishes no verdict.
  This is the one place the
  zone model needs a migration rule, because zone uniqueness (R2) cannot be
  assumed for an install that predates it.  Fortunately for us, installs with
  two+ config entries are very rare — they malfunction horribly — so we can
  expect this corner case of multiple config entries to be very, very rare.
- **Duplicates** (two entries pointing at the same router): dedupe runs
  first — the startup pass removes identical duplicates globally, before the
  subsequent-entry rule is applied to what remains, so fail-and-repair only
  ever meets entries that differ — a startup removal that fails is the one
  exception: the pair stays, and the conflict repair carries an identical
  variant, naming the configurations identical and recording no differences.
  When the two configurations are identical
  the duplicate is removed like any other
  merged entry (logged at INFO level, no repair), and the router keeps being
  tracked through the surviving subentry — but it is not thereby true that the
  duplicate carries nothing to retain. Identical router settings do not imply
  identical registry contents: entity and device ownership is split by who
  created what first, and an offline client may be owned only by the duplicate.
  Removing the entry purges its registry records, so the startup pass must
  transfer them first — re-parenting the duplicate's entities and devices to
  the survivor — or Person and automation links dangle until the client is
  rediscovered. The same obligation binds the repair flows that remove a
  refused entry (consolidate, merge, remove): each purges the entry's
  registry records with it, so each must transfer them to the surviving
  entry first — a refused entry never loads again, so nothing else would
  re-parent its offline clients' records before the purge. That transfer is
  registry-driven (re-parent by
  `config_entry_id`), not sighting-driven: dedupe runs before any entry loads,
  so the engine's `Seen(D)` is still empty.  The repair transfers run after
  the survivor has bootstrapped, so they also adopt the records into the
  survivor's engine — re-running §4's registry seeding so the transferred
  offline trackers stand up and attest their absence instead of standing as
  registry ghosts. Consolidation is the exception to the instant attestation:
  it moves the refused entry's router into the survivor as a new subentry,
  and a router that has not answered makes the zone not complete — so the
  survivor republishes its zone before the transfer, and the adopted
  trackers stand up unavailable until that router's first table arrives
  instead of a false absence attested from the previous one. The adoption is
  a no-op while the survivor has no zone, because the dedupe pass runs
  before any entry loads and that entry's bootstrap seeds the records then.
  The address goes to an
  already-migrated owner regardless of ID or enabled state; among pending
  entries the lowest-ID enabled one takes it — a disabled pending entry is
  dormant and cannot block an enabled one.  When they differ, the duplicate
  is kept in place instead and its config entry fails to migrate with
  `MIGRATION_ERROR`; a repair on the failed entry records the differences
  (never a password or any secret value) until the conflict is resolved:
  the repair flow either consolidates the duplicate itself — matching its
  settings to the survivor, moving its router in, and removing the duplicate —
  or removes the duplicate entry outright. Consolidation must not route
  through `async_retry_migration`: retry runs the migration under the entry's
  `setup_lock`, and the merge's `async_remove` of the duplicate takes that
  same non-reentrant lock and deadlocks the repair; the flow does the
  update-verify-remove directly, outside the migration callback.
- **Disabled entries** of the old model: handled by the subsequent config
  entries algorithm above; a disabled pending entry cannot block an enabled
  one, so the enabled sibling migrates while this stays dormant. The minute
  the dormant entry is enabled its migration runs and refuses to complete —
  `MIGRATION_ERROR` — and the repair to address the issue will be raised.
- **Expected failures** (an entry that cannot be unloaded, say): the entry is
  left in place whole, a repair is raised, and the rest of the migration
  continues. **Unexpected failures**: the entry is likewise left in place
  whole and stays visibly at its legacy version — a visible entry state, not a silent
  log line (§9: “a log line is not discoverable”) — and the pass continues
  with the remaining entries; one entry's bug must not block the others.

**Conflict handling** lives outside this section: the load-time uniqueness
check, the reconfigure rejection, and the deleted-zone repair flow are
runtime policy, documented with the zone binding in §3.1. This section
covers only the migration-time defect.

### YAML entries join the legacy-entry migration

The YAML import path is kept as-is: it still creates one CEV 1 entry per
router in YAML, and the host-level uniqueness abort still applies — but that
check must be subentry-aware: a router already configured as a CEV 3 subentry
no longer appears in any entry's `data` or `options`, so matching only those
would miss it and re-import the unchanged YAML on every startup, each
re-import landing in the subsequent-entry refusal and conflict repair. The
abort must resolve the host against both legacy entry data and CEV 3 subentry
addresses before creating an imported entry.  The check precedes the flow's
login await, so an address claimed in between is not a silent duplicate: the
imported entry lands in the legacy-entry pass on the same startup, whose
address-conflict rule refuses it with a conflict repair — the same
enforcement that guards every other legacy arrival.  Those
entries are not special, but their arrival is: the legacy-entry pass is not
a one-shot startup ritual — the import hands each entry it creates straight
to the migration machinery at once, so a late import is migrated on the
same startup instead of waiting for the next restart. The machinery migrates
them by the same rules — the first enabled entry keeps `zone.home` only while
no entry already holds it (a CEV 3 entry that bound `zone.home` on an earlier
startup keeps it; the late CEV 1 entry then refuses to complete and raises
the repair, whose consolidation option subsumes it into the `zone.home`
entry — a unique zone is the alternative).

Enabled-ness needs no migration action: existing trackers keep whatever
enabled state they have, and a migrated entry's newly spotted clients get
trackers born disabled, like every other scanner integration (§4, R10).

## 12. Why — quick answers

**Why is an entry a zone, not a router?** Because the consumer that matters —
Person — reasons about *places*. A tracker whose state names the zone is a
zone detector; a tracker whose state is a bare `home` is not. Binding entries
to zones makes the state meaningful without inventing a new state vocabulary:
Core's device-tracker base already returns a zone's identity, and Person
already consumes it.

**Why one entity per device instead of one per device per zone?** Because two
entities for one phone split Person's `latest_connected` selection into a race
between duplicates (§3.3). One entity per device, carrying the zone of the
latest sighting, is what Person's precedence logic is built to consume. The
shared `device_tracker.MAC` unique ID is the registry's default for this — the
machinery is *keeping* one creator, not building a new identity scheme.

**Why a global engine instead of one entry owning everything?** Because
entries are now zones the user creates and removes freely, and presence is an
installation-wide fact. A per-entry owner would orphan the trackers when its
entry went away; a global engine keeps them pinned to the device. The engine
is where the installation-wide verdict is computed, yet it stays passive — it
does not poll and does not own entry structure.

**Why do per-entry `consider_home` windows survive?** Because the engine judges
each sighting under its own zone's window, and the active sighting is the
globally latest one (§8). A `vacation_home` sighting at 60 seconds ages out on
its own window; the `home` sighting it superseded does not re-claim the device
even though home's window is 180 seconds — the device physically left, so the
older sighting is a memory, not a location. The state and `in_zones` both
follow the latest sighting (§3.5). The same ruling carries the veto: a
superseded stamp, however fresh under its own zone's window, holds no claim
on the device, so a long-window zone never delays the `not_home` of a device
that has already left it (§8, attestation).

**Why is the poll queue shared across the whole installation and long-lived?**
The cap is global because the budget it enforces — concurrent connections and
event-loop pressure on the routers — is installation-wide, not per entry; and
polls outlive entries — a poll started by a coordinator that has since shut
down still settles, and its slot must not go unspent. The queue already spans
entries, so the deferred FIFO the zone model adds lives in one place instead of
per coordinator.

**Why are results discarded instead of polls cancelled?** Cancellation forces
every owner of in-flight state to handle a half-finished world. Polls always
settle; the result callback discards what is no longer valid (shut down,
router removed, settings changed mid-poll) and applies the rest.

**Why doesn't the manual refresh block until fresh?** Because the answers do
not exist when the round returns: a round only submits its routers to the
queue (§6). `CoordinatorEntity`'s hook does await a refresh — the standard
debouncer runs it inline when free and coalesces bursts into one pending
follow-up (§7) — but for a submit-only round even that awaited run finishes
with no answer in hand, so ubus mirrors the hook's shape and keeps its
return-at-once as a property of the round, not of a non-blocking debouncer
Core does not have. Freshness arrives by publication
instead: every answer is published the moment it lands, so a requested round
refreshes the tracker within seconds without any caller waiting for it (§7).

**Why arrival order?** With a global cap, somebody is always skipped. Serving
the submit that has waited longest makes the skips rotate instead of
permanently starving whichever routers the config order happens to put last,
and the key is globally comparable by construction: one queue, one arrival
record, nothing to reconcile across zones.

**Why does each module own only its own repair issues?** So every issue the
interface shows describes state the very module that created it produced —
issues can never outlive or contradict the state behind them.

**Why does the clients-updated signal carry the changed MACs?** So a consumer
can scope its reaction to what actually changed; the trackers themselves are
fed through the engine's per-client subscription and rewrite their state only
for their own client — one signal for the whole fleet would make every
consumer wake on every answer.

**Why does a reconfigured router keep its retained table until the next poll
answers?** The old settings' sightings are still the best available evidence
for one tick; the signature guard makes sure the in-flight poll under the old
settings is discarded rather than applied, and the next poll refreshes under
the new settings.

**What does a router's health actually decide?** Not presence — a fresh
sighting claims its zone regardless of whether the seer is still up, because
the sighting is evidence the device *was* there and the grace window holds it
while fresh; a router's death does not retroactively un-see it. Health decides
*witnesshood*: a router counts toward its zone's `complete` only while its
last successful table read is within the window — anchored to the read, not
the poll's completion, so the witness never outlives the stamps it produced
(§4) — and a zone that is not `complete` cannot vouch for absence. So a dead
router holds its last sighting's freshness, then blocks new `not_home`
claims for the devices it has seen (§8).

**Why doesn't a dead router's device become `not_home` once `consider_home`
passes?** Because the router's failure is evidence about the router, not the
device — the client may still be associated beside it, and nobody can ask. The
dead router's zone is in the device's `Seen(D)` (it was seen there) but is not
`complete`, so the scoped veto blocks the absence claim (R4): `not_home` would
assert an absence no live router confirmed, and Persons and away automations
read that flip as real (§8). The device stays `unavailable`, and the
router-unreachable repair (R6) names the cause. Recovery to `not_home` needs
no fresh sighting — the fixed router answers again, even with an empty table,
its zone is `complete` once more and the absence rule stamps `not_home`;
recovery *to a zone* is always a fresh sighting — the device roams to a live
router, or a peer in the zone sees it.

**Why do second-and-later entries fail to migrate with a repair instead of
being merged automatically, or disabled?** Because zone uniqueness is a user
decision, not a fact the migration can infer: two home-router entries might
both belong to
`home` (consolidate) or one might be a second home (assign a zone). Failing
the entry and asking is the only honest move — and it must fail rather than
disable, because Core hides every repair bound to a disabled entry, leaving
the user with no visible path back. It carries none of the hub manager's
merge machinery.

**Why does ubus follow the scanner's disabled default instead of overriding
it?** To do what every other scanned-network integration does, and to avoid
re-creating the entity spam the 2026-10 Core refactor removed: guests and
randomized-MAC clients arriving as enabled trackers. Trackers are born
disabled and the user enables the ones they use; the engine still tracks
every client, so enabling a tracker reloads the entry and feeds current
presence at once. The cost is that presence for a client stays inert until
its tracker is enabled; the finer-grained direction R10 defers —
subentry-level wireless ignores — would go further.

## 13. Open questions

Recorded so the rewrite does not paper over them. None blocks the design; each
is an implementation decision.

1. **Legacy multi-home installs.** An install whose extra entries are
   genuinely more home routers: does the consolidation repair default to
   merging them into `home`, or always ask? The repair asks; whether a
   sensible default can be offered is open.
2. **First consumer of `async_retry_migration`.** No core integration calls
   the retry API yet — only Core's own tests do — so ubus's repair flows will
   be the first production callers; the full repair-flow / retry / load
   sequence needs its own tests.
3. **The direction channel.** §4 now fixes it: the engine delivers a creation
   direction as a direct call into the entry's controller — ubus code wrapping
   `async_add_entities` / `EntityPlatform.async_remove_entity`, reached via
   `coordinator.config_entry` — not as a signal. What remains is the
   controller's exact shape (where it hangs off the entry and its method
   signatures), an implementation detail.

## 14. Where to look

The module layout below is the **target** design — where each piece of the
zone model lives. The Status column marks each file *new* (yet to be
written), *adapted* (reworked from the existing integration), or *removed*
(absent from the target).

| File | What lives there | Status |
|---|---|---|
| `__init__.py` | entry lifecycle wiring; the legacy-entry migration handler and startup pass; the update listener's routing; engine bootstrap | adapted |
| `coordinator.py` | the per-zone data coordinator, router state, the data model, per-zone presence computation and publication, rounds, `consider_home` | adapted |
| `poll_queue.py` | the shared poll queue — the sole owner of in-flight polls and of the deferred FIFO, and the installation's one drain | adapted |
| `device_tracker.py` | the tracker platform: tracker creation, the entity (state, availability, attributes, the thin submit-only `async_update`, the dynamic zone override), the legacy YAML import | adapted |
| engine module | the global presence merger: cross-zone merge, §8 verdict computation (active sighting, `Seen(D)`, attestation, scoped veto), directing entries to create/move entities, `in_zones` | *new* (name TBD) |
| `config_flow.py` | the zone-entry flow (zone picker, uniqueness abort, zone reconfigure), the router subentry flow, the options flow | adapted |
| `const.py` | domain, storage keys, schema version, defaults, the signal name, the zone option | adapted |
| `hub.py` | the hub lifecycle manager: hub identity, migration, merging, device consolidation and re-parenting | *removed* |