"""Pack the shared entities onto as few bridges as they need."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class Consolidation:
    """How the bridges fill up once Home Assistant manages them."""

    entities: dict[str, list[str]]
    removed_bridges: list[str]
    # Moved entity: the bridge it leaves, and the bridge it goes to
    moves: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Entities an earlier bridge shares too, whose extra copy goes away
    dropped: set[str] = field(default_factory=set)
    # Button or doorbell device of a removed bridge: the bridge it goes to
    device_moves: dict[str, str] = field(default_factory=dict)

    @property
    def moved(self) -> list[str]:
        """Return the entities that move to another bridge."""
        return sorted(self.moves)


def plan_consolidation(
    bridges: Mapping[str, list[str]],
    order: list[str],
    capacity: Callable[[str], int],
    devices: Mapping[str, list[str]],
    extra: int = 0,
) -> Consolidation:
    """Pack the shared entities onto as few bridges as they need.

    The first bridge in the order fills up first, then the bridges that
    hold the most that no kept bridge holds already, so as few entities as
    possible move. Every move
    makes the Apple Home app see a new device, which is why the user is
    warned. `capacity` excludes the buttons and doorbells of a bridge, which
    `devices` lists by device. `extra` entities are about to be shared too,
    so the kept bridges leave room for them.
    """

    entity_count = (
        len({entity_id for entry_id in order for entity_id in bridges[entry_id]})
        + extra
    )

    def needed(keep: list[str]) -> int:
        """Return the slots the kept bridges need beyond their own devices.

        A button or doorbell stays on each kept bridge that has it, which its
        capacity already leaves out; one that only removed bridges have takes
        a slot where it moves.
        """
        kept = {device for entry_id in keep for device in devices.get(entry_id, [])}
        moved = {
            device
            for entry_id in order
            if entry_id not in keep
            for device in devices.get(entry_id, [])
        }
        return entity_count + len(moved - kept)

    def room(keep: list[str]) -> int:
        """Return the slots of the kept bridges, filled or free.

        A bridge from before can hold more than its capacity, which leaves it
        no free slot rather than fewer.
        """
        seen: set[str] = set()
        slots = 0
        for entry_id in keep:
            own = {e for e in bridges[entry_id] if e not in seen}
            seen |= own
            slots += max(capacity(entry_id), len(own))
        return slots

    def unique_load(keep: list[str], entry_id: str) -> int:
        """Return what a bridge holds that no kept bridge holds already."""
        held = {entity_id for kept in keep for entity_id in bridges[kept]}
        held_devices = {device for kept in keep for device in devices.get(kept, [])}
        return len(set(bridges[entry_id]) - held) + len(
            set(devices.get(entry_id, [])) - held_devices
        )

    keep = order[:1]
    candidates = order[1:]
    while candidates and room(keep) < needed(keep):
        best = max(candidates, key=lambda entry_id: unique_load(keep, entry_id))
        keep.append(best)
        candidates.remove(best)
    removed = [entry_id for entry_id in order if entry_id not in keep]

    # What two bridges share stays on a kept one, so it does not move
    seen: set[str] = set()
    dropped: set[str] = set()
    current: dict[str, list[str]] = {}
    for entry_id in (*keep, *removed):
        current[entry_id] = []
        for entity_id in bridges[entry_id]:
            if entity_id in seen:
                dropped.add(entity_id)
                continue
            seen.add(entity_id)
            current[entry_id].append(entity_id)
    kept_devices = {device for entry_id in keep for device in devices.get(entry_id, [])}

    # The kept bridges have room for all that the others hold, so each of
    # those takes the next free slot: buttons and doorbells first, as unlike
    # entities no new bridge would take them
    free_slots = (
        entry_id
        for entry_id in keep
        for _ in range(capacity(entry_id) - len(current[entry_id]))
    )
    device_moves: dict[str, str] = {}
    for entry_id in removed:
        for device_id in devices.get(entry_id, []):
            if device_id not in kept_devices and device_id not in device_moves:
                device_moves[device_id] = next(free_slots)
    entities = {entry_id: list(current[entry_id]) for entry_id in keep}
    moves: dict[str, tuple[str, str]] = {}
    for entry_id in removed:
        for entity_id in current[entry_id]:
            target = next(free_slots)
            entities[target].append(entity_id)
            moves[entity_id] = (entry_id, target)
    return Consolidation(
        entities=entities,
        removed_bridges=removed,
        moves=moves,
        dropped=dropped,
        device_moves=device_moves,
    )
