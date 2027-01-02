"""Support managing States."""

from collections.abc import Sequence
from typing import Any, cast

from sqlalchemy.engine.row import Row
from sqlalchemy.orm.session import Session

from ..db_schema import States
from ..queries import find_oldest_state
from ..util import execute_stmt_lambda_element


class StatesManager:
    """Manage the states table."""

    def __init__(self) -> None:
        """Initialize the states manager for linking old_state_id."""
        self._pending: dict[str, States] = {}
        # The state_id is None if the state failed to save
        self._last_committed_id: dict[str, int | None] = {}
        self._last_reported: dict[int, float] = {}
        self._oldest_ts: float | None = None
        self._linked_state_ids: dict[float, set[int]] = {}

    @property
    def oldest_ts(self) -> float | None:
        """Return the oldest timestamp."""
        return self._oldest_ts

    def pop_pending(self, entity_id: str) -> States | None:
        """Pop a pending state.

        Pending states are states that are in the session but not yet committed.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        return self._pending.pop(entity_id, None)

    def pop_committed(self, entity_id: str) -> int | None:
        """Pop a committed state.

        Committed states are states that have already been committed to the
        database.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        return self._last_committed_id.pop(entity_id, None)

    def committed_state_ids(self) -> set[int]:
        """Return the state_ids of the last committed state of each entity.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        # A NULL in the NOT IN of the purge query would match no rows at all
        return {
            state_id
            for state_id in self._last_committed_id.values()
            if state_id is not None
        }

    def linked_state_ids(self, purge_before: float) -> set[int]:
        """Return the old states the purge before purge_before found linked so far.

        A purge runs over several calls, so they don't have to find the same
        states again, also when another purge runs in between. This call is
        not thread-safe and must be called from the recorder thread.
        """
        return self._linked_state_ids.setdefault(purge_before, set())

    def forget_linked_state_ids(self, purge_before: float) -> None:
        """Forget the linked old states of a purge that ended.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        self._linked_state_ids.pop(purge_before, None)

    def add_pending(self, entity_id: str, state: States) -> None:
        """Add a pending state.

        Pending states are states that are in the session but not yet committed.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        self._pending[entity_id] = state
        if self._oldest_ts is None:
            self._oldest_ts = state.last_updated_ts

    def update_pending_last_reported(
        self, state_id: int, last_reported_timestamp: float
    ) -> None:
        """Update the last reported timestamp for a state."""
        self._last_reported[state_id] = last_reported_timestamp

    def get_pending_last_reported_timestamp(self) -> dict[int, float]:
        """Return the last reported timestamp for all pending states."""
        return self._last_reported

    def post_commit_pending(self) -> None:
        """Call after commit to load the state_id of the new States into committed.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        for entity_id, db_states in self._pending.items():
            self._last_committed_id[entity_id] = db_states.state_id
        self._pending.clear()
        self._last_reported.clear()

    def reset(self) -> None:
        """Reset cached state after the event session is closed.

        This call is not thread-safe and must be called from the
        recorder thread.
        """
        self._last_committed_id.clear()
        self._pending.clear()
        self._last_reported.clear()
        self._linked_state_ids.clear()
        # _oldest_ts is a database aggregate, not session state.

    def load_from_db(self, session: Session) -> None:
        """Update the cache.

        Must run in the recorder thread.
        """
        result = cast(
            Sequence[Row[Any]],
            execute_stmt_lambda_element(session, find_oldest_state()),
        )
        if not result:
            ts = None
        else:
            ts = result[0].last_updated_ts
        self._oldest_ts = ts

    def evict_purged_state_ids(self, purged_state_ids: set[int]) -> None:
        """Evict purged states from the committed states.

        When we purge states we need to make sure the next call to record a state
        does not link the old_state_id to the purged state.
        """
        # Make a map from the committed state_id to the entity_id
        last_committed_ids = self._last_committed_id
        last_committed_ids_reversed = {
            state_id: entity_id for entity_id, state_id in last_committed_ids.items()
        }

        # Evict any purged state from the old states cache
        for purged_state_id in purged_state_ids.intersection(
            last_committed_ids_reversed
        ):
            last_committed_ids.pop(last_committed_ids_reversed[purged_state_id], None)

        # A pending last reported update of a purged state would match no row
        for purged_state_id in purged_state_ids.intersection(self._last_reported):
            del self._last_reported[purged_state_id]

    def evict_purged_entity_ids(self, purged_entity_ids: set[str]) -> None:
        """Evict purged entity_ids from the committed states.

        When we purge states we need to make sure the next call to record a state
        does not link the old_state_id to the purged state.
        """
        last_committed_ids = self._last_committed_id
        for entity_id in purged_entity_ids:
            last_committed_ids.pop(entity_id, None)
