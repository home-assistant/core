"""Helpers to execute scripts."""

import asyncio
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import itertools
import logging
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NamedTuple,
    TypedDict,
    cast,
    overload,
    override,
)

import async_interrupt
import probatio
from propcache.api import cached_property

from homeassistant import exceptions
from homeassistant.components.device_automation import action as device_action
from homeassistant.components.logger import LOGSEVERITY
from homeassistant.components.scene import DOMAIN as SCENE_DOMAIN, SceneService
from homeassistant.const import (
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    CONF_ALIAS,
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
    CONF_ERROR,
    CONF_EVENT,
    CONF_EVENT_DATA,
    CONF_EVENT_DATA_TEMPLATE,
    CONF_EXCLUDE,
    CONF_FOR_EACH,
    CONF_IF,
    CONF_MODE,
    CONF_ON_COMPLETE,
    CONF_ON_TIMEOUT,
    CONF_PARALLEL,
    CONF_REPEAT,
    CONF_RESPONSE_VARIABLE,
    CONF_SCENE,
    CONF_SEQUENCE,
    CONF_SERVICE,
    CONF_SERVICE_DATA,
    CONF_SERVICE_DATA_TEMPLATE,
    CONF_SET_CONVERSATION_RESPONSE,
    CONF_STOP,
    CONF_TARGET,
    CONF_THEN,
    CONF_TIMEOUT,
    CONF_TRIGGERS,
    CONF_UNTIL,
    CONF_VARIABLES,
    CONF_WAIT_FOR_TRIGGER,
    CONF_WAIT_TEMPLATE,
    CONF_WHILE,
    EVENT_HOMEASSISTANT_STOP,
    TargetKey,
)
from homeassistant.core import (
    Context,
    Event,
    HassJob,
    HomeAssistant,
    ServiceResponse,
    State,
    SupportsResponse,
    callback,
    valid_entity_id,
)
from homeassistant.util import slugify
from homeassistant.util.async_ import create_eager_task
from homeassistant.util.dt import utcnow
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.signal_type import SignalType, SignalTypeFormat

from . import (
    condition,
    config_validation as cv,
    service,
    template,
    trigger as trigger_helper,
)
from .condition import ConditionChecker, trace_condition_function
from .dispatcher import async_dispatcher_connect, async_dispatcher_send_internal
from .event import async_call_later, async_track_template
from .script_variables import ScriptRunVariables, ScriptVariables
from .template import Template
from .trace import (
    TraceElement,
    async_trace_path,
    script_execution_set,
    trace_append_element,
    trace_id_get,
    trace_path,
    trace_path_get,
    trace_path_stack_cv,
    trace_set_result,
    trace_stack_cv,
    trace_stack_pop,
    trace_stack_push,
    trace_stack_top,
    trace_update_result,
)
from .typing import ConfigType, TemplateVarsType, Undefined
from .validation_errors import (
    ValidationErrorInfo,
    ValidationErrors,
    iter_validation_errors,
    unexpected_validation_error,
)

SCRIPT_MODE_PARALLEL = "parallel"
SCRIPT_MODE_QUEUED = "queued"
SCRIPT_MODE_RESTART = "restart"
SCRIPT_MODE_SINGLE = "single"
SCRIPT_MODE_CHOICES = [
    SCRIPT_MODE_PARALLEL,
    SCRIPT_MODE_QUEUED,
    SCRIPT_MODE_RESTART,
    SCRIPT_MODE_SINGLE,
]
DEFAULT_SCRIPT_MODE = SCRIPT_MODE_SINGLE

CONF_MAX = "max"
DEFAULT_MAX = 10

CONF_MAX_EXCEEDED = "max_exceeded"
_MAX_EXCEEDED_CHOICES = [*LOGSEVERITY, "SILENT"]
DEFAULT_MAX_EXCEEDED = "WARNING"

ATTR_CUR = "current"
ATTR_MAX = "max"

# Configuration errors which should cause the script to stop also when
# continue_on_error is True.
CONFIGURATION_ERRORS = (
    probatio.Invalid,
    exceptions.TemplateError,
    exceptions.ServiceNotFound,
    exceptions.InvalidEntityFormatError,
    exceptions.NoEntitySpecifiedError,
    exceptions.ConditionError,
)

DATA_SCRIPTS: HassKey[dict[int, ScriptData]] = HassKey("helpers.script")
DATA_SCRIPT_BREAKPOINTS: HassKey[dict[str, dict[str, set[str]]]] = HassKey(
    "helpers.script_breakpoints"
)
DATA_NEW_SCRIPT_RUNS_NOT_ALLOWED: HassKey[None] = HassKey("helpers.script_not_allowed")
RUN_ID_ANY = "*"
NODE_ANY = "*"

_LOGGER = logging.getLogger(__name__)

_LOG_EXCEPTION = logging.ERROR + 1
_TIMEOUT_MSG = "Timeout reached, abort script."

_SHUTDOWN_MAX_WAIT = 60


ACTION_TRACE_NODE_MAX_LEN = 20  # Max length of a trace node for repeated actions

SCRIPT_BREAKPOINT_HIT = SignalType[str, str, str]("script_breakpoint_hit")
SCRIPT_DEBUG_CONTINUE_STOP: SignalTypeFormat[Literal["continue", "stop"]] = (
    SignalTypeFormat("script_debug_continue_stop_{}_{}")
)
SCRIPT_DEBUG_CONTINUE_ALL = "script_debug_continue_all"

script_stack_cv: ContextVar[list[str] | None] = ContextVar("script_stack", default=None)


class ScriptData(TypedDict):
    """Store data related to script instance."""

    instance: Script
    started_before_shutdown: bool


class ScriptStoppedError(Exception):
    """Error to indicate that the script has been stopped."""


def _set_result_unless_done(future: asyncio.Future[None]) -> None:
    """Set result of future unless it is done."""
    if not future.done():
        future.set_result(None)


def action_trace_append(variables: TemplateVarsType, path: str) -> TraceElement:
    """Append a TraceElement to trace[path]."""
    trace_element = TraceElement(variables, path)
    trace_append_element(trace_element, ACTION_TRACE_NODE_MAX_LEN)
    return trace_element


class trace_action:
    """Trace action execution."""

    __slots__ = ("_hass", "_stop", "_trace_element", "_variables")

    _trace_element: TraceElement

    def __init__(
        self,
        hass: HomeAssistant,
        script_run: _ScriptRun,
        stop: asyncio.Future[None],
        variables: TemplateVarsType,
    ) -> None:
        """Store the data needed to trace the action."""
        self._hass = hass
        self._stop = stop
        self._variables = variables

    async def __aenter__(self) -> TraceElement:
        """Start tracing the action, handling any configured breakpoint."""
        hass = self._hass
        stop = self._stop
        path = trace_path_get()
        trace_element = action_trace_append(self._variables, path)
        self._trace_element = trace_element
        trace_stack_push(trace_stack_cv, trace_element)

        trace_id = trace_id_get()
        if trace_id:
            key = trace_id[0]
            run_id = trace_id[1]
            breakpoints = hass.data[DATA_SCRIPT_BREAKPOINTS]
            if key in breakpoints and (
                (
                    run_id in breakpoints[key]
                    and (
                        path in breakpoints[key][run_id]
                        or NODE_ANY in breakpoints[key][run_id]
                    )
                )
                or (
                    RUN_ID_ANY in breakpoints[key]
                    and (
                        path in breakpoints[key][RUN_ID_ANY]
                        or NODE_ANY in breakpoints[key][RUN_ID_ANY]
                    )
                )
            ):
                async_dispatcher_send_internal(
                    hass, SCRIPT_BREAKPOINT_HIT, key, run_id, path
                )

                done = hass.loop.create_future()

                @callback
                def async_continue_stop(
                    command: Literal["continue", "stop"] | None = None,
                ) -> None:
                    if command == "stop":
                        _set_result_unless_done(stop)
                    _set_result_unless_done(done)

                signal = SCRIPT_DEBUG_CONTINUE_STOP.format(key, run_id)
                remove_signal1 = async_dispatcher_connect(
                    hass, signal, async_continue_stop
                )
                remove_signal2 = async_dispatcher_connect(
                    hass, SCRIPT_DEBUG_CONTINUE_ALL, async_continue_stop
                )

                await asyncio.wait([stop, done], return_when=asyncio.FIRST_COMPLETED)
                remove_signal1()
                remove_signal2()

        return trace_element

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Finish tracing the action, recording any error."""
        try:
            if isinstance(exc_val, _AbortScript):
                self._trace_element.set_error(exc_val.__cause__ or exc_val)
            elif isinstance(exc_val, _ConditionFail):
                # Clear errors which may have been set when evaluating the condition
                self._trace_element.set_error(None)
            elif isinstance(exc_val, _StopScript):
                pass
            elif isinstance(exc_val, Exception):
                self._trace_element.set_error(exc_val)
        finally:
            trace_stack_pop(trace_stack_cv)


def make_script_schema(
    schema: Mapping[Any, Any],
    default_script_mode: str,
    extra: int = probatio.PREVENT_EXTRA,
) -> probatio.Schema:
    """Make a schema for a component that uses the script helper."""
    return probatio.Schema(
        {
            **schema,
            probatio.Optional(CONF_MODE, default=default_script_mode): probatio.In(
                SCRIPT_MODE_CHOICES
            ),
            probatio.Optional(CONF_MAX, default=DEFAULT_MAX): probatio.All(
                probatio.Coerce(int), probatio.Range(min=2)
            ),
            probatio.Optional(
                CONF_MAX_EXCEEDED, default=DEFAULT_MAX_EXCEEDED
            ): probatio.All(probatio.Upper, probatio.In(_MAX_EXCEEDED_CHOICES)),
        },
        extra=extra,
    )


STATIC_VALIDATION_ACTION_TYPES = (
    cv.SCRIPT_ACTION_ACTIVATE_SCENE,
    cv.SCRIPT_ACTION_CALL_SERVICE,
    cv.SCRIPT_ACTION_DELAY,
    cv.SCRIPT_ACTION_FIRE_EVENT,
    cv.SCRIPT_ACTION_SET_CONVERSATION_RESPONSE,
    cv.SCRIPT_ACTION_STOP,
    cv.SCRIPT_ACTION_VARIABLES,
)

REPEAT_WARN_ITERATIONS = 5000
REPEAT_TERMINATE_ITERATIONS = 10000


type _BlockKind = Literal["triggers", "conditions", "actions"]


class _Block(NamedTuple):
    """A block of triggers, conditions or actions nested in an action."""

    kind: _BlockKind
    optional: bool = False


# The layout of a config: a block, a dict, or a list of dicts with the layout
type _Layout = Mapping[str, _Block | _Layout | list[_Layout]]

# Blocks are validated in order. A block that is not optional is required by
# the action's schema.
_NESTED_BLOCKS: dict[str, _Layout] = {
    cv.SCRIPT_ACTION_CHOOSE: {
        CONF_DEFAULT: _Block("actions", optional=True),
        CONF_CHOOSE: [
            {CONF_CONDITIONS: _Block("conditions"), CONF_SEQUENCE: _Block("actions")}
        ],
    },
    cv.SCRIPT_ACTION_IF: {
        CONF_IF: _Block("conditions"),
        CONF_THEN: _Block("actions"),
        CONF_ELSE: _Block("actions", optional=True),
    },
    cv.SCRIPT_ACTION_PARALLEL: {CONF_PARALLEL: [{CONF_SEQUENCE: _Block("actions")}]},
    cv.SCRIPT_ACTION_REPEAT: {
        CONF_REPEAT: {
            CONF_UNTIL: _Block("conditions", optional=True),
            CONF_WHILE: _Block("conditions", optional=True),
            CONF_SEQUENCE: _Block("actions"),
        }
    },
    cv.SCRIPT_ACTION_SEQUENCE: {CONF_SEQUENCE: _Block("actions")},
    cv.SCRIPT_ACTION_WAIT_FOR_TRIGGER: {
        CONF_WAIT_FOR_TRIGGER: _Block("triggers"),
        CONF_ON_COMPLETE: _Block("actions", optional=True),
        CONF_ON_TIMEOUT: _Block("actions", optional=True),
    },
    cv.SCRIPT_ACTION_WAIT_TEMPLATE: {
        CONF_ON_COMPLETE: _Block("actions", optional=True),
        CONF_ON_TIMEOUT: _Block("actions", optional=True),
    },
}


async def _async_validate_block(
    hass: HomeAssistant, kind: _BlockKind, block: list[Any]
) -> list[Any]:
    """Validate a block of triggers, conditions or actions."""
    if kind == "triggers":
        return await trigger_helper.async_validate_trigger_config(hass, block)
    if kind == "conditions":
        return await condition.async_validate_conditions_config(hass, block)
    return await async_validate_actions_config(hass, block)


async def _async_validate_nested_blocks(
    hass: HomeAssistant,
    config: ConfigType,
    layout: _Layout,
    path: tuple[str | int, ...] = (),
) -> ConfigType:
    """Return a copy of config with its blocks validated, following layout.

    The path of config in the action is prepended to validation errors.
    """
    config = copy(config)
    for key, nested in layout.items():
        if isinstance(nested, _Block):
            if nested.optional and key not in config:
                continue
            try:
                config[key] = await _async_validate_block(
                    hass, nested.kind, config[key]
                )
            except probatio.Invalid as err:
                err.prepend([*path, key])
                raise
        elif isinstance(nested, list):
            config[key] = [
                await _async_validate_nested_blocks(
                    hass, item, nested[0], (*path, key, index)
                )
                for index, item in enumerate(config[key])
            ]
        else:
            config[key] = await _async_validate_nested_blocks(
                hass, config[key], nested, (*path, key)
            )
    return config


async def async_validate_actions_config(
    hass: HomeAssistant, actions: list[ConfigType]
) -> list[ConfigType]:
    """Validate a list of actions."""
    # No gather here because async_validate_action_config is unlikely
    # to suspend and the overhead of creating many tasks is not worth it
    validated = []
    for index, action in enumerate(actions):
        try:
            validated.append(await async_validate_action_config(hass, action))
        except probatio.Invalid as err:
            err.prepend([index])
            raise
    return validated


async def async_validate_action_config(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    """Validate config."""
    action_type = cv.determine_script_action(config)

    if action_type in STATIC_VALIDATION_ACTION_TYPES:
        return config

    if action_type == cv.SCRIPT_ACTION_DEVICE_AUTOMATION:
        return await device_action.async_validate_action_config(hass, config)

    if action_type == cv.SCRIPT_ACTION_CHECK_CONDITION:
        return await condition.async_validate_condition_config(hass, config)

    if (layout := _NESTED_BLOCKS.get(action_type)) is None:
        raise ValueError(f"No validation for {action_type}")

    # Only the nested blocks are validated: _async_collect_platform_errors
    # relies on an action with nested blocks having no errors of its own
    return await _async_validate_nested_blocks(hass, config, layout)


_BLOCK_SCHEMAS: dict[_BlockKind, Callable[[Any], list[Any]]] = {
    "triggers": cv.TRIGGER_SCHEMA,
    "conditions": cv.CONDITIONS_SCHEMA,
    "actions": cv.SCRIPT_SCHEMA,
}

# The schema and the platform validator of a single item of a block
_ITEM_SCHEMAS: dict[_BlockKind, Callable[[Any], Any]] = {
    "triggers": cv._TRIGGER_ITEM_SCHEMA,  # noqa: SLF001
    "conditions": cv.CONDITION_SCHEMA,
    "actions": cv.script_action,
}

_ITEM_VALIDATORS: dict[
    _BlockKind, Callable[[HomeAssistant, Any], Coroutine[Any, Any, Any]]
] = {
    "triggers": trigger_helper._async_validate_trigger,  # noqa: SLF001
    "conditions": condition.async_validate_condition_config,
    "actions": async_validate_action_config,
}

type _SubmittedPath = tuple[str | int, ...]
type _SubmittedItem = tuple[_BlockKind, Any, _SubmittedPath]


def _iter_list_items(
    value: Any, path: _SubmittedPath
) -> Iterator[tuple[Any, _SubmittedPath]]:
    """Yield the items of a value validated by cv._list_of, with their paths.

    A single item has no index in its path, and None has no items.
    """
    if cv._is_item_list(value):  # noqa: SLF001
        for index, item in enumerate(value):
            yield item, (*path, index)
    elif value is not None:
        yield value, path


def _submitted_layout(kind: _BlockKind, item: Any) -> _Layout | None:
    """Return the layout of the blocks nested in a submitted item, if it has any.

    The item is a condition or an action. The keys of the layout are the ones
    in the item as written.
    """
    if kind == "actions":
        if not isinstance(item, dict):
            return None
        try:
            action_type = cv.determine_script_action(item)
        except ValueError:
            return None
        if action_type != cv.SCRIPT_ACTION_CHECK_CONDITION:
            return _NESTED_BLOCKS.get(action_type)
    if (key := cv._condition_list_key(item)) is None:  # noqa: SLF001
        return None
    return {key: _Block("conditions")}


def _iter_leaf_items(
    kind: _BlockKind, block: Any, path: _SubmittedPath
) -> Iterator[_SubmittedItem]:
    """Yield the items without nested blocks of a block as it was submitted.

    The items are yielded in the order they are validated, with the kind of
    the block they are an item of and their path. Nothing is validated here:
    the walk descends into what the schema takes for a nested block, and
    yields anything else for the schema of an item to accept or reject.
    """
    for item, item_path in _iter_list_items(block, path):
        if kind == "triggers":
            if not cv._is_trigger_sublist(item):  # noqa: SLF001
                yield kind, item, item_path
                continue
            # A sublist can't hold sublists
            for trigger, trigger_path in _iter_list_items(
                item[CONF_TRIGGERS], (*item_path, CONF_TRIGGERS)
            ):
                yield kind, trigger, trigger_path
        elif (layout := _submitted_layout(kind, item)) is None:
            yield kind, item, item_path
        else:
            yield from _iter_nested_leaf_items(item, layout, item_path)


def _iter_nested_leaf_items(
    config: Any, layout: _Layout, path: _SubmittedPath
) -> Iterator[_SubmittedItem]:
    """Yield the leaf items of the blocks in config as submitted, following layout.

    Mirrors _async_validate_nested_blocks for a config which is not validated:
    what is missing or malformed is skipped, and the forms the schema
    normalizes are followed as written.
    """
    if not isinstance(config, dict):
        return
    for key, nested in layout.items():
        if key not in config:
            continue
        if isinstance(nested, _Block):
            yield from _iter_leaf_items(nested.kind, config[key], (*path, key))
        elif isinstance(nested, list):
            for item, item_path in _iter_list_items(config[key], (*path, key)):
                if key != CONF_PARALLEL or cv._is_parallel_sequence_branch(item):  # noqa: SLF001
                    yield from _iter_nested_leaf_items(item, nested[0], item_path)
                else:
                    # The schema wraps the actions of such a branch in a sequence
                    yield from _iter_leaf_items("actions", item, item_path)
        else:
            yield from _iter_nested_leaf_items(config[key], nested, (*path, key))


async def _async_collect_platform_errors(
    hass: HomeAssistant, kind: _BlockKind, submitted: Any
) -> list[ValidationErrorInfo]:
    """Return the errors of the platforms for a block as it was submitted.

    Only the leaf items which pass their own schema are validated by their
    platform. An item with nested blocks is not validated itself: this assumes
    async_validate_action_config and async_validate_condition_config only
    validate the blocks of such an item.
    """
    errors: list[ValidationErrorInfo] = []
    for item_kind, item, path in _iter_leaf_items(kind, submitted, ()):
        try:
            validated = _ITEM_SCHEMAS[item_kind](item)
        except probatio.Invalid:
            # Reported by the schema of the block
            continue
        try:
            await _ITEM_VALIDATORS[item_kind](hass, validated)
        except (probatio.Invalid, exceptions.HomeAssistantError) as err:
            errors.extend(iter_validation_errors(err, path))
        except Exception as err:
            # A bug in the validator of an integration, logged here as each
            # item is validated once
            _LOGGER.exception(
                "Unexpected error validating %s: %s", item_kind.removesuffix("s"), item
            )
            errors.extend(
                iter_validation_errors(unexpected_validation_error(err), path)
            )
    return errors


def _is_same_error(error: ValidationErrorInfo, other: ValidationErrorInfo) -> bool:
    """Return if two errors are the same, wherever they are located."""
    return (
        type(error.exception) is type(other.exception)
        and error.message == other.message
    )


async def async_validate_block_collect_errors(
    hass: HomeAssistant,
    kind: Literal["triggers", "conditions", "actions"],
    submitted: Any,
) -> list[Any]:
    """Validate a block of triggers, conditions or actions, collecting all errors.

    The block is validated as it was submitted, with its schema and then by
    the platforms. The result is the one of the schema of the block followed
    by async_validate_trigger_config, async_validate_conditions_config or
    async_validate_actions_config.

    Raises ValidationErrors if the block is not valid. The path of each error
    is its path in the submitted block. The errors of the schema come first,
    followed by the errors of the platforms for the items which pass their
    own schema. An exception of a platform which is not a validation error is
    collected as the error of its item, and is logged with its traceback.
    """
    validated: list[Any] | None = None
    schema_errors: list[ValidationErrorInfo] = []
    fail_fast_errors: list[ValidationErrorInfo] = []
    try:
        validated = _BLOCK_SCHEMAS[kind](submitted)
    except probatio.Invalid as err:
        schema_errors = list(iter_validation_errors(err))

    if validated is not None:
        try:
            return await _async_validate_block(hass, kind, validated)
        except (probatio.Invalid, exceptions.HomeAssistantError) as err:
            fail_fast_errors = list(iter_validation_errors(err))
        except Exception as err:  # noqa: BLE001
            # A bug in the validator of an integration, located and logged by
            # the walk below
            fail_fast_errors = list(
                iter_validation_errors(unexpected_validation_error(err))
            )

    # Not awaited in an except block: each error would be chained in a cycle
    platform_errors = await _async_collect_platform_errors(hass, kind, submitted)
    if fail_fast_errors and not (
        platform_errors and _is_same_error(platform_errors[0], fail_fast_errors[0])
    ):
        # The walk should find the error the block's validator raised. If it
        # doesn't, the walk misses a submitted form (a bug in the walk), or a
        # platform answered differently the second time, for example because a
        # device was removed in between. Keep the error so it isn't lost.
        _LOGGER.warning(
            "Validating the items of a block of %s one by one did not give the "
            "error of the block: %s",
            kind,
            fail_fast_errors[0],
        )
        platform_errors = [*fail_fast_errors, *platform_errors]
    raise ValidationErrors([*schema_errors, *platform_errors])


class _HaltScript(Exception):
    """Throw if script needs to stop executing."""


class _AbortScript(_HaltScript):
    """Throw if script needs to abort because of an unexpected error."""


class _ConditionFail(_HaltScript):
    """Throw if script needs to stop because a condition evaluated to False."""


class _StopScript(_HaltScript):
    """Throw if script needs to stop."""

    def __init__(
        self,
        message: str,
        response: Any,
        conversation_response: str | Undefined | None = Undefined,
    ) -> None:
        """Initialize a halt exception."""
        super().__init__(message)
        self.response = response
        self.conversation_response = conversation_response


class _ScriptRun:
    """Manage Script sequence run."""

    _action: dict[str, Any]

    def __init__(
        self,
        hass: HomeAssistant,
        script: Script,
        variables: ScriptRunVariables,
        context: Context | None,
        log_exceptions: bool,
    ) -> None:
        self._hass = hass
        self._script = script
        self._variables = variables
        self._context = context
        self._log_exceptions = log_exceptions
        self._step = -1
        self._started = False
        self._stop = hass.loop.create_future()
        self._stopped = asyncio.Event()
        self._conversation_response: str | Undefined | None = Undefined

    def _changed(self) -> None:
        if not self._stop.done():
            self._script._changed()  # noqa: SLF001

    def _log(
        self, msg: str, *args: Any, level: int = logging.INFO, **kwargs: Any
    ) -> None:
        self._script._log(msg, *args, level=level, **kwargs)  # noqa: SLF001

    def _step_log(self, default_message: str, timeout: float | None = None) -> None:
        self._script.last_action = self._action.get(CONF_ALIAS, default_message)
        _timeout = (
            "" if timeout is None else f" (timeout: {timedelta(seconds=timeout)})"
        )
        self._log(
            "Executing step %s%s",
            self._script.last_action,
            _timeout,
            level=logging.DEBUG,
        )

    async def async_run(self) -> ScriptRunResult | None:
        """Run script."""
        self._started = True
        # Push the script to the script execution stack
        if (script_stack := script_stack_cv.get()) is None:
            script_stack = []
            script_stack_cv.set(script_stack)
        script_stack.append(self._script.unique_id)
        response = None

        try:
            self._log(
                "Running %s",
                self._script.running_description,
                level=logging.INFO if self._script.top_level else logging.DEBUG,
            )
            for self._step, self._action in enumerate(self._script.sequence):  # noqa: B020
                if self._stop.done():
                    script_execution_set("cancelled")
                    break
                await self._async_step(log_exceptions=False)
            else:
                script_execution_set("finished")
        except _AbortScript:
            script_execution_set("aborted")
            # Let the _AbortScript bubble up if this is a sub-script
            if not self._script.top_level:
                raise
        except _ConditionFail:
            script_execution_set("aborted")
        except _StopScript as err:
            script_execution_set("finished", err.response)

            # Let the _StopScript bubble up if this is a sub-script
            if not self._script.top_level:
                raise

            response = err.response

            # Bubble up child conversation response
            if err.conversation_response is not Undefined:
                self._conversation_response = err.conversation_response

        except Exception:
            script_execution_set("error")
            raise
        finally:
            # Pop the script from the script execution stack
            script_stack.pop()
            self._finish()

        return ScriptRunResult(
            self._conversation_response, response, self._variables.local_scope
        )

    async def _async_step(self, log_exceptions: bool) -> None:
        continue_on_error = self._action.get(CONF_CONTINUE_ON_ERROR, False)

        with trace_path(str(self._step)):
            async with trace_action(
                self._hass, self, self._stop, self._variables.non_parallel_scope
            ) as trace_element:
                if self._stop.done():
                    return

                action = cv.determine_script_action(self._action)

                if CONF_ENABLED in self._action:
                    enabled = self._action[CONF_ENABLED]
                    if isinstance(enabled, Template):
                        try:
                            enabled = enabled.async_render(self._variables)
                        except exceptions.TemplateError as ex:
                            self._handle_exception(
                                trace_element,
                                ex,
                                continue_on_error,
                                self._log_exceptions or log_exceptions,
                            )
                    if not enabled:
                        self._log(
                            "Skipped disabled step %s",
                            self._action.get(CONF_ALIAS, action),
                            level=logging.DEBUG,
                        )
                        trace_set_result(enabled=False)
                        return

                handler = f"_async_step_{action}"
                try:
                    await getattr(self, handler)()
                except Exception as ex:  # noqa: BLE001
                    self._handle_exception(
                        trace_element,
                        ex,
                        continue_on_error,
                        self._log_exceptions or log_exceptions,
                    )
                finally:
                    trace_element.update_variables(self._variables.non_parallel_scope)

    def _finish(self) -> None:
        self._script._runs.remove(self)  # noqa: SLF001
        if not self._script.is_running:
            self._script.last_action = None
        self._changed()
        self._stopped.set()

    async def async_stop(self) -> None:
        """Stop script run."""
        _set_result_unless_done(self._stop)
        # If the script was never started
        # the stopped event will never be
        # set because the script will never
        # start running
        if self._started:
            await self._stopped.wait()

    def _handle_exception(
        self,
        trace_element: TraceElement,
        exception: Exception,
        continue_on_error: bool,
        log_exceptions: bool,
    ) -> None:
        if not isinstance(exception, _HaltScript) and log_exceptions:
            self._log_exception(exception)

        if not continue_on_error:
            raise exception

        # An explicit request to stop the script has been raised.
        if isinstance(exception, _StopScript):
            raise exception

        # These are configuration errors which should cause the script to
        # stop also when `continue_on_error` is True.
        if isinstance(exception, CONFIGURATION_ERRORS):
            raise exception

        # Only Home Assistant errors can be ignored.
        if not isinstance(exception, exceptions.HomeAssistantError):
            raise exception

        # Mark the step as having an error, but continue running the script.
        trace_element.set_error(exception)

    def _log_exception(self, exception: Exception) -> None:
        action_type = cv.determine_script_action(self._action)

        error = str(exception)
        level = logging.ERROR

        if isinstance(exception, probatio.Invalid):
            error_desc = "Invalid data"

        elif isinstance(exception, exceptions.TemplateError):
            error_desc = "Error rendering template"

        elif isinstance(exception, exceptions.Unauthorized):
            error_desc = "Unauthorized"

        elif isinstance(exception, exceptions.ServiceNotFound):
            error_desc = "Service not found"

        elif isinstance(exception, exceptions.HomeAssistantError):
            error_desc = "Error"

        else:
            error_desc = "Unexpected error"
            level = _LOG_EXCEPTION

        self._log(
            "Error executing script. %s for %s at pos %s: %s",
            error_desc,
            action_type,
            self._step + 1,
            error,
            level=level,
        )

    async def _async_run_long_action[_T](
        self, long_task: asyncio.Task[_T]
    ) -> _T | None:
        """Run a long task while monitoring for stop request."""
        try:
            async with async_interrupt.interrupt(self._stop, ScriptStoppedError, None):
                # if stop is set, interrupt will cancel inside the context
                # manager which will cancel long_task, and raise
                # ScriptStoppedError outside the context manager
                return await long_task
        except ScriptStoppedError as ex:
            raise asyncio.CancelledError from ex

    async def _async_run_script(
        self, script: Script, *, parallel: bool = False
    ) -> None:
        """Execute a script."""
        if not script.enabled:
            self._log("Skipping disabled script: %s", script.name)
            trace_set_result(enabled=False)
            return
        result = await self._async_run_long_action(
            self._hass.async_create_task_internal(
                script.async_run(
                    self._variables.enter_scope(parallel=parallel), self._context
                ),
                eager_start=True,
            )
        )
        if result and result.conversation_response is not Undefined:
            self._conversation_response = result.conversation_response

    ## Flow control actions ##

    ### Sequence actions ###

    @async_trace_path("parallel")
    async def _async_step_parallel(self) -> None:
        """Run a sequence in parallel."""
        scripts = await self._script._async_get_parallel_scripts(self._step)  # noqa: SLF001

        async def async_run_with_trace(idx: int, script: Script) -> None:
            """Run a script with a trace path."""
            trace_path_stack_cv.set(copy(trace_path_stack_cv.get()))
            with trace_path([str(idx), "sequence"]):
                await self._async_run_script(script, parallel=True)

        results = await asyncio.gather(
            *(async_run_with_trace(idx, script) for idx, script in enumerate(scripts)),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                raise result

    @async_trace_path("sequence")
    async def _async_step_sequence(self) -> None:
        """Run a sequence."""
        sequence = await self._script._async_get_sequence_script(self._step)  # noqa: SLF001
        await self._async_run_script(sequence)

    ### Condition actions ###

    async def _async_get_condition(self, config: ConfigType) -> ConditionChecker:
        return await self._script._async_get_condition(config)  # noqa: SLF001

    def _test_conditions(
        self,
        conditions: list[ConditionChecker],
        name: str,
        condition_path: str | None = None,
    ) -> bool | None:
        if condition_path is None:
            condition_path = name

        @trace_condition_function
        def traced_test_conditions(
            hass: HomeAssistant, variables: TemplateVarsType
        ) -> bool | None:
            try:
                with trace_path(condition_path):
                    for idx, cond in enumerate(conditions):
                        with trace_path(str(idx)):
                            if cond.async_check(variables=variables) is False:
                                return False
            except exceptions.ConditionError as ex:
                self._log(
                    "Error in '%s[%s]' evaluation: %s",
                    name,
                    idx,
                    ex,
                    level=logging.WARNING,
                )
                return None

            return True

        return traced_test_conditions(self._hass, self._variables)

    async def _async_step_choose(self) -> None:
        """Choose a sequence."""
        choose_data = await self._script._async_get_choose_data(self._step)  # noqa: SLF001

        with trace_path("choose"):
            for idx, (conditions, enabled, script) in enumerate(choose_data["choices"]):
                with trace_path(str(idx)):
                    if isinstance(enabled, Template):
                        enabled = enabled.async_render(self._variables)
                    if not enabled:
                        self._log(
                            "Skipped disabled choose option %s",
                            idx,
                            level=logging.DEBUG,
                        )
                        continue
                    try:
                        if self._test_conditions(conditions, "choose", "conditions"):
                            trace_set_result(choice=idx)
                            with trace_path("sequence"):
                                await self._async_run_script(script)
                                return
                    except exceptions.ConditionError as ex:
                        self._log(
                            "Error in 'choose' evaluation:\n%s",
                            ex,
                            level=logging.WARNING,
                        )

        if choose_data["default"] is not None:
            trace_set_result(choice="default")
            with trace_path(["default"]):
                await self._async_run_script(choose_data["default"])

    async def _async_step_condition(self) -> None:
        """Test if condition is matching."""
        self._script.last_action = self._action.get(
            CONF_ALIAS, self._action[CONF_CONDITION]
        )
        # The enabled option was already rendered with the run variables when
        # this step started, don't let the condition render it again.
        cond = await self._script._async_get_condition(  # noqa: SLF001
            {key: value for key, value in self._action.items() if key != CONF_ENABLED},
            cache_key=id(self._action),
        )
        try:
            trace_element = trace_stack_top(trace_stack_cv)
            if trace_element:
                trace_element.reuse_by_child = True
            check = cond.async_check(variables=self._variables)
        except exceptions.ConditionError as ex:
            self._log("Error in 'condition' evaluation:\n%s", ex, level=logging.WARNING)
            check = False

        self._log(
            "Test condition %s: %s",
            self._script.last_action,
            check,
            level=logging.DEBUG,
        )
        trace_update_result(result=check)
        if not check:
            raise _ConditionFail

    async def _async_step_if(self) -> None:
        """If sequence."""
        if_data = await self._script._async_get_if_data(self._step)  # noqa: SLF001

        test_conditions: bool | None = False
        with trace_path("if"):
            test_conditions = self._test_conditions(
                if_data["if_conditions"], "if", "condition"
            )

        if test_conditions:
            trace_set_result(choice="then")
            with trace_path("then"):
                await self._async_run_script(if_data["if_then"])
                return

        if if_data["if_else"] is not None:
            trace_set_result(choice="else")
            with trace_path("else"):
                await self._async_run_script(if_data["if_else"])

    async def _async_do_step_repeat(self) -> None:  # noqa: C901
        """Repeat a sequence helper."""
        description = self._action.get(CONF_ALIAS, "sequence")
        repeat = self._action[CONF_REPEAT]

        def set_repeat_var(
            iteration: int, count: int | None = None, item: Any = None
        ) -> None:
            repeat_vars = {"first": iteration == 1, "index": iteration}
            if count:
                repeat_vars["last"] = iteration == count
            if item is not None:
                repeat_vars["item"] = item
            self._variables.define_local("repeat", repeat_vars)

        script = self._script._get_repeat_script(self._step)  # noqa: SLF001
        warned_too_many_loops = False

        async def async_run_sequence(iteration: int, extra_msg: str = "") -> None:
            self._log(
                "Repeating %s: Iteration %i%s",
                description,
                iteration,
                extra_msg,
                level=logging.DEBUG,
            )
            with trace_path("sequence"):
                await self._async_run_script(script)

        if CONF_COUNT in repeat:
            count = repeat[CONF_COUNT]
            if isinstance(count, template.Template):
                try:
                    count = int(count.async_render(self._variables))
                except (exceptions.TemplateError, ValueError) as ex:
                    self._log(
                        "Error rendering %s repeat count template: %s",
                        self._script.name,
                        ex,
                        level=logging.ERROR,
                    )
                    raise _AbortScript from ex
            extra_msg = f" of {count}"
            for iteration in range(1, count + 1):
                set_repeat_var(iteration, count)
                await async_run_sequence(iteration, extra_msg)
                if self._stop.done():
                    break

        elif CONF_FOR_EACH in repeat:
            try:
                items = template.render_complex(repeat[CONF_FOR_EACH], self._variables)
            except (exceptions.TemplateError, ValueError) as ex:
                self._log(
                    "Error rendering %s repeat for each items template: %s",
                    self._script.name,
                    ex,
                    level=logging.ERROR,
                )
                raise _AbortScript from ex

            if not isinstance(items, list):
                self._log(
                    "Repeat 'for_each' must be a list of items in %s, got: %s",
                    self._script.name,
                    items,
                    level=logging.ERROR,
                )
                raise _AbortScript("Repeat 'for_each' must be a list of items")

            count = len(items)
            for iteration, item in enumerate(items, 1):
                set_repeat_var(iteration, count, item)
                extra_msg = f" of {count} with item: {item!r}"
                if self._stop.done():
                    break
                await async_run_sequence(iteration, extra_msg)

        elif CONF_WHILE in repeat:
            conditions = [
                await self._async_get_condition(config) for config in repeat[CONF_WHILE]
            ]
            for iteration in itertools.count(1):
                set_repeat_var(iteration)
                if self._stop.done():
                    break
                if not self._test_conditions(conditions, "while"):
                    break

                if iteration > 1:
                    if iteration > REPEAT_WARN_ITERATIONS:
                        if not warned_too_many_loops:
                            warned_too_many_loops = True
                            self._log(
                                "While condition %s looped %s times",
                                repeat[CONF_WHILE],
                                REPEAT_WARN_ITERATIONS,
                                level=logging.WARNING,
                            )

                        if iteration > REPEAT_TERMINATE_ITERATIONS:
                            self._log(
                                "While condition %s terminated because"
                                " it looped %s times",
                                repeat[CONF_WHILE],
                                REPEAT_TERMINATE_ITERATIONS,
                                level=logging.CRITICAL,
                            )
                            raise _AbortScript(
                                f"While condition {repeat[CONF_WHILE]} "
                                "terminated because it looped "
                                f" {REPEAT_TERMINATE_ITERATIONS} times"
                            )

                    # If the user creates a script with a tight loop,
                    # yield to the event loop so the system stays
                    # responsive while all the cpu time is consumed.
                    await asyncio.sleep(0)

                await async_run_sequence(iteration)

        elif CONF_UNTIL in repeat:
            conditions = [
                await self._async_get_condition(config) for config in repeat[CONF_UNTIL]
            ]
            for iteration in itertools.count(1):
                set_repeat_var(iteration)
                await async_run_sequence(iteration)
                if self._stop.done():
                    break
                if self._test_conditions(conditions, "until") in [True, None]:
                    break

                if iteration >= REPEAT_WARN_ITERATIONS:
                    if not warned_too_many_loops:
                        warned_too_many_loops = True
                        self._log(
                            "Until condition %s looped %s times",
                            repeat[CONF_UNTIL],
                            REPEAT_WARN_ITERATIONS,
                            level=logging.WARNING,
                        )

                    if iteration >= REPEAT_TERMINATE_ITERATIONS:
                        self._log(
                            "Until condition %s terminated because it looped %s times",
                            repeat[CONF_UNTIL],
                            REPEAT_TERMINATE_ITERATIONS,
                            level=logging.CRITICAL,
                        )
                        raise _AbortScript(
                            f"Until condition {repeat[CONF_UNTIL]} "
                            "terminated because it looped "
                            f"{REPEAT_TERMINATE_ITERATIONS} times"
                        )

                # If the user creates a script with a tight loop,
                # yield to the event loop so the system stays responsive
                # while all the cpu time is consumed.
                await asyncio.sleep(0)

    @async_trace_path("repeat")
    async def _async_step_repeat(self) -> None:
        """Repeat a sequence."""
        self._variables = self._variables.enter_scope()
        try:
            await self._async_do_step_repeat()
        finally:
            self._variables = self._variables.exit_scope()

    ### Stop actions ###

    async def _async_step_stop(self) -> None:
        """Stop script execution."""
        stop = self._action[CONF_STOP]
        error = self._action.get(CONF_ERROR, False)
        trace_set_result(stop=stop, error=error)
        if error:
            self._log("Error script sequence: %s", stop)
            raise _AbortScript(stop)

        self._log("Stop script sequence: %s", stop)
        if CONF_RESPONSE_VARIABLE in self._action:
            try:
                response = self._variables[self._action[CONF_RESPONSE_VARIABLE]]
            except KeyError as ex:
                raise _AbortScript(
                    f"Response variable '{self._action[CONF_RESPONSE_VARIABLE]}' "
                    "is not defined"
                ) from ex
        else:
            response = None
        raise _StopScript(stop, response, self._conversation_response)

    ## Variable actions ##

    async def _async_step_variables(self) -> None:
        """Assign values to variables."""
        self._step_log("assigning variables")
        self._variables.update(
            self._action[CONF_VARIABLES].async_simple_render(self._variables)
        )

    ## External actions ##

    async def _async_step_call_service(self) -> None:
        """Call the service specified in the action."""
        self._step_log("call service")

        params = service.async_prepare_call_from_config(
            self._hass, self._action, self._variables
        )

        # Validate response data parameters. This check ignores services that do
        # not exist which will raise an appropriate error in the service call below.
        response_variable = self._action.get(CONF_RESPONSE_VARIABLE)
        return_response = response_variable is not None
        if self._hass.services.has_service(params[CONF_DOMAIN], params[CONF_SERVICE]):
            supports_response = self._hass.services.supports_response(
                params[CONF_DOMAIN], params[CONF_SERVICE]
            )
            if supports_response == SupportsResponse.ONLY and not return_response:
                raise probatio.Invalid(
                    f"Script requires '{CONF_RESPONSE_VARIABLE}' for response data "
                    f"for service call {params[CONF_DOMAIN]}.{params[CONF_SERVICE]}"
                )
            if supports_response == SupportsResponse.NONE and return_response:
                raise probatio.Invalid(
                    f"Script does not support '{CONF_RESPONSE_VARIABLE}' for service "
                    f"'{params[CONF_DOMAIN]}.{params[CONF_SERVICE]}'"
                    " which does not support response data."
                )

        running_script = (
            params[CONF_DOMAIN] == "automation" and params[CONF_SERVICE] == "trigger"
        ) or params[CONF_DOMAIN] in ("python_script", "script")
        trace_set_result(params=params, running_script=running_script)
        try:
            response_data = await self._async_run_long_action(
                self._hass.async_create_task_internal(
                    self._hass.services.async_call(
                        **params,
                        blocking=True,
                        context=self._context,
                        return_response=return_response,
                    ),
                    eager_start=True,
                )
            )
        except (*CONFIGURATION_ERRORS, exceptions.HomeAssistantError):
            raise
        except Exception as ex:
            if not self._action.get(CONF_CONTINUE_ON_ERROR, False):
                raise
            raise exceptions.HomeAssistantError(ex) from ex
        if response_variable:
            self._variables[response_variable] = response_data

    async def _async_step_device(self) -> None:
        """Perform the device automation specified in the action."""
        self._step_log("device automation")
        await device_action.async_call_action_from_config(
            self._hass, self._action, dict(self._variables), self._context
        )

    async def _async_step_event(self) -> None:
        """Fire an event."""
        self._step_log(self._action.get(CONF_ALIAS, self._action[CONF_EVENT]))
        event_data = {}
        for conf in (CONF_EVENT_DATA, CONF_EVENT_DATA_TEMPLATE):
            if conf not in self._action:
                continue

            try:
                event_data.update(
                    template.render_complex(self._action[conf], self._variables)
                )
            except exceptions.TemplateError as ex:
                self._log(
                    "Error rendering event data template: %s", ex, level=logging.ERROR
                )

        trace_set_result(event=self._action[CONF_EVENT], event_data=event_data)
        self._hass.bus.async_fire_internal(
            self._action[CONF_EVENT], event_data, context=self._context
        )

    async def _async_step_scene(self) -> None:
        """Activate the scene specified in the action."""
        self._step_log("activate scene")
        trace_set_result(scene=self._action[CONF_SCENE])
        await self._hass.services.async_call(
            SCENE_DOMAIN,
            SceneService.TURN_ON,
            {TargetKey.ENTITY_ID: self._action[CONF_SCENE]},
            blocking=True,
            context=self._context,
        )

    ## Time-based actions ##

    @overload
    def _async_futures_with_timeout(
        self,
        timeout: float,
    ) -> tuple[
        list[asyncio.Future[None]],
        asyncio.TimerHandle,
        asyncio.Future[None],
    ]: ...

    @overload
    def _async_futures_with_timeout(
        self,
        timeout: None,
    ) -> tuple[
        list[asyncio.Future[None]],
        None,
        None,
    ]: ...

    def _async_futures_with_timeout(
        self,
        timeout: float | None,
    ) -> tuple[
        list[asyncio.Future[None]],
        asyncio.TimerHandle | None,
        asyncio.Future[None] | None,
    ]:
        """Return a list of futures to wait for.

        The list will contain the stop future.

        If timeout is set, a timeout future and handle will be created
        and will be added to the list of futures.
        """
        timeout_handle: asyncio.TimerHandle | None = None
        timeout_future: asyncio.Future[None] | None = None
        futures: list[asyncio.Future[None]] = [self._stop]
        if timeout:
            timeout_future = self._hass.loop.create_future()
            timeout_handle = self._hass.loop.call_later(
                timeout, _set_result_unless_done, timeout_future
            )
            futures.append(timeout_future)
        return futures, timeout_handle, timeout_future

    def _get_pos_time_period_template(self, key: str) -> timedelta:
        try:
            return cv.positive_time_period(
                template.render_complex(self._action[key], self._variables)
            )
        except (exceptions.TemplateError, probatio.Invalid) as ex:
            self._log(
                "Error rendering %s %s template: %s",
                self._script.name,
                key,
                ex,
                level=logging.ERROR,
            )
            raise _AbortScript from ex

    async def _async_step_delay(self) -> None:
        """Handle delay."""
        delay_delta = self._get_pos_time_period_template(CONF_DELAY)

        self._step_log(f"delay {delay_delta}")

        delay = delay_delta.total_seconds()
        self._changed()
        if not delay:
            # Handle an empty delay
            trace_set_result(delay=delay, done=True)
            return

        trace_set_result(delay=delay, done=False)
        futures, timeout_handle, timeout_future = self._async_futures_with_timeout(
            delay
        )

        try:
            await asyncio.wait(futures, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if timeout_future.done():
                trace_set_result(delay=delay, done=True)
            else:
                timeout_handle.cancel()

    def _get_timeout_seconds_from_action(self) -> float | None:
        """Get the timeout from the action."""
        if CONF_TIMEOUT in self._action:
            return self._get_pos_time_period_template(CONF_TIMEOUT).total_seconds()
        return None

    def _async_handle_timeout(self) -> None:
        """Handle timeout."""
        self._variables["wait"]["remaining"] = 0.0
        if not self._action.get(CONF_CONTINUE_ON_TIMEOUT, True):
            self._log(_TIMEOUT_MSG)
            trace_set_result(wait=self._variables["wait"], timeout=True)
            raise _AbortScript from TimeoutError()

    async def _async_wait_with_optional_timeout(
        self,
        futures: list[asyncio.Future[None]],
        timeout_handle: asyncio.TimerHandle | None,
        timeout_future: asyncio.Future[None] | None,
        unsub: Callable[[], None],
    ) -> None:
        try:
            await asyncio.wait(futures, return_when=asyncio.FIRST_COMPLETED)
            if timeout_future and timeout_future.done():
                self._async_handle_timeout()
        finally:
            if timeout_future and not timeout_future.done() and timeout_handle:
                timeout_handle.cancel()

            unsub()

    def _async_set_remaining_time_var(
        self, timeout_handle: asyncio.TimerHandle | None
    ) -> None:
        """Set the remaining time variable for a wait step."""
        wait_var = self._variables["wait"]
        if timeout_handle:
            wait_var["remaining"] = timeout_handle.when() - self._hass.loop.time()
        else:
            wait_var["remaining"] = None

    async def _async_step_wait_for_trigger(self) -> None:
        """Wait for a trigger event."""
        timeout = self._get_timeout_seconds_from_action()

        self._step_log("wait for trigger", timeout)

        variables = dict(self._variables)
        self._variables.assign_parallel_protected(
            "wait",
            {
                "remaining": timeout,
                "completed": False,
                "trigger": None,
            },
        )
        trace_set_result(wait=self._variables["wait"])

        if timeout == 0:
            self._changed()
            self._async_handle_timeout()
            await self._async_run_wait_branch(CONF_ON_TIMEOUT)
            return

        futures, timeout_handle, timeout_future = self._async_futures_with_timeout(
            timeout
        )
        done = self._hass.loop.create_future()
        futures.append(done)

        async def async_done(
            variables: dict[str, Any], context: Context | None = None
        ) -> None:
            self._async_set_remaining_time_var(timeout_handle)
            self._variables["wait"]["completed"] = True
            self._variables["wait"]["trigger"] = variables["trigger"]
            for key, value in variables.items():
                if key != "trigger":
                    self._variables[key] = value
            _set_result_unless_done(done)

        def log_cb(level: int, msg: str, **kwargs: Any) -> None:
            self._log(msg, level=level, **kwargs)

        remove_triggers = await trigger_helper.async_initialize_triggers(
            self._hass,
            self._action[CONF_WAIT_FOR_TRIGGER],
            async_done,
            self._script.domain,
            self._script.name,
            log_cb,
            variables=variables,
        )
        if not remove_triggers:
            if timeout_handle:
                timeout_handle.cancel()
            self._log("No triggers attached, skipping wait for trigger")
            trace_update_result(triggers_attached=False)
            return
        self._changed()
        await self._async_wait_with_optional_timeout(
            futures, timeout_handle, timeout_future, remove_triggers
        )
        if self._stop.done():
            return
        await self._async_run_wait_branch(
            CONF_ON_COMPLETE if done.done() else CONF_ON_TIMEOUT
        )

    async def _async_run_wait_branch(
        self, branch: Literal["on_complete", "on_timeout"]
    ) -> None:
        """Run the on_complete or on_timeout actions of a wait."""
        if branch not in self._action:
            return
        wait_data = await self._script._async_get_wait_branch_data(  # noqa: SLF001
            self._step
        )
        script = wait_data[branch]
        if TYPE_CHECKING:
            assert script is not None
        with trace_path(branch):
            await self._async_run_script(script)

    async def _async_step_wait_template(self) -> None:
        """Handle a wait template."""
        timeout = self._get_timeout_seconds_from_action()
        self._step_log("wait template", timeout)

        self._variables.assign_parallel_protected(
            "wait", {"remaining": timeout, "completed": False}
        )
        trace_set_result(wait=self._variables["wait"])

        wait_template = self._action[CONF_WAIT_TEMPLATE]

        # check if condition already okay
        if condition.async_template(self._hass, wait_template, self._variables, False):
            self._variables["wait"]["completed"] = True
            self._changed()
            await self._async_run_wait_branch(CONF_ON_COMPLETE)
            return

        if timeout == 0:
            self._changed()
            self._async_handle_timeout()
            await self._async_run_wait_branch(CONF_ON_TIMEOUT)
            return

        futures, timeout_handle, timeout_future = self._async_futures_with_timeout(
            timeout
        )
        done = self._hass.loop.create_future()
        futures.append(done)

        @callback
        def async_script_wait(
            entity_id: str, from_s: State | None, to_s: State | None
        ) -> None:
            """Handle script after template condition is true."""
            self._async_set_remaining_time_var(timeout_handle)
            self._variables["wait"]["completed"] = True
            _set_result_unless_done(done)

        unsub = async_track_template(
            self._hass, wait_template, async_script_wait, self._variables
        )
        self._changed()
        await self._async_wait_with_optional_timeout(
            futures, timeout_handle, timeout_future, unsub
        )
        if self._stop.done():
            return
        await self._async_run_wait_branch(
            CONF_ON_COMPLETE if done.done() else CONF_ON_TIMEOUT
        )

    ## Conversation actions ##

    async def _async_step_set_conversation_response(self) -> None:
        """Set conversation response."""
        self._step_log("setting conversation response")
        resp: template.Template | None = self._action[CONF_SET_CONVERSATION_RESPONSE]
        if resp is None:
            self._conversation_response = None
        else:
            self._conversation_response = resp.async_render(
                variables=self._variables, parse_result=False
            )
        trace_set_result(conversation_response=self._conversation_response)


class _QueuedScriptRun(_ScriptRun):
    """Manage queued Script sequence run."""

    lock_acquired = False

    @override
    async def async_run(self) -> ScriptRunResult | None:
        """Run script."""
        # Wait for previous run, if any, to finish by attempting to acquire the script's
        # shared lock. At the same time monitor if we've been told to stop.
        try:
            async with async_interrupt.interrupt(self._stop, ScriptStoppedError, None):
                await self._script._queue_lck.acquire()  # noqa: SLF001
        except ScriptStoppedError as ex:
            # If we've been told to stop, then just finish up.
            self._finish()
            raise asyncio.CancelledError from ex

        self.lock_acquired = True
        # We've acquired the lock so we can go ahead and start the run.
        return await super().async_run()

    @override
    def _finish(self) -> None:
        if self.lock_acquired:
            self._script._queue_lck.release()  # noqa: SLF001
            self.lock_acquired = False
        super()._finish()


def is_same_config(old: Any, new: Any, *, ordered: bool = False) -> bool:
    """Return if two raw configs are the same.

    Variables are rendered one at a time, so the order of dict keys counts
    anywhere below `variables` and `trigger_variables`. Elsewhere it is ignored,
    so that moving keys such as `alias` does not restart automations and scripts.
    """
    if isinstance(old, dict) and isinstance(new, dict):
        if old.keys() != new.keys() or (ordered and list(old) != list(new)):
            return False
        return all(
            is_same_config(
                value,
                new[key],
                ordered=ordered or key in (CONF_VARIABLES, "trigger_variables"),
            )
            for key, value in old.items()
        )
    if isinstance(old, list) and isinstance(new, list):
        return len(old) == len(new) and all(
            is_same_config(old_item, new_item, ordered=ordered)
            for old_item, new_item in zip(old, new, strict=True)
        )
    return bool(old == new)


@callback
def _schedule_stop_scripts_after_shutdown(hass: HomeAssistant) -> None:
    """Stop running Script objects started after shutdown."""
    async_call_later(
        hass, _SHUTDOWN_MAX_WAIT, partial(_async_stop_scripts_after_shutdown, hass)
    )


async def _async_stop_scripts_after_shutdown(
    hass: HomeAssistant, point_in_time: datetime
) -> None:
    """Stop running Script objects started after shutdown."""
    hass.data[DATA_NEW_SCRIPT_RUNS_NOT_ALLOWED] = None
    running_scripts = [
        script
        for script in hass.data[DATA_SCRIPTS].values()
        if script["instance"].is_running
    ]
    if running_scripts:
        names = ", ".join([script["instance"].name for script in running_scripts])
        _LOGGER.warning("Stopping scripts running too long after shutdown: %s", names)
        await asyncio.gather(
            *(
                create_eager_task(script["instance"].async_stop(update_state=False))
                for script in running_scripts
            )
        )


async def _async_stop_scripts_at_shutdown(hass: HomeAssistant, event: Event) -> None:
    """Stop running Script objects started before shutdown."""
    _schedule_stop_scripts_after_shutdown(hass)

    running_scripts = [
        script
        for script in hass.data[DATA_SCRIPTS].values()
        if script["instance"].is_running and script["started_before_shutdown"]
    ]
    if running_scripts:
        names = ", ".join([script["instance"].name for script in running_scripts])
        _LOGGER.debug("Stopping scripts running at shutdown: %s", names)
        await asyncio.gather(
            *(
                create_eager_task(script["instance"].async_stop())
                for script in running_scripts
            )
        )


type _VarsType = dict[str, Any] | Mapping[str, Any] | ScriptRunVariables


def _referenced_extract_ids(data: Any, key: str, found: set[str]) -> None:
    """Extract referenced IDs, including those in an exclude block."""
    # Data may not exist, or be a template
    if not isinstance(data, dict):
        return

    _referenced_extract_ids(data.get(CONF_EXCLUDE), key, found)

    item_ids = data.get(key)

    if item_ids is None or isinstance(item_ids, template.Template):
        return

    if isinstance(item_ids, str):
        found.add(item_ids)
    else:
        for item_id in item_ids:
            found.add(item_id)


class _ChooseData(TypedDict):
    choices: list[tuple[list[ConditionChecker], bool | Template, Script]]
    default: Script | None


class _IfData(TypedDict):
    if_conditions: list[ConditionChecker]
    if_then: Script
    if_else: Script | None


class _WaitBranchData(TypedDict):
    on_complete: Script | None
    on_timeout: Script | None


_WAIT_ACTIONS = (cv.SCRIPT_ACTION_WAIT_FOR_TRIGGER, cv.SCRIPT_ACTION_WAIT_TEMPLATE)


def _wait_branch_actions(step: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the on_complete and on_timeout actions of a wait."""
    return [*step.get(CONF_ON_COMPLETE, []), *step.get(CONF_ON_TIMEOUT, [])]


@dataclass
class ScriptRunResult:
    """Container with the result of a script run."""

    conversation_response: str | Undefined | None
    service_response: ServiceResponse
    variables: Mapping[str, Any]


class Script:
    """Representation of a script."""

    def __init__(
        self,
        hass: HomeAssistant,
        sequence: Sequence[dict[str, Any]],
        name: str,
        domain: str,
        *,
        # Used in "Running <running_description>" log message
        change_listener: Callable[[], Any] | None = None,
        log_exceptions: bool = True,
        logger: logging.Logger | None = None,
        max_exceeded: str = DEFAULT_MAX_EXCEEDED,
        max_runs: int = DEFAULT_MAX,
        running_description: str | None = None,
        script_mode: str = DEFAULT_SCRIPT_MODE,
        top_level: bool = True,
        variables: ScriptVariables | None = None,
        enabled: bool = True,
    ) -> None:
        """Initialize the script.

        enabled attribute is only used for non-top-level scripts.
        """
        if (all_scripts := hass.data.get(DATA_SCRIPTS)) is None:
            all_scripts = hass.data[DATA_SCRIPTS] = {}
            hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STOP, partial(_async_stop_scripts_at_shutdown, hass)
            )
        self.top_level = top_level
        if top_level:
            all_scripts[id(self)] = {
                "instance": self,
                "started_before_shutdown": not hass.is_stopping,
            }
        if DATA_SCRIPT_BREAKPOINTS not in hass.data:
            hass.data[DATA_SCRIPT_BREAKPOINTS] = {}

        self._hass = hass
        self.sequence = sequence
        self.name = name
        self.unique_id = f"{domain}.{name}-{id(self)}"
        self.domain = domain
        self.enabled = enabled
        self.running_description = running_description or f"{domain} script"
        self._change_listener = change_listener
        self._change_listener_job = (
            None if change_listener is None else HassJob(change_listener)
        )

        self.script_mode = script_mode
        self._set_logger(logger)
        self._log_exceptions = log_exceptions

        self.last_action: str | None = None
        self.last_triggered: datetime | None = None

        self._runs: list[_ScriptRun] = []
        self.max_runs = max_runs
        self._max_exceeded = max_exceeded
        if script_mode == SCRIPT_MODE_QUEUED:
            self._queue_lck = asyncio.Lock()
        self._condition_cache: dict[int, ConditionChecker] = {}
        self._repeat_script: dict[int, Script] = {}
        self._choose_data: dict[int, _ChooseData] = {}
        self._if_data: dict[int, _IfData] = {}
        self._wait_branch_data: dict[int, _WaitBranchData] = {}
        self._parallel_scripts: dict[int, list[Script]] = {}
        self._sequence_scripts: dict[int, Script] = {}
        self._unloaded = False
        self.variables = variables

    def __del__(self) -> None:
        """Clean up when the script is deleted."""
        if self._unloaded:
            return
        try:
            self._async_unload()
        except Exception:
            _LOGGER.exception("Error while unloading script")

    @property
    def change_listener(self) -> Callable[..., Any] | None:
        """Return the change_listener."""
        return self._change_listener

    @change_listener.setter
    def change_listener(self, change_listener: Callable[[], Any]) -> None:
        """Update the change_listener."""
        self._change_listener = change_listener
        if (
            self._change_listener_job is None
            or change_listener != self._change_listener_job.target
        ):
            self._change_listener_job = HassJob(change_listener)

    def _set_logger(self, logger: logging.Logger | None = None) -> None:
        if logger:
            self._logger = logger
        else:
            self._logger = logging.getLogger(f"{__name__}.{slugify(self.name)}")

    def update_logger(self, logger: logging.Logger | None = None) -> None:
        """Update logger."""
        self._set_logger(logger)
        for script in self._repeat_script.values():
            script.update_logger(self._logger)
        for parallel_scripts in self._parallel_scripts.values():
            for parallel_script in parallel_scripts:
                parallel_script.update_logger(self._logger)
        for choose_data in self._choose_data.values():
            for _, _, script in choose_data["choices"]:
                script.update_logger(self._logger)
            if choose_data["default"] is not None:
                choose_data["default"].update_logger(self._logger)
        for if_data in self._if_data.values():
            if_data["if_then"].update_logger(self._logger)
            if if_data["if_else"] is not None:
                if_data["if_else"].update_logger(self._logger)
        for wait_data in self._wait_branch_data.values():
            if wait_data["on_complete"] is not None:
                wait_data["on_complete"].update_logger(self._logger)
            if wait_data["on_timeout"] is not None:
                wait_data["on_timeout"].update_logger(self._logger)

    def _changed(self) -> None:
        if self._change_listener_job:
            self._hass.async_run_hass_job(self._change_listener_job)

    @callback
    def _chain_change_listener(self, sub_script: Script) -> None:
        if sub_script.is_running:
            self.last_action = sub_script.last_action
            self._changed()

    @property
    def is_running(self) -> bool:
        """Return true if script is on."""
        return len(self._runs) > 0

    @property
    def runs(self) -> int:
        """Return the number of current runs."""
        return len(self._runs)

    @property
    def supports_max(self) -> bool:
        """Return true if the current mode support max."""
        return self.script_mode in (SCRIPT_MODE_PARALLEL, SCRIPT_MODE_QUEUED)

    @cached_property
    def referenced_labels(self) -> set[str]:
        """Return a set of referenced labels."""
        referenced_labels: set[str] = set()
        Script._find_referenced_target(
            TargetKey.LABEL_ID, referenced_labels, self.sequence
        )
        return referenced_labels

    @cached_property
    def referenced_floors(self) -> set[str]:
        """Return a set of referenced fooors."""
        referenced_floors: set[str] = set()
        Script._find_referenced_target(
            TargetKey.FLOOR_ID, referenced_floors, self.sequence
        )
        return referenced_floors

    @cached_property
    def referenced_areas(self) -> set[str]:
        """Return a set of referenced areas."""
        referenced_areas: set[str] = set()
        Script._find_referenced_target(
            TargetKey.AREA_ID, referenced_areas, self.sequence
        )
        return referenced_areas

    @staticmethod
    def _find_referenced_target(
        target: Literal[TargetKey.AREA_ID, TargetKey.FLOOR_ID, TargetKey.LABEL_ID],
        referenced: set[str],
        sequence: Sequence[dict[str, Any]],
    ) -> None:
        """Find referenced target in a sequence."""
        for step in sequence:
            action = cv.determine_script_action(step)

            if action == cv.SCRIPT_ACTION_CALL_SERVICE:
                for data in (
                    step.get(CONF_TARGET),
                    step.get(CONF_SERVICE_DATA),
                    step.get(CONF_SERVICE_DATA_TEMPLATE),
                ):
                    _referenced_extract_ids(data, target, referenced)

            elif action == cv.SCRIPT_ACTION_CHECK_CONDITION:
                referenced |= condition.async_extract_targets(step, target)

            elif action in _WAIT_ACTIONS:
                for trigger in step.get(CONF_WAIT_FOR_TRIGGER, []):
                    referenced |= set(
                        trigger_helper.async_extract_targets(trigger, target)
                    )
                Script._find_referenced_target(
                    target, referenced, _wait_branch_actions(step)
                )

            elif action == cv.SCRIPT_ACTION_CHOOSE:
                for choice in step[CONF_CHOOSE]:
                    for cond in choice[CONF_CONDITIONS]:
                        referenced |= condition.async_extract_targets(cond, target)
                    Script._find_referenced_target(
                        target, referenced, choice[CONF_SEQUENCE]
                    )
                if CONF_DEFAULT in step:
                    Script._find_referenced_target(
                        target, referenced, step[CONF_DEFAULT]
                    )

            elif action == cv.SCRIPT_ACTION_IF:
                for cond in step[CONF_IF]:
                    referenced |= condition.async_extract_targets(cond, target)
                Script._find_referenced_target(target, referenced, step[CONF_THEN])
                if CONF_ELSE in step:
                    Script._find_referenced_target(target, referenced, step[CONF_ELSE])

            elif action == cv.SCRIPT_ACTION_REPEAT:
                for cond in step[CONF_REPEAT].get(CONF_WHILE, []):
                    referenced |= condition.async_extract_targets(cond, target)
                for cond in step[CONF_REPEAT].get(CONF_UNTIL, []):
                    referenced |= condition.async_extract_targets(cond, target)
                Script._find_referenced_target(
                    target, referenced, step[CONF_REPEAT][CONF_SEQUENCE]
                )

            elif action == cv.SCRIPT_ACTION_PARALLEL:
                for script in step[CONF_PARALLEL]:
                    Script._find_referenced_target(
                        target, referenced, script[CONF_SEQUENCE]
                    )

            elif action == cv.SCRIPT_ACTION_SEQUENCE:
                Script._find_referenced_target(target, referenced, step[CONF_SEQUENCE])

    @cached_property
    def referenced_devices(self) -> set[str]:
        """Return a set of referenced devices."""
        referenced_devices: set[str] = set()
        Script._find_referenced_devices(referenced_devices, self.sequence)
        return referenced_devices

    @staticmethod
    def _find_referenced_devices(
        referenced: set[str], sequence: Sequence[dict[str, Any]]
    ) -> None:
        for step in sequence:
            action = cv.determine_script_action(step)

            if action == cv.SCRIPT_ACTION_CALL_SERVICE:
                for data in (
                    step.get(CONF_TARGET),
                    step.get(CONF_SERVICE_DATA),
                    step.get(CONF_SERVICE_DATA_TEMPLATE),
                ):
                    _referenced_extract_ids(data, TargetKey.DEVICE_ID, referenced)

            elif action == cv.SCRIPT_ACTION_CHECK_CONDITION:
                referenced |= condition.async_extract_devices(step)

            elif action in _WAIT_ACTIONS:
                for trigger in step.get(CONF_WAIT_FOR_TRIGGER, []):
                    referenced |= set(trigger_helper.async_extract_devices(trigger))
                Script._find_referenced_devices(referenced, _wait_branch_actions(step))

            elif action == cv.SCRIPT_ACTION_DEVICE_AUTOMATION:
                referenced.add(step[CONF_DEVICE_ID])

            elif action == cv.SCRIPT_ACTION_FIRE_EVENT:
                if (event_data := step.get(CONF_EVENT_DATA)) and isinstance(
                    device_id := event_data.get(ATTR_DEVICE_ID), str
                ):
                    referenced.add(device_id)

            elif action == cv.SCRIPT_ACTION_CHOOSE:
                for choice in step[CONF_CHOOSE]:
                    for cond in choice[CONF_CONDITIONS]:
                        referenced |= condition.async_extract_devices(cond)
                    Script._find_referenced_devices(referenced, choice[CONF_SEQUENCE])
                if CONF_DEFAULT in step:
                    Script._find_referenced_devices(referenced, step[CONF_DEFAULT])

            elif action == cv.SCRIPT_ACTION_IF:
                for cond in step[CONF_IF]:
                    referenced |= condition.async_extract_devices(cond)
                Script._find_referenced_devices(referenced, step[CONF_THEN])
                if CONF_ELSE in step:
                    Script._find_referenced_devices(referenced, step[CONF_ELSE])

            elif action == cv.SCRIPT_ACTION_REPEAT:
                for cond in step[CONF_REPEAT].get(CONF_WHILE, []):
                    referenced |= condition.async_extract_devices(cond)
                for cond in step[CONF_REPEAT].get(CONF_UNTIL, []):
                    referenced |= condition.async_extract_devices(cond)
                Script._find_referenced_devices(
                    referenced, step[CONF_REPEAT][CONF_SEQUENCE]
                )

            elif action == cv.SCRIPT_ACTION_PARALLEL:
                for script in step[CONF_PARALLEL]:
                    Script._find_referenced_devices(referenced, script[CONF_SEQUENCE])

            elif action == cv.SCRIPT_ACTION_SEQUENCE:
                Script._find_referenced_devices(referenced, step[CONF_SEQUENCE])

    @cached_property
    def referenced_entities(self) -> set[str]:
        """Return a set of referenced entities."""
        referenced_entities: set[str] = set()
        Script._find_referenced_entities(referenced_entities, self.sequence)
        return referenced_entities

    @staticmethod
    def _find_referenced_entities(
        referenced: set[str], sequence: Sequence[dict[str, Any]]
    ) -> None:
        for step in sequence:
            action = cv.determine_script_action(step)

            if action == cv.SCRIPT_ACTION_CALL_SERVICE:
                for data in (
                    step,
                    step.get(CONF_TARGET),
                    step.get(CONF_SERVICE_DATA),
                    step.get(CONF_SERVICE_DATA_TEMPLATE),
                ):
                    _referenced_extract_ids(data, TargetKey.ENTITY_ID, referenced)

            elif action == cv.SCRIPT_ACTION_CHECK_CONDITION:
                referenced |= condition.async_extract_entities(step)

            elif action in _WAIT_ACTIONS:
                for trigger in step.get(CONF_WAIT_FOR_TRIGGER, []):
                    referenced |= set(trigger_helper.async_extract_entities(trigger))
                Script._find_referenced_entities(referenced, _wait_branch_actions(step))

            elif action == cv.SCRIPT_ACTION_DEVICE_AUTOMATION:
                # Only extract the entity if it has been resolved to an entity
                # id during validation; unvalidated configs hold an entity
                # registry id.
                if isinstance(
                    entity_id := step.get(CONF_ENTITY_ID), str
                ) and valid_entity_id(entity_id):
                    referenced.add(entity_id)

            elif action == cv.SCRIPT_ACTION_ACTIVATE_SCENE:
                referenced.add(step[CONF_SCENE])

            elif action == cv.SCRIPT_ACTION_FIRE_EVENT:
                if (
                    (event_data := step.get(CONF_EVENT_DATA))
                    and isinstance(entity_id := event_data.get(ATTR_ENTITY_ID), str)
                    and valid_entity_id(entity_id)
                ):
                    referenced.add(entity_id)

            elif action == cv.SCRIPT_ACTION_CHOOSE:
                for choice in step[CONF_CHOOSE]:
                    for cond in choice[CONF_CONDITIONS]:
                        referenced |= condition.async_extract_entities(cond)
                    Script._find_referenced_entities(referenced, choice[CONF_SEQUENCE])
                if CONF_DEFAULT in step:
                    Script._find_referenced_entities(referenced, step[CONF_DEFAULT])

            elif action == cv.SCRIPT_ACTION_IF:
                for cond in step[CONF_IF]:
                    referenced |= condition.async_extract_entities(cond)
                Script._find_referenced_entities(referenced, step[CONF_THEN])
                if CONF_ELSE in step:
                    Script._find_referenced_entities(referenced, step[CONF_ELSE])

            elif action == cv.SCRIPT_ACTION_REPEAT:
                for cond in step[CONF_REPEAT].get(CONF_WHILE, []):
                    referenced |= condition.async_extract_entities(cond)
                for cond in step[CONF_REPEAT].get(CONF_UNTIL, []):
                    referenced |= condition.async_extract_entities(cond)
                Script._find_referenced_entities(
                    referenced, step[CONF_REPEAT][CONF_SEQUENCE]
                )

            elif action == cv.SCRIPT_ACTION_PARALLEL:
                for script in step[CONF_PARALLEL]:
                    Script._find_referenced_entities(referenced, script[CONF_SEQUENCE])

            elif action == cv.SCRIPT_ACTION_SEQUENCE:
                Script._find_referenced_entities(referenced, step[CONF_SEQUENCE])

    def run(
        self, variables: _VarsType | None = None, context: Context | None = None
    ) -> None:
        """Run script."""
        asyncio.run_coroutine_threadsafe(
            self.async_run(variables, context), self._hass.loop
        ).result()

    async def async_run(
        self,
        run_variables: _VarsType | None = None,
        context: Context | None = None,
        started_action: Callable[..., Any] | None = None,
    ) -> ScriptRunResult | None:
        """Run script."""
        if self._unloaded:
            raise RuntimeError(
                f"Cannot run script '{self.name}' after it has been unloaded"
            )
        if DATA_NEW_SCRIPT_RUNS_NOT_ALLOWED in self._hass.data:
            self._log("Home Assistant is shutting down, starting script blocked")
            return None
        # The fences above rely on there being no await between these checks
        # and the _runs.append below, so that setting either flag is
        # sufficient to block new runs from being added.

        if context is None:
            self._log(
                "Running script requires passing in a context", level=logging.WARNING
            )
            context = Context()

        # Prevent spawning new script runs if not allowed by script mode
        if self.is_running:
            if self.script_mode == SCRIPT_MODE_SINGLE:
                if self._max_exceeded != "SILENT":
                    self._log("Already running", level=LOGSEVERITY[self._max_exceeded])
                script_execution_set("failed_single")
                return None
            if self.script_mode != SCRIPT_MODE_RESTART and self.runs == self.max_runs:
                if self._max_exceeded != "SILENT":
                    self._log(
                        "Maximum number of runs exceeded",
                        level=LOGSEVERITY[self._max_exceeded],
                    )
                script_execution_set("failed_max_runs")
                return None

        # If this is a top level Script then make a copy of the variables in case they
        # are read-only, but more importantly, so as not to leak any variables created
        # during the run back to the caller.
        if self.top_level:
            if self.variables:
                try:
                    run_variables = self.variables.async_render(
                        self._hass,
                        run_variables,
                    )
                except exceptions.TemplateError as err:
                    self._log("Error rendering variables: %s", err, level=logging.ERROR)
                    raise

            variables = ScriptRunVariables.create_top_level(run_variables)
            variables["context"] = context
        else:
            # This is not the top level script, run_variables
            # is an instance of ScriptRunVariables
            variables = cast(ScriptRunVariables, run_variables)

        # Prevent non-allowed recursive calls which will cause deadlocks when we try to
        # stop (restart) or wait for (queued) our own script run.
        script_stack = script_stack_cv.get()
        if (
            self.script_mode in (SCRIPT_MODE_RESTART, SCRIPT_MODE_QUEUED)
            and script_stack is not None
            and self.unique_id in script_stack
        ):
            script_execution_set("disallowed_recursion_detected")
            formatted_stack = [
                f"- {name_id.partition('-')[0]}" for name_id in script_stack
            ]
            self._log(
                "Disallowed recursion detected, "
                f"{script_stack[-1].partition('-')[0]} tried to start "
                f"{self.domain}.{self.name} which is already running "
                "in the current execution path; "
                "Traceback (most recent call last):\n"
                f"{'\n'.join(formatted_stack)}",
                level=logging.WARNING,
            )
            return None

        if self.script_mode != SCRIPT_MODE_QUEUED:
            cls = _ScriptRun
        else:
            cls = _QueuedScriptRun
        run = cls(self._hass, self, variables, context, self._log_exceptions)
        has_existing_runs = bool(self._runs)
        self._runs.append(run)
        if self.script_mode == SCRIPT_MODE_RESTART and has_existing_runs:
            # When script mode is SCRIPT_MODE_RESTART, first add the new run and then
            # stop any other runs. If we stop other runs first, self.is_running will
            # return false after the other script runs were stopped until our task
            # resumes running. Its important that we check if there are existing
            # runs before sleeping as otherwise if two runs are started at the exact
            # same time they will cancel each other out.
            self._log("Restarting")
            await self.async_stop(update_state=False, spare=run)

        if started_action:
            started_action()
        self.last_triggered = utcnow()
        self._changed()

        try:
            return await asyncio.shield(create_eager_task(run.async_run()))
        except asyncio.CancelledError:
            await run.async_stop()
            self._changed()
            raise

    async def _async_stop(
        self, aws: list[asyncio.Task[None]], update_state: bool
    ) -> None:
        await asyncio.wait(aws)
        if update_state:
            self._changed()

    async def async_stop(
        self, update_state: bool = True, spare: _ScriptRun | None = None
    ) -> None:
        """Stop running script."""
        # Collect a list of script runs to stop. This must be done before calling
        # asyncio.shield as asyncio.shield yields to the event loop, which would cause
        # us to wait for script runs added after the call to async_stop.
        aws = [
            create_eager_task(run.async_stop()) for run in self._runs if run != spare
        ]
        if not aws:
            return
        await asyncio.shield(create_eager_task(self._async_stop(aws, update_state)))

    async def async_unload(self) -> None:
        """Unload the script, stopping any in-flight runs first.

        Blocks new runs immediately, stops any in-flight runs, then cleans
        up all resources.
        """
        if self._unloaded:
            return
        # Set the flag before stopping so async_run rejects new runs.
        self._unloaded = True
        await self.async_stop()
        self._async_unload()

    def _async_unload(self) -> None:
        """Unload the script, cleaning up all resources.

        Unloads cached conditions, and recursively unloads sub-scripts.
        The script must not be running when this is called; sub-scripts
        are guaranteed to not be running if the parent is not running.
        """
        if self._runs:
            raise RuntimeError(
                f"Cannot unload script '{self.name}' while it is running"
            )
        self._unloaded = True

        # Remove from global script registry
        if self.top_level:
            del self._hass.data[DATA_SCRIPTS][id(self)]

        for cond in self._condition_cache.values():
            cond.async_unload()
        self._condition_cache.clear()

        for sub_script in self._repeat_script.values():
            sub_script._async_unload()  # noqa: SLF001
        self._repeat_script.clear()

        # Conditions in _choose_data and _if_data are the same objects as in
        # _condition_cache, so they're already unloaded above. Only unload scripts.
        for choose_data in self._choose_data.values():
            for _conditions, _enabled, sub_script in choose_data["choices"]:
                sub_script._async_unload()  # noqa: SLF001
            if choose_data["default"] is not None:
                choose_data["default"]._async_unload()  # noqa: SLF001
        self._choose_data.clear()

        for if_data in self._if_data.values():
            if_data["if_then"]._async_unload()  # noqa: SLF001
            if if_data["if_else"] is not None:
                if_data["if_else"]._async_unload()  # noqa: SLF001
        self._if_data.clear()

        for wait_data in self._wait_branch_data.values():
            if wait_data["on_complete"] is not None:
                wait_data["on_complete"]._async_unload()  # noqa: SLF001
            if wait_data["on_timeout"] is not None:
                wait_data["on_timeout"]._async_unload()  # noqa: SLF001
        self._wait_branch_data.clear()

        for scripts in self._parallel_scripts.values():
            for sub_script in scripts:
                sub_script._async_unload()  # noqa: SLF001
        self._parallel_scripts.clear()

        for sub_script in self._sequence_scripts.values():
            sub_script._async_unload()  # noqa: SLF001
        self._sequence_scripts.clear()

    async def _async_get_condition(
        self, config: ConfigType, *, cache_key: int | None = None
    ) -> ConditionChecker:
        if cache_key is None:
            cache_key = id(config)
        if not (cond := self._condition_cache.get(cache_key)):
            cond = await condition.async_from_config(self._hass, config)
            self._condition_cache[cache_key] = cond
        return cond

    def _prep_repeat_script(self, step: int) -> Script:
        action = self.sequence[step]
        step_name = action.get(CONF_ALIAS, f"Repeat at step {step + 1}")
        sub_script = Script(
            self._hass,
            action[CONF_REPEAT][CONF_SEQUENCE],
            f"{self.name}: {step_name}",
            self.domain,
            running_description=self.running_description,
            script_mode=SCRIPT_MODE_PARALLEL,
            max_runs=self.max_runs,
            logger=self._logger,
            top_level=False,
        )
        sub_script.change_listener = partial(self._chain_change_listener, sub_script)
        return sub_script

    def _get_repeat_script(self, step: int) -> Script:
        if not (sub_script := self._repeat_script.get(step)):
            sub_script = self._prep_repeat_script(step)
            self._repeat_script[step] = sub_script
        return sub_script

    async def _async_prep_choose_data(self, step: int) -> _ChooseData:
        action = self.sequence[step]
        step_name = action.get(CONF_ALIAS, f"Choose at step {step + 1}")
        choices = []
        for idx, choice in enumerate(action[CONF_CHOOSE], start=1):
            conditions = [
                await self._async_get_condition(config)
                for config in choice.get(CONF_CONDITIONS, [])
            ]
            choice_name = choice.get(CONF_ALIAS, f"choice {idx}")
            sub_script = Script(
                self._hass,
                choice[CONF_SEQUENCE],
                f"{self.name}: {step_name}: {choice_name}",
                self.domain,
                running_description=self.running_description,
                script_mode=SCRIPT_MODE_PARALLEL,
                max_runs=self.max_runs,
                logger=self._logger,
                top_level=False,
            )
            sub_script.change_listener = partial(
                self._chain_change_listener, sub_script
            )
            choices.append((conditions, choice.get(CONF_ENABLED, True), sub_script))

        default_script: Script | None
        if CONF_DEFAULT in action:
            default_script = Script(
                self._hass,
                action[CONF_DEFAULT],
                f"{self.name}: {step_name}: default",
                self.domain,
                running_description=self.running_description,
                script_mode=SCRIPT_MODE_PARALLEL,
                max_runs=self.max_runs,
                logger=self._logger,
                top_level=False,
            )
            default_script.change_listener = partial(
                self._chain_change_listener, default_script
            )
        else:
            default_script = None

        return {"choices": choices, "default": default_script}

    async def _async_get_choose_data(self, step: int) -> _ChooseData:
        if not (choose_data := self._choose_data.get(step)):
            choose_data = await self._async_prep_choose_data(step)
            self._choose_data[step] = choose_data
        return choose_data

    async def _async_prep_if_data(self, step: int) -> _IfData:
        """Prepare data for an if statement."""
        action = self.sequence[step]
        step_name = action.get(CONF_ALIAS, f"If at step {step + 1}")

        conditions = [
            await self._async_get_condition(config) for config in action[CONF_IF]
        ]

        then_script = Script(
            self._hass,
            action[CONF_THEN],
            f"{self.name}: {step_name}",
            self.domain,
            running_description=self.running_description,
            script_mode=SCRIPT_MODE_PARALLEL,
            max_runs=self.max_runs,
            logger=self._logger,
            top_level=False,
        )
        then_script.change_listener = partial(self._chain_change_listener, then_script)

        if CONF_ELSE in action:
            else_script = Script(
                self._hass,
                action[CONF_ELSE],
                f"{self.name}: {step_name}",
                self.domain,
                running_description=self.running_description,
                script_mode=SCRIPT_MODE_PARALLEL,
                max_runs=self.max_runs,
                logger=self._logger,
                top_level=False,
            )
            else_script.change_listener = partial(
                self._chain_change_listener, else_script
            )
        else:
            else_script = None

        return _IfData(
            if_conditions=conditions,
            if_then=then_script,
            if_else=else_script,
        )

    async def _async_get_if_data(self, step: int) -> _IfData:
        if not (if_data := self._if_data.get(step)):
            if_data = await self._async_prep_if_data(step)
            self._if_data[step] = if_data
        return if_data

    async def _async_prep_wait_branch_data(self, step: int) -> _WaitBranchData:
        """Prepare the on_complete and on_timeout scripts of a wait."""
        action = self.sequence[step]
        default_name = (
            "Wait for trigger"
            if cv.determine_script_action(action) == cv.SCRIPT_ACTION_WAIT_FOR_TRIGGER
            else "Wait template"
        )
        step_name = action.get(CONF_ALIAS, f"{default_name} at step {step + 1}")

        def prep_branch(branch: str) -> Script | None:
            if branch not in action:
                return None
            sub_script = Script(
                self._hass,
                action[branch],
                f"{self.name}: {step_name}: {branch}",
                self.domain,
                running_description=self.running_description,
                script_mode=SCRIPT_MODE_PARALLEL,
                max_runs=self.max_runs,
                logger=self._logger,
                top_level=False,
            )
            sub_script.change_listener = partial(
                self._chain_change_listener, sub_script
            )
            return sub_script

        return _WaitBranchData(
            on_complete=prep_branch(CONF_ON_COMPLETE),
            on_timeout=prep_branch(CONF_ON_TIMEOUT),
        )

    async def _async_get_wait_branch_data(self, step: int) -> _WaitBranchData:
        if not (wait_data := self._wait_branch_data.get(step)):
            wait_data = await self._async_prep_wait_branch_data(step)
            self._wait_branch_data[step] = wait_data
        return wait_data

    async def _async_prep_parallel_scripts(self, step: int) -> list[Script]:
        action = self.sequence[step]
        step_name = action.get(CONF_ALIAS, f"Parallel action at step {step + 1}")
        parallel_scripts: list[Script] = []
        for idx, parallel_script in enumerate(action[CONF_PARALLEL], start=1):
            parallel_name = parallel_script.get(CONF_ALIAS, f"parallel {idx}")
            parallel_script = Script(
                self._hass,
                parallel_script[CONF_SEQUENCE],
                f"{self.name}: {step_name}: {parallel_name}",
                self.domain,
                running_description=self.running_description,
                script_mode=SCRIPT_MODE_PARALLEL,
                max_runs=self.max_runs,
                logger=self._logger,
                top_level=False,
                enabled=parallel_script.get(CONF_ENABLED, True),
            )
            parallel_script.change_listener = partial(
                self._chain_change_listener, parallel_script
            )
            parallel_scripts.append(parallel_script)

        return parallel_scripts

    async def _async_get_parallel_scripts(self, step: int) -> list[Script]:
        if not (parallel_scripts := self._parallel_scripts.get(step)):
            parallel_scripts = await self._async_prep_parallel_scripts(step)
            self._parallel_scripts[step] = parallel_scripts
        return parallel_scripts

    async def _async_prep_sequence_script(self, step: int) -> Script:
        """Prepare a sequence script."""
        action = self.sequence[step]
        step_name = action.get(CONF_ALIAS, f"Sequence action at step {step + 1}")

        sequence_script = Script(
            self._hass,
            action[CONF_SEQUENCE],
            f"{self.name}: {step_name}",
            self.domain,
            running_description=self.running_description,
            script_mode=SCRIPT_MODE_PARALLEL,
            max_runs=self.max_runs,
            logger=self._logger,
            top_level=False,
        )
        sequence_script.change_listener = partial(
            self._chain_change_listener, sequence_script
        )

        return sequence_script

    async def _async_get_sequence_script(self, step: int) -> Script:
        """Get a (cached) sequence script."""
        if not (sequence_script := self._sequence_scripts.get(step)):
            sequence_script = await self._async_prep_sequence_script(step)
            self._sequence_scripts[step] = sequence_script
        return sequence_script

    def _log(
        self, msg: str, *args: Any, level: int = logging.INFO, **kwargs: Any
    ) -> None:
        msg = f"%s: {msg}"
        args = (self.name, *args)

        if level == _LOG_EXCEPTION:
            self._logger.exception(msg, *args, **kwargs)
        else:
            self._logger.log(level, msg, *args, **kwargs)


@callback
def breakpoint_clear(
    hass: HomeAssistant, key: str, run_id: str | None, node: str
) -> None:
    """Clear a breakpoint."""
    run_id = run_id or RUN_ID_ANY
    breakpoints = hass.data[DATA_SCRIPT_BREAKPOINTS]
    if key not in breakpoints or run_id not in breakpoints[key]:
        return
    breakpoints[key][run_id].discard(node)


@callback
def breakpoint_clear_all(hass: HomeAssistant) -> None:
    """Clear all breakpoints."""
    hass.data[DATA_SCRIPT_BREAKPOINTS] = {}


@callback
def breakpoint_set(
    hass: HomeAssistant, key: str, run_id: str | None, node: str
) -> None:
    """Set a breakpoint."""
    run_id = run_id or RUN_ID_ANY
    breakpoints = hass.data[DATA_SCRIPT_BREAKPOINTS]
    if key not in breakpoints:
        breakpoints[key] = {}
    if run_id not in breakpoints[key]:
        breakpoints[key][run_id] = set()
    breakpoints[key][run_id].add(node)


@callback
def breakpoint_list(hass: HomeAssistant) -> list[dict[str, Any]]:
    """List breakpoints."""
    breakpoints = hass.data[DATA_SCRIPT_BREAKPOINTS]

    return [
        {"key": key, "run_id": run_id, "node": node}
        for key in breakpoints
        for run_id in breakpoints[key]
        for node in breakpoints[key][run_id]
    ]


@callback
def debug_continue(hass: HomeAssistant, key: str, run_id: str) -> None:
    """Continue execution of a halted script."""
    # Clear any wildcard breakpoint
    breakpoint_clear(hass, key, run_id, NODE_ANY)

    signal = SCRIPT_DEBUG_CONTINUE_STOP.format(key, run_id)
    async_dispatcher_send_internal(hass, signal, "continue")


@callback
def debug_step(hass: HomeAssistant, key: str, run_id: str) -> None:
    """Single step a halted script."""
    # Set a wildcard breakpoint
    breakpoint_set(hass, key, run_id, NODE_ANY)

    signal = SCRIPT_DEBUG_CONTINUE_STOP.format(key, run_id)
    async_dispatcher_send_internal(hass, signal, "continue")


@callback
def debug_stop(hass: HomeAssistant, key: str, run_id: str) -> None:
    """Stop execution of a running or halted script."""
    signal = SCRIPT_DEBUG_CONTINUE_STOP.format(key, run_id)
    async_dispatcher_send_internal(hass, signal, "stop")
