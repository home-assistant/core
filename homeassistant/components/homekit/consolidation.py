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
) -> Consolidation:
    """Pack the shared entities onto as few bridges as they need.

    The first bridge in the order fills up first, then the bridges that
    already hold the most, so as few entities as possible move. Every move
    makes the Apple Home app see a new device, which is why the user is
    warned. `capacity` excludes the buttons and doorbells of a bridge, which
    `devices` lists by device.
    """
    seen: set[str] = set()
    dropped: set[str] = set()
    current: dict[str, list[str]] = {}
    for entry_id in order:
        current[entry_id] = []
        for entity_id in bridges[entry_id]:
            if entity_id in seen:
                dropped.add(entity_id)
                continue
            seen.add(entity_id)
            current[entry_id].append(entity_id)

    def free(entry_id: str) -> int:
        # A bridge from before over its limit has no room, rather than less
        return max(0, capacity(entry_id) - len(current[entry_id]))

    def load(entry_id: str) -> int:
        return len(current[entry_id]) + len(devices.get(entry_id, []))

    keep = order[:1]
    room = free(order[0]) if order else 0
    waiting = sum(load(entry_id) for entry_id in order[1:])
    for entry_id in sorted(order[1:], key=load, reverse=True):
        if room >= waiting:
            break
        keep.append(entry_id)
        room += free(entry_id)
        waiting -= load(entry_id)

    # The kept bridges have room for all that the others hold, so each of
    # those takes the next free slot: buttons and doorbells first, as unlike
    # entities no new bridge would take them
    free_slots = (entry_id for entry_id in keep for _ in range(free(entry_id)))
    removed = [entry_id for entry_id in order if entry_id not in keep]
    device_moves = {
        device_id: next(free_slots)
        for entry_id in removed
        for device_id in devices.get(entry_id, [])
    }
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
