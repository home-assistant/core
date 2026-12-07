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

    @property
    def moved(self) -> list[str]:
        """Return the entities that move to another bridge."""
        return sorted(self.moves)


def plan_consolidation(
    bridges: Mapping[str, list[str]],
    order: list[str],
    capacity: Callable[[str], int],
) -> Consolidation:
    """Pack the shared entities onto as few bridges as they need.

    The first bridge in the order fills up first, then the bridges that
    already hold the most, so as few entities as possible move. Every move
    makes the Apple Home app see a new device, which is why the user is
    warned.
    """
    seen: set[str] = set()
    current: dict[str, list[str]] = {}
    for entry_id in order:
        current[entry_id] = []
        for entity_id in bridges[entry_id]:
            if entity_id in seen:
                continue
            seen.add(entity_id)
            current[entry_id].append(entity_id)

    total = sum(len(entities) for entities in current.values())
    keep = order[:1]
    room = capacity(order[0]) if order else 0
    for entry_id in sorted(
        order[1:], key=lambda entry_id: len(current[entry_id]), reverse=True
    ):
        if room >= total:
            break
        keep.append(entry_id)
        room += capacity(entry_id)

    entities = {entry_id: list(current[entry_id]) for entry_id in keep}
    moves: dict[str, tuple[str, str]] = {}
    for entry_id in order:
        if entry_id in keep:
            continue
        for entity_id in current[entry_id]:
            target = next(
                (
                    keep_id
                    for keep_id in keep
                    if len(entities[keep_id]) < capacity(keep_id)
                ),
                None,
            )
            if target is None:
                # More shared than fits; reconcile adds a bridge for the rest
                continue
            entities[target].append(entity_id)
            moves[entity_id] = (entry_id, target)
    return Consolidation(
        entities=entities,
        removed_bridges=[entry_id for entry_id in order if entry_id not in keep],
        moves=moves,
    )
