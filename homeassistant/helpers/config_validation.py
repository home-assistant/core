"""Helpers for config validation using probatio."""

from collections.abc import Callable, Hashable, Iterable, Mapping
import contextlib
from contextvars import ContextVar
import copy
from datetime import (
    date as date_sys,
    datetime as datetime_sys,
    time as time_sys,
    timedelta,
)
from enum import Enum, StrEnum
import functools
import logging
from numbers import Number
import os
import re
from socket import _GLOBAL_DEFAULT_TIMEOUT  # type: ignore[attr-defined]  # private, not in typeshed
import threading
from typing import Any, cast
from urllib.parse import urlparse
from uuid import UUID

import probatio

from homeassistant.const import (
    CONF_ABOVE,
    CONF_ACTION,
    CONF_ALIAS,
    CONF_ATTRIBUTE,
    CONF_BELOW,
    CONF_CHOOSE,
    CONF_CONDITION,
    CONF_CONDITIONS,
    CONF_CONTINUE_ON_ERROR,
    CONF_CONTINUE_ON_TIMEOUT,
    CONF_COUNT,
    CONF_DEFAULT,
    CONF_DELAY,
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_ELSE,
    CONF_ENABLED,
    CONF_ENTITY_ID,
    CONF_ENTITY_NAMESPACE,
    CONF_ERROR,
    CONF_EVENT,
    CONF_EVENT_DATA,
    CONF_EVENT_DATA_TEMPLATE,
    CONF_EXCLUDE,
    CONF_FOR,
    CONF_FOR_EACH,
    CONF_ID,
    CONF_IF,
    CONF_MATCH,
    CONF_NOTE,
    CONF_ON_COMPLETE,
    CONF_ON_TIMEOUT,
    CONF_OPTIONS,
    CONF_PARALLEL,
    CONF_PLATFORM,
    CONF_REPEAT,
    CONF_RESPONSE_VARIABLE,
    CONF_SCAN_INTERVAL,
    CONF_SCENE,
    CONF_SEQUENCE,
    CONF_SERVICE,
    CONF_SERVICE_DATA,
    CONF_SERVICE_DATA_TEMPLATE,
    CONF_SERVICE_TEMPLATE,
    CONF_SET_CONVERSATION_RESPONSE,
    CONF_STATE,
    CONF_STOP,
    CONF_TARGET,
    CONF_THEN,
    CONF_TIMEOUT,
    CONF_TRIGGER,
    CONF_TRIGGERS,
    CONF_UNTIL,
    CONF_VALUE_TEMPLATE,
    CONF_VARIABLES,
    CONF_WAIT_FOR_TRIGGER,
    CONF_WAIT_TEMPLATE,
    CONF_WHILE,
    ENTITY_MATCH_ALL,
    ENTITY_MATCH_ANY,
    ENTITY_MATCH_NONE,
    SUN_EVENT_SUNRISE,
    SUN_EVENT_SUNSET,
    WEEKDAYS,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistant,
    async_get_hass,
    async_get_hass_or_none,
    split_entity_id,
    valid_entity_id,
)
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.generated import currencies
from homeassistant.generated.countries import COUNTRIES
from homeassistant.generated.languages import LANGUAGES
from homeassistant.util import (
    dt as dt_util,
    raise_if_invalid_path,
    slugify as util_slugify,
)
from homeassistant.util.yaml.objects import NodeStrClass

from . import script_variables as script_variables_helper, template as template_helper
from .frame import get_integration_logger
from .typing import VolDictType, VolSchemaType

TIME_PERIOD_ERROR = "offset {} should be format 'HH:MM', 'HH:MM:SS' or 'HH:MM:SS.F'"


class MustValidateInExecutor(HomeAssistantError):
    """Raised when validation must happen in an executor thread."""


class _Hass(threading.local):
    """Container which makes a HomeAssistant instance available to validators."""

    hass: HomeAssistant | None = None


_hass = _Hass()
"""Set when doing async friendly schema validation."""


def _async_get_hass_or_none() -> HomeAssistant | None:
    """Return the HomeAssistant instance or None.

    First tries core.async_get_hass_or_none, then _hass which is
    set when doing async friendly schema validation.
    """
    return async_get_hass_or_none() or _hass.hass


_validating_async: ContextVar[bool] = ContextVar("_validating_async", default=False)
"""Set to True when doing async friendly schema validation."""


def not_async_friendly[**_P, _R](validator: Callable[_P, _R]) -> Callable[_P, _R]:
    """Mark a validator as not async friendly.

    This makes validation happen in an executor thread if validation is done by
    async_validate, otherwise does nothing.
    """

    @functools.wraps(validator)
    def _not_async_friendly(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        if _validating_async.get() and async_get_hass_or_none():
            # Raise if doing async friendly validation and validation
            # is happening in the event loop
            raise MustValidateInExecutor
        return validator(*args, **kwargs)

    return _not_async_friendly


class UrlProtocolSchema(StrEnum):
    """Valid URL protocol schema values."""

    HTTP = "http"
    HTTPS = "https"
    HOMEASSISTANT = "homeassistant"


EXTERNAL_URL_PROTOCOL_SCHEMA_LIST = frozenset(
    {UrlProtocolSchema.HTTP, UrlProtocolSchema.HTTPS}
)
CONFIGURATION_URL_PROTOCOL_SCHEMA_LIST = frozenset(
    {UrlProtocolSchema.HOMEASSISTANT, UrlProtocolSchema.HTTP, UrlProtocolSchema.HTTPS}
)

# Home Assistant types
byte = probatio.All(probatio.Coerce(int), probatio.Byte())
small_float = probatio.All(probatio.Coerce(float), probatio.SmallFloat())
positive_int = probatio.All(probatio.Coerce(int), probatio.NonNegative())
positive_float = probatio.All(probatio.Coerce(float), probatio.NonNegative())
latitude = probatio.All(
    probatio.Coerce(float), probatio.Latitude(), msg="invalid latitude"
)
longitude = probatio.All(
    probatio.Coerce(float), probatio.Longitude(), msg="invalid longitude"
)
gps = probatio.ExactSequence([latitude, longitude])
sun_event = probatio.All(
    probatio.Lower, probatio.Any(SUN_EVENT_SUNSET, SUN_EVENT_SUNRISE)
)
port = probatio.Port()


def path(value: Any) -> str:
    """Validate it's a safe path."""
    if not isinstance(value, str):
        raise probatio.Invalid("Expected a string")

    try:
        raise_if_invalid_path(value)
    except ValueError as err:
        raise probatio.Invalid("Invalid path") from err

    return value


# Kept for custom integrations; core uses the probatio validators directly.
has_at_least_one_key = probatio.AtLeastOne
has_at_most_one_key = probatio.AtMostOne


def boolean(value: Any) -> bool:
    """Validate and coerce a boolean value."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        value = value.lower().strip()
        if value in ("1", "true", "yes", "on", "enable"):
            return True
        if value in ("0", "false", "no", "off", "disable"):
            return False
    elif isinstance(value, Number):
        # type ignore: https://github.com/python/mypy/issues/3186
        return value != 0  # type: ignore[comparison-overlap]
    raise probatio.Invalid(f"invalid boolean value {value}")


def whitespace(value: Any) -> str:
    """Validate result contains only whitespace."""
    if isinstance(value, str) and (value == "" or value.isspace()):
        return value

    raise probatio.Invalid(f"contains non-whitespace: {value}")


@not_async_friendly
def isdevice(value: Any) -> str:
    """Validate that value is a real device."""
    try:
        os.stat(value)
        return str(value)
    except OSError as err:
        raise probatio.Invalid(f"No device at {value} found") from err


def matches_regex(regex: str) -> Callable[[Any], str]:
    """Validate that the value is a string that matches a regex."""
    compiled = re.compile(regex)

    def validator(value: Any) -> str:
        """Validate that value matches the given regex."""
        if not isinstance(value, str):
            raise probatio.Invalid(f"not a string value: {value}")

        if not compiled.match(value):
            raise probatio.Invalid(
                f"value {value} does not match regular expression {compiled.pattern}"
            )

        return value

    return validator


def is_regex(value: Any) -> re.Pattern[Any]:
    """Validate that a string is a valid regular expression."""
    try:
        r = re.compile(value)
    except TypeError as err:
        raise probatio.Invalid(
            f"value {value} is of the wrong type for a regular expression"
        ) from err
    except re.error as err:
        raise probatio.Invalid(
            f"value {value} is not a valid regular expression"
        ) from err
    return r


@not_async_friendly
def isfile(value: Any) -> str:
    """Validate that the value is an existing file."""
    if value is None:
        raise probatio.Invalid("None is not file")
    file_in = os.path.expanduser(str(value))

    if not os.path.isfile(file_in):
        raise probatio.Invalid("not a file")
    if not os.access(file_in, os.R_OK):
        raise probatio.Invalid("file not readable")
    return file_in


@not_async_friendly
def isdir(value: Any) -> str:
    """Validate that the value is an existing dir."""
    if value is None:
        raise probatio.Invalid("not a directory")
    dir_in = os.path.expanduser(str(value))

    if not os.path.isdir(dir_in):
        raise probatio.Invalid("not a directory")
    if not os.access(dir_in, os.R_OK):
        raise probatio.Invalid("directory not readable")
    return dir_in


ensure_list = probatio.EnsureList()


def _is_item_list(value: Any) -> bool:
    """Return if _list_of takes a value for a list of items, not for one item."""
    return isinstance(value, list)


def _list_of(item_validator: Callable[[Any], Any]) -> Callable[[Any], list[Any]]:
    """Validate a list of items, or a single item which is wrapped in a list.

    Unlike All(ensure_list, [item_validator]), errors of a single item have no
    list index in their path, so the path is valid in the config as written.

    script.async_validate_block_collect_errors follows the forms accepted here
    to find the items of a config as written: a new form needs a rule there,
    and a test case.
    """
    list_schema = probatio.Schema([item_validator])
    # A schema, to raise MultipleInvalid like the list schema does
    item_schema = probatio.Schema(item_validator)

    def validate(value: Any) -> list[Any]:
        if value is None:
            return []
        if _is_item_list(value):
            return cast(list[Any], list_schema(value))
        return [item_schema(value)]

    return validate


def entity_id(value: Any) -> str:
    """Validate Entity ID."""
    str_value = string(value).lower()
    if valid_entity_id(str_value):
        return str_value

    raise probatio.Invalid(f"Entity ID {value} is an invalid entity ID")


def strict_entity_id(value: Any) -> str:
    """Validate Entity ID, strictly."""
    if not isinstance(value, str):
        raise probatio.Invalid(f"Entity ID {value} is not a string")

    if valid_entity_id(value):
        return value

    raise probatio.Invalid(f"Entity ID {value} is not a valid entity ID")


def entity_id_or_uuid(value: Any) -> str:
    """Validate Entity specified by entity_id or uuid."""
    with contextlib.suppress(probatio.Invalid):
        return entity_id(value)
    with contextlib.suppress(probatio.Invalid):
        return fake_uuid4_hex(value)
    raise probatio.Invalid(
        f"Entity {value} is neither a valid entity ID nor a valid UUID"
    )


def _entity_ids(value: str | list, allow_uuid: bool) -> list[str]:
    """Help validate entity IDs or UUIDs."""
    if value is None:
        raise probatio.Invalid("Entity IDs cannot be None")
    if isinstance(value, str):
        value = [ent_id.strip() for ent_id in value.split(",")]
    elif not isinstance(value, Iterable):
        raise probatio.Invalid("Entity IDs must be a string or a list")

    validator = entity_id_or_uuid if allow_uuid else entity_id
    return [validator(ent_id) for ent_id in value]


def entity_ids(value: str | list) -> list[str]:
    """Validate Entity IDs."""
    return _entity_ids(value, False)


def entity_ids_or_uuids(value: str | list) -> list[str]:
    """Validate entities specified by entity IDs or UUIDs."""
    return _entity_ids(value, True)


comp_entity_ids = probatio.Any(
    entity_ids,
    probatio.All(probatio.Lower, probatio.Any(ENTITY_MATCH_ALL, ENTITY_MATCH_NONE)),
)


comp_entity_ids_or_uuids = probatio.Any(
    entity_ids_or_uuids,
    probatio.All(probatio.Lower, probatio.Any(ENTITY_MATCH_ALL, ENTITY_MATCH_NONE)),
)


def domain_key(config_key: Any) -> str:
    """Validate a top level config key with an optional label and return the domain.

    A domain is separated from a label by one or more spaces, empty labels are not
    allowed.

    Examples:
    'hue' returns 'hue'
    'hue 1' returns 'hue'
    'hue  1' returns 'hue'
    'hue ' raises
    'hue  ' raises

    """
    if not isinstance(config_key, str):
        raise probatio.Invalid("invalid domain", path=[config_key])

    parts = config_key.partition(" ")
    _domain = parts[0] if parts[2].strip(" ") else config_key
    if not _domain or _domain.strip(" ") != _domain:
        raise probatio.Invalid("invalid domain", path=[config_key])

    return _domain


def entity_domain(domain: str | list[str]) -> Callable[[Any], str]:
    """Validate that entity belong to domain."""
    ent_domain = entities_domain(domain)

    def validate(value: str) -> str:
        """Test if entity domain is domain."""
        validated = ent_domain(value)
        if len(validated) != 1:
            raise probatio.Invalid(f"Expected exactly 1 entity, got {len(validated)}")
        return validated[0]

    return validate


def entities_domain(domain: str | list[str]) -> Callable[[str | list], list[str]]:
    """Validate that entities belong to domain."""
    if isinstance(domain, str):

        def check_invalid(val: str) -> bool:
            return val != domain

    else:

        def check_invalid(val: str) -> bool:
            return val not in domain

    def validate(values: str | list) -> list[str]:
        """Test if entity domain is domain."""
        values = entity_ids(values)
        for ent_id in values:
            if check_invalid(split_entity_id(ent_id)[0]):
                raise probatio.Invalid(
                    f"Entity ID '{ent_id}' does not belong to domain '{domain}'"
                )
        return values

    return validate


def enum(enumClass: type[Enum]) -> probatio.All:
    """Create validator for specified enum."""
    return probatio.All(probatio.In(enumClass.__members__), enumClass.__getitem__)


_WHITESPACE = re.compile(r"\s")


def icon(value: Any) -> str:
    """Validate icon."""
    if (
        isinstance(value, str)
        and ":" in (str_value := value.strip())
        and not _WHITESPACE.search(str_value)
    ):
        return str_value

    raise probatio.Invalid('Icons should be specified in the form "prefix:name"')


_COLOR_HEX = re.compile(r"^#[0-9A-F]{6}\Z", re.IGNORECASE)


def color_hex(value: Any) -> str:
    """Validate a hex color code."""
    str_value = str(value)

    if not _COLOR_HEX.match(str_value):
        raise probatio.Invalid("Color should be in the format #RRGGBB")

    return str_value


_TIME_PERIOD_DICT_KEYS = ("days", "hours", "minutes", "seconds", "milliseconds")


def _timedelta(**kwargs: float) -> timedelta:
    """Create a timedelta, raising Invalid if it is out of range."""
    try:
        return timedelta(**kwargs)
    except OverflowError as err:
        raise probatio.Invalid("Time period is out of range") from err


time_period_dict = probatio.All(
    dict,
    probatio.Schema(
        {
            "days": probatio.Coerce(float),
            "hours": probatio.Coerce(float),
            "minutes": probatio.Coerce(float),
            "seconds": probatio.Coerce(float),
            "milliseconds": probatio.Coerce(float),
        }
    ),
    probatio.AtLeastOne(*_TIME_PERIOD_DICT_KEYS),
    lambda value: _timedelta(**value),
)


def time(value: Any) -> time_sys:
    """Validate and transform a time."""
    if isinstance(value, time_sys):
        return value

    try:
        time_val = dt_util.parse_time(value)
    except TypeError as err:
        raise probatio.Invalid("Not a parseable type") from err

    if time_val is None:
        raise probatio.Invalid(f"Invalid time specified: {value}")

    return time_val


def date(value: Any) -> date_sys:
    """Validate and transform a date."""
    if isinstance(value, date_sys):
        return value

    try:
        date_val = dt_util.parse_date(value)
    except TypeError as err:
        raise probatio.Invalid("Not a parseable type") from err

    if date_val is None:
        raise probatio.Invalid("Could not parse date")

    return date_val


def time_period_str(value: str) -> timedelta:
    """Validate and transform time offset."""
    if isinstance(value, int):  # type: ignore[unreachable]
        raise probatio.Invalid("Make sure you wrap time values in quotes")
    if not isinstance(value, str):
        raise probatio.Invalid(TIME_PERIOD_ERROR.format(value))

    negative_offset = False
    if value.startswith("-"):
        negative_offset = True
        value = value[1:]
    elif value.startswith("+"):
        value = value[1:]

    parsed = value.split(":")
    if len(parsed) not in (2, 3):
        raise probatio.Invalid(TIME_PERIOD_ERROR.format(value))
    try:
        hour = int(parsed[0])
        minute = int(parsed[1])
        try:
            second = float(parsed[2])
        except IndexError:
            second = 0
    except ValueError as err:
        raise probatio.Invalid(TIME_PERIOD_ERROR.format(value)) from err

    offset = _timedelta(hours=hour, minutes=minute, seconds=second)

    if negative_offset:
        offset *= -1

    return offset


def time_period_seconds(value: float | str) -> timedelta:
    """Validate and transform seconds to a time offset."""
    try:
        return _timedelta(seconds=float(value))
    except (ValueError, TypeError, OverflowError) as err:
        raise probatio.Invalid(f"Expected seconds, got {value}") from err


time_period = probatio.Any(
    time_period_str, time_period_seconds, timedelta, time_period_dict
)


def match_all[_T](value: _T) -> _T:
    """Validate that matches all values."""
    return value


def positive_timedelta(value: timedelta) -> timedelta:
    """Validate timedelta is positive."""
    if value < timedelta(0):
        raise probatio.Invalid("Time period should be positive")
    return value


positive_time_period_dict = probatio.All(time_period_dict, positive_timedelta)
positive_time_period = probatio.All(time_period, positive_timedelta)


def remove_falsy[_T](value: list[_T]) -> list[_T]:
    """Remove falsy values from a list."""
    return [v for v in value if v]


def service(value: Any) -> str:
    """Validate service."""
    # Services use same format as entities so we can use same helper.
    str_value = string(value).lower()
    if valid_entity_id(str_value):
        return str_value

    raise probatio.Invalid(f"Service {value} does not match format <domain>.<name>")


def slug(value: Any) -> str:
    """Validate value is a valid slug."""
    if value is None:
        raise probatio.Invalid("Slug should not be None")
    str_value = str(value)
    slg = util_slugify(str_value)
    if str_value == slg:
        return str_value
    raise probatio.Invalid(f"invalid slug {value} (try {slg})")


def underscore_slug(value: Any) -> str:
    """Validate value is a valid slug, possibly starting with an underscore."""
    if isinstance(value, str) and value.startswith("_"):
        return f"_{slug(value[1:])}"
    return slug(value)


def schema_with_slug_keys(
    value_schema: dict | Callable, *, slug_validator: Callable[[Any], str] = slug
) -> Callable:
    """Ensure dicts have slugs as keys.

    Replacement of probatio.Schema({cv.slug: value_schema}) to prevent misleading
    "Extra keys" errors from probatio.
    """
    schema = probatio.Schema({str: value_schema})

    def verify(value: dict) -> dict:
        """Validate all keys are slugs and then the value_schema."""
        if not isinstance(value, dict):
            raise probatio.Invalid("expected dictionary")

        for key in value:
            slug_validator(key)

        return cast(dict, schema(value))

    return verify


def slugify(value: Any) -> str:
    """Coerce a value to a slug."""
    if value is None:
        raise probatio.Invalid("Slug should not be None")
    slg = util_slugify(str(value))
    if slg:
        return slg
    raise probatio.Invalid(f"Unable to slugify {value}")


def string(value: Any) -> str:
    """Coerce value to string, except for None, list or dict."""
    if value is None:
        raise probatio.Invalid("string value is None")

    # This is expected to be the most common case, so check it first.
    if type(value) is str or type(value) is NodeStrClass or isinstance(value, str):
        return value

    if isinstance(value, template_helper.ResultWrapper):
        value = value.render_result

    elif isinstance(value, (list, dict)):
        raise probatio.Invalid("value should be a string")

    return str(value)


def string_with_no_html(value: Any) -> str:
    """Validate that the value is a string without HTML."""
    value = string(value)
    regex = re.compile(r"<[a-z].*?>", re.IGNORECASE)
    if regex.search(value):
        raise probatio.Invalid("the string should not contain HTML")
    return str(value)


def temperature_unit(value: Any) -> UnitOfTemperature:
    """Validate and transform temperature unit."""
    value = str(value).upper()
    if value == "C":
        return UnitOfTemperature.CELSIUS
    if value == "F":
        return UnitOfTemperature.FAHRENHEIT
    raise probatio.Invalid("invalid temperature unit (expected C or F)")


def template(value: Any) -> template_helper.Template:
    """Validate a jinja2 template."""
    if value is None:
        raise probatio.Invalid("template value is None")
    if isinstance(value, (list, dict, template_helper.Template)):
        raise probatio.Invalid("template value should be a string")
    if not (hass := _async_get_hass_or_none()):
        raise probatio.Invalid("Validates schema outside the event loop")

    template_value = template_helper.Template(str(value), hass)

    try:
        template_value.ensure_valid()
    except TemplateError as ex:
        raise probatio.Invalid(f"invalid template ({ex})") from ex
    return template_value


def dynamic_template(value: Any) -> template_helper.Template:
    """Validate a dynamic (non static) jinja2 template."""
    if value is None:
        raise probatio.Invalid("template value is None")
    if isinstance(value, (list, dict, template_helper.Template)):
        raise probatio.Invalid("template value should be a string")
    if not template_helper.is_template_string(str(value)):
        raise probatio.Invalid("template value does not contain a dynamic template")
    if not (hass := _async_get_hass_or_none()):
        raise probatio.Invalid("Validates schema outside the event loop")

    template_value = template_helper.Template(str(value), hass)

    try:
        template_value.ensure_valid()
    except TemplateError as ex:
        raise probatio.Invalid(f"invalid template ({ex})") from ex
    return template_value


def template_complex(value: Any) -> Any:
    """Validate a complex jinja2 template."""
    if isinstance(value, list):
        return_list = value.copy()
        for idx, element in enumerate(return_list):
            try:
                return_list[idx] = template_complex(element)
            except probatio.Invalid as err:
                err.prepend([idx])
                raise
        return return_list
    if isinstance(value, dict):
        return_dict = {}
        for key, element in value.items():
            try:
                return_dict[template_complex(key)] = template_complex(element)
            except probatio.Invalid as err:
                err.prepend([key])
                raise
        return return_dict
    if isinstance(value, str) and template_helper.is_template_string(value):
        return template(value)

    return value


def _positive_time_period_template_complex(value: Any) -> Any:
    """Do basic validation of a positive time period expressed as a templated dict."""
    if not isinstance(value, dict) or not value:
        raise probatio.Invalid("template should be a dict")
    for key, element in value.items():
        if not isinstance(key, str):
            raise probatio.Invalid("key should be a string")
        if not template_helper.is_template_string(key):
            probatio.In(_TIME_PERIOD_DICT_KEYS)(key)
        if not isinstance(element, str) or (
            isinstance(element, str) and not template_helper.is_template_string(element)
        ):
            probatio.All(probatio.Coerce(float), probatio.Range(min=0))(element)
    return template_complex(value)


positive_time_period_template = probatio.Any(
    positive_time_period, dynamic_template, _positive_time_period_template_complex
)


def datetime(value: Any) -> datetime_sys:
    """Validate datetime."""
    if isinstance(value, datetime_sys):
        return value

    try:
        date_val = dt_util.parse_datetime(value)
    except TypeError:
        date_val = None

    if date_val is None:
        raise probatio.Invalid(f"Invalid datetime specified: {value}")

    return date_val


def time_zone(value: str) -> str:
    """Validate timezone."""
    if isinstance(value, str) and dt_util.get_time_zone(value) is not None:
        return value
    raise probatio.Invalid(
        "Invalid time zone passed in. Valid options can be found here: "
        "http://en.wikipedia.org/wiki/List_of_tz_database_time_zones"
    )


weekdays = probatio.All(ensure_list, [probatio.In(WEEKDAYS)])


def socket_timeout(value: Any | None) -> object:
    """Validate timeout float > 0.0.

    None coerced to socket._GLOBAL_DEFAULT_TIMEOUT bare object.
    """
    if value is None:
        return _GLOBAL_DEFAULT_TIMEOUT
    try:
        float_value = float(value)
        if float_value > 0.0:
            return float_value
    except Exception as err:
        raise probatio.Invalid(f"Invalid socket timeout: {err}") from err
    raise probatio.Invalid("Invalid socket timeout value. float > 0.0 required.")


_URL_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_URL_WHITESPACE = re.compile(r"\s")


def url(
    value: Any,
    _schema_list: frozenset[UrlProtocolSchema] = EXTERNAL_URL_PROTOCOL_SCHEMA_LIST,
) -> str:
    """Validate a URL."""
    url_in = str(value).strip()
    # urlparse silently drops tabs/newlines, so check the raw string
    if _URL_CONTROL_CHARS.search(url_in):
        raise probatio.Invalid("invalid url")
    parsed = urlparse(url_in)

    # HTTP clients encode spaces in the userinfo, path and query, but not the host
    if parsed.scheme not in _schema_list or _URL_WHITESPACE.search(
        parsed.hostname or ""
    ):
        raise probatio.Invalid("invalid url")

    try:
        _port = parsed.port
    except ValueError as err:
        raise probatio.Invalid("invalid url") from err
    return cast(str, probatio.Schema(probatio.Url())(url_in))


def configuration_url(value: Any) -> str:
    """Validate a URL that allows the homeassistant schema."""
    return url(value, CONFIGURATION_URL_PROTOCOL_SCHEMA_LIST)


def url_no_path(value: Any) -> str:
    """Validate a url without a path."""
    url_in = url(value)

    if urlparse(url_in).path not in ("", "/"):
        raise probatio.Invalid("url is not allowed to have a path component")

    return url_in


def x10_address(value: str) -> str:
    """Validate an x10 address."""
    regex = re.compile(r"([A-Pa-p]{1})(?:[2-9]|1[0-6]?)\Z")
    if not isinstance(value, str) or not regex.match(value):
        raise probatio.Invalid("Invalid X10 Address")
    return str(value).lower()


def uuid4_hex(value: Any) -> str:
    """Validate a v4 UUID in hex format."""
    try:
        result = UUID(value, version=4)
    except (ValueError, AttributeError, TypeError) as error:
        raise probatio.Invalid(
            "Invalid Version4 UUID", error_message=str(error)
        ) from error

    if result.hex != value.lower():
        # UUID() will create a uuid4 if input is invalid
        raise probatio.Invalid("Invalid Version4 UUID")

    return result.hex


_FAKE_UUID_4_HEX = re.compile(r"^[0-9a-f]{32}$")


def fake_uuid4_hex(value: Any) -> str:
    """Validate a fake v4 UUID generated by random_uuid_hex."""
    try:
        if not _FAKE_UUID_4_HEX.match(value):
            raise probatio.Invalid("Invalid UUID")
    except TypeError as exc:
        raise probatio.Invalid("Invalid UUID") from exc
    return cast(str, value)  # Pattern.match throws if input is not a string


def ensure_list_csv(value: Any) -> list:
    """Ensure that input is a list or make one from comma-separated string."""
    if isinstance(value, str):
        return [member.strip() for member in value.split(",")]
    return ensure_list(value)


class multi_select:
    """Multi select validator returning list of selected values."""

    def __init__(self, options: dict | list) -> None:
        """Initialize multi select."""
        self.options = options

    def __call__(self, selected: list) -> list:
        """Validate input."""
        if not isinstance(selected, list):
            raise probatio.Invalid("Not a list")

        for value in selected:
            if value not in self.options:
                raise probatio.Invalid(f"{value} is not a valid option")

        return selected


def _deprecated_or_removed(
    key: str,
    replacement_key: str | None,
    default: Any | None,
    raise_if_present: bool,
    option_removed: bool,
    breaks_in_ha_version: str | None = None,
) -> Callable[[dict], dict]:
    """Log key as deprecated and provide a replacement (if exists) or fail.

    Expected behavior:
        - Outputs or throws the appropriate deprecation warning if key is detected
        - Outputs or throws the appropriate error if key is detected
          and removed from support
        - Processes schema moving the value from key to replacement_key
        - Processes schema changing nothing if only replacement_key provided
        - No warning if only replacement_key provided
        - No warning if neither key nor replacement_key are provided
            - Adds replacement_key with default value in this case
        - Returns a changed copy when it changes the config, the given config
          is never changed
    """

    def validator(config: Any) -> dict:
        """Check if key is in config and log warning or error."""
        if not isinstance(config, Mapping):
            # Raises the error a dict schema gives
            return probatio.AtMostOne(key)(config)  # type: ignore[no-any-return]
        copied = False
        if key in config:
            if option_removed:
                level = logging.ERROR
                option_status = "has been removed"
            else:
                level = logging.WARNING
                option_status = "is deprecated"
                if breaks_in_ha_version:
                    option_status += (
                        f" and will be removed in Home Assistant {breaks_in_ha_version}"
                    )

            try:
                near = (
                    f"near {config.__config_file__}"  # type: ignore[attr-defined]
                    f":{config.__line__} "  # type: ignore[attr-defined]
                )
            except AttributeError:
                near = ""
            arguments: tuple[str, ...]
            if replacement_key:
                warning = "The '%s' option %s%s, please replace it with '%s'"
                arguments = (key, near, option_status, replacement_key)
            else:
                warning = (
                    "The '%s' option %s%s, please remove it from your configuration"
                )
                arguments = (key, near, option_status)

            if raise_if_present:
                raise probatio.Invalid(warning % arguments)

            get_integration_logger(__name__).log(level, warning, *arguments)
            value = config[key]
            if replacement_key or option_removed:
                # copy.copy keeps the type and the YAML location of the config
                config = copy.copy(config)
                copied = True
                config.pop(key)
        else:
            value = default

        keys = [key]
        if replacement_key:
            keys.append(replacement_key)
            if (
                value is not None
                and (
                    replacement_key not in config
                    or default == config.get(replacement_key)
                )
                and config.get(replacement_key) is not value
            ):
                if not copied:
                    config = copy.copy(config)
                config[replacement_key] = value

        return probatio.AtMostOne(*keys)(config)  # type: ignore[no-any-return]

    return validator


def deprecated(
    key: str,
    replacement_key: str | None = None,
    default: Any | None = None,
    raise_if_present: bool | None = False,
    breaks_in_ha_version: str | None = None,
) -> Callable[[dict], dict]:
    """Log key as deprecated and provide a replacement (if exists).

    Expected behavior:
        - Outputs the appropriate deprecation warning if key is detected
          or raises an exception
        - Mentions the version in which the key will be removed, if
          breaks_in_ha_version is provided
        - Processes schema moving the value from key to replacement_key
        - Processes schema changing nothing if only replacement_key provided
        - No warning if only replacement_key provided
        - No warning if neither key nor replacement_key are provided
            - Adds replacement_key with default value in this case
    """
    return _deprecated_or_removed(
        key,
        replacement_key=replacement_key,
        default=default,
        raise_if_present=raise_if_present or False,
        option_removed=False,
        breaks_in_ha_version=breaks_in_ha_version,
    )


def removed(
    key: str,
    default: Any | None = None,
    raise_if_present: bool | None = True,
) -> Callable[[dict], dict]:
    """Log key as deprecated and fail the config validation.

    Expected behavior:
        - Outputs the appropriate error if key is detected and removed from
          support or raises an exception.
    """
    return _deprecated_or_removed(
        key,
        replacement_key=None,
        default=default,
        raise_if_present=raise_if_present or False,
        option_removed=True,
    )


def renamed(
    old_key: str,
    new_key: str,
) -> Callable[[Any], Any]:
    """Replace key with a new key.

    Returns a copy when the key is replaced. Fails if both the new and old key
    are present.
    """

    def validator(value: Any) -> Any:
        if not isinstance(value, dict):
            return value

        if old_key in value:
            if new_key in value:
                raise probatio.Invalid(
                    f"Cannot specify both '{old_key}' and"
                    f" '{new_key}'. Please use '{new_key}' only."
                )
            # Not dict(value): the copy keeps the location a YAML dict has
            value = copy.copy(value)
            value[new_key] = value.pop(old_key)

        return value

    return validator


type ValueSchemas = dict[Hashable, VolSchemaType | Callable[[Any], dict[str, Any]]]


def key_value_schemas(
    key: str,
    value_schemas: ValueSchemas,
    default_schema: VolSchemaType | Callable[[Any], dict[str, Any]] | None = None,
    default_description: str | None = None,
    list_alternatives: bool = True,
) -> Callable[[Any], dict[Hashable, Any]]:
    """Create a validator that validates based on a value for specific key.

    This gives better error messages.

    default_schema: An optional schema to use if the key value is not in value_schemas.
    default_description: A description of what is expected by the default schema, this
    will be added to the error message.
    list_alternatives: If True, list the keys in `value_schemas` in the error message.
    """
    if not list_alternatives and not default_description:
        raise ValueError(
            "default_description must be provided if list_alternatives is False"
        )

    def key_value_validator(value: Any) -> dict[Hashable, Any]:
        if not isinstance(value, dict):
            raise probatio.Invalid("Expected a dictionary")

        key_value = value.get(key)

        if isinstance(key_value, Hashable) and key_value in value_schemas:
            return cast(dict[Hashable, Any], value_schemas[key_value](value))

        if default_schema:
            with contextlib.suppress(probatio.Invalid):
                return cast(dict[Hashable, Any], default_schema(value))

        if list_alternatives:
            alternatives = ", ".join(str(alternative) for alternative in value_schemas)
            if default_description:
                alternatives = f"{alternatives}, {default_description}"
        else:
            # mypy does not understand that default_description is not None here
            alternatives = default_description  # type: ignore[assignment]
        raise probatio.Invalid(
            f"Unexpected value for {key}: '{key_value}'. Expected {alternatives}"
        )

    return key_value_validator


# Validator helpers


def key_dependency[_KT: Hashable, _VT](
    key: Hashable, dependency: Hashable
) -> Callable[[dict[_KT, _VT]], dict[_KT, _VT]]:
    """Validate that all dependencies exist for key."""

    def validator(value: dict[_KT, _VT]) -> dict[_KT, _VT]:
        """Test dependencies."""
        if not isinstance(value, dict):
            raise probatio.Invalid("key dependencies require a dict")
        if key in value and dependency not in value:
            raise probatio.Invalid(
                f'dependency violation - key "{key}" requires '
                f'key "{dependency}" to exist'
            )

        return value

    return validator


def custom_serializer(schema: Any) -> Any:
    """Serialize additional types for to_field_list."""
    return _custom_serializer(schema, allow_section=True)


def _custom_serializer(schema: Any, *, allow_section: bool) -> Any:
    """Serialize additional types for to_field_list."""
    from homeassistant import data_entry_flow  # noqa: PLC0415

    from . import selector  # noqa: PLC0415

    if schema is positive_time_period_dict:
        return {"type": "positive_time_period_dict"}

    if schema is string:
        return {"type": "string"}

    if schema is boolean:
        return {"type": "boolean"}

    if isinstance(schema, data_entry_flow.section):
        if not allow_section:
            raise ValueError("Nesting expandable sections is not supported")
        return {
            "type": "expandable",
            "schema": probatio.to_field_list(
                schema.schema,
                custom_serializer=functools.partial(
                    _custom_serializer, allow_section=False
                ),
            ),
            "expanded": not schema.options["collapsed"],
        }

    if isinstance(schema, multi_select):
        return {"type": "multi_select", "options": schema.options}

    if isinstance(schema, selector.Selector):
        return schema.serialize()

    return probatio.UNSUPPORTED


# Schemas
def empty_config_schema(domain: str) -> Callable[[dict], dict]:
    """Return a config schema which logs if there are configuration parameters."""

    def validator(config: dict) -> dict:
        if config_domain := config.get(domain):
            get_integration_logger(__name__).error(
                (
                    "The %s integration does not support any configuration parameters, "
                    "got %s. Please remove the configuration parameters from your "
                    "configuration."
                ),
                domain,
                _describe_config_keys(config_domain),
            )
        return config

    return validator


def _describe_config_keys(config: Any) -> str:
    """Describe a configuration section by its key names only.

    The values are never included, since they may be credentials.
    """
    items = config if isinstance(config, list) else [config]
    if keys := sorted(
        {str(key) for item in items if isinstance(item, dict) for key in item}
    ):
        return ", ".join(keys)
    return f"a value of type {type(config).__name__}"


def _no_yaml_config_schema(
    domain: str,
    issue_base: str,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> Callable[[dict], dict]:
    """Return a config schema which logs if attempted to setup from YAML."""

    def raise_issue() -> None:
        from .issue_registry import IssueSeverity, async_create_issue  # noqa: PLC0415

        # HomeAssistantError is raised if called from the wrong thread
        with contextlib.suppress(HomeAssistantError):
            hass = async_get_hass()
            async_create_issue(
                hass,
                HOMEASSISTANT_DOMAIN,
                f"{issue_base}_{domain}",
                is_fixable=False,
                issue_domain=domain,
                severity=IssueSeverity.ERROR,
                translation_key=translation_key,
                translation_placeholders={"domain": domain} | translation_placeholders,
            )

    def validator(config: dict) -> dict:
        if domain in config:
            get_integration_logger(__name__).error(
                (
                    "The %s integration does not support YAML setup, please remove it "
                    "from your configuration file"
                ),
                domain,
            )
            raise_issue()
        return config

    return validator


def config_entry_only_config_schema(domain: str) -> Callable[[dict], dict]:
    """Return a config schema which logs if attempted to setup from YAML.

    Use this when an integration's __init__.py defines setup or async_setup
    but setup from yaml is not supported.
    """

    return _no_yaml_config_schema(
        domain,
        "config_entry_only",
        "config_entry_only",
        {"add_integration": f"/config/integrations/dashboard/add?domain={domain}"},
    )


def platform_only_config_schema(domain: str) -> Callable[[dict], dict]:
    """Return a config schema which logs if attempted to setup from YAML.

    Use this when an integration's __init__.py defines setup or async_setup
    but setup from the integration key is not supported.
    """

    return _no_yaml_config_schema(
        domain,
        "platform_only",
        "platform_only",
        {},
    )


PLATFORM_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_PLATFORM): string,
        probatio.Optional(CONF_ENTITY_NAMESPACE): string,
        probatio.Optional(CONF_SCAN_INTERVAL): time_period,
    }
)

PLATFORM_SCHEMA_BASE = PLATFORM_SCHEMA.extend({}, extra=probatio.ALLOW_EXTRA)


# The keys which select what a target refers to. A target may additionally
# contain an exclude block, which uses the same keys.
TARGET_ID_KEYS = (
    TargetKey.ENTITY_ID,
    TargetKey.DEVICE_ID,
    TargetKey.AREA_ID,
    TargetKey.FLOOR_ID,
    TargetKey.LABEL_ID,
)

TARGET_ID_FIELDS: VolDictType = {
    probatio.Optional(TargetKey.ENTITY_ID): probatio.All(
        ensure_list, [strict_entity_id]
    ),
    probatio.Optional(TargetKey.DEVICE_ID): probatio.All(ensure_list, [str]),
    probatio.Optional(TargetKey.AREA_ID): probatio.All(ensure_list, [str]),
    probatio.Optional(TargetKey.FLOOR_ID): probatio.All(ensure_list, [str]),
    probatio.Optional(TargetKey.LABEL_ID): probatio.All(ensure_list, [str]),
}

TARGET_EXCLUDE_SCHEMA = probatio.Schema(TARGET_ID_FIELDS)

TARGET_FIELDS: VolDictType = {
    **TARGET_ID_FIELDS,
    probatio.Optional(CONF_EXCLUDE): TARGET_EXCLUDE_SCHEMA,
}


def exclude_requires_target(value: dict[str, Any]) -> dict[str, Any]:
    """Reject a target which only has an exclude block.

    Not part of TARGET_FIELDS, which also validates partial targets while editing.
    """
    if CONF_EXCLUDE in value and not any(value.get(key) for key in TARGET_ID_KEYS):
        raise probatio.Invalid("an exclude block requires a target to exclude from")
    return value


ENTITY_SERVICE_FIELDS: VolDictType = {
    probatio.Optional(TargetKey.ENTITY_ID): comp_entity_ids,
    probatio.Optional(TargetKey.DEVICE_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        probatio.All(ensure_list, [str]),
    ),
    probatio.Optional(TargetKey.AREA_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        probatio.All(ensure_list, [str]),
    ),
    probatio.Optional(TargetKey.FLOOR_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        probatio.All(ensure_list, [str]),
    ),
    probatio.Optional(TargetKey.LABEL_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        probatio.All(ensure_list, [str]),
    ),
    probatio.Optional(CONF_EXCLUDE): TARGET_EXCLUDE_SCHEMA,
}

TARGET_SERVICE_FIELDS: VolDictType = {
    # Same as ENTITY_SERVICE_FIELDS but supports specifying entity
    # by entity registry ID.
    **ENTITY_SERVICE_FIELDS,
    probatio.Optional(TargetKey.ENTITY_ID): comp_entity_ids_or_uuids,
}

_TARGET_SERVICE_FIELDS_TEMPLATED: VolDictType = {
    # Either accept static entity IDs, a single dynamic template or a mixed list
    # of static and dynamic templates. While this could be solved with a single
    # complex template, handling it like this, keeps config validation useful.
    # Entity ID can be specified as either a user visible one or by entity registry ID.
    #
    # The schema supports templates as it is meant to be used in the initial validation
    # before templates are automatically rendered by the core logic.
    probatio.Optional(TargetKey.ENTITY_ID): probatio.Any(
        comp_entity_ids_or_uuids,
        dynamic_template,
        probatio.All(list, template_complex),
    ),
    probatio.Optional(TargetKey.DEVICE_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        dynamic_template,
        probatio.All(ensure_list, [probatio.Any(dynamic_template, str)]),
    ),
    probatio.Optional(TargetKey.AREA_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        dynamic_template,
        probatio.All(ensure_list, [probatio.Any(dynamic_template, str)]),
    ),
    probatio.Optional(TargetKey.FLOOR_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        dynamic_template,
        probatio.All(ensure_list, [probatio.Any(dynamic_template, str)]),
    ),
    probatio.Optional(TargetKey.LABEL_ID): probatio.Any(
        ENTITY_MATCH_NONE,
        dynamic_template,
        probatio.All(ensure_list, [probatio.Any(dynamic_template, str)]),
    ),
    probatio.Optional(CONF_EXCLUDE): probatio.Schema(
        {
            probatio.Optional(TargetKey.ENTITY_ID): probatio.Any(
                TARGET_ID_FIELDS[TargetKey.ENTITY_ID],
                dynamic_template,
                probatio.All(list, template_complex),
            ),
            **{
                probatio.Optional(key): probatio.Any(
                    dynamic_template,
                    probatio.All(ensure_list, [probatio.Any(dynamic_template, str)]),
                )
                for key in (
                    TargetKey.DEVICE_ID,
                    TargetKey.AREA_ID,
                    TargetKey.FLOOR_ID,
                    TargetKey.LABEL_ID,
                )
            },
        }
    ),
}

_HAS_ENTITY_SERVICE_FIELD = probatio.AtLeastOne(*TARGET_ID_KEYS)


def is_entity_service_schema(validator: VolSchemaType) -> bool:
    """Check if the passed validator is an entity schema validator.

    The validator must be either of:
    - A validator returned by cv._make_entity_service_schema
    - A validator returned by cv._make_entity_service_schema, wrapped in a probatio.Schema
    - A validator returned by cv._make_entity_service_schema, wrapped in a probatio.All
    Nesting is allowed.
    """
    if hasattr(validator, "_entity_service_schema"):
        return True
    if isinstance(validator, (probatio.All)):
        return any(is_entity_service_schema(val) for val in validator.validators)
    if isinstance(validator, (probatio.Schema)):
        return is_entity_service_schema(validator.schema)

    return False


def _make_entity_service_schema(schema: dict, extra: int) -> VolSchemaType:
    """Create an entity service schema."""
    validator = probatio.All(
        probatio.Schema(
            {
                # The frontend stores data here. Don't use in core.
                probatio.Remove("metadata"): dict,
                **schema,
                **ENTITY_SERVICE_FIELDS,
            },
            extra=extra,
        ),
        _HAS_ENTITY_SERVICE_FIELD,
    )
    setattr(validator, "_entity_service_schema", True)  # noqa: B010
    # Wrap in a probatio.Schema so the probatio.All compiles its sub-validators once,
    # instead of re-wrapping them in a new probatio.Schema on every validation as a
    # top-level probatio.All does.
    return probatio.Schema(validator)


BASE_ENTITY_SCHEMA = _make_entity_service_schema({}, probatio.PREVENT_EXTRA)


def make_entity_service_schema(
    schema: dict | None, *, extra: int = probatio.PREVENT_EXTRA
) -> VolSchemaType:
    """Create an entity service schema."""
    if not schema and extra == probatio.PREVENT_EXTRA:
        # If the schema is empty and we don't allow extra keys, we can return
        # the base schema and avoid compiling a new schema which is the case
        # for ~50% of services.
        return BASE_ENTITY_SCHEMA
    return _make_entity_service_schema(schema or {}, extra)


SCRIPT_CONVERSATION_RESPONSE_SCHEMA = probatio.Any(template, None)


SCRIPT_VARIABLES_SCHEMA = probatio.All(
    probatio.Schema({str: template_complex}),
    # pylint: disable-next=unnecessary-lambda
    lambda val: script_variables_helper.ScriptVariables(val),
)


def script_action(value: Any) -> dict:
    """Validate a script action."""
    if not isinstance(value, dict):
        raise probatio.Invalid("expected dictionary")

    try:
        action = determine_script_action(value)
    except ValueError as err:
        raise probatio.Invalid(str(err)) from err

    return ACTION_TYPE_SCHEMAS[action](value)


SCRIPT_SCHEMA = _list_of(script_action)

SCRIPT_ACTION_BASE_SCHEMA: VolDictType = {
    probatio.Optional(CONF_ALIAS): string,
    probatio.Remove(CONF_NOTE): str,  # Is only used in frontend
    probatio.Optional(CONF_CONTINUE_ON_ERROR): boolean,
    probatio.Optional(CONF_ENABLED): probatio.Any(boolean, template),
}

EVENT_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_EVENT): string,
        probatio.Optional(CONF_EVENT_DATA): probatio.All(dict, template_complex),
        probatio.Optional(CONF_EVENT_DATA_TEMPLATE): probatio.All(
            dict, template_complex
        ),
    }
)


_SERVICE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **SCRIPT_ACTION_BASE_SCHEMA,
            probatio.Exclusive(CONF_ACTION, "service name"): probatio.Any(
                service, dynamic_template
            ),
            probatio.Exclusive(CONF_SERVICE_TEMPLATE, "service name"): probatio.Any(
                service, dynamic_template
            ),
            probatio.Optional(CONF_SERVICE_DATA): probatio.Any(
                template, probatio.All(dict, template_complex)
            ),
            probatio.Optional(CONF_SERVICE_DATA_TEMPLATE): probatio.Any(
                template, probatio.All(dict, template_complex)
            ),
            probatio.Optional(CONF_ENTITY_ID): comp_entity_ids,
            probatio.Optional(CONF_TARGET): probatio.Any(
                probatio.All(_TARGET_SERVICE_FIELDS_TEMPLATED, exclude_requires_target),
                dynamic_template,
            ),
            probatio.Optional(CONF_RESPONSE_VARIABLE): str,
            # The frontend stores data here. Don't use in core.
            probatio.Remove("metadata"): dict,
        }
    ),
    probatio.AtLeastOne(CONF_ACTION, CONF_SERVICE_TEMPLATE),
)


def SERVICE_SCHEMA(value: Any | None) -> Any:
    """Validate a service action, which may use the legacy service key.

    Errors about the action key are located at the service key if that is the
    key which was written.
    """
    if not isinstance(value, dict) or CONF_SERVICE not in value:
        return _SERVICE_SCHEMA(value)

    if CONF_ACTION in value:
        raise probatio.MultipleInvalid(
            [
                probatio.Invalid(
                    "Cannot specify both 'service' and 'action'. "
                    "Please use 'action' only."
                )
            ]
        )
    # `service` has been renamed to `action`
    config = copy.copy(value)
    config[CONF_ACTION] = config.pop(CONF_SERVICE)
    try:
        return _SERVICE_SCHEMA(config)
    except probatio.Invalid as err:
        errors = err.errors if isinstance(err, probatio.MultipleInvalid) else [err]
        for error in errors:
            if error.path and error.path[0] == CONF_ACTION:
                error.path[0] = CONF_SERVICE
        raise


NUMERIC_STATE_THRESHOLD_SCHEMA = probatio.Any(
    probatio.Coerce(float),
    probatio.All(str, entity_domain(["input_number", "number", "sensor", "zone"])),
)

CONDITION_BASE_SCHEMA: VolDictType = {
    probatio.Optional(CONF_ALIAS): string,
    probatio.Remove(CONF_NOTE): str,  # Is only used in frontend
    probatio.Optional(CONF_ENABLED): probatio.Any(boolean, template),
}

NUMERIC_STATE_CONDITION_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **CONDITION_BASE_SCHEMA,
            probatio.Required(CONF_CONDITION): "numeric_state",
            probatio.Required(CONF_ENTITY_ID): entity_ids_or_uuids,
            probatio.Optional(CONF_ATTRIBUTE): str,
            CONF_BELOW: NUMERIC_STATE_THRESHOLD_SCHEMA,
            CONF_ABOVE: NUMERIC_STATE_THRESHOLD_SCHEMA,
            probatio.Optional(CONF_VALUE_TEMPLATE): template,
        }
    ),
    probatio.AtLeastOne(CONF_BELOW, CONF_ABOVE),
)

INPUT_ENTITY_ID = re.compile(
    r"^input_(?:select|text|number|boolean|datetime)\.(?!.+__)(?!_)[\da-z_]+(?<!_)$"
)

STATE_CONDITION_BASE_SCHEMA = {
    **CONDITION_BASE_SCHEMA,
    probatio.Required(CONF_CONDITION): "state",
    probatio.Required(CONF_ENTITY_ID): entity_ids_or_uuids,
    probatio.Optional(CONF_MATCH, default=ENTITY_MATCH_ALL): probatio.All(
        probatio.Lower, probatio.Any(ENTITY_MATCH_ALL, ENTITY_MATCH_ANY)
    ),
    probatio.Optional(CONF_ATTRIBUTE): str,
    probatio.Optional(CONF_FOR): positive_time_period_template,
}

STATE_CONDITION_STATE_SCHEMA = probatio.Schema(
    {
        **STATE_CONDITION_BASE_SCHEMA,
        probatio.Required(CONF_STATE): probatio.Any(str, [str]),
    }
)

STATE_CONDITION_ATTRIBUTE_SCHEMA = probatio.Schema(
    {
        **STATE_CONDITION_BASE_SCHEMA,
        probatio.Required(CONF_STATE): match_all,
    }
)


def STATE_CONDITION_SCHEMA(value: Any) -> dict[str, Any]:
    """Validate a state condition."""
    if not isinstance(value, dict):
        raise probatio.Invalid("Expected a dictionary")

    if CONF_ATTRIBUTE in value:
        validated: dict[str, Any] = STATE_CONDITION_ATTRIBUTE_SCHEMA(value)
    else:
        validated = STATE_CONDITION_STATE_SCHEMA(value)

    validated = key_dependency("for", "state")(validated)

    if CONF_FOR in validated:
        # `for` is anchored to the entity's last_changed, so it can't track an
        # attribute or a state resolved from another entity. With a list of
        # states, the entity must stay in one of them for the whole duration.
        if CONF_ATTRIBUTE in validated:
            raise probatio.Invalid("Cannot use 'for' with an attribute")
        states = validated[CONF_STATE]
        if not isinstance(states, list):
            states = [states]
        if any(INPUT_ENTITY_ID.match(state) for state in states):
            raise probatio.Invalid(
                "Cannot use 'for' with a state referencing an entity"
            )

    return validated


TEMPLATE_CONDITION_SCHEMA = probatio.Schema(
    {
        **CONDITION_BASE_SCHEMA,
        probatio.Required(CONF_CONDITION): "template",
        probatio.Required(CONF_VALUE_TEMPLATE): template,
    }
)

TIME_CONDITION_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **CONDITION_BASE_SCHEMA,
            probatio.Required(CONF_CONDITION): "time",
            probatio.Optional("before"): probatio.Any(
                time,
                probatio.All(str, entity_domain(["input_datetime", "time", "sensor"])),
            ),
            probatio.Optional("after"): probatio.Any(
                time,
                probatio.All(str, entity_domain(["input_datetime", "time", "sensor"])),
            ),
            probatio.Optional("weekday"): weekdays,
        }
    ),
    probatio.AtLeastOne("before", "after", "weekday"),
)

TRIGGER_CONDITION_SCHEMA = probatio.Schema(
    {
        **CONDITION_BASE_SCHEMA,
        probatio.Required(CONF_CONDITION): "trigger",
        probatio.Required(CONF_ID): probatio.All(ensure_list, [string]),
    }
)

_CONDITION_LIST_SCHEMA = _list_of(lambda value: CONDITION_SCHEMA(value))


def _logical_condition_schemas(
    condition: str, shorthand_key: str
) -> tuple[probatio.Schema, probatio.Schema]:
    """Return the schema and the shorthand schema of a logical condition.

    A shorthand is validated with the shorthand schema only, so the two must
    differ in nothing but the keys which hold the condition and its children.
    """
    return (
        probatio.Schema(
            {
                **CONDITION_BASE_SCHEMA,
                probatio.Required(CONF_CONDITION): condition,
                probatio.Required(CONF_CONDITIONS): _CONDITION_LIST_SCHEMA,
            }
        ),
        probatio.Schema(
            {
                **CONDITION_BASE_SCHEMA,
                probatio.Required(shorthand_key): _CONDITION_LIST_SCHEMA,
            }
        ),
    )


AND_CONDITION_SCHEMA, AND_CONDITION_SHORTHAND_SCHEMA = _logical_condition_schemas(
    "and", "and"
)
OR_CONDITION_SCHEMA, OR_CONDITION_SHORTHAND_SCHEMA = _logical_condition_schemas(
    "or", "or"
)
NOT_CONDITION_SCHEMA, NOT_CONDITION_SHORTHAND_SCHEMA = _logical_condition_schemas(
    "not", "not"
)
# A list of conditions as the condition is a shorthand for an and condition
CONDITION_SHORTHAND_SCHEMA = _logical_condition_schemas("and", CONF_CONDITION)[1]

DEVICE_CONDITION_BASE_SCHEMA = probatio.Schema(
    {
        **CONDITION_BASE_SCHEMA,
        probatio.Required(CONF_CONDITION): "device",
        probatio.Required(CONF_DEVICE_ID): str,
        probatio.Required(CONF_DOMAIN): str,
        probatio.Remove("metadata"): dict,
    }
)

DEVICE_CONDITION_SCHEMA = DEVICE_CONDITION_BASE_SCHEMA.extend(
    {}, extra=probatio.ALLOW_EXTRA
)


# This is first round of validation, we don't want to mutate the config here already:
# device_automation and the platform of the condition validate it again.
def _base_device_condition_validator(value: Any) -> Any:
    DEVICE_CONDITION_SCHEMA(value)
    return value


dynamic_template_condition = probatio.All(
    # Wrap a shorthand template condition in a template condition
    dynamic_template,
    lambda config: {
        CONF_VALUE_TEMPLATE: config,
        CONF_CONDITION: "template",
    },
)

BUILT_IN_CONDITIONS: ValueSchemas = {
    "and": AND_CONDITION_SCHEMA,
    "device": _base_device_condition_validator,
    "not": NOT_CONDITION_SCHEMA,
    "numeric_state": NUMERIC_STATE_CONDITION_SCHEMA,
    "or": OR_CONDITION_SCHEMA,
    "state": STATE_CONDITION_SCHEMA,
    "template": TEMPLATE_CONDITION_SCHEMA,
    "time": TIME_CONDITION_SCHEMA,
    "trigger": TRIGGER_CONDITION_SCHEMA,
}


# This is first round of validation, we don't want to mutate the config here already,
# just ensure basics as condition type and alias are there.
def _base_condition_validator(value: Any) -> Any:
    probatio.Schema(
        {
            **CONDITION_BASE_SCHEMA,
            probatio.Required(CONF_CONDITION): probatio.All(
                str, probatio.NotIn(BUILT_IN_CONDITIONS)
            ),
        },
        extra=probatio.ALLOW_EXTRA,
    )(value)
    return value


# The conditions without a platform which can be written with their fields in options
_OPTIONS_CONDITION_SCHEMAS: dict[str, Callable[[Any], Any]] = {
    "numeric_state": NUMERIC_STATE_CONDITION_SCHEMA,
    "state": STATE_CONDITION_SCHEMA,
    "template": TEMPLATE_CONDITION_SCHEMA,
    "time": TIME_CONDITION_SCHEMA,
    "trigger": TRIGGER_CONDITION_SCHEMA,
}

_OPTIONS_CONDITION_BASE_SCHEMA = probatio.Schema(
    {**CONDITION_BASE_SCHEMA, probatio.Required(CONF_CONDITION): str}
)


def _condition_shorthand(value: Any) -> tuple[str, str, probatio.Schema] | None:
    """Return the key, the condition and the schema of a condition shorthand."""
    if not isinstance(value, dict) or CONF_CONDITIONS in value:
        return None

    if CONF_CONDITION in value:
        if isinstance(value[CONF_CONDITION], list):
            return CONF_CONDITION, "and", CONDITION_SHORTHAND_SCHEMA
        return None

    for key, schema in (
        ("and", AND_CONDITION_SHORTHAND_SCHEMA),
        ("or", OR_CONDITION_SHORTHAND_SCHEMA),
        ("not", NOT_CONDITION_SHORTHAND_SCHEMA),
    ):
        if key in value:
            return key, key, schema

    return None


def _condition_list_key(value: Any) -> str | None:
    """Return the key which holds the conditions of an `and`, `or` or `not` condition.

    The key is the one in the condition as written, also for a shorthand.

    script.async_validate_block_collect_errors uses this to find the items of
    a config as written: a new form needs a rule there, and a test case.
    """
    if (shorthand := _condition_shorthand(value)) is not None:
        return shorthand[0]
    if (
        isinstance(value, dict)
        and CONF_CONDITIONS in value
        and value.get(CONF_CONDITION) in ("and", "or", "not")
    ):
        return CONF_CONDITIONS
    return None


def _condition_validator(
    default_schema: VolSchemaType | Callable[[Any], dict[str, Any]],
) -> Callable[[Any], dict[Hashable, Any]]:
    """Create a validator for a condition, which may be written as a shorthand."""
    condition_validator = key_value_schemas(
        CONF_CONDITION,
        BUILT_IN_CONDITIONS,
        default_schema,
        "a condition, a list of conditions or a valid template",
        list_alternatives=False,
    )

    # probatio.to_openapi reads this annotation when the schema is serialized
    # for LLM tools. Keep None in it, or the condition is no longer nullable.
    def validator(value: Any | None) -> dict[Hashable, Any]:
        if (shorthand := _condition_shorthand(value)) is None:
            if (
                isinstance(value, dict)
                and CONF_OPTIONS in value
                and isinstance(condition := value.get(CONF_CONDITION), str)
                and (options_schema := _OPTIONS_CONDITION_SCHEMAS.get(condition))
            ):
                # Imported here to avoid a circular import
                from .automation import validate_options_fields_at_top_level  # noqa: PLC0415

                with validate_options_fields_at_top_level(
                    value, _OPTIONS_CONDITION_BASE_SCHEMA
                ) as flat_value:
                    flat_validated: dict[Hashable, Any] = options_schema(flat_value)
                    return flat_validated
            return condition_validator(value)

        # The shorthand is validated as written, so errors have the path of
        # the failing child, and the children are validated only once.
        key, condition, schema = shorthand
        validated: dict[Hashable, Any] = schema(value)
        return {
            CONF_CONDITION: condition,
            CONF_CONDITIONS: validated.pop(key),
            **validated,
        }

    return validator


CONDITION_SCHEMA: probatio.Schema = probatio.Schema(
    probatio.Any(
        _condition_validator(_base_condition_validator),
        dynamic_template_condition,
    )
)

CONDITIONS_SCHEMA = _list_of(CONDITION_SCHEMA)

dynamic_template_condition_action = probatio.All(
    # Wrap a shorthand template condition action in a template condition
    probatio.Schema(
        {**CONDITION_BASE_SCHEMA, probatio.Required(CONF_CONDITION): dynamic_template}
    ),
    lambda config: {
        **config,
        CONF_VALUE_TEMPLATE: config[CONF_CONDITION],
        CONF_CONDITION: "template",
    },
)


CONDITION_ACTION_SCHEMA: probatio.Schema = probatio.Schema(
    _condition_validator(
        probatio.Any(dynamic_template_condition_action, _base_condition_validator)
    )
)


def _trigger_pre_validator(value: Any | None) -> Any:
    """Rewrite trigger `trigger` to `platform`.

    `platform` has been renamed to `trigger` in user documentation and in the automation
    editor. The Python trigger implementation still uses `platform`, so we need to
    rename `trigger` to `platform.
    """

    if not isinstance(value, Mapping):
        # If the value is not a mapping, we let that be handled by the TRIGGER_SCHEMA
        return value

    if CONF_TRIGGER in value:
        if CONF_PLATFORM in value:
            raise probatio.Invalid(
                "Cannot specify both 'platform' and 'trigger'."
                " Please use 'trigger' only."
            )
        if not isinstance(value[CONF_TRIGGER], str):
            # Validated before the rename, so the error is reported at `trigger`
            _trigger_key_validator_schema(value)
        value = dict(value)
        value[CONF_PLATFORM] = value.pop(CONF_TRIGGER)
    elif CONF_PLATFORM not in value:
        raise probatio.RequiredFieldInvalid("required key not provided", [CONF_TRIGGER])

    return value


_TRIGGER_COMMON_FIELDS: dict[probatio.Marker, Any] = {
    probatio.Optional(CONF_ALIAS): str,
    probatio.Optional(CONF_ID): str,
    probatio.Optional(CONF_VARIABLES): SCRIPT_VARIABLES_SCHEMA,
    probatio.Optional(CONF_ENABLED): probatio.Any(boolean, template),
    probatio.Remove(CONF_NOTE): str,  # Is only used in frontend
}

TRIGGER_BASE_SCHEMA = probatio.Schema(
    {**_TRIGGER_COMMON_FIELDS, probatio.Required(CONF_PLATFORM): str}
)


_base_trigger_validator_schema = TRIGGER_BASE_SCHEMA.extend(
    {}, extra=probatio.ALLOW_EXTRA
)

_trigger_key_validator_schema = probatio.Schema(
    {**_TRIGGER_COMMON_FIELDS, probatio.Required(CONF_TRIGGER): str},
    extra=probatio.ALLOW_EXTRA,
)


# This is first round of validation, we don't want to mutate the config here already,
# just ensure basics as platform and ID are there.
def _base_trigger_validator(value: Any) -> Any:
    _base_trigger_validator_schema(value)
    return value


_TRIGGER_ITEM_SCHEMA = probatio.All(_trigger_pre_validator, _base_trigger_validator)

_TRIGGER_SUBLIST_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_TRIGGERS): _list_of(_TRIGGER_ITEM_SCHEMA)}
)


def _is_trigger_sublist(value: Any) -> bool:
    """Return if an item of a trigger list is a 'triggers:' sublist.

    script.async_validate_block_collect_errors uses this to find the items of
    a config as written: a new form needs a rule there, and a test case.
    """
    return isinstance(value, dict) and CONF_TRIGGERS in value and len(value) == 1


def _trigger_list_item(value: Any) -> list[Any]:
    """Validate an item of a trigger list, a 'triggers:' sublist gives several."""
    if _is_trigger_sublist(value):
        return cast(list[Any], _TRIGGER_SUBLIST_SCHEMA(value)[CONF_TRIGGERS])
    return [_TRIGGER_ITEM_SCHEMA(value)]


def _flatten_trigger_lists(triggers: list[list[Any]]) -> list[Any]:
    """Flatten the lists of triggers given by the items of a trigger list."""
    return [trigger for sublist in triggers for trigger in sublist]


# Sublists are validated before they are flattened, so that the path of an error
# is the position of the trigger in the config as written.
TRIGGER_SCHEMA = probatio.All(_list_of(_trigger_list_item), _flatten_trigger_lists)

_SCRIPT_DELAY_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_DELAY): positive_time_period_template,
    }
)

DEVICE_ACTION_BASE_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_DEVICE_ID): string,
        probatio.Required(CONF_DOMAIN): str,
        probatio.Remove("metadata"): dict,
    }
)

DEVICE_ACTION_SCHEMA = DEVICE_ACTION_BASE_SCHEMA.extend({}, extra=probatio.ALLOW_EXTRA)


# This is first round of validation, we don't want to mutate the config here already:
# device_automation and the platform of the action validate it again.
def _base_device_action_validator(value: Any) -> Any:
    DEVICE_ACTION_SCHEMA(value)
    return value


_SCRIPT_SCENE_SCHEMA = probatio.Schema(
    {**SCRIPT_ACTION_BASE_SCHEMA, probatio.Required(CONF_SCENE): entity_domain("scene")}
)

_SCRIPT_REPEAT_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_REPEAT): probatio.All(
            {
                probatio.Exclusive(CONF_COUNT, "repeat"): probatio.Any(
                    probatio.Coerce(int), template
                ),
                probatio.Exclusive(CONF_FOR_EACH, "repeat"): probatio.Any(
                    dynamic_template, probatio.All(list, template_complex)
                ),
                probatio.Exclusive(CONF_WHILE, "repeat"): CONDITIONS_SCHEMA,
                probatio.Exclusive(CONF_UNTIL, "repeat"): CONDITIONS_SCHEMA,
                probatio.Required(CONF_SEQUENCE): SCRIPT_SCHEMA,
            },
            probatio.AtLeastOne(CONF_COUNT, CONF_FOR_EACH, CONF_WHILE, CONF_UNTIL),
        ),
    }
)

_SCRIPT_CHOOSE_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_CHOOSE): _list_of(
            probatio.Schema(
                {
                    probatio.Optional(CONF_ALIAS): string,
                    probatio.Remove(CONF_NOTE): str,  # Is only used in frontend
                    probatio.Required(CONF_CONDITIONS): CONDITIONS_SCHEMA,
                    probatio.Required(CONF_SEQUENCE): SCRIPT_SCHEMA,
                    probatio.Optional(CONF_ENABLED): probatio.Any(boolean, template),
                }
            )
        ),
        probatio.Optional(CONF_DEFAULT): SCRIPT_SCHEMA,
    }
)


def _validate_wait_branches(value: dict[str, Any]) -> dict[str, Any]:
    """Only allow on_complete/on_timeout when the wait can time out and continue."""
    for key in (CONF_ON_COMPLETE, CONF_ON_TIMEOUT):
        if key not in value:
            continue
        if CONF_TIMEOUT not in value:
            raise probatio.Invalid(
                f"{key} requires {CONF_TIMEOUT} to be set", path=[key]
            )
        if not value.get(CONF_CONTINUE_ON_TIMEOUT, True):
            raise probatio.Invalid(
                f"{key} cannot be used when {CONF_CONTINUE_ON_TIMEOUT} is false",
                path=[key],
            )
    return value


_SCRIPT_WAIT_FOR_TRIGGER_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **SCRIPT_ACTION_BASE_SCHEMA,
            probatio.Required(CONF_WAIT_FOR_TRIGGER): TRIGGER_SCHEMA,
            probatio.Optional(CONF_TIMEOUT): positive_time_period_template,
            probatio.Optional(CONF_CONTINUE_ON_TIMEOUT): boolean,
            probatio.Optional(CONF_ON_COMPLETE): SCRIPT_SCHEMA,
            probatio.Optional(CONF_ON_TIMEOUT): SCRIPT_SCHEMA,
        }
    ),
    _validate_wait_branches,
)

_SCRIPT_WAIT_TEMPLATE_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **SCRIPT_ACTION_BASE_SCHEMA,
            probatio.Required(CONF_WAIT_TEMPLATE): template,
            probatio.Optional(CONF_TIMEOUT): positive_time_period_template,
            probatio.Optional(CONF_CONTINUE_ON_TIMEOUT): boolean,
            probatio.Optional(CONF_ON_COMPLETE): SCRIPT_SCHEMA,
            probatio.Optional(CONF_ON_TIMEOUT): SCRIPT_SCHEMA,
        }
    ),
    _validate_wait_branches,
)

_SCRIPT_IF_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_IF): CONDITIONS_SCHEMA,
        probatio.Required(CONF_THEN): SCRIPT_SCHEMA,
        probatio.Optional(CONF_ELSE): SCRIPT_SCHEMA,
    }
)

_SCRIPT_SET_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_VARIABLES): SCRIPT_VARIABLES_SCHEMA,
    }
)

_SCRIPT_SET_CONVERSATION_RESPONSE_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(
            CONF_SET_CONVERSATION_RESPONSE
        ): SCRIPT_CONVERSATION_RESPONSE_SCHEMA,
    }
)


def _stop_action_check_error_response(config: dict) -> dict:
    """Validate that error stop actions don't have a response variable."""
    if config.get(CONF_ERROR) and CONF_RESPONSE_VARIABLE in config:
        raise probatio.Invalid("not allowed to add a response to an error stop action")
    return config


_SCRIPT_STOP_SCHEMA = probatio.All(
    probatio.Schema(
        {
            **SCRIPT_ACTION_BASE_SCHEMA,
            probatio.Required(CONF_STOP): probatio.Any(None, string),
            probatio.Optional(CONF_ERROR): boolean,
            probatio.Optional(CONF_RESPONSE_VARIABLE): str,
        }
    ),
    _stop_action_check_error_response,
)

_SCRIPT_SEQUENCE_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        # The frontend stores data here. Don't use in core.
        probatio.Remove("metadata"): dict,
        probatio.Required(CONF_SEQUENCE): SCRIPT_SCHEMA,
    }
)


def _is_parallel_sequence_branch(value: Any) -> bool:
    """Return if a parallel branch is a sequence action, not a shorthand.

    script.async_validate_block_collect_errors uses this to find the items of
    a config as written: a new form needs a rule there, and a test case.
    """
    return (
        isinstance(value, dict)
        and CONF_SEQUENCE in value
        and determine_script_action(value) == SCRIPT_ACTION_SEQUENCE
    )


def _parallel_branch(value: Any) -> dict[str, Any]:
    """Validate a parallel branch, wrapping shorthand actions in a sequence."""
    if _is_parallel_sequence_branch(value):
        return cast(dict[str, Any], _SCRIPT_SEQUENCE_SCHEMA(value))
    return {CONF_SEQUENCE: SCRIPT_SCHEMA(value)}


_SCRIPT_PARALLEL_SCHEMA = probatio.Schema(
    {
        **SCRIPT_ACTION_BASE_SCHEMA,
        probatio.Required(CONF_PARALLEL): _list_of(_parallel_branch),
    }
)


SCRIPT_ACTION_ACTIVATE_SCENE = "scene"
SCRIPT_ACTION_CALL_SERVICE = "call_service"
SCRIPT_ACTION_CHECK_CONDITION = "condition"
SCRIPT_ACTION_CHOOSE = "choose"
SCRIPT_ACTION_DELAY = "delay"
SCRIPT_ACTION_DEVICE_AUTOMATION = "device"
SCRIPT_ACTION_FIRE_EVENT = "event"
SCRIPT_ACTION_IF = "if"
SCRIPT_ACTION_PARALLEL = "parallel"
SCRIPT_ACTION_REPEAT = "repeat"
SCRIPT_ACTION_SEQUENCE = "sequence"
SCRIPT_ACTION_SET_CONVERSATION_RESPONSE = "set_conversation_response"
SCRIPT_ACTION_STOP = "stop"
SCRIPT_ACTION_VARIABLES = "variables"
SCRIPT_ACTION_WAIT_FOR_TRIGGER = "wait_for_trigger"
SCRIPT_ACTION_WAIT_TEMPLATE = "wait_template"


ACTIONS_MAP = {
    CONF_DELAY: SCRIPT_ACTION_DELAY,
    CONF_WAIT_TEMPLATE: SCRIPT_ACTION_WAIT_TEMPLATE,
    CONF_CONDITION: SCRIPT_ACTION_CHECK_CONDITION,
    "and": SCRIPT_ACTION_CHECK_CONDITION,
    "or": SCRIPT_ACTION_CHECK_CONDITION,
    "not": SCRIPT_ACTION_CHECK_CONDITION,
    CONF_EVENT: SCRIPT_ACTION_FIRE_EVENT,
    CONF_DEVICE_ID: SCRIPT_ACTION_DEVICE_AUTOMATION,
    CONF_SCENE: SCRIPT_ACTION_ACTIVATE_SCENE,
    CONF_REPEAT: SCRIPT_ACTION_REPEAT,
    CONF_CHOOSE: SCRIPT_ACTION_CHOOSE,
    CONF_WAIT_FOR_TRIGGER: SCRIPT_ACTION_WAIT_FOR_TRIGGER,
    CONF_VARIABLES: SCRIPT_ACTION_VARIABLES,
    CONF_IF: SCRIPT_ACTION_IF,
    CONF_ACTION: SCRIPT_ACTION_CALL_SERVICE,
    CONF_SERVICE: SCRIPT_ACTION_CALL_SERVICE,
    CONF_SERVICE_TEMPLATE: SCRIPT_ACTION_CALL_SERVICE,
    CONF_STOP: SCRIPT_ACTION_STOP,
    CONF_PARALLEL: SCRIPT_ACTION_PARALLEL,
    CONF_SEQUENCE: SCRIPT_ACTION_SEQUENCE,
    CONF_SET_CONVERSATION_RESPONSE: SCRIPT_ACTION_SET_CONVERSATION_RESPONSE,
}

ACTIONS_SET = set(ACTIONS_MAP)


def determine_script_action(action: dict[str, Any]) -> str:
    """Determine action type."""
    if not (actions := ACTIONS_SET.intersection(action)):
        raise ValueError("Unable to determine action")
    if len(actions) > 1:
        # Ambiguous action, select the first one in the
        # order of the ACTIONS_MAP
        for action_key, _script_action in ACTIONS_MAP.items():
            if action_key in actions:
                return _script_action
    return ACTIONS_MAP[actions.pop()]


ACTION_TYPE_SCHEMAS: dict[str, Callable[[Any], dict]] = {
    SCRIPT_ACTION_ACTIVATE_SCENE: _SCRIPT_SCENE_SCHEMA,
    SCRIPT_ACTION_CALL_SERVICE: SERVICE_SCHEMA,
    SCRIPT_ACTION_CHECK_CONDITION: CONDITION_ACTION_SCHEMA,
    SCRIPT_ACTION_CHOOSE: _SCRIPT_CHOOSE_SCHEMA,
    SCRIPT_ACTION_DELAY: _SCRIPT_DELAY_SCHEMA,
    SCRIPT_ACTION_DEVICE_AUTOMATION: _base_device_action_validator,
    SCRIPT_ACTION_FIRE_EVENT: EVENT_SCHEMA,
    SCRIPT_ACTION_IF: _SCRIPT_IF_SCHEMA,
    SCRIPT_ACTION_PARALLEL: _SCRIPT_PARALLEL_SCHEMA,
    SCRIPT_ACTION_REPEAT: _SCRIPT_REPEAT_SCHEMA,
    SCRIPT_ACTION_SEQUENCE: _SCRIPT_SEQUENCE_SCHEMA,
    SCRIPT_ACTION_SET_CONVERSATION_RESPONSE: _SCRIPT_SET_CONVERSATION_RESPONSE_SCHEMA,
    SCRIPT_ACTION_STOP: _SCRIPT_STOP_SCHEMA,
    SCRIPT_ACTION_VARIABLES: _SCRIPT_SET_SCHEMA,
    SCRIPT_ACTION_WAIT_FOR_TRIGGER: _SCRIPT_WAIT_FOR_TRIGGER_SCHEMA,
    SCRIPT_ACTION_WAIT_TEMPLATE: _SCRIPT_WAIT_TEMPLATE_SCHEMA,
}


currency = probatio.In(
    currencies.ACTIVE_CURRENCIES, msg="invalid ISO 4217 formatted currency"
)

historic_currency = probatio.In(
    currencies.HISTORIC_CURRENCIES, msg="invalid ISO 4217 formatted historic currency"
)

country = probatio.In(COUNTRIES, msg="invalid ISO 3166 formatted country")

language = probatio.In(LANGUAGES, msg="invalid RFC 5646 formatted language")


async def async_validate(
    hass: HomeAssistant, validator: Callable[[Any], Any], value: Any
) -> Any:
    """Async friendly schema validation.

    If a validator decorated with @not_async_friendly is called, validation will be
    deferred to an executor. If not, validation will happen in the event loop.
    """
    _validating_async.set(True)
    try:
        return validator(value)
    except MustValidateInExecutor:
        return await hass.async_add_executor_job(
            _validate_in_executor, hass, validator, value
        )
    finally:
        _validating_async.set(False)


def _validate_in_executor(
    hass: HomeAssistant, validator: Callable[[Any], Any], value: Any
) -> Any:
    _hass.hass = hass
    try:
        return validator(value)
    finally:
        _hass.hass = None
