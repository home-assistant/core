"""Let Home Assistant manage the HomeKit bridges, merging what fits.

Switching to Home Assistant managing the bridges is done once, with its own
order: climate types are copied, then the plan is saved, then the buttons and
doorbells move and bridges are renamed, and only then are merged bridges
removed.
"""

from collections.abc import Collection, Mapping
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import CONF_DEVICES, CONF_NAME
from homeassistant.core import HomeAssistant, callback, split_entity_id

from .consolidation import Consolidation, plan_consolidation
from .const import (
    BRIDGE_NAME,
    CONF_RULES,
    DOMAIN,
    ERR_PREVIEW_OUTDATED,
    FIRST_BRIDGE_NAME,
    MANAGEMENT_AUTO,
    TYPE_THERMOSTAT,
)
from .models import (
    ChangeNotApplied,
    entry_config,
    entry_is_accessory,
    running_entry_data,
)
from .repairs import async_rename_new_bridge_issue
from .rules import Preview, Rules, async_merge_exceptions
from .util import with_yaml_identity

if TYPE_CHECKING:
    from .manager import AppleHomeManager

_LOGGER = logging.getLogger(__name__)


@callback
def async_preview_take_over(manager: AppleHomeManager) -> Preview:
    """Return what Home Assistant taking over the bridges would do."""
    rules = manager.rules_for(None)
    exceptions = _merge_exceptions(manager, rules)
    preview = manager.async_preview(None, rules.with_always(exceptions))
    plan = _plan_consolidation(manager, len(preview.added))
    return Preview(
        preview.added,
        [],
        plan.moved,
        plan.removed_bridges,
        exceptions,
        sorted(plan.dropped),
        sorted(plan.device_moves),
    )


async def async_take_over(
    manager: AppleHomeManager, preview_token: str | None = None
) -> None:
    """Let Home Assistant manage the bridges, merging what fits.

    Runs under the manager's lock, so nothing else changes the bridges
    meanwhile. Raises ChangeNotApplied when the plan is no longer the preview
    the user confirmed.
    """
    hass = manager.hass
    data = manager.data
    # Awaited before the plan is applied, so what changes meanwhile, like
    # a renamed entity, is in it; again until no new climate entity moves
    copied: dict[str, tuple[str, str]] = {}
    while True:
        rules, plan = _plan_take_over(manager)
        if not (
            moves := {
                entity_id: move
                for entity_id, move in plan.moves.items()
                if copied.get(entity_id) != move
            }
        ):
            break
        await async_keep_climate_types(manager, moves)
        copied.update(moves)
    # What changed while it waited can make the plan differ from what the
    # user confirmed, like a bridge more to remove
    if preview_token is not None and preview_token != (
        manager.management_preview_token(async_preview_take_over(manager))
    ):
        raise ChangeNotApplied(ERR_PREVIEW_OUTDATED)
    for entry_id in plan.removed_bridges:
        manager.async_drop_bridge(entry_id)
    for entry_id, entities in plan.entities.items():
        data.bridges[entry_id] = entities
    # A moved entity keeps the options its bridge had of its own
    overrides = data.entity_config_overrides
    for entity_id, (source, target) in plan.moves.items():
        if (options := overrides.get(source, {}).pop(entity_id, None)) is not None:
            overrides.setdefault(target, {})[entity_id] = options
    data.management = MANAGEMENT_AUTO
    data.rules = rules
    # Saved before the merged bridges and their pairings go
    await manager.async_save()
    # Before the bridges sync, so moved accessories start with them
    await manager.async_push_entity_config()
    devices: dict[str, list[str]] = {}
    for device_id, target_id in plan.device_moves.items():
        devices.setdefault(target_id, []).append(device_id)
    # The buttons and doorbells reach their bridge before the one they
    # leave goes; also before reconcile, so new entities leave room for
    # them, and no bridge it adds takes Home Assistant's name
    names = _main_bridge_names(manager, plan.removed_bridges)
    # The names it would take if it stayed, for one that cannot be removed
    names_if_kept = _main_bridge_names(manager, ())
    for entry_id in devices.keys() | names.keys():
        _async_update_bridge(
            hass, entry_id, name=names.get(entry_id), devices=devices.get(entry_id, [])
        )
    for entry_id in plan.removed_bridges:
        try:
            await manager.async_remove_entry(entry_id)
        except Exception:
            _LOGGER.exception("Could not remove merged HomeKit bridge %s", entry_id)
            # Its buttons and doorbells are on the bridge they moved to
            _async_drop_devices(hass, entry_id, plan.device_moves)
            # It still has the name the main bridge took
            if entry_id in names_if_kept:
                _async_update_bridge(
                    hass, entry_id, name=names_if_kept[entry_id], devices=[]
                )
            # Kept as a bridge that shares nothing, which the page shows
            await manager.async_keep_bridge_not_removed(entry_id)
            await manager.async_save()


async def async_keep_climate_types(
    manager: AppleHomeManager, moves: Mapping[str, tuple[str, str]]
) -> None:
    """Keep moved climate entities on the accessory they have.

    Each bridge stores which one a climate entity uses, and one from
    before the HeaterCooler is a Thermostat as its bridge has it already;
    the bridge it goes to takes that over.
    """
    for entity_id, (source_id, target_id) in moves.items():
        if split_entity_id(entity_id)[0] != CLIMATE_DOMAIN:
            continue
        source = await manager.async_aid_storage(source_id)
        accessory_type = source.get_accessory_type(entity_id)
        if accessory_type is None and source.entity_is_allocated(entity_id):
            accessory_type = TYPE_THERMOSTAT
        if accessory_type is None:
            continue
        target = await manager.async_aid_storage(target_id)
        target.async_set_accessory_type(entity_id, accessory_type)
        target.async_schedule_save()


@callback
def _merge_exceptions(manager: AppleHomeManager, rules: Rules) -> list[str]:
    """Return what the other bridges share that the main bridge's rules don't."""
    data = manager.data
    return async_merge_exceptions(
        manager.hass,
        rules,
        [
            manager.bridge_rules(entry_id)
            for entry_id in data.bridges
            # A disabled bridge keeps what it has, but takes nothing new
            if entry_id != data.main_bridge
            and (entry := manager.hass.config_entries.async_get_entry(entry_id))
            and entry.disabled_by is None
        ],
        # The repairs keep asking about what the rules of a bridge dropped,
        # and the main bridge's about all it shares
        {
            entry_id: [
                entity_id
                for entity_id in entities
                if entity_id not in manager.no_longer_matching.get(entry_id, ())
            ]
            for entry_id, entities in data.bridges.items()
            if entry_id != data.main_bridge
        },
        manager.accessory_entries(),
    )


def _plan_consolidation(manager: AppleHomeManager, extra: int) -> Consolidation:
    """Plan how the bridges fill up once Home Assistant manages them.

    Disabled bridges keep what they have, as they cannot take more, and so
    do ones that do not run, and legacy ones not converted yet, as what they
    share is not known.
    """
    data = manager.data
    main = data.main_bridge
    order = [
        entry_id
        for entry_id in (main, *(b for b in data.bridges if b != main))
        if entry_id
        and (entry := manager.hass.config_entries.async_get_entry(entry_id))
        and entry.disabled_by is None
        and CONF_RULES in entry.options
        and running_entry_data(manager.hass, entry_id) is not None
    ]
    return plan_consolidation(
        data.bridges,
        order,
        manager.capacity,
        {entry_id: manager.trigger_devices(entry_id) for entry_id in order},
        extra,
    )


def _plan_take_over(manager: AppleHomeManager) -> tuple[Rules, Consolidation]:
    """Return Apple Home's rules once it manages the bridges, and the plan."""
    rules = manager.rules_for(None)
    rules = rules.with_always(_merge_exceptions(manager, rules))
    return rules, _plan_consolidation(
        manager, len(manager.async_preview(None, rules).added)
    )


def _main_bridge_names(
    manager: AppleHomeManager, going: Collection[str]
) -> dict[str, str]:
    """Return the names that give the main bridge Home Assistant's name.

    Only done as Home Assistant starts managing the bridges: a bridge that
    becomes the main one later keeps the name Apple Home knows it by, and
    a rename reloads the bridge.
    """
    if (main_bridge := manager.data.main_bridge) is None:
        return {}
    hass = manager.hass
    main = hass.config_entries.async_get_entry(main_bridge)
    if main is None or (name := main.data.get(CONF_NAME, BRIDGE_NAME)) == (
        FIRST_BRIDGE_NAME
    ):
        return {}
    holders = [
        other
        for other in hass.config_entries.async_entries(DOMAIN)
        if other is not main
        and other.entry_id not in going
        and other.data.get(CONF_NAME) == FIRST_BRIDGE_NAME
    ]
    # An accessory paired on its own keeps its name
    if any(entry_is_accessory(other) for other in holders):
        return {}
    # Names must stay unique, so the bridge that has the name takes the old one
    return {
        **{other.entry_id: name for other in holders},
        main.entry_id: FIRST_BRIDGE_NAME,
    }


@callback
def _async_drop_devices(
    hass: HomeAssistant, entry_id: str, devices: Collection[str]
) -> None:
    """Take buttons and doorbells off a bridge."""
    if (entry := hass.config_entries.async_get_entry(entry_id)) is None:
        return
    current: list[str] = entry_config(entry).get(CONF_DEVICES, [])
    if (kept := [d for d in current if d not in devices]) != current:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_DEVICES: kept}
        )


@callback
def _async_update_bridge(
    hass: HomeAssistant, entry_id: str, *, name: str | None, devices: list[str]
) -> None:
    """Rename a bridge and add buttons and doorbells, so it reloads once."""
    if (entry := hass.config_entries.async_get_entry(entry_id)) is None:
        return
    title = entry.title
    data: Mapping[str, Any] = entry.data
    options: Mapping[str, Any] = entry.options
    if name is not None:
        title = name
        data = with_yaml_identity(entry, {**entry.data, CONF_NAME: name})
    if devices:
        merged = [*entry_config(entry).get(CONF_DEVICES, []), *devices]
        options = {**options, CONF_DEVICES: list(dict.fromkeys(merged))}
    hass.config_entries.async_update_entry(
        entry, title=title, data=data, options=options
    )
    if name is not None:
        async_rename_new_bridge_issue(hass, entry)
