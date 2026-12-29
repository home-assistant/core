"""Main-side :class:`ConfigEntryRouter` implementation."""

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowContext
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.translation import async_invalidate_translations
from homeassistant.loader import async_get_integration

from ._proto import sandbox_pb2 as pb
from .channel import ChannelClosedError, ChannelRemoteError
from .classifier import GROUP_BUILT_IN, GROUP_CUSTOM, MAIN, SandboxAssignment, classify
from .manager import SandboxError, SandboxManager
from .messages import (
    MSG_DEVICE_REMOVE,
    MSG_DIAGNOSTICS,
    MSG_ENTRY_REMOVE,
    MSG_ENTRY_SETUP,
    MSG_ENTRY_UNLOAD,
    core_config_to_proto,
    decode_json,
    decode_json_dict,
    device_entry_to_proto,
    entry_to_setup_proto,
)
from .proxy_flow import (
    SandboxFlowProxy,
    SandboxOptionsFlowProxy,
    SandboxSubentryFlowProxy,
)
from .service_forwarder import translate_remote_error
from .sources import SandboxSourceError, async_resolve_integration_source

if TYPE_CHECKING:
    from . import SandboxData

_LOGGER = logging.getLogger(__name__)

# Core holds the entry's lock and does not save a deletion while it waits for these.
CLEANUP_TIMEOUT = 60


class SandboxFlowRouter:
    """Route config flows and entry setup to sandbox processes."""

    def __init__(
        self,
        hass: HomeAssistant,
        manager: SandboxManager,
        *,
        data: SandboxData | None = None,
        domains: frozenset[str] | None = None,
    ) -> None:
        """Initialise the router with the active sandbox manager."""
        self._hass = hass
        self._manager = manager
        self._data = data
        self._domains = domains
        self._diagnostics: dict[str, tuple[bool, bool, list[str]]] = {}

    def is_remote_domain(self, domain: str) -> bool:
        """Return if the integration's code must not run on main."""
        return self._domains is not None and domain in self._domains

    async def async_setup_component(self, domain: str) -> bool | None:
        """Set up only config entries for selected domains, without running YAML setup."""
        if self._domains is None or domain not in self._domains:
            return None
        self._hass.config.components.add(domain)
        await asyncio.gather(
            *(
                entry.async_setup_locked(self._hass)
                for entry in self._hass.config_entries.async_entries(
                    domain, include_ignore=False, include_disabled=False
                )
            )
        )
        return True

    async def async_create_flow(
        self,
        handler_key: str,
        *,
        context: ConfigFlowContext,
        data: Any,
    ) -> ConfigFlow | None:
        """Return a :class:`SandboxFlowProxy` if the integration is sandboxed."""
        assignment = await self._assignment_for_new_flow(handler_key)
        if assignment.is_main:
            return None
        assert assignment.group is not None
        return SandboxFlowProxy(
            sandbox_group=assignment.group,
            manager=self._manager,
            handler_key=handler_key,
        )

    async def async_create_subentry_flow(
        self, entry: ConfigEntry, subentry_type: str
    ) -> SandboxSubentryFlowProxy | None:
        """Run subentry flows beside the integration's live Python objects."""
        if entry.sandbox is None:
            return None
        return SandboxSubentryFlowProxy(
            sandbox_group=entry.sandbox,
            manager=self._manager,
            handler_key=entry.domain,
            subentry_type=subentry_type,
        )

    async def async_create_options_flow(
        self, entry: ConfigEntry
    ) -> SandboxOptionsFlowProxy | None:
        """Run options flows beside the integration's live Python objects."""
        if entry.sandbox is None:
            return None
        return SandboxOptionsFlowProxy(
            sandbox_group=entry.sandbox,
            manager=self._manager,
            handler_key=entry.domain,
        )

    async def async_setup_entry(self, entry: ConfigEntry) -> bool | None:
        """Hand a sandboxed entry to the manager and run its setup remotely."""
        if self._domains is not None:
            if entry.domain not in self._domains:
                return None
            # Own-domain proxy registration must not re-enter this entry's setup lock.
            self._hass.config.components.add(entry.domain)
        group = entry.sandbox
        if group is None and self._domains is None:
            return None
        if entry.supports_unload is None:
            # Offer a reload even if the worker fails before it reports capabilities.
            object.__setattr__(entry, "supports_unload", True)
        try:
            if group is None:
                assignment = await self._assignment_for_new_flow(entry.domain)
                group = assignment.group
                assert group is not None
                await self._hass.config_entries.async_set_sandbox(entry, group)
            sandbox = await self._manager.ensure_started(group)
        except Exception as err:
            raise ConfigEntryError("Sandbox failed to start") from err

        channel = sandbox.channel
        if channel is None:
            raise ConfigEntryError("Sandbox channel down")

        try:
            payload = await _entry_setup_payload(self._hass, entry)
        except SandboxSourceError as err:
            raise ConfigEntryError(str(err)) from err
        if (
            self._data is not None
            and (bridge := self._data.bridges.get(group)) is not None
        ):
            bridge.async_prepare_entry(entry, payload)
        try:
            result = await channel.call(MSG_ENTRY_SETUP, payload)
        except ChannelClosedError as err:
            # The entry may have crashed the worker, so do not retry it automatically.
            raise ConfigEntryError(
                "Sandbox channel closed during setup; reload to retry"
            ) from err
        except ChannelRemoteError as err:
            raise ConfigEntryError(
                f"Sandbox raised {err.error_type or 'error'}: {err.error}"
            ) from err

        if result.HasField("capabilities"):
            _apply_capabilities(entry, result.capabilities)
            self._diagnostics[entry.domain] = (
                result.capabilities.entry_diagnostics,
                result.capabilities.device_diagnostics,
                list(result.capabilities.issue_keys_to_redact),
            )
        if not result.ok:
            raise _setup_error(result)

        return True

    async def async_unload_entry(self, entry: ConfigEntry) -> bool | None:
        """Push the unload back to the sandbox if the entry is sandboxed."""
        group = entry.sandbox
        if group is None:
            return None
        # A reload re-fetches the integration code (possibly at a new commit
        # ref) and re-runs setup, so its translation strings may have changed.
        # Drop the cached strings; the next frontend fetch re-pulls them.
        async_invalidate_translations(self._hass, {entry.domain})
        # Startup never unloads, so only a reload gives a failed worker another try.
        self._manager.async_reset_failed(group)
        sandbox = self._manager.get(group)
        if sandbox is None or sandbox.channel is None:
            # Release local platforms even when the worker cannot acknowledge unload.
            await self._async_unload_main_side(group, entry)
            return True
        try:
            result = await sandbox.channel.call(
                MSG_ENTRY_UNLOAD,
                pb.EntryUnload(entry_id=entry.entry_id),
                timeout=CLEANUP_TIMEOUT,
            )
        except TimeoutError as err:
            raise ConfigEntryError("Sandbox did not finish the unload in time") from err
        except ChannelClosedError:
            # The channel died mid-unload — same as "down": the process is
            # effectively gone, so clean up the main side anyway rather than
            # leaking the platform.
            _LOGGER.warning(
                "Sandbox %r channel closed while unloading entry %s (%s);"
                " cleaning up main-side proxies",
                group,
                entry.title,
                entry.domain,
            )
            await self._async_unload_main_side(group, entry)
            return True
        except ChannelRemoteError as err:
            # A live sandbox refused the unload — the entry is still loaded
            # remotely, so leave the main-side proxies in place and report
            # the failure.
            raise ConfigEntryError(f"Sandbox refused to unload: {err.error}") from err
        if not result.ok:
            raise ConfigEntryError("Sandbox reported the unload failed")
        await self._async_unload_main_side(group, entry)
        return True

    async def async_remove_entry(self, entry: ConfigEntry) -> None:
        """Run the integration's cleanup for a deleted entry in its worker."""
        group = entry.sandbox
        assert group is not None
        # A failed unload leaves the proxies in place.
        await self._async_unload_main_side(group, entry)
        try:
            sandbox = await self._manager.ensure_started(group)
            request = pb.EntryRemove(
                entry=await _entry_setup_payload(self._hass, entry),
                siblings=[
                    entry_to_setup_proto(sibling)
                    for sibling in self._hass.config_entries.async_entries(entry.domain)
                    if sibling.sandbox == group
                ],
            )
            bridge = self._data.bridges.get(group) if self._data is not None else None
            if bridge is not None:
                bridge.async_prepare_entry(entry, request.entry)
                # Core has already dropped the entry from its registry.
                bridge.stores.removing[entry.entry_id] = entry.domain
            try:
                assert sandbox.channel is not None
                await sandbox.channel.call(
                    MSG_ENTRY_REMOVE, request, timeout=CLEANUP_TIMEOUT
                )
            finally:
                if bridge is not None:
                    del bridge.stores.removing[entry.entry_id]
        except (
            SandboxError,
            SandboxSourceError,
            ChannelClosedError,
            ChannelRemoteError,
            TimeoutError,
        ) as err:
            # The user wants the entry gone, so a broken worker must not keep it.
            _LOGGER.warning(
                "Sandbox %r could not clean up after deleted entry %s (%s): %s",
                group,
                entry.title,
                entry.domain,
                str(err) or "the cleanup did not finish in time",
            )

    async def async_remove_config_entry_device(
        self, entry: ConfigEntry, device: dr.DeviceEntry | dr.ChildDeviceEntry
    ) -> bool | None:
        """Ask the integration in the worker whether a device may be removed."""
        if entry.sandbox is None:
            return None
        result = await self._async_call(
            entry.sandbox,
            MSG_DEVICE_REMOVE,
            pb.DeviceRemove(
                entry_id=entry.entry_id, device=device_entry_to_proto(device)
            ),
        )
        return bool(result.ok)

    @callback
    def async_get_diagnostics_support(
        self,
    ) -> dict[str, tuple[bool, bool, list[str]]]:
        """Return the diagnostics that sandboxed domains offer."""
        return self._diagnostics

    async def async_get_diagnostics(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        device: dr.DeviceEntry | dr.ChildDeviceEntry | None = None,
    ) -> dict[str, Any]:
        """Collect diagnostics in the worker, beside the live integration."""
        if entry.sandbox is None:
            raise HomeAssistantError(f"{entry.title} does not run in the sandbox")
        request = pb.Diagnostics(entry_id=entry.entry_id)
        if device is not None:
            request.device.CopyFrom(device_entry_to_proto(device))
        result = await self._async_call(entry.sandbox, MSG_DIAGNOSTICS, request)
        return decode_json_dict(result.data)

    async def _async_call(self, group: str, msg_type: str, request: Any) -> Any:
        """Call a running worker and raise errors that the user can read."""
        sandbox = self._manager.get(group)
        if sandbox is None or sandbox.channel is None:
            raise HomeAssistantError(f"Sandbox {group!r} is not running")
        try:
            return await sandbox.channel.call(msg_type, request)
        except ChannelRemoteError as err:
            raise translate_remote_error(err) from err
        except ChannelClosedError as err:
            raise HomeAssistantError(f"Sandbox {group!r} stopped") from err

    async def _async_unload_main_side(self, group: str, entry: ConfigEntry) -> None:
        """Tear down the main-side proxies + platform slot for ``entry``."""
        if self._data is None:
            return
        bridge = self._data.bridges.get(group)
        if bridge is not None:
            await bridge.async_unload_entry(entry)

    async def _assignment_for_new_flow(self, handler_key: str) -> SandboxAssignment:
        """Decide where a new flow for ``handler_key`` should run."""
        if self._domains is not None and handler_key not in self._domains:
            return MAIN
        for existing in self._hass.config_entries.async_entries(handler_key):
            if (group := existing.sandbox) is not None:
                return SandboxAssignment(group=group)
        integration = await async_get_integration(self._hass, handler_key)
        if self._domains is None:
            return classify(integration)
        return SandboxAssignment(
            group=GROUP_BUILT_IN if integration.is_built_in else GROUP_CUSTOM
        )


def _apply_capabilities(entry: ConfigEntry, capabilities: pb.EntryCapabilities) -> None:
    """Fill the properties that core derives from the integration's own code."""
    for attribute, value in (
        ("_supports_options", capabilities.supports_options),
        ("_supports_reconfigure", capabilities.supports_reconfigure),
        ("_supported_subentry_types", decode_json_dict(capabilities.subentry_types)),
        ("supports_unload", capabilities.supports_unload),
        ("supports_remove_device", capabilities.supports_remove_device),
    ):
        object.__setattr__(entry, attribute, value)
    entry.clear_state_cache()


def _setup_error(
    result: pb.EntrySetupResult,
) -> ConfigEntryError | ConfigEntryNotReady:
    """Rebuild the error the integration raised, including its translation."""
    reason = result.reason if result.HasField("reason") else "sandbox refused setup"
    translation: dict[str, Any] = {}
    if result.HasField("translation_key"):
        translation = {
            "translation_domain": result.translation_domain,
            "translation_key": result.translation_key,
            "translation_placeholders": decode_json(result.translation_placeholders),
        }
    if not result.retry:
        return ConfigEntryError(reason, **translation)
    return ConfigEntryNotReady(
        reason,
        retry_after=result.retry_after if result.HasField("retry_after") else None,
        **translation,
    )


async def _entry_setup_payload(
    hass: HomeAssistant, entry: ConfigEntry
) -> pb.EntrySetup:
    """Build the typed ``EntrySetup`` message for ``sandbox/entry_setup``."""
    msg = entry_to_setup_proto(entry)
    msg.integration_source.CopyFrom(
        await async_resolve_integration_source(hass, entry.domain)
    )
    msg.core_config.CopyFrom(core_config_to_proto(hass.config))
    return msg


__all__ = ["SandboxFlowRouter"]
