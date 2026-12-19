"""Validate the visible conditions of fields."""

from graphlib import CycleError, TopologicalSorter
from typing import Any

import probatio


def visible_field_validator(fields: Any) -> Any:
    """Validate visible conditions only refer to other fields.

    A section cannot depend on its own fields, it could never be shown again
    once hidden. Fields cannot depend on each other in a loop either.
    """
    names = set()
    records: list[tuple[str, Any, set[str]]] = []
    for key, value in fields.items():
        if value and "fields" in value:
            records.append((key, value.get("visible"), set(value["fields"])))
            for field_key, field in value["fields"].items():
                names.add(field_key)
                records.append((field_key, (field or {}).get("visible"), {field_key}))
        else:
            names.add(key)
            records.append((key, (value or {}).get("visible"), {key}))

    depends_on: dict[str, set[str]] = {}
    for key, visible, own_fields in records:
        if not isinstance(visible, (dict, list)):
            continue
        for condition in visible if isinstance(visible, list) else [visible]:
            if condition["field"] in own_fields:
                raise probatio.Invalid(
                    f"Visible condition of {key} cannot refer to its own field"
                    f" {condition['field']}."
                )
            if condition["field"] not in names:
                raise probatio.Invalid(
                    f"Visible condition of {key} refers to unknown field"
                    f" {condition['field']}."
                )
            for own_field in own_fields:
                depends_on.setdefault(own_field, set()).add(condition["field"])

    try:
        TopologicalSorter(depends_on).prepare()
    except CycleError as err:
        raise probatio.Invalid(
            f"Visible conditions of {', '.join(sorted(set(err.args[1])))}"
            " depend on each other."
        ) from err

    return fields
