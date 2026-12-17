"""Template config validation methods."""

from collections.abc import Callable
from enum import StrEnum
from itertools import chain
import logging
import math
from typing import TYPE_CHECKING, Any

import probatio

from homeassistant.const import (
    CONF_NAME,
    CONF_UNIQUE_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.condition import ConditionsChecker
from homeassistant.helpers.template import Template, is_template_string
from homeassistant.helpers.trace import trace_get
from homeassistant.helpers.typing import ConfigType, TemplateVarsType

from .const import CONF_DEFAULT_ENTITY_ID, DEFAULT_NAMES

if TYPE_CHECKING:
    from .entity import AbstractTemplateEntity

_LOGGER = logging.getLogger(__name__)

# Valid on/off values for booleans. These tuples are pulled
# from cv.boolean and are used to produce logger errors for the user.
RESULT_ON = ("1", "true", "yes", "on", "enable")
RESULT_OFF = ("0", "false", "no", "off", "disable")


def entity_config_identifier(platform: Platform, entity_config: ConfigType) -> str:
    """Return the most specific user facing identifier for an entity config."""
    default_name = DEFAULT_NAMES[platform]
    if (
        (name := entity_config.get(CONF_NAME))
        and isinstance(name, Template)
        and name.template != default_name
    ):
        return f"{CONF_NAME}: {name.template}"
    if default_entity_id := entity_config.get(CONF_DEFAULT_ENTITY_ID):
        return f"{CONF_DEFAULT_ENTITY_ID}: {default_entity_id}"
    if unique_id := entity_config.get(CONF_UNIQUE_ID):
        return f"{CONF_UNIQUE_ID}: {unique_id}"
    return f"{CONF_NAME}: {default_name}"


def entity_config_repair_identifier(
    platform: Platform,
    entity_config: ConfigType,
    section_unique_id: str | None = None,
) -> str:
    """Return the most stable identifier of an entity config for a repair issue.

    Entities can share a name but not a unique_id, so unlike
    entity_config_identifier the unique_id and default_entity_id win over the name.
    """
    if unique_id := entity_config.get(CONF_UNIQUE_ID):
        # Matches the unique_id the entity is created with
        if section_unique_id:
            unique_id = f"{section_unique_id}-{unique_id}"
        return f"{CONF_UNIQUE_ID}: {unique_id}"
    if default_entity_id := entity_config.get(CONF_DEFAULT_ENTITY_ID):
        return f"{CONF_DEFAULT_ENTITY_ID}: {default_entity_id}"
    return entity_config_identifier(platform, entity_config)


class BlockedTemplateAttributes:
    """Blocked template attributes."""

    def __init__(
        self,
        *,
        attributes: tuple[type[StrEnum], ...] | type[StrEnum] | None = None,
        device_class: bool = False,
        allowed_attributes: tuple[StrEnum | str, ...] | None = None,
    ) -> None:
        """Initialize."""
        blocked_attributes: set[str]
        if (attributes := attributes) is None:
            blocked_attributes = set()
        elif isinstance(attributes, tuple):
            blocked_attributes = set(chain(*attributes))
        else:
            blocked_attributes = set(attributes)

        if allowed_attributes:
            blocked_attributes -= set(allowed_attributes)

        if device_class:
            blocked_attributes.add("device_class")

        self._blocked = blocked_attributes

    def blocked(self, other: dict) -> set[str]:
        """Return a set of attributes that are blocked."""
        return self._blocked.intersection(set(other.keys()))


def validate_attributes(
    breadcrumb: str,
    blocked_attributes: BlockedTemplateAttributes | None,
) -> Callable[[dict], dict]:
    """Validate entity attributes."""

    def validate(obj: dict):
        obj = {cv.string(key): value for key, value in obj.items()}
        if blocked_attributes is None:
            return obj

        if blocked := blocked_attributes.blocked(obj):
            raise probatio.Invalid(
                f"Unsupported attribute(s) found for {breadcrumb}: {', '.join(blocked)}"
            )

        return obj

    return validate


def log_validation_result_error(
    entity: AbstractTemplateEntity,
    attribute: str,
    value: Any,
    expected: tuple[str, ...] | str,
    *,
    template: Template | None = None,
) -> None:
    """Log a template result error."""
    if template is None:
        template = entity.get_template(attribute)

    # in some cases, like `preview` entities, the entity_id does not exist.
    if entity.entity_id is None:
        logger = logging.getLogger(__package__)
        message = f"Received invalid {attribute}: {value} for entity {entity.name}"
    else:
        domain = entity.entity_id.split(".", maxsplit=1)[0]
        logger = logging.getLogger(f"{__package__}.{domain}")
        message = (
            f"Received invalid {domain} {attribute}"
            f": {value} for entity {entity.entity_id}"
        )

    if template is not None:
        message = f"{message} from template '{template.template}'"

    logger.error(
        "%s, %s",
        message,
        expected
        if isinstance(expected, str)
        else "expected one of " + ", ".join(expected),
    )


def check_result_for_none(result: Any, **kwargs: Any) -> bool:
    """Checks the result for none, unknown, unavailable."""
    if result is None:
        return True

    if kwargs.get("none_on_unknown_unavailable") and isinstance(result, str):
        return result.lower() in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    return False


def strenum[T: StrEnum](
    entity: AbstractTemplateEntity,
    attribute: str,
    state_enum: type[T],
    state_on: T | None = None,
    state_off: T | None = None,
    *,
    deprecated_enums: tuple[T, ...] | None = None,
    **kwargs: Any,
) -> Callable[[Any], T | None]:
    """Converts the template result to an StrEnum.

    All strings will attempt to convert to the StrEnum
    If state_on or state_off are provided, boolean values will return the
    enum that represents each boolean value.
    Anything that cannot convert will result in None.

    none_on_unknown_unavailable
    """

    def convert(result: Any) -> T | None:
        if check_result_for_none(result, **kwargs):
            return None

        if isinstance(result, str):
            value = result.lower().strip()
            try:
                enum_value = state_enum(value)
            except ValueError:
                pass
            else:
                if enum_value not in (deprecated_enums or ()):
                    return enum_value

        if state_on or state_off:
            try:
                bool_value = cv.boolean(result)
                if state_on and bool_value:
                    return state_on

                if state_off and not bool_value:
                    return state_off

            except probatio.Invalid:
                pass

        expected = tuple(
            s.value for s in state_enum if s.value not in (deprecated_enums or ())
        )
        if state_on:
            expected += RESULT_ON
        if state_off:
            expected += RESULT_OFF

        log_validation_result_error(
            entity,
            attribute,
            result,
            expected,
        )
        return None

    return convert


def boolean(
    entity: AbstractTemplateEntity,
    attribute: str,
    as_true: tuple[str, ...] | None = None,
    as_false: tuple[str, ...] | None = None,
    **kwargs: Any,
) -> Callable[[Any], bool | None]:
    """Convert the result to a boolean.

    True/not 0/'1'/'true'/'yes'/'on'/'enable' are considered truthy
    False/0/'0'/'false'/'no'/'off'/'disable' are considered falsy
    Additional values provided by as_true are considered truthy
    Additional values provided by as_false are considered truthy
    All other values are None
    """

    def convert(result: Any) -> bool | None:
        if check_result_for_none(result, **kwargs):
            return None

        if isinstance(result, bool):
            return result

        if isinstance(result, str) and (as_true or as_false):
            value = result.lower().strip()
            if as_true and value in as_true:
                return True
            if as_false and value in as_false:
                return False

        try:
            return cv.boolean(result)
        except probatio.Invalid:
            pass

        items: tuple[str, ...] = RESULT_ON + RESULT_OFF
        if as_true:
            items += as_true
        if as_false:
            items += as_false

        log_validation_result_error(entity, attribute, result, items)
        return None

    return convert


def number(
    entity: AbstractTemplateEntity,
    attribute: str,
    minimum: float | None = None,
    maximum: float | None = None,
    return_type: type[float | int] = float,
    **kwargs: Any,
) -> Callable[[Any], float | int | None]:
    """Convert the result to a number (float or int).

    Any value in the range is converted to a float or int
    All other values are None
    """
    message = "expected a number"
    if minimum is not None and maximum is not None:
        message = f"{message} between {minimum:0.1f} and {maximum:0.1f}"
    elif minimum is not None and maximum is None:
        message = f"{message} greater than or equal to {minimum:0.1f}"
    elif minimum is None and maximum is not None:
        message = f"{message} less than or equal to {maximum:0.1f}"

    def convert(result: Any) -> float | int | None:
        if check_result_for_none(result, **kwargs):
            return None

        if type(result) is bool:
            log_validation_result_error(entity, attribute, result, message)
            return None

        if isinstance(result, (float, int)):
            value = result
        else:
            try:
                value = probatio.Coerce(float)(result)
            except probatio.Invalid:
                log_validation_result_error(entity, attribute, result, message)
                return None

        # int() raises on NaN and infinity
        if isinstance(value, float) and not math.isfinite(value):
            log_validation_result_error(entity, attribute, result, message)
            return None

        if return_type is int and isinstance(value, float):
            value = int(value)
        elif return_type is float and isinstance(value, int):
            value = float(value)

        if minimum is None and maximum is None:
            return value

        if (
            (
                minimum is not None
                and maximum is not None
                and minimum <= value <= maximum
            )
            or (minimum is not None and maximum is None and value >= minimum)
            or (minimum is None and maximum is not None and value <= maximum)
        ):
            return value

        log_validation_result_error(entity, attribute, result, message)
        return None

    return convert


def list_of_strings(
    entity: AbstractTemplateEntity,
    attribute: str,
    none_on_empty: bool = False,
    **kwargs: Any,
) -> Callable[[Any], list[str] | None]:
    """Convert the result to a list of strings.

    This ensures the result is a list of strings.
    All other values that are not lists will result in None.

    none_on_empty will cause the converter to return None when the list is empty.
    """

    def convert(result: Any) -> list[str] | None:
        if check_result_for_none(result, **kwargs):
            return None

        if not isinstance(result, list):
            log_validation_result_error(
                entity,
                attribute,
                result,
                "expected a list of strings",
            )
            return None

        if none_on_empty and len(result) == 0:
            return None

        # Ensure the result are strings.
        return [str(v) for v in result]

    return convert


def item_in_list[T](
    entity: AbstractTemplateEntity,
    attribute: str,
    items: list[Any] | str | None,
    items_attribute: str | None = None,
    stringify_result: bool = False,
    **kwargs: Any,
) -> Callable[[Any], Any | None]:
    """Assert the result of the template is an item inside a list.

    Returns the result if the result is inside the list.
    All results that are not inside the list will return None.
    """

    def convert(result: Any) -> Any | None:
        if check_result_for_none(result, **kwargs):
            return None

        # items may be mutable based on another template field. Always
        # perform this check when the items come from an configured
        # attribute.
        if isinstance(items, str):
            _items = getattr(entity, items)
        else:
            _items = items

        if _items is None or (len(_items) == 0):
            if items_attribute:
                log_validation_result_error(
                    entity,
                    attribute,
                    result,
                    f"{items_attribute} is empty",
                )

            return None

        if stringify_result:
            result = str(result)

        if result not in _items:
            log_validation_result_error(
                entity,
                attribute,
                result,
                tuple(str(v) for v in _items),
            )
            return None

        return result

    return convert


def url(
    entity: AbstractTemplateEntity,
    attribute: str,
    **kwargs: Any,
) -> Callable[[Any], str | None]:
    """Convert the result to a string url or None."""

    def convert(result: Any) -> str | None:
        if check_result_for_none(result, **kwargs):
            return None

        try:
            return cv.url(result)
        except probatio.Invalid:
            log_validation_result_error(
                entity,
                attribute,
                result,
                "expected a url",
            )
            return None

    return convert


def string(
    entity: AbstractTemplateEntity,
    attribute: str,
    **kwargs: Any,
) -> Callable[[Any], str | None]:
    """Convert the result to a string or None."""

    def convert(result: Any) -> str | None:
        if check_result_for_none(result, **kwargs):
            return None

        if isinstance(result, str):
            return result

        try:
            return cv.string(result)
        except probatio.Invalid:
            log_validation_result_error(
                entity,
                attribute,
                result,
                "expected a string",
            )
            return None

    return convert


def check_conditions(
    condition_func: ConditionsChecker | None, run_variables: TemplateVarsType
) -> bool:
    """Check if conditions have been met using run variables."""
    if not condition_func:
        return True

    condition_result = condition_func.async_check(variables=run_variables)
    if condition_result is False:
        _LOGGER.debug(
            "Conditions not met, aborting template trigger update. Condition summary: %s",
            trace_get(clear=False),
        )

    return condition_result


def inclusive_group(name: str, optional: str, *required: str) -> Callable[[dict], dict]:
    """Validate an inclusive group of configuration options, with 1 optional option.

    The optional member requires all required options, however the required options
    do not require the optional option.
    """
    _all = {optional, *required}
    _required = set(required)

    def verify(obj: dict) -> dict:
        options = set(obj.keys())
        if not (common := options.intersection(_all)) or common in (_required, _all):
            return obj

        missing = _required - common
        raise probatio.Invalid(
            f"Some required option(s) are missing from inclusive group '{name}', expected missing options: {', '.join(missing)}."
        )

    return verify


def requires_option(option: str, required_option: str) -> Callable[[dict], dict]:
    """Validate a pair of options.

    Raises probatio.Invalid if required_option is missing when option is present.
    """

    def verify(obj: dict) -> dict:
        if (option in obj and required_option in obj) or option not in obj:
            return obj

        raise probatio.Invalid(
            f"Required option: '{required_option}' is missing for option '{option}'. Remove '{option}' from your config or add '{required_option}'."
        )

    return verify


def _not_a_template(value: Any) -> Any:
    """Reject a list item that is a template."""
    if isinstance(value, str) and is_template_string(value):
        raise probatio.Invalid(
            "List items can't be templates, use a template for the whole list instead"
        )
    return value


def list_or_template(
    item_validator: Callable[[Any], Any] = cv.string,
    wrap_plain_string: bool = False,
) -> Callable[[Any], list[Any] | Template]:
    """Validate a static list or a template that renders a list.

    wrap_plain_string turns a number or a string without a template into a single
    item list and an empty value into an empty list.
    """
    validate_list = probatio.Schema([probatio.All(_not_a_template, item_validator)])

    def validate(value: Any) -> list[Any] | Template:
        if isinstance(value, list):
            return validate_list(value)
        if wrap_plain_string and value is None:
            return []
        if (
            wrap_plain_string
            and isinstance(value, str | int | float)
            and not is_template_string(str(value))
        ):
            return validate_list([value])
        return cv.template(value)

    return validate
