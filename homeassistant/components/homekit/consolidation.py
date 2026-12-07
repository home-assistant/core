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
    # Entity shared by an earlier bridge too: the bridge it leaves
    dropped: dict[str, str] = field(default_factory=dict)
    # Removed bridge: the bridge its buttons and doorbells go to
    device_moves: dict[str, str] = field(default_factory=dict)

    @property
    def moved(self) -> list[str]:
        """Return the entities that move to another bridge."""
        return sorted(self.moves)


def plan_consolidation(
    bridges: Mapping[str, list[str]],
    order: list[str],
    capacity: Callable[[str], int],
    devices: Mapping[str, int],
) -> Consolidation:
    """Pack the shared entities onto as few bridges as they need.

    The first bridge in the order fills up first, then the bridges that
    already hold the most, so as few entities as possible move. Every move
    makes the Apple Home app see a new device, which is why the user is
    warned. `capacity` excludes the buttons and doorbells of a bridge, which
    `devices` counts.
    """
    seen: set[str] = set()
    dropped: dict[str, str] = {}
    current: dict[str, list[str]] = {}
    for entry_id in order:
        current[entry_id] = []
        for entity_id in bridges[entry_id]:
            if entity_id in seen:
                dropped[entity_id] = entry_id
                continue
            seen.add(entity_id)
            current[entry_id].append(entity_id)

    def slots(entry_id: str) -> int:
        return capacity(entry_id) + devices.get(entry_id, 0)

    def load(entry_id: str) -> int:
        return len(current[entry_id]) + devices.get(entry_id, 0)

    total = sum(load(entry_id) for entry_id in order)
    keep = order[:1]
    room = slots(order[0]) if order else 0
    for entry_id in sorted(order[1:], key=load, reverse=True):
        if room >= total:
            break
        keep.append(entry_id)
        room += slots(entry_id)

    free = {entry_id: capacity(entry_id) - len(current[entry_id]) for entry_id in keep}
    device_moves: dict[str, str] = {}
    # Buttons and doorbells first: unlike entities, no new bridge takes them
    for entry_id in order:
        if entry_id in keep or not (count := devices.get(entry_id, 0)):
            continue
        target = next((k for k in keep if free[k] >= count), None)
        if target is None:
            keep.append(entry_id)
            free[entry_id] = capacity(entry_id) - len(current[entry_id])
            continue
        free[target] -= count
        device_moves[entry_id] = target

    entities = {entry_id: list(current[entry_id]) for entry_id in keep}
    moves: dict[str, tuple[str, str]] = {}
    for entry_id in order:
        if entry_id in keep:
            continue
        for entity_id in current[entry_id]:
            target = next((k for k in keep if free[k] > 0), None)
            if target is None:
                # More shared than fits; reconcile adds a bridge for the rest
                continue
            free[target] -= 1
            entities[target].append(entity_id)
            moves[entity_id] = (entry_id, target)
    return Consolidation(
        entities=entities,
        removed_bridges=[entry_id for entry_id in order if entry_id not in keep],
        moves=moves,
        dropped=dropped,
        device_moves=device_moves,
    )
