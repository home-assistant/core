"""All queries for logbook."""

from collections.abc import Collection

from sqlalchemy import lambda_stmt
from sqlalchemy.sql.lambdas import StatementLambdaElement
from sqlalchemy.sql.selectable import Select

from homeassistant.components.recorder.db_schema import (
    LAST_UPDATED_INDEX_TS,
    Events,
    States,
)
from homeassistant.components.recorder.filters import Filters

from .common import (
    apply_states_filters,
    select_events_without_states,
    select_states,
    select_states_with_logged_attributes,
)
from .entities import apply_entities_hints


def all_stmt(
    start_day: float,
    end_day: float,
    event_type_ids: tuple[int, ...],
    filters: Filters | None,
    logged_attributes_metadata_ids: Collection[int],
    context_id_bin: bytes | None = None,
) -> StatementLambdaElement:
    """Generate a logbook query for all entities."""
    stmt = lambda_stmt(
        lambda: select_events_without_states(start_day, end_day, event_type_ids)
    )
    if context_id_bin is not None:
        stmt += lambda s: s.where(Events.context_id_bin == context_id_bin).union_all(
            _states_query_for_context_id(start_day, end_day, context_id_bin),
            select_states_with_logged_attributes(
                start_day, end_day, logged_attributes_metadata_ids
            ).where(States.context_id_bin == context_id_bin),
        )
    elif filters and filters.has_config:
        stmt = stmt.add_criteria(
            lambda q: q.filter(filters.events_entity_filter()).union_all(
                _states_query_for_all(start_day, end_day).where(
                    filters.states_metadata_entity_filter()
                ),
                apply_entities_hints(
                    select_states_with_logged_attributes(
                        start_day, end_day, logged_attributes_metadata_ids
                    )
                ).where(filters.states_metadata_entity_filter()),
            ),
            track_on=[filters],
        )
    else:
        stmt += lambda s: s.union_all(
            _states_query_for_all(start_day, end_day),
            apply_entities_hints(
                select_states_with_logged_attributes(
                    start_day, end_day, logged_attributes_metadata_ids
                )
            ),
        )

    stmt += lambda s: s.order_by(Events.time_fired_ts)
    return stmt


def _states_query_for_all(start_day: float, end_day: float) -> Select:
    return apply_states_filters(_apply_all_hints(select_states()), start_day, end_day)


def _apply_all_hints(sel: Select) -> Select:
    """Force mysql to use the right index on large selects."""
    return sel.with_hint(
        States, f"FORCE INDEX ({LAST_UPDATED_INDEX_TS})", dialect_name="mysql"
    ).with_hint(
        States, f"FORCE INDEX ({LAST_UPDATED_INDEX_TS})", dialect_name="mariadb"
    )


def _states_query_for_context_id(
    start_day: float, end_day: float, context_id_bin: bytes
) -> Select:
    return apply_states_filters(select_states(), start_day, end_day).where(
        States.context_id_bin == context_id_bin
    )
