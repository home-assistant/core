"""Proxy :class:`ConfigFlow` that forwards every step to a sandbox runtime."""

import asyncio
import logging
from typing import TYPE_CHECKING, Any, cast, override

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType

from ._proto import sandbox_pb2 as pb
from .channel import ChannelClosedError, ChannelRemoteError
from .const import DATA_SANDBOX
from .manager import SandboxError, SandboxManager
from .messages import (
    MSG_FLOW_ABORT,
    MSG_FLOW_INIT,
    MSG_FLOW_STEP,
    decode_json,
    decode_json_dict,
    encode_json,
    entry_to_setup_proto,
    to_jsonable,
)
from .schema_bridge import reconstruct_schema

if TYPE_CHECKING:
    from .bridge import SandboxBridge

_LOGGER = logging.getLogger(__name__)

# Holds fire-and-forget abort tasks alive long enough to complete; the
# framework's ``async_remove`` is synchronous so we can't await them inline.
_BACKGROUND_ABORTS: set = set()


class SandboxProxyFlow:
    """A flow handler that forwards each step to a sandbox runtime."""

    # Marker so other code (e.g. tests) can spot a proxy without isinstance
    # importing the sandbox package eagerly.
    _is_sandbox_proxy = True

    # Replaced by the versions of the integration when it creates an entry
    VERSION = 1
    MINOR_VERSION = 1

    def __init__(
        self,
        *,
        sandbox_group: str,
        manager: SandboxManager,
        handler_key: str,
        subentry_type: str | None = None,
    ) -> None:
        """Initialise the proxy flow."""
        super().__init__()
        self._sandbox_group = sandbox_group
        self._manager = manager
        self._handler_key = handler_key
        self._remote_subentry_type = subentry_type
        self._sandbox_flow_id: str | None = None
        self._terminated: bool = False
        self._worker_lost = False
        # The worker reports a running progress step by itself. Main answers from
        # the newest report, so it never runs the integration's step twice.
        self._progress_result: pb.FlowResult | None = None
        self._progress_task: asyncio.Task[Any] | None = None
        self._progress_changed = asyncio.Event()
        self._remote_result: pb.FlowResult | None = None
        # Translate menu dispatch into navigation on the existing worker flow.
        self._awaiting_menu_selection: bool = False

    @property
    def sandbox_group(self) -> str:
        """The sandbox group this in-progress flow forwards to."""
        return self._sandbox_group

    @override
    def __getattribute__(self, name: str) -> Any:
        """Catch every ``async_step_*`` access and forward to the sandbox."""
        if name.startswith("async_step_"):
            step_id = name[len("async_step_") :]
            forward = object.__getattribute__(self, "_forward_step")

            async def _step(
                user_input: dict[str, Any] | None = None,
            ) -> ConfigFlowResult:
                return await forward(step_id, user_input)

            _step.__name__ = name
            return _step
        return object.__getattribute__(self, name)

    async def _forward_step(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        if self.cur_step and self.cur_step["type"] is FlowResultType.SHOW_PROGRESS:
            return self._continue_progress(step_id)
        if self._worker_lost:
            return self.async_abort(reason="sandbox_unavailable")
        if self._terminated:
            return self.async_abort(reason="sandbox_flow_terminated")

        try:
            sandbox = await self._manager.ensure_started(self._sandbox_group)
        except SandboxError as err:
            _LOGGER.warning("Cannot run %s flow: %s", self._handler_key, err)
            self._terminated = True
            return self.async_abort(reason="sandbox_unavailable")
        channel = sandbox.channel
        if channel is None:  # pragma: no cover - manager guarantees this
            return self.async_abort(reason="sandbox_unavailable")

        try:
            if self._sandbox_flow_id is None:
                # Discovery and reauth flows need their initial payload on the first step.
                request = pb.FlowInit(
                    handler=self._handler_key,
                    context=encode_json(to_jsonable(dict(self.context))),
                    main_flow_id=self.flow_id,
                )
                if self._remote_subentry_type is not None:
                    request.subentry_type = self._remote_subentry_type
                request.options_flow = isinstance(self, SandboxOptionsFlowProxy)
                if user_input is not None:
                    request.data = encode_json(to_jsonable(user_input))
                if (entry := await self._async_prepare_entry(request)) is not None and (
                    (subentry_id := self.context.get("subentry_id")) is not None
                    and (bridge := self._bridge) is not None
                ):
                    request.context = encode_json(
                        to_jsonable(dict(self.context))
                        | {
                            "subentry_id": bridge.entry_sync.remote_subentry_id(
                                entry.entry_id, subentry_id
                            )
                        }
                    )
                result = await channel.call(MSG_FLOW_INIT, request)
                self._sandbox_flow_id = (
                    result.flow_id if result.HasField("flow_id") else None
                )
            else:
                step = pb.FlowStep(flow_id=self._sandbox_flow_id)
                await self._async_prepare_entry(step)
                if self._awaiting_menu_selection:
                    # Menu choices continue the current step instead of starting a new one.
                    self._awaiting_menu_selection = False
                    step.user_input = encode_json({"next_step_id": step_id})
                elif user_input is not None:
                    step.user_input = encode_json(user_input)
                result = await channel.call(MSG_FLOW_STEP, step)
        except ChannelClosedError:
            self._terminated = True
            _LOGGER.warning(
                "Sandbox %r channel closed mid-flow; aborting %s flow",
                self._sandbox_group,
                self._handler_key,
            )
            return self.async_abort(reason="sandbox_unavailable")
        except ChannelRemoteError as err:
            _LOGGER.warning(
                "Sandbox %r raised %s on %s step %s: %s",
                self._sandbox_group,
                err.error_type or "error",
                self._handler_key,
                step_id,
                err,
            )
            return self.async_abort(reason="sandbox_flow_error")
        except (TypeError, ValueError) as err:
            # Backstop: an unmapped payload type slipped past ``to_jsonable``
            # and ``encode_json`` rejected it (orjson raises a TypeError
            # subclass). Abort cleanly rather than let the marshalling
            # exception crash the flow unhandled.
            _LOGGER.warning(
                "Sandbox %r could not marshal %s step %s payload: %s; aborting",
                self._sandbox_group,
                self._handler_key,
                step_id,
                err,
            )
            return self.async_abort(reason="sandbox_flow_error")

        await self._apply_remote_context(result)
        return self._adapt_result(result, step_id)

    @callback
    def async_remote_update(self, msg: pb.FlowUpdate) -> None:
        """Handle a change that the worker reports outside of a step."""
        if msg.HasField("progress"):
            self.async_update_progress(msg.progress)
        if not msg.HasField("result"):
            return
        self._remote_result = msg.result
        self._progress_changed.set()
        if self._apply_card_context(msg.result) and self.cur_step:
            self.async_notify_flow_changed()

    @callback
    def async_worker_lost(self) -> None:
        """End the flow the next time it is used, because its worker is gone."""
        self._worker_lost = True
        self._terminated = True
        self._progress_changed.set()

    def _continue_progress(self, step_id: str) -> ConfigFlowResult:
        """Return the state of a progress step that runs in the worker."""
        if self._worker_lost:
            # A progress step cannot abort the flow directly.
            return self.async_show_progress_done(next_step_id="worker_lost")
        result = self._progress_result
        if TYPE_CHECKING:
            assert result is not None
        if (
            self._remote_result is not None
            and self._remote_result.revision > result.revision
        ):
            result = self._remote_result
        return self._adapt_result(result, step_id)

    def _show_progress(self, result: pb.FlowResult, step_id: str) -> ConfigFlowResult:
        """Show a progress step until the worker reports a change."""
        self._progress_result = result
        if self._progress_task is None or self._progress_task.done():
            self._progress_changed = asyncio.Event()
            if self._worker_lost or (
                self._remote_result is not None
                and self._remote_result.revision > result.revision
            ):
                self._progress_changed.set()
            self._progress_task = self.hass.async_create_background_task(
                self._progress_changed.wait(), f"sandbox flow progress {self.flow_id}"
            )
        return self.async_show_progress(
            step_id=result.step_id if result.HasField("step_id") else step_id,
            progress_action=result.progress_action,
            description_placeholders=decode_json_dict(result.description_placeholders)
            if result.HasField("description_placeholders")
            else None,
            progress_task=self._progress_task,
            translation_domain=result.translation_domain
            if result.HasField("translation_domain")
            else None,
        )

    @property
    def _bridge(self) -> SandboxBridge | None:
        """The live bridge to this flow's worker."""
        sandbox_data = self.hass.data.get(DATA_SANDBOX)
        if sandbox_data is None:
            return None
        return sandbox_data.bridges.get(self._sandbox_group)

    @property
    def _target_entry_id(self) -> str | None:
        """The ID of the entry this flow works on, if any."""
        return self.context.get("entry_id")

    async def _async_prepare_entry(
        self, request: pb.FlowInit | pb.FlowStep
    ) -> ConfigEntry | None:
        """Attach the main-owned entry so worker flows can resolve it."""
        if (entry_id := self._target_entry_id) is None or (
            entry := self.hass.config_entries.async_get_entry(entry_id)
        ) is None:
            return None
        request.entry.CopyFrom(entry_to_setup_proto(entry))
        if (bridge := self._bridge) is not None:
            await bridge.entry_sync.flush(entry.entry_id)
            bridge.entry_sync.async_prepare_setup(entry, request.entry)
        return entry

    async def _apply_remote_context(self, result: pb.FlowResult) -> None:
        """Mirror the context that core and the frontend use onto our own flow."""
        if not isinstance(self, ConfigFlow) or not result.HasField("context"):
            return
        self._apply_card_context(result)
        remote = decode_json_dict(result.context)
        if "unique_id" not in remote:
            return
        unique_id = remote["unique_id"]
        if self.context.get("unique_id") == unique_id:
            return
        # ``async_set_unique_id`` raises ``AbortFlow("already_in_progress")``
        # if another flow for the same handler already has this unique
        # id; that's exactly the duplicate-rejection signal we want.
        await self.async_set_unique_id(unique_id)

    @callback
    def _apply_card_context(self, result: pb.FlowResult) -> bool:
        """Mirror what the discovery card shows and return whether it changed."""
        if not isinstance(self, ConfigFlow) or not result.HasField("context"):
            return False
        remote = decode_json_dict(result.context)
        context = cast(dict[str, Any], self.context)
        changes: dict[str, Any] = {
            key: remote[key]
            for key in ("title_placeholders", "configuration_url")
            if key in remote and remote[key] != context.get(key)
        }
        context.update(changes)
        return bool(changes)

    def _adapt_result(self, result: pb.FlowResult, step_id: str) -> ConfigFlowResult:
        """Translate a sandbox-side ``FlowResult`` message into a main-side one."""
        result_type = FlowResultType(result.type)
        placeholders = (
            decode_json_dict(result.description_placeholders)
            if result.HasField("description_placeholders")
            else None
        )

        if result_type is FlowResultType.CREATE_ENTRY:
            entry_data = decode_json_dict(result.data)
            if self._remote_subentry_type is not None:
                self._terminated = True
                return self.async_create_entry(
                    title=result.title,
                    data=entry_data,
                    unique_id=result.unique_id
                    if result.HasField("unique_id")
                    else None,
                )
            if isinstance(self, SandboxOptionsFlowProxy):
                self._terminated = True
                self.automatic_reload = result.automatic_reload
                # Without data, core leaves the stored options alone.
                return self.async_create_entry(
                    title=result.title if result.HasField("title") else None,
                    data=decode_json(result.data),
                    description=(
                        result.description if result.HasField("description") else None
                    ),
                    description_placeholders=placeholders,
                )
            options = (
                decode_json_dict(result.options) if result.HasField("options") else None
            )
            self._terminated = True
            # Preserve the integration schema version to avoid a spurious migration.
            if result.HasField("version"):
                self.VERSION = result.version
            if result.HasField("minor_version"):
                self.MINOR_VERSION = result.minor_version
            create_result = self.async_create_entry(
                title=(result.title if result.HasField("title") else self._handler_key),
                data=entry_data,
                description=(
                    result.description if result.HasField("description") else None
                ),
                description_placeholders=placeholders,
                options=options,
                subentries=decode_json(result.subentries) or (),
            )
            # Set placement before config-entry setup consults the router.
            create_result["sandbox"] = self._sandbox_group
            return create_result

        if result_type is FlowResultType.ABORT:
            self._terminated = True
            return self.async_abort(
                reason=(
                    result.reason if result.HasField("reason") else "sandbox_aborted"
                ),
                translation_domain=result.translation_domain
                if result.HasField("translation_domain")
                else None,
                description_placeholders=placeholders,
            )

        if result_type is FlowResultType.FORM:
            data_schema = reconstruct_schema(decode_json(result.data_schema))
            if data_schema is None and result.has_data_schema:
                _LOGGER.debug(
                    "Sandbox %r returned a FORM with an unserialisable"
                    " data_schema; rendering schema-less",
                    self._sandbox_group,
                )
            errors = (
                decode_json_dict(result.errors) if result.HasField("errors") else None
            )
            return self.async_show_form(
                step_id=result.step_id if result.HasField("step_id") else step_id,
                data_schema=data_schema,
                errors=errors or None,
                description_placeholders=placeholders,
                last_step=result.last_step if result.HasField("last_step") else None,
            )

        if result_type is FlowResultType.MENU:
            menu_options = _reconstruct_menu_options(
                decode_json(result.menu_options) or []
            )
            # The framework will dispatch ``async_step_<chosen>`` for the
            # option the user picks; mark that the next forwarded step is a
            # menu navigation choice (see ``_forward_step``).
            self._awaiting_menu_selection = True
            return self.async_show_menu(
                step_id=result.step_id if result.HasField("step_id") else step_id,
                menu_options=menu_options,
                sort=result.sort if result.HasField("sort") else False,
                description_placeholders=placeholders,
            )

        if result_type is FlowResultType.SHOW_PROGRESS:
            return self._show_progress(result, step_id)

        if result_type is FlowResultType.SHOW_PROGRESS_DONE:
            return self.async_show_progress_done(next_step_id=result.step_id)

        # Leave the flow abortable so unsupported results cannot strand its unique ID.
        _LOGGER.warning(
            "Sandbox %r returned unsupported flow result type %s for %s; aborting",
            self._sandbox_group,
            result_type,
            self._handler_key,
        )
        return self.async_abort(reason="sandbox_unsupported_result_type")

    def async_remove(self) -> None:
        """Tell the sandbox to drop its flow when the framework discards us."""
        if self._sandbox_flow_id is None or self._terminated:
            return
        sandbox = self._manager.get(self._sandbox_group)
        channel = sandbox.channel if sandbox is not None else None
        if channel is None:
            return
        # async_remove is a sync framework callback, but we're inside a
        # running HA loop — schedule the abort and move on.
        flow_id = self._sandbox_flow_id
        self._terminated = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Called outside an event loop (teardown path); nothing useful
            # we can do — the sandbox's flow will GC when the process dies.
            return
        task = loop.create_task(
            _safe_abort(channel, flow_id, self._sandbox_group, self._handler_key)
        )
        _BACKGROUND_ABORTS.add(task)
        task.add_done_callback(_BACKGROUND_ABORTS.discard)


class SandboxFlowProxy(SandboxProxyFlow, ConfigFlow):
    """Forward a config-entry flow to its worker."""


class SandboxSubentryFlowProxy(SandboxProxyFlow, ConfigSubentryFlow):
    """Forward a subentry flow while main owns the resulting subentry."""

    @property
    @override
    def _target_entry_id(self) -> str:
        return self.handler[0]


class SandboxOptionsFlowProxy(SandboxProxyFlow, OptionsFlowWithReload):
    """Forward an options flow while main saves the options and reloads."""

    @property
    @override
    def _target_entry_id(self) -> str:
        return self.handler


def _reconstruct_menu_options(items: list[Any]) -> list[str] | dict[str, str]:
    """Rebuild MENU ``menu_options`` from the wire list."""
    if items and all(isinstance(item, list) and len(item) == 2 for item in items):
        return {str(item[0]): str(item[1]) for item in items}
    return [str(item) for item in items]


async def _safe_abort(channel: Any, flow_id: str, group: str, handler: str) -> None:
    """Fire ``flow_abort`` on the sandbox and swallow errors."""
    try:
        await channel.call(MSG_FLOW_ABORT, pb.FlowAbort(flow_id=flow_id))
    except (ChannelClosedError, ChannelRemoteError) as err:
        _LOGGER.debug("Sandbox %r flow_abort for %s failed: %s", group, handler, err)


__all__ = [
    "SandboxFlowProxy",
    "SandboxOptionsFlowProxy",
    "SandboxProxyFlow",
    "SandboxSubentryFlowProxy",
]
