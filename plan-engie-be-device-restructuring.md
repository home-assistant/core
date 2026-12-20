# ENGIE BE Device Restructuring — Implementation Plan

Status: implemented 2026-12-20. All 184 tests pass. Lint clean (ruff, pylint, mypy).

## Problem

ToU slot sensor EAN suffixes are lost when a cross-source reload wipes in-memory
suffix state. A supplier sensor that had an EAN suffix (from 2+ meters) loses it
when a network-triggered reload recomputes suffix status from scratch.

Root cause: `translation_placeholders` cannot be updated in-place via the entity
registry. Entities must be recreated to change their suffix, forcing a
reload-to-rename anti-pattern — the only integration in HA core doing this in a
sensor platform.

Bug confirmed via failing test (see `engie-be-tou-suffix-bug-research.md`).
Blocks PR #198937 (network ToU sensors).

## Chosen Fix: Device Restructuring with Child Devices

Each EAN (service point / metering point) gets its own child device under the
BAN (household) parent device. The device name provides the distinction between
meters — no entity name suffixes, no reload logic, no bug.

EAN = service point (metering point), confirmed via APK decompilation of the
ENGIE Smart App. Hierarchy: Customer Account → BAN → Premise → Service Point
(EAN) → Grid Meter (day/night registers within an EAN).

## All Settled Decisions

| # | Decision | Choice |
|---|----------|--------|
| 1 | EAN semantics | Service point, confirmed via APK analysis |
| 2 | Bug blocks #198937 | Yes — fix before merging network ToU |
| 3 | Breaking change | Accepted with migration path |
| 4 | Scope | Price + ToU slot sensors move to EAN child devices |
| 5 | Topology | Child devices: BAN parent → EAN children via `parent_device_id` |
| 6 | EAN device name | Full EAN with suffix (e.g., `541448820070414088_ID1`) |
| 7 | BAN device role | Parent container for peaks + EPEX sensors only |
| 8 | Migration | Keep unique_ids, auto device_id update via entity registry |
| 9 | Display name change | Acceptable — entity_ids stay stable |
| 10 | Price `_with_ean` suffixes | Remove — redundant with per-EAN devices |
| 11 | Library changes | None — aioengiebelgium 0.18.1 exposes everything needed |
| 12 | Config entry version | No bump — registry handles migration automatically |
| 13 | Architecture discussion | Not needed — child devices are established convention |
| 14 | PR sequencing | This restructuring PR first, then rebase #198937 |
| 15 | Timeline | HA 2027.1 release cycle |

## What Gets Deleted

- `_TouKnownSensors` dataclass and `known_tou_sensors` dict tracking
- `_tou_names_outdated()` function
- `_async_reload_once_to_rename_tou_sensors()` callback
- `known_tou_sensors.clear()` before reload
- `hass.config_entries.async_schedule_reload()` call in sensor.py
- `_duplicate_type_eans()` function
- `_energy_type_key()` function
- `_FALLBACK_TYPE_KEY` constant
- `_ENERGY_TYPE_KEYS` constant
- All `_with_ean` translation keys in strings.json (price and ToU)
- `ean_suffix` parameter from `EngieBePriceSensor.__init__`
- `ean_suffix` parameter from `EngieBeTouSlotSensor.__init__`
- `translation_placeholders` with `ean_suffix` from both sensor classes
- The `unsuffixed` field from `_TouKnownSensors`
- `_has_several_slot_meters()` function
- `_TouSensorKey` NamedTuple (replaced by simpler keying)
- `_tou_slot_keys()` function
- `_new_household_tou_sensors()` function
- `_new_tou_sensors()` function
- `_PriceSensorKey` NamedTuple (simplified — no more duplicate-type tracking)

## What Gets Created

### Device Structure

```
BAN device (parent, SERVICE, existing)
├── name: consumption address (e.g., "Lindestraat 27, 1000 Brussels")
├── identifiers: {(DOMAIN, ban)}
├── peaks sensors (unchanged)
├── EPEX sensors (unchanged)
│
├── EAN child device (ChildDeviceInfo, NEW)
│   ├── name: full EAN with suffix (e.g., "541448820070414088_ID1")
│   ├── identifiers: {(DOMAIN, ean_with_suffix)}
│   ├── parent_device_id: <ban_device_id>
│   ├── price sensors for this EAN
│   └── ToU slot sensors for this EAN
│
└── EAN child device (ChildDeviceInfo, NEW)
    ├── name: full EAN with suffix
    ├── identifiers: {(DOMAIN, ean_with_suffix)}
    ├── parent_device_id: <ban_device_id>
    ├── price sensors for this EAN
    └── ToU slot sensors for this EAN
```

### API Used

- `ChildDeviceInfo` from `homeassistant.helpers.device_registry`
  - Fields: `identifiers`, `name`, `parent_device_id`, `translation_key`, `translation_placeholders`
- `async_get_or_create_child()` or entity `device_info` with `ChildDeviceInfo`
- Available in HA 2026.9+, confirmed present in 2027.1.dev

### Sensor Changes

**EngieBePriceSensor**:
- `device_info` becomes `ChildDeviceInfo` pointing to the EAN child device
- Remove `ean_suffix` parameter
- Remove `_with_ean` translation key logic
- Remove `translation_placeholders` with `ean_suffix`
- `type_key` still needed for electricity/gas translation key distinction
- unique_id format unchanged: `{ban}_{ean}_{direction}_{slot_code}[_per_m3][_excl_vat]`

**EngieBeTouSlotSensor**:
- `device_info` becomes `ChildDeviceInfo` pointing to the EAN child device
- Remove `ean_suffix` parameter
- Remove `_with_ean` translation key logic
- Remove `translation_placeholders` with `ean_suffix`
- unique_id format unchanged: `{ban}_{ean}_supplier_{direction}`

**EngieBePeaksSensor**: No change — stays on BAN parent device.

**EngieBeEpexPriceSensor**: No change — stays on BAN parent device.

### Coordinator Changes

**EngieBePricesCoordinator**:
- `device_info` currently creates the BAN device — keep this as the parent
- Add method or property to get/create `ChildDeviceInfo` for a specific EAN
- The coordinator already fetches `ean_energy_types` per EAN via service points

**EngieBeTouCoordinator**:
- No device_info currently — sensors use `household.prices.device_info`
- Will need access to the EAN child device info (via prices coordinator or shared helper)

### File-by-File Changes

#### `homeassistant/components/engie_be/coordinator.py`

- `EngieBePricesCoordinator`: add `async_get_or_create_ean_device(ean)` method
  that returns `ChildDeviceInfo` for the given EAN, with the BAN device as parent
- Store BAN device_id after initial device registration
- The `device_info` property remains as the BAN parent device info

#### `homeassistant/components/engie_be/__init__.py`

- `_async_create_households`: after creating the BAN device, also create EAN
  child devices for each EAN in the household
- `_async_remove_stale_devices`: also handle EAN child device cleanup
- `async_remove_config_entry_device`: handle EAN child device removal

#### `homeassistant/components/engie_be/sensor.py`

- Delete all suffix/reload logic (see "What Gets Deleted" above)
- `EngieBePriceSensor`: use `ChildDeviceInfo` for the EAN device
- `EngieBeTouSlotSensor`: use `ChildDeviceInfo` for the EAN device
- Simplify entity creation — no more `known_tou_sensors` tracking, no reload
- `_async_add_new_tou_sensors` becomes straightforward: just add missing sensors
- `_async_add_new_entities` (price): simplify — no more duplicate-type detection

#### `homeassistant/components/engie_be/strings.json`

- Remove all `_with_ean` translation keys for price sensors
- Remove `_with_ean` translation keys for ToU slot sensors
- Keep base translation keys (`supplier_offtake_slot`, `supplier_injection_slot`, etc.)

#### `homeassistant/components/engie_be/translations/en.json`

- Regenerate after strings.json changes:
  `python3 -m script.translations develop --integration engie_be`

## Migration Path

No explicit migration callback needed. The entity registry automatically matches
entities by `unique_id` and updates `device_id` when entities are recreated with
the same unique_id but different device_info.

**What happens for existing users:**

1. HA starts, integration loads
2. BAN parent device is found or created (same as today)
3. EAN child devices are created (new)
4. Sensors are recreated with `ChildDeviceInfo` pointing to EAN child devices
5. Entity registry matches by unique_id, updates device_id automatically
6. Display names change (device name prefix changes from address to EAN)
7. entity_ids and unique_ids stay the same — automations keep working

**Before/after example:**

```
BEFORE:
  Device:      "Lindestraat 27, 1000 Brussels" (BAN)
  unique_id:   {ban}_541448820070414088_ID1_supplier_offtake
  entity_id:   sensor.lindestraat_27_1000_brussels_supplier_offtake_slot_4088
  name:        "Lindestraat 27, 1000 Brussels Supplier offtake slot (4088)"

AFTER:
  Parent:      "Lindestraat 27, 1000 Brussels" (BAN, unchanged)
  Child:       "541448820070414088_ID1" (EAN, NEW)
  unique_id:   {ban}_541448820070414088_ID1_supplier_offtake   [UNCHANGED]
  entity_id:   sensor.lindestraat_27_1000_brussels_supplier_offtake_slot_4088   [UNCHANGED]
  name:        "541448820070414088_ID1 Supplier offtake slot"   [CHANGED]
```

## EAN Child Device Lifecycle

### Creation
EAN child devices are created during `async_setup_entry` for each EAN discovered
in the household's price data and ToU data. The set of EANs comes from:
- `EngieBePricesData.eans` (from price response)
- `EngieBeTouData.meters` keys (from ToU response)

### Removal
When an EAN disappears from the account (service point removed), its child device
should be removed. This happens during the periodic household sync
(`_async_sync_households`). The existing `_async_remove_stale_devices` logic needs
to be extended to also clean up EAN child devices.

### `async_remove_config_entry_device`
Currently handles BAN device removal. Needs to also handle EAN child device
removal — but only when the parent BAN device is being removed, or when the EAN
is no longer part of the account.

## Testing Strategy

### Existing tests that will break
- Tests asserting `_with_ean` suffix behavior
- Tests asserting reload-on-meter-count-change behavior
- Tests using `known_tou_sensors` internals
- Snapshot tests containing suffix-related entity names

### New tests needed
- EAN child device creation on setup
- EAN child device removal when service point disappears
- Price sensors on EAN child devices (no suffixes)
- ToU slot sensors on EAN child devices (no suffixes)
- Multiple EANs of same energy type (no suffixes needed)
- Migration: existing entities move to new devices, unique_ids preserved
- Peaks and EPEX sensors stay on BAN parent device
- `async_remove_config_entry_device` with EAN child devices

### Test fixtures (conftest.py)
- Update builders to not include suffix-related parameters
- Add helpers for asserting child device structure
- Update `get_state` helper if it references device names

## PR Strategy

1. **This PR**: Device restructuring — create EAN child devices, move price and
   ToU sensors, delete all suffix/reload logic. Breaking change label required.
2. **After merge**: Rebase #198937 (network ToU sensors) on top. The network
   sensors will naturally fit on EAN child devices with no suffix logic.

## References

- Child devices blog: https://contributors.home-assistant.io/blog/2026/10/22/child-devices/
- Device registry docs: https://contributors.home-assistant.io/core/integrations/device-registry/
- `ChildDeviceInfo` in `homeassistant/helpers/device_registry.py:385`
- Bug research: `engie-be-tou-suffix-bug-research.md`
- Original ToU plan: `plan-engie-be-tou.md`
- Network ToU plan: `plan-engie-be-network-tou.md`
- Blocking PR: https://github.com/home-assistant/core/pull/198937

## Out of Scope

- Network (dgo_tgo) ToU sensors — handled in #198937 after rebase
- Dynamic tariff / EPEX changes
- Peaks sensor changes
- aioengiebelgium library changes
- Architecture discussion
- Config entry version bump
- Happy hours / solar surplus features

## Implementation Notes (2026-12-20 session)

Deviations and additions from the original plan, settled during implementation:

- Parent device ID stored as `ban_device_id` on `EngieBeHouseholdCoordinators`,
  captured from the `DeviceEntry` returned by `async_get_or_create_from_info`.
  Matches the esphome/fronius/bluetti pattern.
- EAN discovery uses `async_get_service_points(ban)` (the MeteringServicePoints
  endpoint), not the union of price + ToU data. This is the authoritative source
  and catches EANs that have no price or ToU data.
- Child devices created eagerly via `_async_reconcile_ean_devices()`, which also
  removes child devices for EANs that disappear from the service points response.
  Called from both `_async_create_households` and `_async_sync_households`.
- Child device identifiers use the full EAN with suffix (e.g.
  `541448820070414088_ID1`), matching `TouScheduleItem.ean_with_suffix`.
- `_ID<n>` is a delivery-point discriminator within a service point, not a
  day/night indicator. Day/night is the `exclusive_night_meter` flag on grid
  meters within a `TouScheduleItem`. Real capture data only shows `_ID1`.
- HA core prohibits child devices from parenting other child devices. The
  2-level hierarchy (BAN -> EAN child) is the maximum depth for all-child
  hierarchies.
- HA does not auto-remove orphaned child devices. Explicit cleanup is required.
- `energy_type_key` / `_energy_type_key()` / `_ENERGY_TYPE_KEYS` /
  `_FALLBACK_TYPE_KEY` were kept (plan listed them for deletion). The translation
  key still determines the energy-type word in entity names.
- Test infrastructure: `eans_for_ban()` returns BAN-specific EANs.
  `BAN_2_OFFTAKE_ONLY_EAN` / `BAN_2_OFFTAKE_INJECTION_EAN` added.
  `make_mocks_ban_aware()` sets BAN-aware side effects for multi-BAN tests.
  The default `async_get_service_points` mock is BAN-aware (no test overrides
  its `return_value`). 5 tests for deleted suffix/reload functionality removed.
- `known_price_sensors` / `known_tou_sensors` tracking was kept (plan listed
  `known_tou_sensors` for deletion). Some tracking is required to prevent
  duplicate entities on every coordinator refresh. The dicts were simplified to
  plain key sets. Stale keys are cleared when a child device is recreated
  (`ean_device_changed_listeners` on the runtime data), so an EAN that leaves
  and returns gets its sensors back without a reload.
- `ean_device_info()` lives on `EngieBeHouseholdCoordinators` (plan suggested
  `async_get_or_create_ean_device()` on the prices coordinator). Functionally
  equivalent — the household dataclass already holds `ban_device_id`.
- EAN device identifiers use `sp.ean_with_suffix or sp.ean` (plan said always
  suffixed). The fallback handles service points where the API omits
  `eanWithSuffix`.
- `_async_reconcile_ean_devices()` returns early on fetch failure instead of
  treating it as "zero EANs" — a network error must not wipe all child devices.
- `_TouSensorKey` NamedTuple restored for ToU sensor keys, matching the
  `_PriceSensorKey` pattern (code review finding).
