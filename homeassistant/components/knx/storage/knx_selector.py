"""Selectors for KNX."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, override

import probatio
from xknx.telegram.address import DeviceAddressableType

from homeassistant.const import CONF_PAYLOAD
from homeassistant.helpers import config_validation as cv, selector

from ..const import CONF_PAYLOAD_LENGTH, CONF_VALUE, SelectConf
from ..dpt import HaDptClass, get_supported_dpts
from ..validation import ga_validator, maybe_ga_validator, sync_state_validator
from .const import CONF_DPT, CONF_GA_PASSIVE, CONF_GA_STATE, CONF_GA_WRITE
from .util import dpt_string_to_dict


class AllSerializeFirst(probatio.All):
    """Use the first validated value for serialization.

    This is a version of probatio.All with custom error handling to
    show proper invalid markers for sub-schema items in the UI.
    """


class KNXSelectorBase:
    """Base class for KNX selectors supporting optional nested schemas."""

    schema: probatio.Schema | probatio.Any | probatio.All | GroupSelectSchema
    selector_type: str
    # mark if self.schema should be serialized to `schema` key
    serialize_subschema: bool = False

    def __call__(self, data: Any) -> Any:
        """Validate the passed data."""
        return self.schema(data)

    def serialize(self) -> dict[str, Any]:
        """Serialize the selector to a dictionary."""
        # don't use "name", "default", "optional" or
        # "required" in base output as it will be
        # overwritten by the parent keys attributes
        # "schema" will be overwritten by knx serializer
        # if `self.serialize_subschema` is True
        raise NotImplementedError("Subclasses must implement this method.")


class KNXSectionFlat(KNXSelectorBase):
    """Generate a schema-neutral section with title and description."""

    selector_type = "knx_section_flat"
    schema = probatio.Schema(None)

    def __init__(
        self,
        collapsible: bool = False,
    ) -> None:
        """Initialize the section."""
        self.collapsible = collapsible

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the selector to a dictionary."""
        return {
            "type": self.selector_type,
            "collapsible": self.collapsible,
        }


class KNXSection(KNXSelectorBase):
    """Configuration groups similar to DataEntryFlow sections but with more options."""

    selector_type = "knx_section"
    serialize_subschema = True

    def __init__(
        self,
        schema: dict[str | probatio.Marker, probatio.Schemable],
        collapsible: bool = True,
    ) -> None:
        """Initialize the section."""
        self.collapsible = collapsible
        self.schema = probatio.Schema(schema)

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the section to a dictionary."""
        return {
            "type": self.selector_type,
            "collapsible": self.collapsible,
        }


class GroupSelectOption(KNXSelectorBase):
    """Schema for group select options."""

    selector_type = "knx_group_select_option"
    serialize_subschema: bool = True

    def __init__(self, schema: probatio.Schemable, translation_key: str) -> None:
        """Initialize the group select option schema."""
        self.translation_key = translation_key
        # a `DataclassSchema` stays unwrapped so it serializes as its fields
        self.schema = (
            schema if isinstance(schema, probatio.Schema) else probatio.Schema(schema)
        )

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the group select option to a dictionary."""
        return {
            "type": self.selector_type,
            "translation_key": self.translation_key,
        }


def _has_extra_keys_error(exc: probatio.Invalid) -> bool:
    """Check if any of the errors is about extra keys."""
    errors = exc.errors if isinstance(exc, probatio.MultipleInvalid) else [exc]
    return any(isinstance(error, probatio.ExtraKeysInvalid) for error in errors)


class GroupSelectSchema:
    """Use the first validated value, like ``probatio.Any``.

    A standalone validator rather than a ``probatio.Any`` subclass, so it does not
    reach into validation-engine internals. On total failure it raises the most
    useful branch error (the first that is not an unknown-key error, else the
    first) so the UI marks a real problem instead of an extra key.
    """

    def __init__(self, *options: probatio.Schemable, msg: str | None = None) -> None:
        """Store the options to try in order."""
        self.validators = options
        self.msg = msg
        self._compiled = [probatio.Schema(option) for option in options]

    def __call__(self, data: Any) -> Any:
        """Return the first option that validates, else raise the best error."""
        errors: list[probatio.Invalid] = []
        for option in self._compiled:
            try:
                return option(data)
            except probatio.Invalid as err:
                errors.append(err)
        if errors:
            # an option is only reported when it matches the given keys;
            # `code` of a MultipleInvalid is just its first errors code, so
            # every error of an option is checked for being about extra keys
            raise next(
                (err for err in errors if not _has_extra_keys_error(err)),
                errors[0],
            )
        raise probatio.AnyInvalid(self.msg, translation_key="no_valid_value")


class GroupSelect(KNXSelectorBase):
    """Selector for group select options.

    Yields the value of the matching option - an instance of its dataclass for
    options built by `group_select`.
    """

    selector_type = "knx_group_select"
    serialize_subschema = True

    def __init__(
        self,
        *options: GroupSelectOption,
        collapsible: bool = True,
    ) -> None:
        """Initialize the group select selector."""
        self.collapsible = collapsible
        self.schema = GroupSelectSchema(*options)

    @override
    def __call__(self, data: Any) -> Any:
        """Validate the passed data."""
        if data is None:  # `Optional(key, default=None)` passes its default through
            return None
        return self.schema(data)

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the group select to a dictionary."""
        return {
            "type": self.selector_type,
            "collapsible": self.collapsible,
        }


class KnxDurationSelector(KNXSelectorBase):
    """HA duration selector whose stored value is a number of seconds.

    Serializes as a plain `ha_selector` so the frontend renders the standard
    duration input. Accepts every `cv.time_period` form on write (seconds,
    `HH:MM:SS` string or duration dict) and yields seconds. Negative durations
    are rejected; the selector has no negative mode.
    """

    selector_type = "ha_selector"

    def __init__(self, config: selector.DurationSelectorConfig) -> None:
        """Initialize with the HA duration selector config to serialize."""
        self._duration_selector = selector.DurationSelector(config)

    @override
    def __call__(self, data: Any) -> float:
        """Validate the passed data and return seconds."""
        try:
            return cv.positive_time_period(data).total_seconds()
        except OverflowError as err:
            raise probatio.Invalid(f"duration {data} is out of range") from err

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize as the wrapped HA duration selector."""
        return self._duration_selector.serialize() | {"type": self.selector_type}


def _require_group_address(config: dict[str, Any]) -> dict[str, Any]:
    """Require at least one group address."""
    if not any(
        config.get(key) for key in (CONF_GA_WRITE, CONF_GA_STATE, CONF_GA_PASSIVE)
    ):
        raise probatio.AnyInvalid(
            "At least one group address must be set",
            translation_key="group_address_required",
        )
    return config


class GASelector(KNXSelectorBase):
    """Selector for a KNX group address structure yielding a `GroupAddressConfig`.

    `dpt_required` optional dpt only apply to dpt-class lists, enums are always required.
    `valid_dpt` is used in frontend to filter dropdown menu - no validation is done.
    Combined with a dpt-class list it names additional DPTs outside of these classes.
    `dpa_write` / `dpa_state` are KNX Information Model datapoint application
    identifiers used by entity suggestion providers to assign addresses from
    project data to that key - no validation is done and they are not serialized.
    """

    selector_type = "knx_group_address"

    def __init__(
        self,
        write: bool = True,
        state: bool = True,
        passive: bool = True,
        write_required: bool = False,
        state_required: bool = False,
        dpt: type[Enum] | list[HaDptClass] | None = None,
        dpt_required: bool = True,
        valid_dpt: str | Iterable[str] | None = None,
        dpa_write: Iterable[str] | None = None,
        dpa_state: Iterable[str] | None = None,
    ) -> None:
        """Initialize the group address selector."""
        if dpa_write is not None and not write:
            raise ValueError("`dpa_write` requires `write` to be allowed")
        if dpa_state is not None and not state:
            raise ValueError("`dpa_state` requires `state` to be allowed")
        self.write = write
        self.state = state
        self.passive = passive
        self.write_required = write_required
        self.state_required = state_required
        self.dpt = dpt
        self.dpt_required = dpt_required
        self.valid_dpt = (valid_dpt,) if isinstance(valid_dpt, str) else valid_dpt
        self.dpa_write = tuple(dpa_write) if dpa_write is not None else None
        self.dpa_state = tuple(dpa_state) if dpa_state is not None else None

        self.schema = self.build_schema()

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the selector to a dictionary."""

        options: dict[str, Any] = {
            "write": {"required": self.write_required} if self.write else False,
            "state": {"required": self.state_required} if self.state else False,
            "passive": self.passive,
        }
        if self.dpt is not None:
            if isinstance(self.dpt, list):
                # optional / required is not passed to FE - only validated in BE
                options["dptClasses"] = self.dpt
            else:
                options["dptSelect"] = [
                    {
                        "value": item.value,
                        "translation_key": item.value.replace(".", "_"),
                        "dpt": dpt_string_to_dict(item.value),  # used for filtering GAs
                    }
                    for item in self.dpt
                ]
        if self.valid_dpt is not None:
            options["validDPTs"] = [dpt_string_to_dict(dpt) for dpt in self.valid_dpt]

        return {
            "type": self.selector_type,
            "options": options,
        }

    @override
    def __call__(self, data: Any) -> GroupAddressConfig | None:
        """Validate the passed data."""
        if data is None:  # `Optional(key, default=None)` passes its default through
            return None
        return GroupAddressConfig(**self.schema(data))

    def to_storage(self, value: GroupAddressConfig | None) -> dict[str, Any] | None:
        """Render a validated value to exactly the keys its schema emits."""
        if value is None:
            return None
        data: dict[str, Any] = {}
        if self.write:
            data[CONF_GA_WRITE] = value.write
        if self.state:
            data[CONF_GA_STATE] = value.state
        if self.passive:
            data[CONF_GA_PASSIVE] = value.passive
        if value.dpt is not None:
            data[CONF_DPT] = value.dpt
        return data

    def build_schema(self) -> probatio.Schema:
        """Create the schema based on configuration."""
        schema: dict[probatio.Marker, Any] = {}  # will be modified in-place
        self._add_group_addresses(schema)
        self._add_passive(schema)
        self._add_dpt(schema)
        return probatio.Schema(probatio.All(schema, _require_group_address))

    def _add_group_addresses(self, schema: dict[probatio.Marker, Any]) -> None:
        """Add basic group address items to the schema."""

        def add_ga_item(key: str, allowed: bool, required: bool) -> None:
            """Add a group address item validator to the schema."""
            if not allowed:
                schema[probatio.Remove(key)] = object
                return
            if required:
                schema[probatio.Required(key)] = ga_validator
            else:
                schema[probatio.Optional(key, default=None)] = maybe_ga_validator

        add_ga_item(CONF_GA_WRITE, self.write, self.write_required)
        add_ga_item(CONF_GA_STATE, self.state, self.state_required)

    def _add_passive(self, schema: dict[probatio.Marker, Any]) -> None:
        """Add passive group addresses validator to the schema."""
        if self.passive:
            schema[probatio.Optional(CONF_GA_PASSIVE, default=list)] = probatio.Any(
                [ga_validator],
                probatio.All(  # Coerce `None` to an empty list if passive is allowed
                    probatio.IsFalse(), probatio.SetTo(list)
                ),
            )
        else:
            schema[probatio.Remove(CONF_GA_PASSIVE)] = object

    def _add_dpt(self, schema: dict[probatio.Marker, Any]) -> None:
        """Add DPT validator to the schema."""
        if self.dpt is not None:
            if isinstance(self.dpt, list):
                marker = probatio.Required if self.dpt_required else probatio.Optional
                schema[marker(CONF_DPT)] = probatio.In(get_supported_dpts())
            else:
                schema[probatio.Required(CONF_DPT)] = probatio.In(
                    {item.value for item in self.dpt}
                )
        else:
            schema[probatio.Remove(CONF_DPT)] = object


@dataclass(kw_only=True, slots=True)
class GroupAddressConfig:
    """Validated group address configuration of a `GASelector`."""

    write: str | int | None = None
    state: str | int | None = None
    passive: list[str | int] = field(default_factory=list)
    dpt: str | None = None


def write_and_passive(
    config: GroupAddressConfig | None,
) -> list[DeviceAddressableType | None] | None:
    """Return the write address followed by the passive addresses."""
    return [config.write, *config.passive] if config is not None else None


def state_and_passive(
    config: GroupAddressConfig | None,
) -> list[DeviceAddressableType | None] | None:
    """Return the state address followed by the passive addresses."""
    return [config.state, *config.passive] if config is not None else None


def write_address(config: GroupAddressConfig | None) -> DeviceAddressableType | None:
    """Return the write address of an optional group address."""
    return config.write if config is not None else None


def group_select(
    *options: tuple[str, type], collapsible: bool = True
) -> probatio.Coerce:
    """Annotate a dataclass field with a group select of `(translation_key, type)`.

    `Coerce` makes probatio run the selector before the field type check, like `ga`.
    """
    return probatio.Coerce(
        GroupSelect(
            *(
                GroupSelectOption(
                    probatio.DataclassSchema(config_type),
                    translation_key=translation_key,
                )
                for translation_key, config_type in options
            ),
            collapsible=collapsible,
        )
    )


def ga(
    write: bool = True,
    state: bool = True,
    passive: bool = True,
    write_required: bool = False,
    state_required: bool = False,
    dpt: type[Enum] | list[HaDptClass] | None = None,
    dpt_required: bool = True,
    valid_dpt: str | Iterable[str] | None = None,
    dpa_write: Iterable[str] | None = None,
    dpa_state: Iterable[str] | None = None,
) -> probatio.Coerce:
    """Annotate a dataclass field with a group address selector.

    `Coerce` makes probatio run the selector before the field type check, so
    the selector receives the raw mapping instead of a constructed instance.
    """
    return probatio.Coerce(
        GASelector(
            write=write,
            state=state,
            passive=passive,
            write_required=write_required,
            state_required=state_required,
            dpt=dpt,
            dpt_required=dpt_required,
            valid_dpt=valid_dpt,
            dpa_write=dpa_write,
            dpa_state=dpa_state,
        )
    )


def knx_selector_in(
    nodes: Iterable[Any],
) -> KNXSelectorBase | selector.Selector | None:
    """Return the first KNX or HA selector in `nodes`.

    Looks into `Coerce` and `Maybe`, the wrappers used in field annotations.
    """
    for node in nodes:
        if isinstance(node, probatio.Coerce):
            node = node.type
        elif isinstance(node, probatio.Maybe):
            node = node.validator
        if isinstance(node, (KNXSelectorBase, selector.Selector)):
            return node
    return None


class SyncStateSelector(KNXSelectorBase):
    """Selector for knx sync state validation."""

    schema = probatio.Schema(sync_state_validator)
    selector_type = "knx_sync_state"

    def __init__(self, allow_false: bool = False) -> None:
        """Initialize the sync state validator."""
        self.allow_false = allow_false

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the selector to a dictionary."""
        return {
            "type": self.selector_type,
            "allow_false": self.allow_false,
        }

    @override
    def __call__(self, data: Any) -> Any:
        """Validate the passed data."""
        if not self.allow_false and not data:
            raise probatio.Invalid(
                f"Sync state cannot be {data}",
                translation_key="sync_state_disabled",
                placeholders={"value": str(data)},
            )
        return self.schema(data)


@dataclass(kw_only=True, slots=True)
class PayloadValue:
    """A value encoded with the DPT of the linked group address."""

    value: Any


@dataclass(kw_only=True, slots=True)
class RawPayload:
    """A raw payload sent as is."""

    payload: int
    payload_length: int


type KnxPayload = PayloadValue | RawPayload


@dataclass(kw_only=True, slots=True)
class SelectOption:
    """A select option mapping a name to a payload."""

    name: str
    data: KnxPayload


class KnxPayloadSelector(KNXSelectorBase):
    """Selector for KNX payload configuration.

    Raw payloads are stored as hex strings.
    """

    schema = probatio.Any(
        {
            probatio.Required(CONF_VALUE): object,
        },
        {
            probatio.Required(CONF_PAYLOAD): str,
            probatio.Required(CONF_PAYLOAD_LENGTH): probatio.All(
                int, probatio.Range(min=0, max=14)
            ),
        },
    )
    selector_type = "knx_payload"

    def __init__(self, ga_path: str) -> None:
        """Initialize the KNX payload selector."""
        self.ga_path = ga_path

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the selector to a dictionary."""
        return {
            "type": self.selector_type,
            "ga_path": self.ga_path,
        }

    @override
    def __call__(self, data: Any) -> KnxPayload:
        """Validate the passed data."""
        validated = self.schema(data)
        if CONF_VALUE in validated:
            # the value is checked against the DPT by the platform sub-validator
            return PayloadValue(value=validated[CONF_VALUE])
        payload = validated[CONF_PAYLOAD]
        payload_length = validated[CONF_PAYLOAD_LENGTH]
        try:
            int_payload = int(payload, 16)
        except ValueError as ex:
            raise probatio.Invalid(
                f"Invalid payload format: {payload}",
                translation_key="payload_invalid_format",
                placeholders={"payload": payload},
            ) from ex

        if int_payload < 0:
            raise probatio.Invalid(
                f"Payload cannot be negative: {payload}",
                translation_key="payload_negative",
                placeholders={"payload": payload},
            )
        if payload_length == 0:
            # DPT 1,2,3 is marked length 0, has 6 bit size
            if int_payload > 63:
                raise probatio.Invalid(
                    f"Payload exceeds DPT 1,2,3 limit of 0x3f (63): {payload}",
                    translation_key="payload_exceeds_6_bit",
                    placeholders={"payload": payload},
                )
        else:
            max_payload = (1 << (payload_length * 8)) - 1
            if int_payload > max_payload:
                raise probatio.Invalid(
                    f"Payload {payload} exceeds possible maximum for "
                    f"length {payload_length}: {hex(max_payload)}",
                    translation_key="payload_exceeds_length",
                    placeholders={
                        "payload": payload,
                        "payload_length": payload_length,
                        "max_payload": hex(max_payload),
                    },
                )
        return RawPayload(payload=int_payload, payload_length=payload_length)

    @staticmethod
    def to_storage(value: KnxPayload) -> dict[str, Any]:
        """Render a validated payload to its storage form."""
        match value:
            case PayloadValue():
                return {CONF_VALUE: value.value}
            case RawPayload():
                return {
                    CONF_PAYLOAD: hex(value.payload),
                    CONF_PAYLOAD_LENGTH: value.payload_length,
                }


class KnxSelectOptionsSelector(KNXSelectorBase):
    """Selector for a list of select options mapping names to payloads.

    Each option pairs a name with a payload following the `KnxPayloadSelector`
    contract (a typed `value` or a raw `payload` + `payload_length`), resolved
    against the linked group address's DPT via `ga_path`.
    """

    selector_type = "knx_select_options"

    def __init__(self, ga_path: str) -> None:
        """Initialize the options selector."""
        self.ga_path = ga_path
        self._payload_selector = KnxPayloadSelector(ga_path=ga_path)
        self.schema = probatio.Schema([self._validate_option])

    @override
    def serialize(self) -> dict[str, Any]:
        """Serialize the selector to a dictionary."""
        return {
            "type": self.selector_type,
            "ga_path": self.ga_path,
        }

    def _validate_option(self, data: Any) -> SelectOption:
        """Validate a single option entry.

        The typed `value` branch needs the DPT and is validated by the platform
        sub-validator.
        """
        if not isinstance(data, dict):
            raise probatio.Invalid(
                "Each option must be a dictionary",
                translation_key="select_option_not_a_mapping",
            )
        option = data.get(SelectConf.OPTION)
        if not isinstance(option, str) or not option:
            raise probatio.Invalid(
                "Option name is required",
                path=[SelectConf.OPTION],
                translation_key="select_option_name_required",
            )
        payload = {
            key: value for key, value in data.items() if key != SelectConf.OPTION
        }
        return SelectOption(name=option, data=self._payload_selector(payload))

    @staticmethod
    def to_storage(value: list[SelectOption]) -> list[dict[str, Any]]:
        """Render validated options to their storage form."""
        return [
            {
                SelectConf.OPTION: option.name,
                **KnxPayloadSelector.to_storage(option.data),
            }
            for option in value
        ]
