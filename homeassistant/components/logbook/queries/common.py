"""Queries for logbook."""

from collections.abc import Collection
from typing import Final

import sqlalchemy
from sqlalchemy import lambda_stmt, select, union_all
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import BooleanClauseList, ColumnElement
from sqlalchemy.sql.expression import literal
from sqlalchemy.sql.lambdas import StatementLambdaElement
from sqlalchemy.sql.selectable import Select

from homeassistant.components.recorder.db_schema import (
    EVENTS_CONTEXT_ID_BIN_INDEX,
    JSON_VARIANT_CAST,
    OLD_FORMAT_ATTRS_JSON,
    OLD_STATE,
    SHARED_ATTR_OR_LEGACY_ATTRIBUTES,
    SHARED_ATTRS_JSON,
    SHARED_DATA_OR_LEGACY_EVENT_DATA,
    STATES_CONTEXT_ID_BIN_INDEX,
    EventData,
    Events,
    EventTypes,
    StateAttributes,
    States,
    StatesMeta,
)
from homeassistant.components.recorder.filters import like_domain_matchers

from ..const import (
    ALWAYS_CONTINUOUS_DOMAINS,
    CONDITIONALLY_CONTINUOUS_DOMAINS,
    LOGGED_ATTRIBUTE_CHANGES,
)

# Domains that are continuous if there is a UOM set on the entity
CONDITIONALLY_CONTINUOUS_ENTITY_ID_LIKE = like_domain_matchers(
    CONDITIONALLY_CONTINUOUS_DOMAINS
)
# Domains that are always continuous
ALWAYS_CONTINUOUS_ENTITY_ID_LIKE = like_domain_matchers(ALWAYS_CONTINUOUS_DOMAINS)
# Domains that have attributes whose changes are logged
LOGGED_ATTRIBUTE_CHANGES_ENTITY_ID_LIKE = like_domain_matchers(LOGGED_ATTRIBUTE_CHANGES)

LOGGED_ATTRIBUTE_NAMES = sorted(set().union(*LOGGED_ATTRIBUTE_CHANGES.values()))

OLD_STATE_ATTRIBUTES = aliased(StateAttributes, name="old_state_attributes")
OLD_SHARED_ATTRS_JSON = sqlalchemy.type_coerce(
    OLD_STATE_ATTRIBUTES.shared_attrs.cast(JSON_VARIANT_CAST),
    sqlalchemy.JSON(none_as_null=True),
)

UNIT_OF_MEASUREMENT_JSON = '"unit_of_measurement":'
UNIT_OF_MEASUREMENT_JSON_LIKE = f"%{UNIT_OF_MEASUREMENT_JSON}%"

ICON_OR_OLD_FORMAT_ICON_JSON = sqlalchemy.case(
    (SHARED_ATTRS_JSON["icon"].is_(None), OLD_FORMAT_ATTRS_JSON["icon"].as_string()),
    else_=SHARED_ATTRS_JSON["icon"].as_string(),
).label("icon")

PSEUDO_EVENT_STATE_CHANGED: Final = None
# Since we don't store event_types and None
# and we don't store state_changed in events
# we use a NULL for state_changed events
# when we synthesize them from the states table
# since it avoids another column being sent
# in the payload

EVENT_COLUMNS = (
    Events.event_id.label("row_id"),
    EventTypes.event_type.label("event_type"),
    SHARED_DATA_OR_LEGACY_EVENT_DATA,
    Events.time_fired_ts.label("time_fired_ts"),
    Events.context_id_bin.label("context_id_bin"),
    Events.context_user_id_bin.label("context_user_id_bin"),
    Events.context_parent_id_bin.label("context_parent_id_bin"),
)

STATE_COLUMNS = (
    States.state.label("state"),
    StatesMeta.entity_id.label("entity_id"),
    ICON_OR_OLD_FORMAT_ICON_JSON,
    SHARED_ATTR_OR_LEGACY_ATTRIBUTES,
)

# A NULL old state means the query already checked that the state changed
NO_OLD_STATE_COLUMNS = (
    literal(value=None, type_=sqlalchemy.String).label("old_state"),
    literal(value=None, type_=sqlalchemy.String).label("old_attributes"),
)
OLD_STATE_COLUMNS = (
    OLD_STATE.state.label("old_state"),
    OLD_STATE_ATTRIBUTES.shared_attrs.label("old_attributes"),
)

STATE_CONTEXT_ONLY_COLUMNS = (
    States.state.label("state"),
    StatesMeta.entity_id.label("entity_id"),
    literal(value=None, type_=sqlalchemy.String).label("icon"),
    literal(value=None, type_=sqlalchemy.String).label("attributes"),
    literal(value=None, type_=sqlalchemy.String).label("old_state"),
    literal(value=None, type_=sqlalchemy.String).label("old_attributes"),
)

EVENT_COLUMNS_FOR_STATE_SELECT = (
    States.state_id.label("row_id"),
    # We use PSEUDO_EVENT_STATE_CHANGED aka None for
    # state_changed events since it takes up less
    # space in the response and every row has to be
    # marked with the event_type
    literal(value=PSEUDO_EVENT_STATE_CHANGED, type_=sqlalchemy.String).label(
        "event_type"
    ),
    literal(value=None, type_=sqlalchemy.Text).label("event_data"),
    States.last_updated_ts.label("time_fired_ts"),
    States.context_id_bin.label("context_id_bin"),
    States.context_user_id_bin.label("context_user_id_bin"),
    States.context_parent_id_bin.label("context_parent_id_bin"),
)

EMPTY_STATE_COLUMNS = (
    literal(value=None, type_=sqlalchemy.String).label("state"),
    literal(value=None, type_=sqlalchemy.String).label("entity_id"),
    literal(value=None, type_=sqlalchemy.String).label("icon"),
    literal(value=None, type_=sqlalchemy.String).label("attributes"),
    literal(value=None, type_=sqlalchemy.String).label("old_state"),
    literal(value=None, type_=sqlalchemy.String).label("old_attributes"),
)


EVENT_ROWS_NO_STATES = (
    *EVENT_COLUMNS,
    *EMPTY_STATE_COLUMNS,
)

# Virtual column to tell logbook if it should avoid processing
# the event as its only used to link contexts
CONTEXT_ONLY = literal(value="1", type_=sqlalchemy.String).label("context_only")
NOT_CONTEXT_ONLY = literal(value=None, type_=sqlalchemy.String).label("context_only")


def select_events_context_id_subquery(
    start_day: float,
    end_day: float,
    event_type_ids: tuple[int, ...],
) -> Select:
    """Generate the select for a context_id subquery."""
    return (
        select(Events.context_id_bin)
        .where((Events.time_fired_ts > start_day) & (Events.time_fired_ts < end_day))
        .where(Events.event_type_id.in_(event_type_ids))
        .outerjoin(EventTypes, (Events.event_type_id == EventTypes.event_type_id))
        .outerjoin(EventData, (Events.data_id == EventData.data_id))
    )


def select_context_user_ids_for_context_ids(
    context_ids: Collection[bytes],
) -> StatementLambdaElement:
    """Select (context_id_bin, context_user_id_bin) for the given context ids.

    Union of events and states since a parent context can originate from
    either table (e.g., a state set directly via the API).
    """
    return lambda_stmt(
        lambda: union_all(
            select(Events.context_id_bin, Events.context_user_id_bin)
            .where(Events.context_id_bin.in_(context_ids))
            .where(Events.context_user_id_bin.is_not(None)),
            select(States.context_id_bin, States.context_user_id_bin)
            .where(States.context_id_bin.in_(context_ids))
            .where(States.context_user_id_bin.is_not(None)),
        )
    )


def select_events_context_only() -> Select:
    """Generate an events query that mark them as for context_only.

    By marking them as context_only we know they are only for
    linking context ids and we can avoid processing them.
    """
    return select(*EVENT_ROWS_NO_STATES, CONTEXT_ONLY)


def select_states_context_only() -> Select:
    """Generate an states query that mark them as for context_only.

    By marking them as context_only we know they are only for
    linking context ids and we can avoid processing them.
    """
    return select(
        *EVENT_COLUMNS_FOR_STATE_SELECT, *STATE_CONTEXT_ONLY_COLUMNS, CONTEXT_ONLY
    )


def select_events_without_states(
    start_day: float, end_day: float, event_type_ids: tuple[int, ...]
) -> Select:
    """Generate an events select that does not join states."""
    return (
        select(*EVENT_ROWS_NO_STATES, NOT_CONTEXT_ONLY)
        .where((Events.time_fired_ts > start_day) & (Events.time_fired_ts < end_day))
        .where(Events.event_type_id.in_(event_type_ids))
        .outerjoin(EventTypes, (Events.event_type_id == EventTypes.event_type_id))
        .outerjoin(EventData, (Events.data_id == EventData.data_id))
    )


def select_states() -> Select:
    """Generate a states select that formats the states table as event rows."""
    return select(
        *EVENT_COLUMNS_FOR_STATE_SELECT,
        *STATE_COLUMNS,
        *NO_OLD_STATE_COLUMNS,
        NOT_CONTEXT_ONLY,
    )


def apply_states_filters(sel: Select, start_day: float, end_day: float) -> Select:
    """Filter states by time range.

    Filters states that do not have an old state or new state (added / removed)
    Filters states that are in a continuous domain with a UOM.
    Filters states that do not have matching last_updated_ts and last_changed_ts.
    Filters states that are in a domain with logged attributes, because
    select_states_with_logged_attributes selects those.
    """
    return (
        sel.filter(
            (States.last_updated_ts > start_day) & (States.last_updated_ts < end_day)
        )
        .outerjoin(OLD_STATE, (States.old_state_id == OLD_STATE.state_id))
        .where(_missing_state_matcher())
        .where(_not_continuous_entity_matcher())
        .where(~_logged_attributes_domain_matcher())
        .where(_state_change_matcher())
        .outerjoin(
            StateAttributes, (States.attributes_id == StateAttributes.attributes_id)
        )
        .outerjoin(StatesMeta, (States.metadata_id == StatesMeta.metadata_id))
    )


def select_logged_attributes_metadata_ids() -> Select:
    """Generate a select for the metadata ids of the domains with logged attributes."""
    return select(StatesMeta.metadata_id).where(_logged_attributes_domain_matcher())


def select_states_with_logged_attributes(
    start_day: float, end_day: float, metadata_ids: Collection[int]
) -> Select:
    """Generate a states select for the domains that have logged attributes.

    Only these domains need the old attributes, and rows with the same state. Takes
    the metadata ids, because PostgreSQL scans all states if it has to look them up.
    The caller still has to compare the values, because some databases compare
    text here, where 68 and 68.0 differ.
    """
    return (
        select(
            *EVENT_COLUMNS_FOR_STATE_SELECT,
            *STATE_COLUMNS,
            *OLD_STATE_COLUMNS,
            NOT_CONTEXT_ONLY,
        )
        .where(
            (States.last_updated_ts > start_day) & (States.last_updated_ts < end_day)
        )
        .where(States.metadata_id.in_(metadata_ids))
        .where(States.state.is_not(None))
        .join(OLD_STATE, (States.old_state_id == OLD_STATE.state_id))
        .where(
            ((States.state != OLD_STATE.state) & _state_change_matcher())
            | (
                (States.state == OLD_STATE.state)
                & (States.attributes_id != OLD_STATE.attributes_id)
                & sqlalchemy.or_(
                    *[
                        SHARED_ATTRS_JSON[name]
                        .as_string()
                        .is_distinct_from(OLD_SHARED_ATTRS_JSON[name].as_string())
                        for name in LOGGED_ATTRIBUTE_NAMES
                    ]
                )
            )
        )
        .outerjoin(
            StateAttributes, (States.attributes_id == StateAttributes.attributes_id)
        )
        .outerjoin(
            OLD_STATE_ATTRIBUTES,
            (OLD_STATE.attributes_id == OLD_STATE_ATTRIBUTES.attributes_id),
        )
        .join(StatesMeta, (States.metadata_id == StatesMeta.metadata_id))
    )


def _logged_attributes_domain_matcher() -> ColumnElement[bool]:
    """Match the domains that have logged attributes."""
    return sqlalchemy.or_(
        *[
            StatesMeta.entity_id.like(entity_domain)
            for entity_domain in LOGGED_ATTRIBUTE_CHANGES_ENTITY_ID_LIKE
        ]
    ).self_group()


def _state_change_matcher() -> ColumnElement[bool]:
    """Match the rows written when the state changed."""
    return (
        States.last_updated_ts == States.last_changed_ts
    ) | States.last_changed_ts.is_(None)


def _missing_state_matcher() -> ColumnElement[bool]:
    # The below removes state change events that do not have
    # and old_state or the old_state is missing (newly added entities)
    # or the new_state is missing (removed entities)
    return sqlalchemy.and_(
        OLD_STATE.state_id.is_not(None),
        (States.state != OLD_STATE.state),
        States.state.is_not(None),
    )


def _not_continuous_entity_matcher() -> ColumnElement[bool]:
    """Match non continuous entities."""
    return sqlalchemy.or_(
        # First exclude domains that may be continuous
        _not_possible_continuous_domain_matcher(),
        # But let in the entities in the possible continuous domains
        # that are not actually continuous sensors because they lack a UOM
        sqlalchemy.and_(
            _conditionally_continuous_domain_matcher, _not_uom_attributes_matcher()
        ).self_group(),
    )


def _not_possible_continuous_domain_matcher() -> ColumnElement[bool]:
    """Match not continuous domains.

    This matches domain that are always considered continuous
    and domains that are conditionally (if they have a UOM)
    continuous domains.
    """
    return sqlalchemy.and_(
        *[
            ~StatesMeta.entity_id.like(entity_domain)
            for entity_domain in (
                *ALWAYS_CONTINUOUS_ENTITY_ID_LIKE,
                *CONDITIONALLY_CONTINUOUS_ENTITY_ID_LIKE,
            )
        ],
    ).self_group()


def _conditionally_continuous_domain_matcher() -> ColumnElement[bool]:
    """Match conditionally continuous domains.

    This matches domain that are only considered
    continuous if a UOM is set.
    """
    return sqlalchemy.or_(
        *[
            StatesMeta.entity_id.like(entity_domain)
            for entity_domain in CONDITIONALLY_CONTINUOUS_ENTITY_ID_LIKE
        ],
    ).self_group()


def _not_uom_attributes_matcher() -> BooleanClauseList:
    """Prefilter ATTR_UNIT_OF_MEASUREMENT as its much faster in sql."""
    return ~StateAttributes.shared_attrs.like(
        UNIT_OF_MEASUREMENT_JSON_LIKE
    ) | ~States.attributes.like(UNIT_OF_MEASUREMENT_JSON_LIKE)


def apply_states_context_hints(sel: Select) -> Select:
    """Force mysql to use the right index on large context_id selects."""
    return sel.with_hint(
        States, f"FORCE INDEX ({STATES_CONTEXT_ID_BIN_INDEX})", dialect_name="mysql"
    ).with_hint(
        States, f"FORCE INDEX ({STATES_CONTEXT_ID_BIN_INDEX})", dialect_name="mariadb"
    )


def apply_events_context_hints(sel: Select) -> Select:
    """Force mysql to use the right index on large context_id selects."""
    return sel.with_hint(
        Events, f"FORCE INDEX ({EVENTS_CONTEXT_ID_BIN_INDEX})", dialect_name="mysql"
    ).with_hint(
        Events, f"FORCE INDEX ({EVENTS_CONTEXT_ID_BIN_INDEX})", dialect_name="mariadb"
    )
